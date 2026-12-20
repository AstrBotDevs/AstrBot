"""Resolve the capabilities of a specific SDK installation."""

import json
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from astrbot_sdk.capabilities import (
    DEFAULT_CAPABILITY_IDS,
    CapabilityGrant,
    CapabilitySet,
)
from astrbot_sdk.runtime.metadata import PluginMetadata, parse_metadata

from astrbot.core.star.star import StarMetadata

# Only known basic capabilities are granted by declaration. Special capabilities
# require their own Host policy; a new or misspelled ID never grants access.
CAPABILITY_REGISTRY: MappingProxyType[str, Literal["basic", "special"]] = (
    MappingProxyType(
        {
            "agent.run": "basic",
            "assets.transfer": "basic",
            "conversation.read": "basic",
            "conversation.write": "basic",
            "decision.ask": "basic",
            "llm.agent": "basic",
            "llm.embed": "basic",
            "llm.generate": "basic",
            "llm.modify": "basic",
            "llm.observe": "basic",
            "llm.rerank": "basic",
            "llm.tool.register": "basic",
            "message.modify": "basic",
            "message.observe": "basic",
            "message.receive": "basic",
            "message.send": "basic",
            "message.wait": "basic",
            "persona.read": "basic",
            "plugin.inspect": "basic",
            "plugin.reload": "special",
            "skill.provide": "special",
            "render.image": "basic",
            "service.call": "basic",
            "service.provide": "basic",
            "session.locale": "basic",
            "speech.synthesize": "basic",
            "speech.transcribe": "basic",
            "storage.kv": "basic",
            "web.route": "basic",
        }
    )
)


def resolve_grants(
    metadata: StarMetadata,
    local: PluginMetadata | None,
    external: dict | None,
    config_dir: Path,
) -> CapabilitySet:
    """Resolve local declarations or Host-configured external capabilities.

    Args:
        metadata: The plugin identity selected by the manager.
        local: Parsed declaration for a local SDK installation.
        external: Host configuration for a remote Runner.
        config_dir: Host-owned configuration directory.

    Returns:
        Effective grants, including only explicitly permitted reload targets.

    Raises:
        ValueError: The manifest does not match the installation.
        RuntimeError: No supported local runtime exists.
    """
    requested_targets = None
    reload_required = False
    if external is not None:
        if external["plugin_id"] != metadata.plugin_id:
            raise ValueError("External ID does not match the plugin identity")
        capabilities = external.get("capabilities") or ()
    else:
        if local is None or local.plugin_id != metadata.plugin_id:
            raise ValueError("SDK manifest does not match the plugin identity")
        if local.runtime.language != "python":
            raise RuntimeError(
                f"SDK plugin {local.name} declares runtime.language={local.runtime.language}; only Python runners are supported yet"
            )
        capabilities = local.capabilities.all_ids
        reload_required = "plugin.reload" in local.capabilities.required_ids
        for item in (*local.capabilities.required, *local.capabilities.optional):
            if item.id == "plugin.reload" and "targets" in item.scope:
                requested_targets = item.scope["targets"]
                if not isinstance(requested_targets, list) or not all(
                    isinstance(target, str) for target in requested_targets
                ):
                    raise ValueError(
                        "plugin.reload scope.targets must be a list of plugin IDs"
                    )

    grants = [
        CapabilityGrant(item)
        for item in sorted(DEFAULT_CAPABILITY_IDS.union(capabilities))
        if CAPABILITY_REGISTRY.get(item) == "basic"
    ]
    # Local installs disclose this grant in the review dialog. External slots
    # must be explicitly allowed to contribute instructions by the Host.
    if "skill.provide" in capabilities:
        grants.append(CapabilityGrant("skill.provide"))
    allowed: tuple[str, ...] = ()
    policy_file = config_dir / "sdk_bridge_grants.json"
    if "plugin.reload" in capabilities and policy_file.is_file():
        policy = json.loads(policy_file.read_text(encoding="utf-8"))
        caller = policy.get(metadata.plugin_id, {})
        targets = caller.get("plugin.reload", [])
        if (
            metadata.root_dir_name
            and caller.get("installation") == metadata.root_dir_name
            and isinstance(targets, list)
            and targets
            and all(isinstance(item, str) and item.count("/") == 1 for item in targets)
        ):
            allowed = tuple(
                target
                for target in targets
                if target != metadata.plugin_id
                and (requested_targets is None or target in requested_targets)
            )
    # A local Runner can require the API without permission to reload any target.
    # PluginReloadService checks every call against this explicit allowlist.
    if allowed or reload_required:
        grants.append(CapabilityGrant("plugin.reload", {"targets": allowed}))
    return CapabilitySet(grants)


def preview_capabilities(
    metadata: StarMetadata,
    declaration: dict,
    config_dir: Path,
    previous: dict | None = None,
) -> list[dict]:
    """Describe local SDK permissions without loading plugin code.

    Args:
        metadata: Plugin identity with its final installation directory name.
        declaration: Downloaded SDK manifest.
        config_dir: Host-owned directory containing the special grant policy.
        previous: Previously installed SDK manifest, if updating.

    Returns:
        Requested and implicit capabilities, including denied requests. On
        updates, added also marks a changed scope or a new requirement.
    """
    local = parse_metadata(declaration)
    grants = resolve_grants(metadata, local, None, config_dir)
    current = local.capabilities
    scopes = {item.id: item.scope for item in (*current.required, *current.optional)}
    required = current.required_ids
    previous_scopes = {}
    previous_required = frozenset()
    if previous is not None:
        old = parse_metadata(previous).capabilities
        previous_scopes = {
            item.id: item.scope for item in (*old.required, *old.optional)
        }
        previous_required = old.required_ids

    result = []
    for capability_id in sorted(DEFAULT_CAPABILITY_IDS.union(scopes)):
        grant = grants.get(capability_id)
        added = previous is not None and (
            (
                capability_id not in previous_scopes
                and capability_id not in DEFAULT_CAPABILITY_IDS
            )
            or scopes.get(capability_id, {}) != previous_scopes.get(capability_id, {})
            or (capability_id in required and capability_id not in previous_required)
        )
        result.append(
            {
                "id": capability_id,
                "type": CAPABILITY_REGISTRY.get(capability_id, "special"),
                "required": capability_id in required,
                "granted": grant is not None,
                "added": added,
                "targets": list(grant.scope.get("targets", ())) if grant else [],
            }
        )
    return result
