from types import SimpleNamespace

from astrbot.core.message.components import Image, Plain
from astrbot.core.pipeline.process_stage.follow_up import try_capture_follow_up


class RecordingTurn:
    def __init__(self):
        self.steered = []

    def steer(self, input):
        self.steered.append(input)
        return None


def make_event(*components):
    return SimpleNamespace(
        unified_msg_origin="test:GroupMessage:group",
        role="member",
        message_obj=SimpleNamespace(message=list(components)),
        get_extra=lambda key, default=None: default,
    )


def test_follow_up_with_image_is_not_steered():
    turn = RecordingTurn()

    try_capture_follow_up(make_event(Plain("hello")), turn)
    assert len(turn.steered) == 1

    image = Image.fromURL("https://example.com/a.png")
    assert try_capture_follow_up(make_event(Plain("look"), image), turn) is None
    assert len(turn.steered) == 1
