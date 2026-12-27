"""Exercise the native SDK interfaces through the Host and Runner."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

from astrbot.core.agent.events import (
    AgentSessionRef,
    RuntimeEvent,
    TextDelta,
    TurnFinished,
    TurnResult,
)
from astrbot.core.agent.output import PlainOutput
from astrbot.core.agent.runtime import (
    AgentPermissions,
    InputReceipt,
    Principal,
    PrincipalType,
    SessionState,
)
from astrbot.core.agent_service import AgentSessionStatus
from astrbot.core.message import components, interactive_ui
from astrbot.core.pipeline.context_utils import call_handler
from astrbot.core.provider.entities import DecisionBooleanAnswer, DecisionChoiceAnswer
from astrbot.core.star.star_handler import star_handlers_registry
from tests.unit.sdk_runtime import SDKTestPlugin, core_event, write_sdk_plugin

SOURCE = """
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.agents import PlainInput, TextDelta
from astrbot_plugin.decision import DecisionBooleanQuestion
from astrbot_plugin.errors import InvalidRequest
from astrbot_plugin.message_components import ActionRow, Button, CallbackAction


class TestPlugin(Star):
    @on.command("decide")
    async def decide(self, event: MessageEvent):
        decision = self.context.models.decision
        answers = await decision.ask(
            {"reply": DecisionBooleanQuestion("Should we reply?")},
            state={"messages": ["hi"]},
        )
        choice = await decision.choose("Tone?", ["formal", "casual"])
        assert choice.choice == "casual"
        assert await decision.yes_no("Reply now?") is True
        yield event.plain_result(str(answers["reply"].probability))

    @on.command("run")
    async def run(self, event: MessageEvent):
        self.previous_event = event
        turn = await self.context.agent.run_turn(
            input_message=[PlainInput("work")], send_to_user=False,
            metadata={"marker": True},
        )
        observed = []
        async for current in turn.events():
            if isinstance(current.payload, TextDelta):
                observed.append(current.payload.text)
        assert observed == ["w", "ork", "ing"]
        receipt = await turn.steer(input_message=[PlainInput("more")])
        assert receipt is not None and await receipt
        assert (await turn.get_session()).id == "session"
        following = await turn.follow_up(input_message=[PlainInput("next")])
        await following.cancel()
        yield event.plain_result(f"{''.join(observed)}:{(await turn.result()).text}")

    @on.command("run_from_event")
    async def run_from_event(self, event: MessageEvent):
        try:
            await self.context.agent.run_turn(
                input_message=[PlainInput("expired")],
                source_event=self.previous_event,
            )
        except InvalidRequest:
            pass
        else:
            raise AssertionError("expired source event was accepted")
        turn = await self.context.agent.run_turn(
            input_message=[PlainInput("explicit")],
            source_event=event,
            send_to_user=False,
        )
        yield event.plain_result((await turn.result()).text)

    @on.command("locale")
    async def locale(self, event: MessageEvent):
        yield event.plain_result(await self.context.get_locale())

    @on.command("button")
    async def button(self, event: MessageEvent):
        yield event.chain_result(ActionRow((Button("go", "Go", CallbackAction({"n": 3})),)))

    @on.button_action("go")
    async def clicked(self, event: MessageEvent):
        yield event.plain_result(str(event.get_button_interaction().data["n"]))

    @on.command("view")
    async def view(self, event: MessageEvent):
        yield event.view_result(name="counter", text="Count", data={"n": 1})

    @on.ui_action("increase")
    async def increase(self, event: MessageEvent):
        view = event.get_ui_interaction().view
        yield event.view_result(data={"n": view.data["n"] + 1})
