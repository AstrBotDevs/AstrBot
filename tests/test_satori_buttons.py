import asyncio

import pytest

from astrbot.api.message_components import (
    ActionRow,
    Button,
    ButtonInteraction,
    File,
)
from astrbot.core.platform.button_interaction import decode_button_callback
from astrbot.core.platform.sources.satori.satori_adapter import (
    SatoriPlatformAdapter,
)
from astrbot.core.platform.sources.satori.satori_event import SatoriPlatformEvent
from tests.fixtures.helpers import make_platform_config


def _build_adapter() -> SatoriPlatformAdapter:
    return SatoriPlatformAdapter(
        make_platform_config("satori", id="test_satori"),
        {},
        asyncio.Queue(),
    )


@pytest.mark.asyncio
async def test_satori_renders_portable_callback_and_link_buttons():
    rendered = await SatoriPlatformEvent._convert_component_to_satori_static(
        ActionRow(
            buttons=[
                Button(
                    id="approve",
                    label="Approve & continue",
                    action=Button.CallbackAction(data={"request_id": 42}),
                    style=Button.Style.SUCCESS,
                ),
                Button(
                    id="docs",
                    label="Docs",
                    action=Button.UrlAction(url="https://example.com/?a=1&b=2"),
                    style=Button.Style.PRIMARY,
                ),
            ]
        )
    )

    assert rendered.count("<button") == 2
    assert 'type="action"' in rendered
    assert 'theme="success"' in rendered
    assert "Approve &amp; continue" in rendered
    assert 'type="link"' in rendered
    assert 'href="https://example.com/?a=1&amp;b=2"' in rendered

    callback_id = rendered.split('id="', 1)[1].split('"', 1)[0]
    assert decode_button_callback(callback_id) == (
        "approve",
        {"request_id": 42},
    )


def test_satori_button_interaction_enters_portable_pipeline():
    adapter = _build_adapter()
    callback_markup = asyncio.run(
        SatoriPlatformEvent._convert_component_to_satori_static(
            Button(
                id="approve",
                label="Approve",
                action=Button.CallbackAction(data={"request_id": 42}),
            )
        )
    )
    callback_id = callback_markup.split('id="', 1)[1].split('"', 1)[0]

    message = adapter.convert_satori_button_interaction(
        {
            "sn": 17,
            "type": "interaction/button",
            "timestamp": 1_700_000_000,
            "button": {"id": callback_id},
            "channel": {"id": "channel-1"},
            "guild": {"id": "guild-1"},
            "operator": {"id": "user-1", "name": "Alice"},
            "login": {"platform": "test", "user": {"id": "bot-1"}},
            "message": {"id": "source-message-1"},
        }
    )

    assert message is not None
    assert message.session_id == "channel-1"
    assert message.group_id == "guild-1"
    assert message.sender.user_id == "user-1"
    assert message.message_str == "approve"
    interaction = message.message[0]
    assert isinstance(interaction, ButtonInteraction)
    assert interaction.action_id == "approve"
    assert interaction.data == {"request_id": 42}
    assert interaction.interaction_id == "17"
    assert interaction.source_message_id == "source-message-1"


@pytest.mark.asyncio
async def test_satori_dispatches_button_interaction(monkeypatch):
    adapter = _build_adapter()
    rendered = await SatoriPlatformEvent._convert_component_to_satori_static(
        Button(
            id="approve",
            label="Approve",
            action=Button.CallbackAction(),
        )
    )
    callback_id = rendered.split('id="', 1)[1].split('"', 1)[0]
    dispatched = []

    async def capture_submission(event):
        dispatched.append(event)

    monkeypatch.setattr(adapter, "submit_event", capture_submission)

    await adapter.handle_event(
        {
            "sn": 18,
            "type": "interaction/button",
            "button": {"id": callback_id},
            "channel": {"id": "channel-1"},
            "operator": {"id": "user-1"},
            "login": {"platform": "test", "user": {"id": "bot-1"}},
        }
    )

    assert len(dispatched) == 1
    assert dispatched[0].is_button_interaction()


@pytest.mark.asyncio
async def test_satori_escapes_file_attributes(tmp_path):
    file_path = tmp_path / "x&y.html"
    file_path.write_text("report")
    rendered = await SatoriPlatformEvent._convert_component_to_satori_static(
        File(name='a"/><at id="all"/><file name="b.html', file=str(file_path))
    )

    escaped_src = str(file_path).replace("&", "&amp;")
    assert rendered == (
        f'<file src="{escaped_src}" '
        'name="a&quot;/&gt;&lt;at id=&quot;all&quot;/&gt;'
        '&lt;file name=&quot;b.html"/>'
    )
