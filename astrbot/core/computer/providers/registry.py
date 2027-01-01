"""Register host and sandbox adapters without importing optional SDKs at startup.

Add a sandbox factory here under the adapter's lowercase provider_name. Its
defaults drive discovery before boot. Once a session exists, only its reported
capabilities and services are used. Services such as upload, download and
skill_sync must be declared explicitly. Skill sync requires a POSIX shell
with a Python executable. Workspace transfer additionally requires a relative
working directory, nested uploads and recursive directory cleanup.

Host access is granted by the host factory and a per-caller policy. No
sandbox capability or configuration string grants a host binding.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass

from astrbot.core import logger
from astrbot.core.utils.runtime_env import resolve_windows_shell

from ..base import ComputerBooter, HostComputer
from .bay_credentials import _discover_bay_credentials

DEFAULT_SANDBOX = "shipyard_neo"
_BASIC = frozenset({"filesystem", "python", "shell"})
HOST_CAPABILITIES = _BASIC | {"shell_session", "process_python", "native_search"}


@dataclass(frozen=True)
class SandboxProvider:
    """Describe a sandbox without constructing it or opening a session.

    Args:
        create: Lazy constructor taking sandbox configuration and session ID.
        defaults: Capabilities to advertise before the runtime reports a profile.
        configure: Optional configuration check before offering tools.
        idle_timeout_key: Setting for inactivity-based session expiry.
    """

    create: Callable[[dict, str], ComputerBooter]
    defaults: frozenset[str] = frozenset()
    configure: Callable[[dict], None] | None = None
    idle_timeout_key: str | None = None


def create_host() -> HostComputer:
    """Construct the trusted host implementation outside the sandbox registry."""
    from .local import LocalBooter

    if sys.platform == "win32":
        logger.info(
            "[Computer] Windows local runtime shell: %s", resolve_windows_shell()
        )
    return LocalBooter()


def _configure_shipyard(config: dict) -> None:
    endpoint = config.get("shipyard_endpoint")
    token = config.get("shipyard_access_token")
    if not endpoint or not token:
        raise ValueError("Shipyard sandbox configuration is incomplete.")
    os.environ["SHIPYARD_ENDPOINT"] = endpoint
    os.environ["SHIPYARD_ACCESS_TOKEN"] = token


def _shipyard(sandbox_cfg: dict, session_id: str) -> ComputerBooter:
    from .shipyard import ShipyardBooter

    return ShipyardBooter(
        endpoint_url=sandbox_cfg.get("shipyard_endpoint", ""),
        access_token=sandbox_cfg.get("shipyard_access_token", ""),
        ttl=sandbox_cfg.get("shipyard_ttl", 3600),
        session_num=sandbox_cfg.get("shipyard_max_sessions", 10),
    )


def _neo(sandbox_cfg: dict, session_id: str) -> ComputerBooter:
    from .shipyard_neo import ShipyardNeoBooter

    ep = sandbox_cfg.get("shipyard_neo_endpoint", "")
    token = sandbox_cfg.get(
        "shipyard_neo_access_token", ""
    ) or _discover_bay_credentials(ep)
    ttl = sandbox_cfg.get("shipyard_neo_ttl", 3600)
    profile = sandbox_cfg.get("shipyard_neo_profile", "python-default")
    logger.info(
        f"[Computer] Shipyard Neo config: endpoint={ep}, profile={profile}, ttl={ttl}"
    )
    return ShipyardNeoBooter(
        endpoint_url=ep,
        access_token=token,
        profile=profile,
        ttl=ttl,
        workspace_key=session_id,
    )


def _cua(sandbox_cfg: dict, session_id: str) -> ComputerBooter:
    from .cua import CuaBooter, build_cua_booter_kwargs

    cua_kwargs = build_cua_booter_kwargs(sandbox_cfg)
    logger.info(
        f"[Computer] CUA config: image={cua_kwargs['image']}, "
        f"os_type={cua_kwargs['os_type']}, ttl={cua_kwargs['ttl']}"
    )
    return CuaBooter(**cua_kwargs)


def _boxlite(sandbox_cfg: dict, session_id: str) -> ComputerBooter:
    from .boxlite import BoxliteBooter

    return BoxliteBooter()


# Static declarations cover only cold starts. A live instance always supplies
# its own profile and services, even when the profile is empty.
FILE_SERVICES = frozenset({"upload", "download", "skill_sync"})
NEO_SERVICES = FILE_SERVICES | {
    "relative_paths",
    "skill_lifecycle",
    "workspace_transfer",
}
BOX_SERVICES = frozenset({"upload", "skill_sync"})
SANDBOX_PROVIDERS = {
    "shipyard": SandboxProvider(
        _shipyard, _BASIC | FILE_SERVICES, configure=_configure_shipyard
    ),
    "shipyard_neo": SandboxProvider(_neo, _BASIC | {"browser"} | NEO_SERVICES),
    "cua": SandboxProvider(
        _cua,
        _BASIC | {"screenshot", "mouse", "keyboard"} | FILE_SERVICES,
        idle_timeout_key="cua_idle_timeout",
    ),
    "boxlite": SandboxProvider(_boxlite, _BASIC | BOX_SERVICES),
}


def sandbox_provider(name: str) -> SandboxProvider:
    """Resolve a registered factory, rejecting unknown or host-only names."""
    try:
        return SANDBOX_PROVIDERS[name.lower()]
    except KeyError:
        raise ValueError(f"Unknown booter type: {name}") from None
