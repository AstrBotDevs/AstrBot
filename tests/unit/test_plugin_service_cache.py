import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from astrbot.dashboard.services import plugin_service
from astrbot.dashboard.services.plugin_service import PluginService


def _write_cache(cache_path: Path, data: dict, md5: str = "abc123") -> None:
    cache_path.write_text(
        json.dumps(
            {
                "timestamp": "2026-01-01T00:00:00",
                "data": data,
                "md5": md5,
            }
        ),
        encoding="utf-8",
    )


def _mock_http_session(
    monkeypatch,
    *,
    response_data=None,
    error: Exception | None = None,
    before_error=None,
):
    class _ResponseCtx:
        def __init__(self):
            self.status = 200

        async def __aenter__(self):
            if before_error is not None:
                before_error()
            if error is not None:
                raise error
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def json(self):
            return response_data

    class _Session:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def get(self, url):
            return _ResponseCtx()

    monkeypatch.setattr(plugin_service.aiohttp, "ClientSession", _Session)


def _spy_json_load(monkeypatch) -> list[int]:
    calls: list[int] = []
    real_load = json.load

    def tracked_load(fp, *args, **kwargs):
        calls.append(1)
        return real_load(fp, *args, **kwargs)

    monkeypatch.setattr(
        plugin_service,
        "json",
        SimpleNamespace(load=tracked_load, loads=json.loads, dump=json.dump),
    )
    return calls


@pytest.mark.asyncio
async def test_online_plugins_valid_cache_reads_once(tmp_path, monkeypatch):
    """Valid MD5 cache hit parses plugins.json exactly once."""
    monkeypatch.setattr(plugin_service, "get_astrbot_data_path", lambda: str(tmp_path))
    expected = {"demo": {"name": "demo"}}
    _write_cache(tmp_path / "plugins.json", expected, md5="same-md5")

    load_calls = _spy_json_load(monkeypatch)
    service = PluginService(SimpleNamespace(), SimpleNamespace())
    fetch_md5 = AsyncMock(return_value="same-md5")
    monkeypatch.setattr(service, "fetch_remote_md5", fetch_md5)

    data, warning = await service.get_online_plugins(
        custom_registry=None, force_refresh=False
    )

    assert data == expected
    assert warning is None
    assert len(load_calls) == 1
    fetch_md5.assert_awaited_once()


@pytest.mark.asyncio
async def test_online_plugins_unreachable_md5_uses_cache_with_single_read(
    tmp_path, monkeypatch
):
    """Unreachable remote MD5 still reuses the single parsed cache payload."""
    monkeypatch.setattr(plugin_service, "get_astrbot_data_path", lambda: str(tmp_path))
    expected = {"demo": {"name": "demo"}}
    _write_cache(tmp_path / "plugins.json", expected, md5="cached-md5")

    load_calls = _spy_json_load(monkeypatch)
    service = PluginService(SimpleNamespace(), SimpleNamespace())
    fetch_md5 = AsyncMock(return_value=None)
    monkeypatch.setattr(service, "fetch_remote_md5", fetch_md5)

    data, warning = await service.get_online_plugins(
        custom_registry=None, force_refresh=False
    )

    assert data == expected
    assert warning is None
    assert len(load_calls) == 1
    fetch_md5.assert_awaited_once()


@pytest.mark.asyncio
async def test_online_plugins_md5_mismatch_fetches_remote_data(tmp_path, monkeypatch):
    """Mismatched MD5 bypasses cached payload and fetches fresh remote registry."""
    monkeypatch.setattr(plugin_service, "get_astrbot_data_path", lambda: str(tmp_path))
    _write_cache(tmp_path / "plugins.json", {"old": {"name": "old"}}, md5="old-md5")
    fresh = {"fresh": {"name": "fresh"}}

    load_calls = _spy_json_load(monkeypatch)
    _mock_http_session(monkeypatch, response_data=fresh)
    service = PluginService(SimpleNamespace(), SimpleNamespace())
    fetch_md5 = AsyncMock(return_value="new-md5")
    monkeypatch.setattr(service, "fetch_remote_md5", fetch_md5)

    data, warning = await service.get_online_plugins(
        custom_registry=None, force_refresh=False
    )

    assert data == fresh
    assert warning is None
    assert len(load_calls) == 1
    assert fetch_md5.await_count == 2


@pytest.mark.asyncio
async def test_online_plugins_stale_cache_fallback_reloads_latest_cache(
    tmp_path, monkeypatch
):
    """Failed remote refresh reloads the latest on-disk cache fallback."""
    monkeypatch.setattr(plugin_service, "get_astrbot_data_path", lambda: str(tmp_path))
    cache_path = tmp_path / "plugins.json"
    _write_cache(cache_path, {"old": {"name": "old"}}, md5="old-md5")
    newer = {"newer": {"name": "newer"}}

    _spy_json_load(monkeypatch)
    _mock_http_session(
        monkeypatch,
        error=aiohttp.ClientError("offline"),
        before_error=lambda: _write_cache(cache_path, newer, md5="new-md5"),
    )
    service = PluginService(SimpleNamespace(), SimpleNamespace())
    fetch_md5 = AsyncMock(return_value="new-md5")
    monkeypatch.setattr(service, "fetch_remote_md5", fetch_md5)

    data, warning = await service.get_online_plugins(
        custom_registry=None, force_refresh=False
    )

    assert data == newer
    assert warning is not None
    fetch_md5.assert_awaited_once()


@pytest.mark.asyncio
async def test_online_plugins_force_refresh_skips_reading_cache(tmp_path, monkeypatch):
    """Forced refresh fetches remote data directly without parsing local cache."""
    monkeypatch.setattr(plugin_service, "get_astrbot_data_path", lambda: str(tmp_path))
    _write_cache(tmp_path / "plugins.json", {"old": {"name": "old"}}, md5="old-md5")
    fresh = {"fresh": {"name": "fresh"}}

    load_calls = _spy_json_load(monkeypatch)
    _mock_http_session(monkeypatch, response_data=fresh)
    service = PluginService(SimpleNamespace(), SimpleNamespace())
    monkeypatch.setattr(service, "fetch_remote_md5", AsyncMock(return_value="new-md5"))

    data, warning = await service.get_online_plugins(
        custom_registry=None, force_refresh=True
    )

    assert data == fresh
    assert warning is None
    assert len(load_calls) == 0
