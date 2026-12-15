from __future__ import annotations

import ast
import asyncio
import platform
import re
import threading
import time
import traceback
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from functools import cmp_to_key
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

import aiohttp
import psutil
from packaging.version import InvalidVersion, Version
from sqlmodel import col, func, select

from astrbot.core import DEMO_MODE, logger
from astrbot.core.astr_agent_runtime.computer.process_sandbox import (
    get_process_sandbox_status,
)
from astrbot.core.config import VERSION
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.core_lifecycle import AstrBotCoreLifecycle
from astrbot.core.dashboard_assets import (
    get_dashboard_version,
)
from astrbot.core.db import BaseDatabase
from astrbot.core.db.chat_usage import chat_usage
from astrbot.core.db.po import PlatformStat, ProviderStat
from astrbot.core.desktop_runtime import (
    DESKTOP_MANAGED_RESTART_MESSAGE,
    is_desktop_managed_backend,
    is_desktop_session_auth_enabled,
)
from astrbot.core.umo_alias import build_umo_alias_map, serialize_umo_alias
from astrbot.core.utils.astrbot_path import get_astrbot_data_path, get_astrbot_path
from astrbot.core.utils.auth_password import (
    is_default_dashboard_password,
    is_md5_dashboard_password,
)
from astrbot.core.utils.storage_cleaner import StorageCleaner
from astrbot.core.utils.version_comparator import VersionComparator
from astrbot.dashboard.password_state import (
    get_dashboard_password_hash,
    is_password_change_required,
    is_password_storage_upgraded,
)


class StatServiceError(Exception):
    pass


# Speed tests download real payloads, so these budgets stop a single click
# from pulling tens of megabytes.
_SPEED_SAMPLE_SECONDS = 6.0
_SPEED_SAMPLE_MAX_BYTES = 4 * 1024 * 1024
# The simple index page of one package lists every release ever published, so
# it can grow without bound on a misbehaving or hostile mirror.
_PACKAGE_PAGE_MAX_BYTES = 8 * 1024 * 1024
_PIP_USER_AGENT = "pip/24.3.1"
# A real repository asset the dashboard downloads (the t2i runtime bundle),
# large enough to produce a meaningful throughput number.
_GITHUB_SPEED_TARGET_URL = (
    "https://github.com/AstrBotDevs/AstrBot/raw/refs/heads/master/"
    "astrbot/core/utils/t2i/template/shiki_runtime.iife.js"
)


