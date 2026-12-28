import asyncio
from types import SimpleNamespace

from astrbot.core.agent.input import ImageInput, PlainInput
from astrbot.core.agent.runners.tool_loop_agent_runner import (
    FollowUpTicket,
    ToolLoopAgentRunner,
)
from astrbot.core.agent.runtime import InputReceipt
from astrbot.core.astr_agent_runtime.session import NativeAgentSession
from astrbot.core.message.components import Image
from astrbot.core.pipeline.process_stage import follow_up as follow_up_mod
from astrbot.core.platform.message_type import MessageType

PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def test_capture_follow_up_keeps_image_with_text(monkeypatch):
    event = SimpleNamespace(
        message_obj=SimpleNamespace(message=[Image(file=PNG_DATA_URL)]),
        unified_msg_origin="test:FriendMessage:u1",
        get_extra=lambda _key: None,
        get_sender_id=lambda: "u1",
        get_message_type=lambda: MessageType.FRIEND_MESSAGE,
        role="member",
    )

    class FakeChat:
        def __init__(self):
            self.turn = SimpleNamespace(
                id="turn-id", input=SimpleNamespace(sender_id="u1")
            )
            self.received = None
            self.receipt = None

        def steer(self, agent_input, _event):
            self.received = agent_input
            self.receipt = InputReceipt()
            return self.receipt

    async def run():
        monkeypatch.setattr(
            follow_up_mod,
            "follow_up_text",
            lambda _event: ("look at this", None),
        )
        chat = FakeChat()
        capture = await follow_up_mod.try_capture_follow_up(event, chat)
        assert capture is not None
        content = chat.received.content
        assert isinstance(content[0], PlainInput)
        assert content[0].text == "look at this"
        images = [part for part in content if isinstance(part, ImageInput)]
        assert len(images) == 1
        assert images[0].url == PNG_DATA_URL
        capture.receipt.resolve(True)
        await capture.monitor_task

    asyncio.run(run())


def test_session_steer_passes_images_to_runner():
    class FakeRunner:
        def __init__(self):
            self.kwargs = None

        def follow_up(self, **kwargs):
            self.kwargs = kwargs
            return FollowUpTicket(seq=0, text=kwargs["message_text"])

    async def run():
        session = object.__new__(NativeAgentSession)
        session._memory = None
        session._steering = []
        session._runner = FakeRunner()
        agent_input = SimpleNamespace(
            content=[
                PlainInput.model_construct(text="look at this"),
                ImageInput(url=PNG_DATA_URL),
            ],
            temporary_text=None,
        )

        receipt = session.steer_turn(None, agent_input)

        assert receipt is not None
        assert session._runner.kwargs == {
            "message_text": "look at this",
            "temp_text": None,
            "image_urls": [PNG_DATA_URL],
        }

    asyncio.run(run())


def test_pending_follow_up_appends_image_part():
    runner = object.__new__(ToolLoopAgentRunner)
    runner._pending_follow_ups = [
        FollowUpTicket(
            seq=0,
            text="look at this",
            image_urls=[PNG_DATA_URL],
        )
    ]
    runner._steering_signal = asyncio.Event()
    runner._steering_signal.set()
    committed = []

    async def append_messages(messages):
        committed.extend(messages)

    runner._append_context_messages = append_messages

    asyncio.run(runner._append_pending_follow_ups())

    assert len(committed) == 1
    content = committed[0].content
    assert [part.type for part in content] == ["text", "image_url", "text"]
    assert content[1].image_url.url == PNG_DATA_URL
    assert runner._pending_follow_ups == []
