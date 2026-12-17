"""Lightweight per-channel prompt cache and usage metering health diagnostics.

Distinguishes genuine cache misses (unstable prefixes or cold requests) from
upstream relay metering distortion (streaming paths that omit real usage
metering, report zero output, strip cached token counts, or omit tool payloads
from ``prompt_tokens``). A ``relay_metering_distorted`` status only indicates
that the client cannot observe real cache hits or output counts—it does not
imply upstream missed cache; actual cache billing should be verified on the
relay's billing statement.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

DEFAULT_MIN_ANOMALY_STREAK = 10
DEFAULT_RECENT_WINDOW = 30
DEFAULT_RECOVERY_STREAK = 3
DEFAULT_INPUT_UNDERREPORT_RATIO = 2.5
DEFAULT_CHARS_PER_TOKEN = 4.0

DIAGNOSIS_MESSAGES: dict[str, dict[str, str]] = {
    "zh-CN": {
        "healthy": "该通道缓存命中与用量计量正常。",
        "insufficient_data": "样本量不足或尚未观测到缓存命中，暂无法判断缓存健康状态。",
        "true_cache_miss": (
            "上游计量正常但系统前缀频繁变化，连续未命中缓存；"
            "建议检查系统提示词或工具定义稳定性。"
        ),
        "relay_cache_unsupported": (
            "系统前缀稳定且输出计量正常，但上游连续未报告缓存读取"
            "（可能为中转未透传或通道未开启缓存计数，请以中转账单为准）。"
        ),
        "relay_metering_distorted": (
            "中转流式未回传真实计量（仅代表客户端无法观测真实缓存与输出，"
            "不代表上游未命中缓存，请以中转账单为准）。"
        ),
    },
    "en-US": {
        "healthy": "Prompt cache hits and usage metering look healthy on this channel.",
        "insufficient_data": "Insufficient completed samples to classify cache health yet.",
        "true_cache_miss": (
            "Metering looks accurate while the system prefix changes across requests "
            "with sustained zero cache hits; check system prompt or tool stability."
        ),
        "relay_cache_unsupported": (
            "System prefix is stable and output metering looks normal, but cached tokens "
            "were not reported (the relay may not pass through cache metrics or enable "
            "caching; please refer to your relay billing statement)."
        ),
        "relay_metering_distorted": (
            "Relay streaming did not report real usage metering (this only means the "
            "client cannot observe real cache hits or output tokens, not that upstream "
            "missed cache; please refer to your relay billing statement)."
        ),
    },
}


def get_cache_health_message(status: str, *, locale: str = "zh-CN") -> str:
    """Return a clear user-facing diagnostic explanation for a channel health status."""
    normalized = (locale or "zh-CN").strip().lower()
    lang = "zh-CN" if normalized.startswith("zh") else "en-US"
    messages = DIAGNOSIS_MESSAGES[lang]
    return messages.get(status, messages["insufficient_data"])


def _normalize_scope_part(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _record_prefix_scope(record: Any) -> tuple[str | None, str | None, str | None]:
    return (
        _normalize_scope_part(_read_field(record, "umo")),
        _normalize_scope_part(_read_field(record, "conversation_id")),
        _normalize_scope_part(_read_field(record, "plugin_id")),
    )


def _read_field(record: Any, name: str, default: Any = None) -> Any:
    if isinstance(record, Mapping):
        return record.get(name, default)
    return getattr(record, name, default)


def _parse_wire_profile(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if isinstance(parsed, dict):
            return parsed
    return None


def _estimate_local_input_tokens(
    record: Any,
    wire_profile: dict[str, Any] | None,
) -> float | None:
    for key in ("local_input_est", "estimated_input", "local_est_input"):
        explicit = _read_field(record, key)
        if (
            isinstance(explicit, (int, float))
            and not isinstance(explicit, bool)
            and explicit > 0
        ):
            return float(explicit)

    if not wire_profile:
        return None
    total_chars = 0
    for key in ("system_chars", "history_chars", "tail_chars"):
        value = wire_profile.get(key)
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value > 0
        ):
            total_chars += int(value)
    if total_chars <= 0:
        return None
    return total_chars / DEFAULT_CHARS_PER_TOKEN


def _sort_key(indexed_record: tuple[int, Any]) -> tuple[int, float, int]:
    idx, record = indexed_record
    created_at = _read_field(record, "created_at")
    if isinstance(created_at, datetime):
        dt = (
            created_at.replace(tzinfo=UTC)
            if created_at.tzinfo is None
            else created_at.astimezone(UTC)
        )
        return (0, dt.timestamp(), idx)
    if isinstance(created_at, (int, float)) and not isinstance(created_at, bool):
        return (0, float(created_at), idx)
    return (1, 0.0, idx)


def evaluate_channel_cache_health(
    records: Iterable[Any],
    *,
    provider_id: str | None = None,
    provider_model: str | None = None,
    min_streak: int = DEFAULT_MIN_ANOMALY_STREAK,
    underreport_ratio: float = DEFAULT_INPUT_UNDERREPORT_RATIO,
    locale: str = "zh-CN",
    recent_window: int = DEFAULT_RECENT_WINDOW,
) -> dict[str, Any]:
    """Classify cache and metering health for one upstream provider channel.

    Args:
        records: Request usage records (ORM rows, SQLAlchemy ``Row`` objects,
            or plain dicts) for a single channel.
        provider_id: Optional explicit provider identifier override.
        provider_model: Optional explicit model identifier override.
        min_streak: Minimum consecutive anomaly count before flagging (default 10).
        underreport_ratio: Minimum ``local_est / reported_input`` ratio treated as
            severe input under-reporting (default 2.5).
        locale: Locale for ``diagnosis_message`` (defaults to ``"zh-CN"``).
        recent_window: Sliding tail window size used so recovered channels are
            not permanently locked into stale historical anomaly peaks.

    Returns:
        Structured health profile distinguishing ``healthy``, ``insufficient_data``,
        ``true_cache_miss``, ``relay_cache_unsupported``, and
        ``relay_metering_distorted`` (client-side metering unobservability only,
        not evidence of an upstream cache miss).
    """
    threshold = max(1, int(min_streak))
    ratio_threshold = float(underreport_ratio)
    window_size = max(int(recent_window), threshold * 3)
    recovery_threshold = min(DEFAULT_RECOVERY_STREAK, threshold)

    filtered: list[tuple[int, Any]] = []
    resolved_provider_id = provider_id
    resolved_model = provider_model
    for idx, record in enumerate(records):
        is_request = _read_field(record, "is_request")
        if is_request is False:
            continue
        status = _read_field(record, "status")
        if status is not None and status != "completed":
            continue
        if resolved_provider_id is None:
            pid = _read_field(record, "provider_id")
            if pid:
                resolved_provider_id = str(pid)
        if resolved_model is None:
            model = _read_field(record, "provider_model")
            if model:
                resolved_model = str(model)
        filtered.append((idx, record))

    filtered.sort(key=_sort_key)

    completed_count = len(filtered)
    recent_start = max(0, completed_count - window_size)
    covered = 0
    hits = 0
    covered_input = 0
    cached_total = 0

    cur_zero_output = max_zero_output = tail_healthy_output = 0
    cur_underreport = max_underreport = tail_accurate_input = 0
    cur_zero_cache = max_zero_cache = tail_cache_hits = 0

    recent_cur_zero_output = recent_max_zero_output = 0
    recent_cur_underreport = recent_max_underreport = 0
    recent_cur_zero_cache = recent_max_zero_cache = 0

    ratio_samples = 0
    ratio_sum = 0.0
    max_ratio = 0.0

    prev_system_hash_by_scope: dict[tuple[str | None, str | None, str | None], str] = {}
    prefix_pairs = 0
    stable_prefix_pairs = 0

    recent_prev_system_hash_by_scope: dict[
        tuple[str | None, str | None, str | None], str
    ] = {}
    recent_prefix_pairs = 0
    recent_stable_prefix_pairs = 0

    for pos, (_, record) in enumerate(filtered):
        in_recent = pos >= recent_start
        usage_source = _read_field(record, "usage_source")
        cached = _read_field(record, "token_input_cached")
        reported_input = _read_field(record, "token_input_reported")
        if reported_input is None:
            input_other = _read_field(record, "token_input_other")
            if input_other is not None:
                reported_input = input_other + (cached or 0)
        reported_output = _read_field(record, "token_output_reported")
        if reported_output is None:
            reported_output = _read_field(record, "token_output")
        wire_profile = _parse_wire_profile(_read_field(record, "wire_profile"))

        if (
            reported_input is not None
            and cached is not None
            and 0 <= cached <= reported_input
        ):
            covered += 1
            covered_input += reported_input
            cached_total += cached
            if cached > 0:
                hits += 1

        if reported_output == 0:
            cur_zero_output += 1
            tail_healthy_output = 0
            if cur_zero_output > max_zero_output:
                max_zero_output = cur_zero_output
            if in_recent:
                recent_cur_zero_output += 1
                if recent_cur_zero_output > recent_max_zero_output:
                    recent_max_zero_output = recent_cur_zero_output
        elif reported_output is not None and reported_output > 0:
            cur_zero_output = 0
            tail_healthy_output += 1
            if in_recent:
                recent_cur_zero_output = 0

        local_est = _estimate_local_input_tokens(record, wire_profile)
        if local_est is not None and reported_input is not None and reported_input > 0:
            ratio = local_est / reported_input
            ratio_samples += 1
            ratio_sum += ratio
            if ratio > max_ratio:
                max_ratio = ratio
            if ratio > ratio_threshold:
                cur_underreport += 1
                tail_accurate_input = 0
                if cur_underreport > max_underreport:
                    max_underreport = cur_underreport
                if in_recent:
                    recent_cur_underreport += 1
                    if recent_cur_underreport > recent_max_underreport:
                        recent_max_underreport = recent_cur_underreport
            else:
                cur_underreport = 0
                tail_accurate_input += 1
                if in_recent:
                    recent_cur_underreport = 0

        if cached is not None and (
            reported_input is not None or usage_source is not None
        ):
            if cached == 0:
                cur_zero_cache += 1
                tail_cache_hits = 0
                if cur_zero_cache > max_zero_cache:
                    max_zero_cache = cur_zero_cache
                if in_recent:
                    recent_cur_zero_cache += 1
                    if recent_cur_zero_cache > recent_max_zero_cache:
                        recent_max_zero_cache = recent_cur_zero_cache
            elif cached > 0:
                cur_zero_cache = 0
                tail_cache_hits += 1
                if in_recent:
                    recent_cur_zero_cache = 0

        sys_hash = (
            wire_profile.get("system")
            if wire_profile and isinstance(wire_profile.get("system"), str)
            else None
        )
        if sys_hash:
            prefix_scope = _record_prefix_scope(record)
            prev_hash = prev_system_hash_by_scope.get(prefix_scope)
            if prev_hash is not None:
                prefix_pairs += 1
                if sys_hash == prev_hash:
                    stable_prefix_pairs += 1
            prev_system_hash_by_scope[prefix_scope] = sys_hash

            if in_recent:
                recent_prev_hash = recent_prev_system_hash_by_scope.get(prefix_scope)
                if recent_prev_hash is not None:
                    recent_prefix_pairs += 1
                    if sys_hash == recent_prev_hash:
                        recent_stable_prefix_pairs += 1
                recent_prev_system_hash_by_scope[prefix_scope] = sys_hash

    anomalies: list[str] = []
    if cur_zero_output >= threshold or (
        recent_max_zero_output >= threshold and tail_healthy_output < recovery_threshold
    ):
        anomalies.append("zero_reported_output")
    if cur_underreport >= threshold or (
        recent_max_underreport >= threshold and tail_accurate_input < recovery_threshold
    ):
        anomalies.append("input_underreported")
    if cur_zero_cache >= threshold or (
        recent_max_zero_cache >= threshold and tail_cache_hits < recovery_threshold
    ):
        anomalies.append("sustained_zero_cache")

    effective_prefix_pairs = (
        recent_prefix_pairs if recent_prefix_pairs > 0 else prefix_pairs
    )
    effective_stable_pairs = (
        recent_stable_prefix_pairs if recent_prefix_pairs > 0 else stable_prefix_pairs
    )
    prefix_ratio = (
        (effective_stable_pairs / effective_prefix_pairs)
        if effective_prefix_pairs
        else None
    )
    prefix_stable = (
        prefix_ratio is not None and effective_stable_pairs >= 1 and prefix_ratio >= 0.5
    )

    if "zero_reported_output" in anomalies or "input_underreported" in anomalies:
        status = "relay_metering_distorted"
        cache_diagnosis = (
            "relay_unreported_or_unsupported"
            if "sustained_zero_cache" in anomalies
            else "metering_distorted"
        )
    elif "sustained_zero_cache" in anomalies:
        if prefix_stable:
            status = "relay_cache_unsupported"
            cache_diagnosis = "relay_unreported_or_unsupported"
        else:
            status = "true_cache_miss"
            cache_diagnosis = "true_cache_miss"
    elif hits > 0:
        status = "healthy"
        cache_diagnosis = "healthy"
    else:
        status = "insufficient_data"
        cache_diagnosis = "insufficient_data"

    return {
        "provider_id": resolved_provider_id or "unknown",
        "provider_model": resolved_model or "Unknown",
        "status": status,
        "cache_diagnosis": cache_diagnosis,
        "diagnosis_message": get_cache_health_message(status, locale=locale),
        "anomalies": anomalies,
        "requests": completed_count,
        "covered": covered,
        "hits": hits,
        "request_hit_rate": hits / covered if covered else None,
        "input_hit_rate": cached_total / covered_input if covered_input else None,
        "streaks": {
            "zero_reported_output": max_zero_output,
            "input_underreported": max_underreport,
            "sustained_zero_cache": max_zero_cache,
            "current_zero_reported_output": cur_zero_output,
            "current_input_underreported": cur_underreport,
            "current_sustained_zero_cache": cur_zero_cache,
        },
        "prefix_stability": {
            "pairs": effective_prefix_pairs,
            "stable_pairs": effective_stable_pairs,
            "ratio": round(prefix_ratio, 4) if prefix_ratio is not None else None,
        },
        "input_est_ratio": {
            "samples": ratio_samples,
            "avg": round(ratio_sum / ratio_samples, 3) if ratio_samples else None,
            "max": round(max_ratio, 3) if ratio_samples else None,
        },
    }


def summarize_channels_cache_health(
    records: Iterable[Any],
    *,
    min_streak: int = DEFAULT_MIN_ANOMALY_STREAK,
    underreport_ratio: float = DEFAULT_INPUT_UNDERREPORT_RATIO,
    locale: str = "zh-CN",
) -> list[dict[str, Any]]:
    """Group completed request records by ``(provider_id, provider_model)`` and diagnose each."""
    grouped: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for record in records:
        if _read_field(record, "is_request") is False:
            continue
        status = _read_field(record, "status")
        if status is not None and status != "completed":
            continue
        pid = str(_read_field(record, "provider_id") or "unknown")
        model = str(_read_field(record, "provider_model") or "Unknown")
        grouped[(pid, model)].append(record)

    profiles = [
        evaluate_channel_cache_health(
            items,
            provider_id=pid,
            provider_model=model,
            min_streak=min_streak,
            underreport_ratio=underreport_ratio,
            locale=locale,
        )
        for (pid, model), items in grouped.items()
    ]
    profiles.sort(
        key=lambda item: (
            -item["requests"],
            item["provider_id"],
            item["provider_model"],
        )
    )
    return profiles
