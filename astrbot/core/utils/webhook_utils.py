import os
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Self
from urllib.parse import urlparse

from astrbot.core import logger
from astrbot.core.config import AstrBotConfig
from astrbot.core.config.default import WEBHOOK_SUPPORTED_PLATFORMS


@dataclass(frozen=True, slots=True)
class WebhookConfig:
    """Public callback address and local listener settings for one adapter run."""

    callback_api_base: str = ""
    port: int = 6185
    ssl_enabled: bool = False

    @classmethod
    def from_config(cls, config: AstrBotConfig) -> Self:
        """Read the three webhook settings without retaining the host configuration.

        Args:
            config: Current host settings when an adapter starts or reloads.

        Returns:
            A snapshot using the dashboard listener's environment overrides.
        """
        dashboard = config.get("dashboard")
        if not isinstance(dashboard, Mapping):
            dashboard = {}
        ssl = dashboard.get("ssl")
        env_ssl = os.getenv("DASHBOARD_SSL_ENABLE") or os.getenv(
            "ASTRBOT_DASHBOARD_SSL_ENABLE"
        )
        ssl_enabled = (
            env_ssl.strip().lower() in {"1", "true", "yes", "on"}
            if env_ssl is not None
            else isinstance(ssl, Mapping) and bool(ssl.get("enable"))
        )
        port = (
            os.getenv("DASHBOARD_PORT")
            or os.getenv("ASTRBOT_DASHBOARD_PORT")
            or dashboard.get("port", 6185)
        )
        try:
            port = int(port)
        except (TypeError, ValueError):
            port = 6185
        base = config.get("callback_api_base")
        return cls(
            callback_api_base=base if isinstance(base, str) else "",
            port=port,
            ssl_enabled=ssl_enabled,
        )

    def get_callback_url(self, webhook_uuid: str) -> str:
        """Build an absolute callback URL for an adapter.

        Args:
            webhook_uuid: Identifier for the unified webhook route.

        Returns:
            The callback URL, or an empty string if the address is incomplete.
        """
        base = self.callback_api_base.strip().rstrip("/")
        try:
            parsed = urlparse(base)
        except ValueError:
            return ""
        if (
            not webhook_uuid
            or parsed.scheme not in {"http", "https"}
            or not parsed.netloc
        ):
            return ""
        return f"{base}/api/platform/webhook/{webhook_uuid}"


def log_webhook_info(
    platform_name: str, webhook_uuid: str, config: WebhookConfig = WebhookConfig()
) -> None:
    """Log the local and public webhook addresses for an adapter.

    Args:
        platform_name: Adapter display name.
        webhook_uuid: Identifier for the unified webhook route.
        config: Public address and dashboard listener settings.
    """
    webhook_url = config.get_callback_url(webhook_uuid)
    if not webhook_url:
        host = config.callback_api_base.strip().rstrip("/") or "<your-astrbot-domain>"
        webhook_url = f"http(s)://{host}/api/platform/webhook/{webhook_uuid}"
    scheme = "https" if config.ssl_enabled else "http"

    display_log = (
        "\n====================\n"
        f"🔗 机器人平台 {platform_name} 已启用统一 Webhook 模式\n"
        f"📍 Webhook 回调地址: \n"
        f"   ➜  {scheme}://<your-ip>:{config.port}/api/platform/webhook/{webhook_uuid}\n"
        f"   ➜  {webhook_url}\n"
        "====================\n"
    )
    logger.info(display_log)


def ensure_platform_webhook_config(platform_cfg: dict) -> bool:
    """为支持统一 webhook 的平台自动生成 webhook_uuid

    Args:
        platform_cfg (dict): 平台配置字典

    Returns:
        bool: 如果生成了 webhook_uuid 则返回 True，否则返回 False
    """
    pt = platform_cfg.get("type", "")
    if pt in WEBHOOK_SUPPORTED_PLATFORMS and not platform_cfg.get("webhook_uuid"):
        platform_cfg["webhook_uuid"] = uuid.uuid4().hex[:16]
        return True
    return False
