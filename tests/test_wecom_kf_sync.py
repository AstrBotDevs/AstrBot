from astrbot.core.platform.sources.wecom.wecom_adapter import WecomPlatformAdapter


class FakeKFApi:
    def __init__(self, pages: list[dict]) -> None:
        self.pages = pages
        self.cursors: list[str] = []

    def sync_msg(self, token, open_kfid, cursor="", limit=1000):
        self.cursors.append(cursor)
        return self.pages.pop(0)


def _adapter(pages: list[dict], cursor: str = "") -> WecomPlatformAdapter:
    adapter = object.__new__(WecomPlatformAdapter)
    adapter.wechat_kf_api = FakeKFApi(pages)
    adapter._wechat_kf_cursors = {"kf-1": cursor} if cursor else {}
    return adapter


def _msg(msgid: str, origin: int = 3) -> dict:
    return {"msgid": msgid, "origin": origin, "msgtype": "text"}


def test_sync_follows_cursor_and_returns_every_new_customer_message():
    adapter = _adapter(
        [
            {"has_more": 1, "next_cursor": "c2", "msg_list": [_msg("a"), _msg("b", 5)]},
            {"has_more": 0, "next_cursor": "c3", "msg_list": [_msg("c", 4), _msg("d")]},
        ],
        cursor="c1",
    )

    messages = adapter._sync_wechat_kf_messages("token", "kf-1")

    assert [m["msgid"] for m in messages] == ["a", "d"]
    assert adapter.wechat_kf_api.cursors == ["c1", "c2"]
    assert adapter._wechat_kf_cursors["kf-1"] == "c3"


def test_first_sync_returns_only_newest_customer_message():
    adapter = _adapter(
        [{"has_more": 0, "next_cursor": "c1", "msg_list": [_msg("old"), _msg("new")]}]
    )

    messages = adapter._sync_wechat_kf_messages("token", "kf-1")

    assert [m["msgid"] for m in messages] == ["new"]
    assert adapter._wechat_kf_cursors["kf-1"] == "c1"


def test_sync_stops_when_cursor_does_not_advance():
    adapter = _adapter(
        [{"has_more": 1, "next_cursor": "c1", "msg_list": [_msg("a")]}],
        cursor="c1",
    )

    messages = adapter._sync_wechat_kf_messages("token", "kf-1")

    assert [m["msgid"] for m in messages] == ["a"]
    assert adapter.wechat_kf_api.cursors == ["c1"]
