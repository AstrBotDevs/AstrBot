"""Resolve the capabilities of a specific SDK installation."""

import json
from pathlib import Path

from astrbot_sdk.capabilities import (
    DEFAULT_CAPABILITY_IDS,
    CapabilityGrant,
    CapabilitySet,
)
from astrbot_sdk.runtime.metadata import parse_metadata

from astrbot.core.star.star import StarMetadata


def resolve_grants(
    metadata: StarMetadata,
    declaration: dict | None,
    external: dict | None,
    config_dir: Path,
) -> CapabilitySet:
    """Resolve local declarations or Host-configured external capabilities.

    Args:
        metadata: The plugin identity selected by the manager.
        declaration: Local SDK manifest read during discovery.
        external: Host configuration for a remote Runner.
        config_dir: Host-owned configuration directory.

    Returns:
        Effective grants, including only explicitly permitted reload targets.

    Raises:
        ValueError: The manifest does not match the installation.
        RuntimeError: No supported local runtime exists.
    """
    if external is not None:
        if external["plugin_id"] != metadata.plugin_id:
            raise ValueError("External ID does not match the plugin identity")
        capabilities = external.get("capabilities") or ()
    else:
        local = parse_metadata(declaration or {})
        if local.plugin_id != metadata.plugin_id:
            raise ValueError("SDK manifest does not match the plugin identity")
        if local.runtime.language != "python":
            raise RuntimeError(
                f"SDK plugin {local.name} declares runtime.language={local.runtime.language}; only Python runners are supported yet"
            )
        capabilities = local.capabilities.all_ids

    grants = [CapabilityGrant(item) for item in capabilities if item != "plugin.reload"]
    grants.extend(
        CapabilityGrant(item)
        for item in sorted(DEFAULT_CAPABILITY_IDS.difference(capabilities))
    )
    policy_file = config_dir / "sdk_bridge_grants.json"
    if "plugin.reload" in capabilities and policy_file.is_file():
        policy = json.loads(policy_file.read_text(encoding="utf-8"))
        caller = policy.get(metadata.plugin_id, {})
        targets = caller.get("plugin.reload", [])
        if (
            caller.get("installation") == metadata.root_dir_name
            and isinstance(targets, list)
            and targets
            and all(isinstance(item, str) and item.count("/") == 1 for item in targets)
        ):
            grants.append(CapabilityGrant("plugin.reload", {"targets": tuple(targets)}))
    return CapabilitySet(grants)