class StatService:
    def __init__(
        self,
        db_helper: BaseDatabase,
        core_lifecycle: AstrBotCoreLifecycle,
        config: AstrBotConfig,
        *,
        dashboard_static_folder: str | None = None,
    ) -> None:
        self.db_helper = db_helper
        self.core_lifecycle = core_lifecycle
        self.config = config
        self.dashboard_static_folder = dashboard_static_folder
        self.storage_cleaner = StorageCleaner(config)

        self.runtime = {
            "os": platform.system().lower(),
            "arch": platform.machine(),
            "sandbox": get_process_sandbox_status().copy(),
        }

    async def restart_core(self) -> None:
        if DEMO_MODE:
            raise StatServiceError(
                "You are not permitted to do this operation in demo mode"
            )
        if is_desktop_managed_backend():
            raise StatServiceError(DESKTOP_MANAGED_RESTART_MESSAGE)

        await self.core_lifecycle.restart()

    @staticmethod
    def get_running_time_components(total_seconds: int):
        minutes, seconds = divmod(total_seconds, 60)
        hours, minutes = divmod(minutes, 60)
        return {"hours": hours, "minutes": minutes, "seconds": seconds}

    async def is_default_cred(self):
        if is_desktop_session_auth_enabled():
            return False
        password_change_required = await is_password_change_required(
            self.db_helper,
            self.config,
        )
        if password_change_required:
            return not DEMO_MODE

        storage_upgraded = await is_password_storage_upgraded(
            self.db_helper,
            self.config,
        )
        if not storage_upgraded:
            return False

        username = self.config["dashboard"]["username"]
        password = get_dashboard_password_hash(self.config, upgraded=True)
        return (
            username == "astrbot" and is_default_dashboard_password(password)
        ) and not DEMO_MODE

    async def get_version(self) -> dict:
        if is_desktop_session_auth_enabled():
            return {
                "version": VERSION,
                "dashboard_version": await get_dashboard_version(
                    self.dashboard_static_folder
                ),
                "change_pwd_hint": False,
                "md5_pwd_hint": False,
                "password_upgrade_required": False,
                "runtime": self.runtime,
            }
        storage_upgraded = await is_password_storage_upgraded(
            self.db_helper,
            self.config,
        )
        password = get_dashboard_password_hash(
            self.config,
            upgraded=storage_upgraded,
        )

        md5_pwd_hint = is_md5_dashboard_password(password)
        return {
            "version": VERSION,
            "dashboard_version": await get_dashboard_version(
                self.dashboard_static_folder
            ),
            "change_pwd_hint": await self.is_default_cred(),
            "md5_pwd_hint": md5_pwd_hint,
            "password_upgrade_required": not storage_upgraded,
            "runtime": self.runtime,
        }

    async def get_public_versions(
        self,
        dashboard_static_folder: str | None = None,
    ) -> dict:
        """Return version details that are safe to expose before login.

        Args:
            dashboard_static_folder: Static WebUI dist directory currently served by
                the dashboard. Defaults to the directory configured on the service.

        Returns:
            Public WebUI and AstrBot version information.
        """

        def read_code_version() -> str | None:
            """Read the AstrBot code version from the package file.

            Returns:
                The version string from disk, or None when it is unavailable.
            """

            version_file = Path(get_astrbot_path()) / "astrbot" / "__init__.py"
            module = ast.parse(version_file.read_text(encoding="utf-8"))
            for statement in module.body:
                if not isinstance(statement, ast.Assign):
                    continue
                if not any(
                    isinstance(target, ast.Name) and target.id == "__version__"
                    for target in statement.targets
                ):
                    continue
                if isinstance(statement.value, ast.Constant) and isinstance(
                    statement.value.value,
                    str,
                ):
                    return statement.value.value.strip()
                return None
            return None

        dashboard_version = None
        try:
            dashboard_version = await get_dashboard_version(
                dashboard_static_folder
                if dashboard_static_folder is not None
                else self.dashboard_static_folder
            )
        except Exception as exc:
            logger.warning("Failed to read public WebUI version: %s", exc)

        code_version = None
        try:
            code_version = await asyncio.to_thread(read_code_version)
        except Exception as exc:
            logger.warning("Failed to read AstrBot code version from disk: %s", exc)

        return {
            "webui_version": dashboard_version,
            "astrbot_version": VERSION,
            "astrbot_code_version": code_version,
        }

    def get_start_time(self) -> dict:
        return {"start_time": self.core_lifecycle.start_time}

    async def get_storage_status(self) -> dict:
        try:
            return await asyncio.to_thread(self.storage_cleaner.get_status)
        except Exception as exc:
            logger.error("获取存储占用失败", exc_info=True)
            raise StatServiceError(
                "获取存储占用失败，请查看后端日志了解详情。"
            ) from exc

    async def cleanup_storage(self, target: str) -> dict:
        try:
            return await asyncio.to_thread(self.storage_cleaner.cleanup, target)
        except ValueError as exc:
            raise StatServiceError(str(exc)) from exc
        except Exception as exc:
            logger.error("清理存储失败", exc_info=True)
            raise StatServiceError("清理存储失败，请查看后端日志了解详情。") from exc

    async def _get_daily_usage(self) -> dict:
        """Aggregate today's usage and the previous calendar day's usage.

        Returns:
            Daily token and platform message totals, plus distinct sessions with
            chat model activity, using the server's local calendar dates.
        """
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        result = {}
        async with self.db_helper.get_db() as session:
            for label, start in (
                ("today", today),
                ("yesterday", today - timedelta(days=1)),
            ):
                end = start + timedelta(days=1)
                # Platform counters use local timestamps; provider records use UTC.
                start_utc = start.astimezone(UTC).replace(tzinfo=None)
                end_utc = end.astimezone(UTC).replace(tzinfo=None)
                messages = (
                    await session.execute(
                        select(func.coalesce(func.sum(PlatformStat.count), 0)).where(
                            # Legacy counters omit fractional seconds at midnight.
                            func.date(PlatformStat.timestamp) == start.date(),
                        )
                    )
                ).scalar_one()
                tokens, active_sessions = (
                    await session.execute(
                        select(
                            func.coalesce(
                                func.sum(
                                    func.coalesce(chat_usage.c.token_input_other, 0)
                                    + func.coalesce(chat_usage.c.token_input_cached, 0)
                                    + func.coalesce(chat_usage.c.token_output, 0)
                                ),
                                0,
                            ),
                            func.count(
                                func.distinct(func.nullif(chat_usage.c.umo, ""))
                            ),
                        ).where(
                            chat_usage.c.created_at >= start_utc,
                            chat_usage.c.created_at < end_utc,
                        )
                    )
                ).one()
                result[label] = {
                    "tokens": tokens,
                    "messages": messages,
                    "active_sessions": active_sessions,
                }
        return result

    async def get_stat(
        self,
        offset_sec: int,
        end_ts: int | None = None,
        sections: str | None = None,
    ) -> dict:
        """Return only the requested categories of usage and runtime statistics.

        Args:
            offset_sec: Rolling window in seconds for message trends and rankings.
                Daily usage always follows server-local calendar dates.
            sections: Comma-separated messages, daily_usage, process, system, or
                instances. Omit to collect all categories.
            end_ts: Explicit window end (unix seconds). Omit to use current time.
                A non-positive offset_sec opens the full window since deployment.

        Returns:
            Statistics in the existing response shape, omitting unrequested fields.

        Raises:
            StatServiceError: If sections are invalid or statistics cannot be collected.
        """
        available_sections = {
            "messages",
            "daily_usage",
            "process",
            "system",
            "instances",
        }
        requested = (
            available_sections
            if sections is None
            else {section.strip() for section in sections.split(",")}
        )
        if not requested <= available_sections:
            raise StatServiceError(
                "sections must be a comma-separated list of: "
                "messages, daily_usage, process, system, instances"
            )

        try:
            result = {}
            if "messages" in requested:
                now = int(end_ts) if end_ts else int(time.time())
                if offset_sec and offset_sec > 0:
                    start_time = now - offset_sec
                else:
                    # offset_sec <= 0 opens the full window since deployment.
                    async with self.db_helper.get_db() as session:
                        earliest = (
                            await session.execute(
                                select(func.min(PlatformStat.timestamp)),
                            )
                        ).scalar_one_or_none()
                    if isinstance(earliest, datetime):
                        start_time = int(earliest.timestamp())
                    elif earliest is not None:
                        start_time = int(earliest)
                    else:
                        start_time = now - 86400
                    start_time = min(start_time, now)

                window_start = datetime.fromtimestamp(start_time)
                # Exclusive upper bound keeps records written in the same second
                # (they carry microseconds) inside the window.
                window_end = datetime.fromtimestamp(now + 1)
                async with self.db_helper.get_db() as session:
                    platform_result = await session.execute(
                        select(PlatformStat)
                        .where(
                            PlatformStat.timestamp >= window_start,
                            PlatformStat.timestamp < window_end,
                        )
                        .order_by(col(PlatformStat.timestamp), col(PlatformStat.id)),
                    )
                    rows = [
                        (
                            int(row.timestamp.timestamp()),
                            row.count,
                            row.platform_id,
                            row.platform_type,
                        )
                        for row in platform_result.scalars().all()
                    ]
                    total_messages = (
                        await session.execute(
                            select(func.coalesce(func.sum(PlatformStat.count), 0)),
                        )
                    ).scalar_one()

                # Windows longer than 7 days use daily buckets so a month or
                # all-time range does not overwhelm the frontend chart.
                span_seconds = max(0, now - start_time)
                bucket_step = 3600 if span_seconds <= 7 * 86400 else 86400
                message_time_based_stats = []
                idx = 0
                for bucket_end in range(start_time, now, bucket_step):
                    cnt = 0
                    while idx < len(rows) and rows[idx][0] < bucket_end:
                        cnt += rows[idx][1]
                        idx += 1
                    message_time_based_stats.append([bucket_end, cnt])
                # Merge the trailing records into the last bucket so the tail
                # of the window is not dropped.
                if idx < len(rows):
                    tail_count = sum(row[1] for row in rows[idx:])
                    if message_time_based_stats:
                        message_time_based_stats[-1][1] += tail_count
                    else:
                        message_time_based_stats.append([now, tail_count])

                per_platform: dict[str, int] = defaultdict(int)
                platform_type_by_id: dict[str, str] = {}
                for _, count, platform_id, platform_type in rows:
                    per_platform[platform_id] += count
                    # The last row for an instance supplies its most recent type.
                    platform_type_by_id[platform_id] = platform_type
                result.update(
                    {
                        "message_count": total_messages,
                        "range_message_count": sum(row[1] for row in rows),
                        "message_time_series": message_time_based_stats,
                        "range_start": start_time,
                        "range_end": now,
                        "bucket_seconds": bucket_step,
                        "platform": [
                            {
                                "name": platform_id,
                                "platform_type": platform_type_by_id[platform_id],
                                "count": count,
                                "timestamp": int(window_start.timestamp()),
                            }
                            for platform_id, count in per_platform.items()
                        ],
                    }
                )

            if "daily_usage" in requested:
                result["daily_usage"] = await self._get_daily_usage()

            if requested & {"process", "system"}:
                memory = psutil.virtual_memory()
                uptime_seconds = max(
                    0, int(time.time()) - self.core_lifecycle.start_time
                )

            if "process" in requested:
                process = psutil.Process()
                process_cpu = await asyncio.to_thread(process.cpu_percent, 0.5)
                cpu_percent = process_cpu / (psutil.cpu_count() or 1)
                result.update(
                    {
                        "running": self.get_running_time_components(uptime_seconds),
                        "start_time": self.core_lifecycle.start_time,
                        "cpu_percent": round(cpu_percent, 1),
                        "memory": {
                            "process": process.memory_info().rss >> 20,
                            "system": memory.total >> 20,
                        },
                        "thread_count": threading.active_count(),
                    }
                )

            if "system" in requested:
                try:
                    # psutil's Windows extension requires a string rather than a Path.
                    disk = await asyncio.to_thread(
                        psutil.disk_usage, str(Path(get_astrbot_data_path()))
                    )
                    disk_usage = {
                        "used": disk.used,
                        "total": disk.total,
                        "percent": disk.percent,
                    }
                except OSError:
                    disk_usage = None
                result["system"] = {
                    "uptime_seconds": uptime_seconds,
                    "cpu_percent": await asyncio.to_thread(psutil.cpu_percent, 0.1),
                    "memory": {
                        "used": memory.total - memory.available,
                        "total": memory.total,
                        "percent": memory.percent,
                    },
                    "disk": disk_usage,
                }

            if "instances" in requested:
                plugins = self.core_lifecycle.star_context.get_all_stars()
                result.update(
                    {
                        "platform_count": len(
                            self.core_lifecycle.platform_manager.get_insts()
                        ),
                        "plugin_count": len(plugins),
                        "plugins": [
                            {
                                "name": getattr(
                                    plugin, "name", plugin.__class__.__name__
                                ),
                                "version": getattr(plugin, "version", "1.0.0"),
                                "is_enabled": True,
                            }
                            for plugin in plugins
                        ],
                    }
                )
            return result
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise StatServiceError(str(exc)) from exc

    @staticmethod
    def _ensure_aware_utc(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    async def get_provider_token_stats(
        self,
        days: int = 1,
        start_ts: int | None = None,
        end_ts: int | None = None,
    ) -> dict:
        try:
            local_tz = datetime.now().astimezone().tzinfo or UTC
            now_local = (
                datetime.fromtimestamp(int(end_ts), local_tz)
                if end_ts
                else datetime.now(local_tz)
            )
            # Exclusive upper bound keeps records in the same second inside the window.
            window_end_local = now_local + timedelta(seconds=1)

            # Three modes: custom start_ts/end_ts; days > 0 presets (1/3/7/30);
            # days <= 0 for all-time since the earliest internal usage record.
            if start_ts:
                range_start_local = datetime.fromtimestamp(int(start_ts), local_tz)
            elif days and days > 0:
                range_start_local = now_local - timedelta(days=days)
            else:
                async with self.db_helper.get_db() as session:
                    earliest = (
                        await session.execute(
                            select(func.min(ProviderStat.created_at)).where(
                                ProviderStat.agent_type == "internal",
                            ),
                        )
                    ).scalar_one_or_none()
                if isinstance(earliest, datetime):
                    range_start_local = self._ensure_aware_utc(earliest).astimezone(
                        local_tz
                    )
                elif earliest is not None:
                    range_start_local = datetime.fromtimestamp(int(earliest), local_tz)
                else:
                    range_start_local = now_local - timedelta(days=1)

            range_start_local = min(range_start_local, now_local)
            # Long windows use daily buckets to bound the number of data points.
            if now_local - range_start_local <= timedelta(days=7):
                bucket_step = timedelta(hours=1)
            else:
                bucket_step = timedelta(days=1)
            range_start_local = range_start_local.replace(
                minute=0, second=0, microsecond=0
            )
            if bucket_step >= timedelta(days=1):
                bucket_start_local = range_start_local.replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
            else:
                bucket_start_local = range_start_local

            today_start_local = now_local.replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            query_start_local = min(range_start_local, today_start_local)
            query_start_utc = query_start_local.astimezone(UTC)
            query_end_utc = window_end_local.astimezone(UTC)

            async with self.db_helper.get_db() as session:
                result = await session.execute(
                    select(chat_usage).where(
                        chat_usage.c.created_at >= query_start_utc,
                        chat_usage.c.created_at < query_end_utc,
                    )
                )
                records = result.all()

            bucket_timestamps: list[int] = []
            bucket_cursor = bucket_start_local
            while bucket_cursor <= now_local:
                bucket_timestamps.append(int(bucket_cursor.timestamp() * 1000))
                bucket_cursor += bucket_step
            if not bucket_timestamps:
                bucket_timestamps.append(int(range_start_local.timestamp() * 1000))

            trend_by_provider: dict[str, dict[int, int]] = defaultdict(
                lambda: defaultdict(int)
            )
            total_by_provider: dict[str, int] = defaultdict(int)
            total_by_umo: dict[str, int] = defaultdict(int)
            total_by_plugin: dict[str, int] = defaultdict(int)
            calls_by_plugin: dict[str, int] = defaultdict(int)
            total_by_bucket: dict[int, int] = defaultdict(int)
            range_total_tokens = 0
            range_input_tokens = 0
            range_cached_input_tokens = 0
            range_total_output_tokens = 0
            range_total_calls = 0
            range_unknown_usage_calls = 0
            range_success_calls = 0
            range_ttft_total_ms = 0.0
            range_ttft_samples = 0
            range_duration_total_ms = 0.0
            range_duration_samples = 0
            today_by_model: dict[str, int] = defaultdict(int)
            today_by_provider: dict[str, int] = defaultdict(int)
            today_total_tokens = 0
            today_total_calls = 0

            for record in records:
                created_at_utc = self._ensure_aware_utc(record.created_at)
                created_at_local = created_at_utc.astimezone(local_tz)
                cached_input = record.token_input_cached or 0
                input_tokens = (record.token_input_other or 0) + cached_input
                token_total = input_tokens + (record.token_output or 0)
                provider_id = record.provider_id or "unknown"
                provider_model = record.provider_model or "Unknown"

                if range_start_local <= created_at_local < window_end_local:
                    if bucket_step >= timedelta(days=1):
                        bucket_local = created_at_local.replace(
                            hour=0, minute=0, second=0, microsecond=0
                        )
                    else:
                        bucket_local = created_at_local.replace(
                            minute=0, second=0, microsecond=0
                        )
                    bucket_ts = int(bucket_local.timestamp() * 1000)
                    trend_by_provider[provider_id][bucket_ts] += token_total
                    total_by_provider[provider_id] += token_total
                    if record.umo:
                        total_by_umo[record.umo] += token_total
                    total_by_bucket[bucket_ts] += token_total
                    range_total_tokens += token_total
                    range_input_tokens += input_tokens
                    range_cached_input_tokens += cached_input
                    range_total_calls += 1
                    if record.is_request:
                        if record.plugin_id:
                            total_by_plugin[record.plugin_id] += token_total
                            calls_by_plugin[record.plugin_id] += 1
                        if record.token_input_other is None:
                            range_unknown_usage_calls += 1
                    # Historical turn statistics counted every status except error.
                    if record.status == "completed" or (
                        not record.is_request and record.status != "error"
                    ):
                        range_success_calls += 1
                    if (record.time_to_first_token or 0) > 0:
                        range_ttft_total_ms += record.time_to_first_token * 1000
                        range_ttft_samples += 1
                    if record.duration > 0:
                        range_duration_total_ms += record.duration * 1000
                        range_duration_samples += 1
                        range_total_output_tokens += record.token_output or 0

                if today_start_local <= created_at_local < window_end_local:
                    today_total_calls += 1
                    today_total_tokens += token_total
                    today_by_model[provider_model] += token_total
                    today_by_provider[provider_id] += token_total

            sorted_provider_ids = sorted(
                total_by_provider.keys(),
                key=lambda item: total_by_provider[item],
                reverse=True,
            )

            series = [
                {
                    "name": provider_id,
                    "data": [
                        [bucket_ts, trend_by_provider[provider_id].get(bucket_ts, 0)]
                        for bucket_ts in bucket_timestamps
                    ],
                    "total_tokens": total_by_provider[provider_id],
                }
                for provider_id in sorted_provider_ids
            ]

            total_series = [
                [bucket_ts, total_by_bucket.get(bucket_ts, 0)]
                for bucket_ts in bucket_timestamps
            ]

            today_by_model_data = [
                {"provider_model": model_name, "tokens": tokens}
                for model_name, tokens in sorted(
                    today_by_model.items(),
                    key=lambda item: item[1],
                    reverse=True,
                )
            ]
            today_by_provider_data = [
                {"provider_id": provider_id, "tokens": tokens}
                for provider_id, tokens in sorted(
                    today_by_provider.items(),
                    key=lambda item: item[1],
                    reverse=True,
                )
            ]
            range_by_provider_data = [
                {"provider_id": provider_id, "tokens": tokens}
                for provider_id, tokens in sorted(
                    total_by_provider.items(),
                    key=lambda item: item[1],
                    reverse=True,
                )
            ]
            platform_type_by_id = {"webchat": "webchat"}
            for platform_config in self.config.get("platform", []):
                platform_id = platform_config.get("id")
                platform_type = platform_config.get("type")
                if platform_id and platform_type:
                    platform_type_by_id[str(platform_id)] = str(platform_type)
            alias_map = build_umo_alias_map(
                await self.db_helper.get_umo_aliases(list(total_by_umo))
            )
            range_by_umo_data = []
            for umo, tokens in sorted(
                total_by_umo.items(),
                key=lambda item: item[1],
                reverse=True,
            ):
                alias_info = serialize_umo_alias(alias_map.get(umo), umo)
                range_by_umo_data.append(
                    {
                        "umo": umo,
                        "display_name": alias_info["display_name"],
                        "platform_type": platform_type_by_id.get(
                            umo.split(":", 1)[0],
                            umo.split(":", 1)[0],
                        ),
                        "tokens": tokens,
                    }
                )

            return {
                "days": days,
                "bucket_seconds": int(bucket_step.total_seconds()),
                "range_start": int(range_start_local.timestamp()),
                "range_end": int(now_local.timestamp()),
                "trend": {
                    "series": series,
                    "total_series": total_series,
                },
                "range_total_tokens": range_total_tokens,
                "range_total_calls": range_total_calls,
                "range_unknown_usage_calls": range_unknown_usage_calls,
                "range_avg_ttft_ms": (
                    range_ttft_total_ms / range_ttft_samples
                    if range_ttft_samples
                    else 0
                ),
                "range_avg_duration_ms": (
                    range_duration_total_ms / range_duration_samples
                    if range_duration_samples
                    else 0
                ),
                "range_avg_tpm": (
                    range_total_output_tokens / (range_duration_total_ms / 1000 / 60)
                    if range_duration_total_ms > 0
                    else 0
                ),
                "range_success_rate": (
                    range_success_calls / range_total_calls if range_total_calls else 0
                ),
                "range_cache_hit_rate": (
                    range_cached_input_tokens / range_input_tokens
                    if range_input_tokens
                    else None
                ),
                "range_by_provider": range_by_provider_data,
                "range_by_umo": range_by_umo_data,
                "range_by_plugin": [
                    {
                        "plugin_id": plugin_id,
                        "tokens": total_by_plugin[plugin_id],
                        "calls": calls_by_plugin[plugin_id],
                    }
                    for plugin_id in sorted(
                        total_by_plugin,
                        key=lambda plugin_id: (
                            -total_by_plugin[plugin_id],
                            -calls_by_plugin[plugin_id],
                            plugin_id,
                        ),
                    )
                ],
                "today_total_tokens": today_total_tokens,
                "today_total_calls": today_total_calls,
                "today_by_model": today_by_model_data,
                "today_by_provider": today_by_provider_data,
            }
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise StatServiceError(f"Error: {exc!s}") from exc

    async def test_ghproxy_connection(self, proxy_url: str | None) -> dict:
        try:
            target_url = "https://github.com/AstrBotDevs/AstrBot/raw/refs/heads/master/.python-version"
            # An empty proxy_url means "no acceleration", so GitHub is tested directly.
            normalized_proxy = (proxy_url or "").strip().rstrip("/")
            test_url = (
                f"{normalized_proxy}/{target_url}" if normalized_proxy else target_url
            )
            start_time = time.time()

            async with (
                aiohttp.ClientSession() as session,
                session.get(
                    test_url,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as response,
            ):
                if response.status == 200:
                    end_time = time.time()
                    _ = await response.text()
                    return {
                        "latency": round((end_time - start_time) * 1000, 2),
                    }
                raise StatServiceError(f"Failed. Status code: {response.status}")
        except StatServiceError:
            raise
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise StatServiceError(f"Error: {exc!s}") from exc

    async def test_pypi_index_connection(self, index_url: str | None) -> dict:
        """Check whether a PyPI index (mirror) answers requests.

        Only the response headers are awaited: a simple index page can be very
        large, so the body is never downloaded.

        Args:
            index_url: Base URL of the PyPI index, e.g.
                ``https://mirrors.aliyun.com/pypi/simple/``.

        Returns:
            A dict with the round trip latency in milliseconds.

        Raises:
            StatServiceError: If the URL is missing, malformed, or unreachable.
        """
        try:
            normalized_url = (index_url or "").strip().rstrip("/")
            if not normalized_url:
                raise StatServiceError("index_url is required")

            parsed = urlparse(normalized_url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise StatServiceError("index_url must be a valid http(s) URL")

            start_time = time.time()
            async with (
                aiohttp.ClientSession() as session,
                session.get(
                    f"{normalized_url}/",
                    # Some mirrors reject non-pip user agents, so mimic pip itself.
                    headers={"User-Agent": _PIP_USER_AGENT},
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as response,
            ):
                if response.status == 200:
                    end_time = time.time()
                    return {
                        "latency": round((end_time - start_time) * 1000, 2),
                    }
                raise StatServiceError(f"Failed. Status code: {response.status}")
        except StatServiceError:
            raise
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise StatServiceError(f"Error: {exc!s}") from exc

    async def measure_pypi_index_speed(self, index_url: str | None) -> dict:
        """Download a real wheel from a PyPI index and report the throughput.

        The speed test pulls an actual package file, so the result reflects what
        ``pip install`` would experience instead of a bare round trip. Only the
        first few megabytes and seconds are sampled so slow mirrors answer fast.

        The package listing page is streamed with a hard byte budget, so a
        misbehaving mirror cannot push an unbounded page into memory.

        Args:
            index_url: Base URL of the PyPI index, e.g.
                ``https://mirrors.aliyun.com/pypi/simple/``.

        Returns:
            A dict with the throughput in MB/s, the sampled byte count, and the
            elapsed seconds.

        Raises:
            StatServiceError: If the URL is missing, malformed, or unreachable.
        """
        try:
            normalized_url = (index_url or "").strip().rstrip("/")
            if not normalized_url:
                raise StatServiceError("index_url is required")

            parsed = urlparse(normalized_url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise StatServiceError("index_url must be a valid http(s) URL")

            async with aiohttp.ClientSession() as session:
                # pip ships a single platform independent wheel and every mirror
                # serves the same file, which keeps the numbers comparable.
                package_page_url = f"{normalized_url}/pip/"
                async with session.get(
                    package_page_url,
                    headers={"User-Agent": _PIP_USER_AGENT},
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as response:
                    if response.status != 200:
                        raise StatServiceError(
                            f"Failed. Status code: {response.status}"
                        )
                    # Stream the page and reject it as soon as it exceeds the
                    # budget, so an oversized or endless response cannot be
                    # buffered into memory first.
                    page_bytes = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        page_bytes += chunk
                        if len(page_bytes) > _PACKAGE_PAGE_MAX_BYTES:
                            raise StatServiceError(
                                "Package page from this index is too large "
                                f"(over {_PACKAGE_PAGE_MAX_BYTES // 1048576} MB)"
                            )
                    page = page_bytes.decode(
                        response.charset or "utf-8", errors="replace"
                    )

                class _AnchorHrefParser(HTMLParser):
                    """Collect ``href`` values of anchor tags from a simple index.

                    A real parser is used instead of a regex so that valid markup
                    with single quotes, unquoted values, or uppercase ``HREF``
                    is handled; tag and attribute names arrive lowercased.
                    """

                    def __init__(self) -> None:
                        super().__init__(convert_charrefs=True)
                        self.hrefs: list[str] = []

                    def handle_starttag(
                        self, tag: str, attrs: list[tuple[str, str | None]]
                    ) -> None:
                        if tag != "a":
                            return
                        for name, value in attrs:
                            if name == "href" and value:
                                self.hrefs.append(value)

                anchor_parser = _AnchorHrefParser()
                anchor_parser.feed(page)
                anchor_parser.close()

                wheels: list[tuple[Version, str]] = []
                for href in anchor_parser.hrefs:
                    # Simple indexes append a "#sha256=..." fragment.
                    href = href.split("#", 1)[0]
                    file_name = href.rsplit("/", 1)[-1]
                    suffix = "-py3-none-any.whl"
                    if not (
                        file_name.startswith("pip-") and file_name.endswith(suffix)
                    ):
                        continue
                    try:
                        version = Version(file_name[len("pip-") : -len(suffix)])
                    except InvalidVersion:
                        continue
                    wheels.append((version, urljoin(package_page_url, href)))

                if not wheels:
                    raise StatServiceError("No pip wheel found on this index")
                wheels.sort(key=lambda wheel: wheel[0])
                wheel_url = wheels[-1][1]

                start_time = time.time()
                received = 0
                async with session.get(
                    wheel_url,
                    headers={"User-Agent": _PIP_USER_AGENT},
                    timeout=aiohttp.ClientTimeout(total=_SPEED_SAMPLE_SECONDS + 5),
                ) as response:
                    if response.status != 200:
                        raise StatServiceError(
                            f"Failed. Status code: {response.status}"
                        )
                    async for chunk in response.content.iter_chunked(65536):
                        received += len(chunk)
                        if (
                            received >= _SPEED_SAMPLE_MAX_BYTES
                            or time.time() - start_time > _SPEED_SAMPLE_SECONDS
                        ):
                            break

            duration = time.time() - start_time
            if not received or duration <= 0:
                raise StatServiceError("No data received")
            return {
                "speed": round(received / 1048576 / duration, 2),
                "bytes": received,
                "duration": round(duration, 2),
            }
        except StatServiceError:
            raise
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise StatServiceError(f"Error: {exc!s}") from exc

    async def measure_ghproxy_speed(self, proxy_url: str | None) -> dict:
        """Download a repository file through a GitHub proxy and report throughput.

        Args:
            proxy_url: Proxy prefix such as ``https://gh-proxy.com``; an empty
                value measures the direct route.

        Returns:
            A dict with the throughput in MB/s, the sampled byte count, and the
            elapsed seconds.

        Raises:
            StatServiceError: If the download fails.
        """
        try:
            normalized_proxy = (proxy_url or "").strip().rstrip("/")
            test_url = (
                f"{normalized_proxy}/{_GITHUB_SPEED_TARGET_URL}"
                if normalized_proxy
                else _GITHUB_SPEED_TARGET_URL
            )

            start_time = time.time()
            received = 0
            async with (
                aiohttp.ClientSession() as session,
                session.get(
                    test_url,
                    timeout=aiohttp.ClientTimeout(total=_SPEED_SAMPLE_SECONDS + 5),
                ) as response,
            ):
                if response.status != 200:
                    raise StatServiceError(f"Failed. Status code: {response.status}")
                async for chunk in response.content.iter_chunked(65536):
                    received += len(chunk)
                    if (
                        received >= _SPEED_SAMPLE_MAX_BYTES
                        or time.time() - start_time > _SPEED_SAMPLE_SECONDS
                    ):
                        break

            duration = time.time() - start_time
            if not received or duration <= 0:
                raise StatServiceError("No data received")
            return {
                "speed": round(received / 1048576 / duration, 2),
                "bytes": received,
                "duration": round(duration, 2),
            }
        except StatServiceError:
            raise
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise StatServiceError(f"Error: {exc!s}") from exc

    def get_changelog(self, version: str | None) -> dict:
        try:
            if not version:
                raise StatServiceError("version parameter is required")

            version = version.lstrip("v")
            if not re.match(r"^[a-zA-Z0-9._-]+$", version):
                raise StatServiceError("Invalid version format")
            if ".." in version or "/" in version or "\\" in version:
                raise StatServiceError("Invalid version format")

            changelogs_dir = (Path(get_astrbot_path()) / "changelogs").resolve()
            changelog_path = (changelogs_dir / f"v{version}.md").resolve(strict=False)
            if not changelog_path.is_relative_to(changelogs_dir):
                logger.warning(
                    "Path traversal attempt detected: %s -> %s",
                    version,
                    changelog_path,
                )
                raise StatServiceError("Invalid version format")

            if not changelog_path.is_file():
                raise StatServiceError(f"Changelog for version {version} not found")

            content = changelog_path.read_text(encoding="utf-8")
            return {"content": content, "version": version}
        except StatServiceError:
            raise
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise StatServiceError(f"Error: {exc!s}") from exc

    def list_changelog_versions(self) -> dict:
        try:
            changelogs_dir = Path(get_astrbot_path()) / "changelogs"
            if not changelogs_dir.exists():
                return {"versions": []}

            versions = []
            for path in changelogs_dir.iterdir():
                filename = path.name
                if filename.endswith(".md") and filename.startswith("v"):
                    version = filename[1:-3]
                    if re.match(r"^[a-zA-Z0-9._-]+$", version):
                        versions.append(version)

            versions.sort(
                key=cmp_to_key(
                    lambda v1, v2: VersionComparator.compare_version(v2, v1),
                ),
            )

            return {"versions": versions}
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise StatServiceError(f"Error: {exc!s}") from exc

    def get_first_notice(self, locale: str | None) -> dict:
        try:
            locale = (locale or "").strip()
            if not re.match(r"^[A-Za-z0-9_-]*$", locale):
                locale = ""

            base_path = Path(get_astrbot_path())
            candidates: list[Path] = []

            if locale:
                candidates.append(base_path / f"FIRST_NOTICE.{locale}.md")
                if locale.lower().startswith("zh"):
                    candidates.append(base_path / "FIRST_NOTICE.md")
                    candidates.append(base_path / "FIRST_NOTICE.zh-CN.md")
                elif locale.lower().startswith("en"):
                    candidates.append(base_path / "FIRST_NOTICE.en-US.md")

            candidates.extend(
                [
                    base_path / "FIRST_NOTICE.md",
                    base_path / "FIRST_NOTICE.en-US.md",
                ],
            )

            for notice_path in candidates:
                if not notice_path.is_file():
                    continue
                content = notice_path.read_text(encoding="utf-8")
                if content.strip():
                    return {"content": content}

            return {"content": None}
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise StatServiceError(f"Error: {exc!s}") from exc
