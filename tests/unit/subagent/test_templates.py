from copy import deepcopy
from types import SimpleNamespace

import pytest

from astrbot.core.agent.message import dump_messages
from astrbot.core.astr_agent_runtime.main_agent import persona as persona_build
from astrbot.core.skills.skill_manager import SkillInfo


@pytest.mark.asyncio
@pytest.mark.parametrize("persona_id", [None, "default", "missing"])
async def test_child_persona_is_resolved_before_the_first_turn(environment, persona_id):
    env = environment
    dialogs = [{"role": "assistant", "content": "Opening"}]
    persona = {
        "prompt": "Persona instructions",
        "tools": None,
        "_begin_dialogs_processed": dialogs,
    }
    env.context.persona_manager.get_persona_v3_by_id.side_effect = lambda value: (
        deepcopy(persona) if value == "default" else None
    )
    profile = env.context.get_config()
    profile["agent"]["config"]["persona"] = {
        "persona_id": "",
        "system_prompt": "Parent instructions",
        "tools": ["tool_a"],
    }
    env.context.get_config = lambda **kwargs: profile
    selected = await env.save_agent("planner", persona_id=persona_id)
    if persona_id == "missing":
        before = set(env.native._sessions)
        with pytest.raises(ValueError, match="persona"):
            await env.service.spawn_configured(
                env.root,
                [{"type": "plain", "text": "Task"}],
                config_id=selected.config_id,
            )
        assert set(env.native._sessions) == before
        return
    agent = await env.service.spawn_configured(
        env.root, [{"type": "plain", "text": "Task"}], config_id=selected.config_id
    )
    await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    session = await env.native.open_session(
        session_id=agent["conversation_id"],
        options={"profile": "subagent"},
    )
    assert session.conversation.instructions == (
        "Persona instructions" if persona_id == "default" else "Parent instructions"
    )
    assert session.conversation.tools == (
        None if persona_id == "default" else ["tool_a"]
    )
    assert dump_messages(session.conversation.initial_dialogs) == (
        dialogs if persona_id == "default" else []
    )


@pytest.mark.asyncio
async def test_expert_changes_take_effect_when_the_conversation_reopens(environment):
    env = environment
    persona = {"prompt": "Original instructions", "tools": []}
    env.context.persona_manager.get_persona_v3_by_id.side_effect = lambda _: deepcopy(
        persona
    )
    selected = await env.save_agent(
        "researcher", persona_id="researcher", provider_id="alternate"
    )
    agent = await env.service.spawn_configured(
        env.root, [{"type": "plain", "text": "Initial"}], config_id=selected.config_id
    )
    await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    persona["prompt"] = "Updated instructions"
    selected.config["model"]["provider_id"] = "model"
    await env.agent_configs.save(selected)
    await env.service.send(
        env.root, agent["agent_id"], [{"type": "plain", "text": "Continue"}]
    )
    await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    assert env.context.provider_manager.get_provider_by_id.call_args.args == (
        "alternate",
    )
    assert "Original instructions" in str(
        env.provider.text_chat.call_args.kwargs["contexts"]
    )
    assert "Updated instructions" not in str(
        env.provider.text_chat.call_args.kwargs["contexts"]
    )
    session = await env.native.open_session(
        session_id=agent["conversation_id"],
        options={"profile": "subagent"},
    )
    await session.close()
    await env.service.send(
        env.root, agent["agent_id"], [{"type": "plain", "text": "After reopening"}]
    )
    result = await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    assert result["agents"][0]["state"] == "completed"
    assert env.context.provider_manager.get_provider_by_id.call_args.args == ("model",)
    contexts = str(env.provider.text_chat.call_args.kwargs["contexts"])
    assert "Updated instructions" in contexts
    assert "Initial" in contexts
    assert "Continue" in contexts


@pytest.mark.asyncio
async def test_temporary_persona_dialogue_is_used_once_but_not_saved_as_history(
    environment,
):
    env = environment
    env.context.persona_manager.get_persona_v3_by_id.return_value = {
        "prompt": "Instructions",
        "tools": [],
        "_begin_dialogs_processed": [
            {"role": "user", "content": "Temporary setup", "_no_save": True}
        ],
    }
    selected = await env.save_agent("expert", persona_id="default")
    agent = await env.service.spawn_configured(
        env.root, [{"type": "plain", "text": "Initial"}], config_id=selected.config_id
    )
    await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    assert "Temporary setup" in str(env.provider.text_chat.call_args.kwargs["contexts"])
    snapshot = await env.db.conversation_store.read(agent["conversation_id"])
    assert "Temporary setup" not in str(snapshot.messages)
    await env.service.send(
        env.root, agent["agent_id"], [{"type": "plain", "text": "Continue"}]
    )
    await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    assert "Temporary setup" not in str(
        env.provider.text_chat.call_args.kwargs["contexts"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", [None, [], ["authorized_skill"]])
async def test_native_skills_combine_runtime_and_authorized_plugin_selection(
    environment, monkeypatch, selection
):
    env = environment
    local = SkillInfo("runtime_skill", "Runtime skill", "runtime/SKILL.md", True)
    authorized = SkillInfo(
        "authorized_skill",
        "Authorized skill",
        "plugin/SKILL.md",
        True,
        source_type="plugin",
        plugin_name="test_plugin",
    )
    excluded = SkillInfo(
        "excluded_skill",
        "Excluded skill",
        "excluded/SKILL.md",
        True,
        source_type="plugin",
        plugin_name="test_plugin",
    )
    monkeypatch.setattr(
        persona_build,
        "SkillManager",
        lambda: SimpleNamespace(list_skills=lambda **_: [local, excluded]),
    )
    monkeypatch.setattr(
        persona_build.plugins,
        "star_registry",
        [
            SimpleNamespace(
                root_dir_name="test_plugin",
                name="test-plugin",
                activated=True,
                reserved=False,
            )
        ],
    )
    env.root.plugin_skills = [authorized]
    env.context.persona_manager.get_persona_v3_by_id.return_value = {
        "prompt": "Expert instructions",
        "tools": [],
        "skills": selection,
    }
    selected = await env.save_agent("expert", persona_id="default")
    agent = await env.service.spawn_configured(
        env.root, [{"type": "plain", "text": "Task"}], config_id=selected.config_id
    )
    await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    prompt = str(env.provider.text_chat.call_args.kwargs["contexts"])
    assert ("authorized_skill" in prompt) == (selection != [])
    assert ("runtime_skill" in prompt) == (selection is None)
    assert "excluded_skill" not in prompt
