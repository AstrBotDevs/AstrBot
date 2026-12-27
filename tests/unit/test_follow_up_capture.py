from types import SimpleNamespace

from astrbot.core.agent.message import ImageURLPart
from astrbot.core.message.components import Image, Plain
from astrbot.core.pipeline.process_stage.follow_up import try_capture_follow_up
from astrbot.core.provider.entities import ProviderRequest


class RecordingTurn:
    def __init__(self):
        self.steered = []

    def steer(self, input):
        self.steered.append(input)
        return None


def make_event(*components, request=None):
    extras = {"provider_request": request}
    return SimpleNamespace(
        unified_msg_origin="test:GroupMessage:group",
        role="member",
        message_obj=SimpleNamespace(message=list(components)),
        get_extra=lambda key, default=None: extras.get(key, default),
    )


def test_follow_up_with_image_is_not_steered():
    turn = RecordingTurn()

    try_capture_follow_up(make_event(Plain("hello")), turn)
    assert len(turn.steered) == 1

    image = Image.fromURL("https://example.com/a.png")
    assert try_capture_follow_up(make_event(Plain("look"), image), turn) is None
    assert len(turn.steered) == 1


def test_follow_up_with_image_in_plugin_request_is_not_steered():
    turn = RecordingTurn()
    url = "https://example.com/a.png"
    part = ImageURLPart(image_url=ImageURLPart.ImageURL(url=url))

    text_only = ProviderRequest(prompt="look")
    try_capture_follow_up(make_event(Plain("look"), request=text_only), turn)
    assert len(turn.steered) == 1

    for request in (
        ProviderRequest(prompt="look", image_urls=[url]),
        ProviderRequest(prompt="look", extra_user_content_parts=[part]),
        ProviderRequest(prompt="look", extra_user_content_parts=[part.model_dump()]),
    ):
        event = make_event(Plain("look"), request=request)
        assert try_capture_follow_up(event, turn) is None
    assert len(turn.steered) == 1
