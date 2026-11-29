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
    monkeypatch, *, response_data=None, error: Exception | None = None
):
    class _ResponseCtx:
        def __init__(self):
            self.status = 200

        async def __aenter__(self):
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
    monkeypatch.setattr(service, "fetch_remote_md5", AsyncMock(return_value="same-md5"))

    data, warning = await service.get_online_plugins(
        custom_registry=None, force_refresh=False
    )

    assert data == expected
    assert warning is None
    assert len(load_calls) == 1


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
    monkeypatch.setattr(service, "fetch_remote_md5", AsyncMock(return_value=None))

    data, warning = await service.get_online_plugins(
        custom_registry=None, force_refresh=False
    )

    assert data == expected
    assert warning is None
    assert len(load_calls) == 1


@pytest.mark.asyncio
async def test_online_plugins_stale_cache_fallback_reads_once(tmp_path, monkeypatch):
    """Stale MD5 followed by remote failure falls back without re-reading cache."""
    monkeypatch.setattr(plugin_service, "get_astrbot_data_path", lambda: str(tmp_path))
    expected = {"demo": {"name": "demo"}}
    _write_cache(tmp_path / "plugins.json", expected, md5="old-md5")

    load_calls = _spy_json_load(monkeypatch)
    _mock_http_session(monkeypatch, error=aiohttp.ClientError("offline"))
    service = PluginService(SimpleNamespace(), SimpleNamespace())
    monkeypatch.setattr(service, "fetch_remote_md5", AsyncMock(return_value="new-md5"))

    data, warning = await service.get_online_plugins(
        custom_registry=None, force_refresh=False
    )

    assert data == expected
    assert warning is not None
    assert len(load_calls) == 1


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
