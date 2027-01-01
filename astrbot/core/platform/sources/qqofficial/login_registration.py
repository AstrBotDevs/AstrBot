from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from qqbot import BindResult, BindStatus, BindTask, BotRegistration, RegistrationError

DEFAULT_QQOFFICIAL_BIND_HOST = "q.qq.com"
DEFAULT_QQOFFICIAL_QR_POLL_INTERVAL = 2
DEFAULT_QQOFFICIAL_API_TIMEOUT_MS = 10_000


@dataclass
class QQOfficialLoginRegistration:
    task_id: str = field(repr=False)
    bind_key: str = field(repr=False)
    qrcode: str = field(repr=False)
    interval: int


def _string_field(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if isinstance(value, str):
        return value.strip()
    return ""


def _int_config(value: Any, default: int, minimum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(parsed, minimum)


def _bind_host(platform_config: dict[str, Any]) -> str:
    host = _string_field(platform_config, "qqofficial_bind_host")
    if not host:
        host = DEFAULT_QQOFFICIAL_BIND_HOST
    host = host.removeprefix("https://").removeprefix("http://").rstrip("/")
    return host or DEFAULT_QQOFFICIAL_BIND_HOST


def _registration(config: dict[str, Any]) -> BotRegistration:
    return BotRegistration(
        base_url=f"https://{_bind_host(config)}",
        timeout=_int_config(
            config.get("qqofficial_api_timeout_ms"),
            DEFAULT_QQOFFICIAL_API_TIMEOUT_MS,
            1000,
        )
        / 1000,
        interval=_int_config(
            config.get("qqofficial_qr_poll_interval"),
            DEFAULT_QQOFFICIAL_QR_POLL_INTERVAL,
            1,
        ),
    )


def qqofficial_login_result(result: BindResult) -> dict[str, Any]:
    """Map a verified binding status to the existing dashboard schema."""
    status = int(result.status)
    if result.credentials:
        bot = result.credentials
        return {
            "status": "created",
            "qr_status": status,
            "appid": bot.app_id,
            "secret": bot.secret,
            "platform_id_suffix": f"_{bot.app_id}",
        }
    if result.status == BindStatus.EXPIRED:
        return {"status": "expired", "qr_status": status, "message": "二维码已过期"}
    return {"status": "pending", "qr_status": status}


async def request_qqofficial_login_qr(
    platform_config: dict[str, Any],
) -> QQOfficialLoginRegistration:
    """Request a fresh QR binding task from QQ."""
    async with _registration(platform_config) as registration:
        task = await registration.create()
        return QQOfficialLoginRegistration(
            task_id=task.task_id,
            bind_key=task.bind_key,
            qrcode=task.qr_url,
            interval=int(registration.interval),
        )


async def poll_qqofficial_login_once(
    *, platform_config: dict[str, Any], task_id: str, bind_key: str
) -> dict[str, Any]:
    """Resume a dashboard binding task without storing an open HTTP session."""
    async with _registration(platform_config) as registration:
        try:
            result = await registration.poll(BindTask(task_id, bind_key))
        except RegistrationError as exc:
            return {"status": "error", "message": str(exc)}
        return qqofficial_login_result(result)