"""


@pytest.fixture
def native_bridge(tmp_path, monkeypatch, database):
    """Build a native Runner with a persistent view and mocked model endpoints."""
    plugin_root = tmp_path / "native"
    write_sdk_plugin(
        plugin_root,
        SOURCE,
        capabilities=[
            {"id": "models.decision"},
            {"id": "agent.run"},
        ],
    )
    metadata_path = plugin_root / "metadata.yaml"
    metadata = yaml.safe_load(metadata_path.read_text())
    metadata["views"] = [
        {"name": "counter", "target": "chat_message", "actions": ["increase"]}
    ]
    metadata_path.write_text(yaml.safe_dump(metadata))
    html = plugin_root / "views/counter/index.html"
    html.parent.mkdir(parents=True)
    html.write_text("<html></html>")
    monkeypatch.setattr(
        "astrbot.core.star.runtime.sdk._asset_root", lambda: tmp_path / "assets"
    )
    monkeypatch.setattr(
        interactive_ui, "view_store", interactive_ui.ViewStore(Path(database.db_path))
    )
    context = MagicMock()
    context.decision.ask = AsyncMock(return_value={"reply": DecisionBooleanAnswer(0.8)})
    context.decision.choose = AsyncMock(
        return_value=DecisionChoiceAnswer(
            "casual", 0.9, {"formal": 0.1, "casual": 0.9}, 0.8
        )
    )
    context.decision.yes_no = AsyncMock(return_value=True)
    context.get_locale = AsyncMock(return_value="en-US")
    context.registered_web_apis = []
    return SDKTestPlugin(plugin_root, context)


@pytest.mark.asyncio
async def test_models_over_native_bridge(native_bridge):
    """Decision and Agent models keep their types across the protocol."""
    bridge = native_bridge
    session = AgentSessionRef("astrbot", "session")
    result = TurnResult(content=(PlainOutput(text="done"),))
    pending = InputReceipt()
    pending.resolve(True)

    async def events():
        for index, payload in enumerate(
            (
                TextDelta(message_id="m", part_index=0, text="w"),
                TextDelta(message_id="m", part_index=0, text="ork"),
                TextDelta(message_id="m", part_index=0, text="ing"),
                TurnFinished(result=result),
            )
        ):
            yield RuntimeEvent(
                event_id=str(index),
                turn_id="turn",
                session=session,
                created_at=datetime.now(UTC),
                payload=payload,
            )

    following = SimpleNamespace(id="next", done=True, cancel=AsyncMock())
    run = SimpleNamespace(
        id="first",
        done=True,
        events=events,
        result=AsyncMock(return_value=result),
        get_session=AsyncMock(
            return_value=AgentSessionStatus(session, SessionState.RUNNING, 0, "first")
        ),
        steer=AsyncMock(return_value=pending),
        follow_up=AsyncMock(return_value=following),
    )
    bridge.context.agent._run_turn = AsyncMock(return_value=run)
    try:
        await bridge.start()
        for name, expected in (
            ("decide", "0.8"),
            ("run", "working:done"),
            ("run_from_event", "done"),
            ("locale", "en-US"),
        ):
            event = core_event(name)
            event.role = "admin"
            await bridge.invoke(name, event)
            assert event.get_result().chain[0].text == expected
            if name in {"run", "run_from_event"}:
                params = bridge.context.agent._run_turn.await_args.kwargs
                assert params["source_event"] is event
                assert params["permissions"] == AgentPermissions(
                    principal=Principal(PrincipalType.PLUGIN, bridge.plugin_id)
                )
                assert event.role == "admin"
                assert params["send_to_user"] is False
                if name == "run":
                    assert params["metadata"] == {"marker": True}
                    assert params["input_message"][0].text == "work"
                else:
                    assert params["input_message"][0].text == "explicit"
            if name == "locale":
                bridge.context.get_locale.assert_awaited_once_with(
                    event.unified_msg_origin
                )
        assert bridge.context.decision.ask.await_args.args[1] == {"messages": ["hi"]}
        assert bridge.context.agent._run_turn.await_count == 2
        following.cancel.assert_awaited_once()
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_native_buttons_and_views(native_bridge):
    """Core receives button segments and owns view creation and updates."""
    bridge = native_bridge
    try:
        await bridge.start()
        clicked = star_handlers_registry.star_handlers_map[
            f"{bridge.module_path}_clicked"
        ]
        view = star_handlers_registry.star_handlers_map[f"{bridge.module_path}_view"]
        increase = star_handlers_registry.star_handlers_map[
            f"{bridge.module_path}_increase"
        ]

        event = core_event("button")
        await bridge.invoke("button", event)
        assert event.get_result().chain[0].buttons[0].action.data == {"n": 3}

        event = core_event(
            "",
            components.ButtonInteraction(
                action_id="go", interaction_id="click", data={"n": 3}
            ),
        )
        assert clicked.event_filters[0].filter(event, {})
        await bridge.invoke("clicked", event)
        assert event.get_result().chain[0].text == "3"

        event = core_event("view")
        _ = [value async for value in call_handler(event, view)]
        emitted = event.send.await_args.args[0].chain[0]
        assert isinstance(emitted, components.InteractiveView)
        assert emitted.module == view.handler_module_path
        record = interactive_ui.view_store.get(emitted.view_id)
        assert record["data"] == {"n": 1}

        event = core_event(
            "",
            components.UIInteraction(
                action_id="increase",
                interaction_id="click",
                view=components.ViewContext(
                    id=emitted.view_id,
                    name="counter",
                    version=1,
                    revision=record["revision"],
                    data={"n": 1},
                ),
            ),
        )
        assert increase.event_filters[0].filter(event, {})
        updates = [item async for item in call_handler(event, increase)]
        assert (
            isinstance(updates[0], interactive_ui.ViewResult)
            and updates[0].name is None
        )
        assert updates[0].data == {"n": 2}
    finally:
        await bridge.stop()
