import pytest

from astrbot.dashboard.services.plugin_service import (
    PluginService,
    PluginServiceError,
)


def _empty_plugin_service() -> PluginService:
    return PluginService.__new__(PluginService)


def _market_data(*, repo: str) -> dict[str, dict[str, str]]:
    return {
        "owner/astrbot_plugin_demo": {
            "name": "astrbot_plugin_demo",
            "repo": repo,
        }
    }


@pytest.mark.asyncio
async def test_market_readme_resolves_entry_by_repository_url(monkeypatch) -> None:
    service = _empty_plugin_service()
    requested_urls: list[str] = []

    async def fake_get_online_plugins(**_kwargs):
        return _market_data(repo="https://github.com/owner/astrbot_plugin_demo"), None

    async def fake_fetch_remote_readme(url: str):
        requested_urls.append(url)
        if url.endswith("/README.md"):
            return "# Demo"
        return None

    monkeypatch.setattr(service, "get_online_plugins", fake_get_online_plugins)
    monkeypatch.setattr(service, "_fetch_remote_readme", fake_fetch_remote_readme)

    data, _ = await service.get_market_plugin_readme(
        plugin_id="https://github.com/owner/astrbot_plugin_demo",
    )

    assert data == {"content": "# Demo"}
    assert requested_urls == [
        "https://raw.githubusercontent.com/owner/astrbot_plugin_demo/HEAD/README.md"
    ]


@pytest.mark.asyncio
async def test_market_readme_prepends_github_proxy(monkeypatch) -> None:
    service = _empty_plugin_service()
    requested_urls: list[str] = []

    async def fake_get_online_plugins(**_kwargs):
        return _market_data(repo="https://github.com/owner/astrbot_plugin_demo"), None

    async def fake_fetch_remote_readme(url: str):
        requested_urls.append(url)
        return "# Demo"

    monkeypatch.setattr(service, "get_online_plugins", fake_get_online_plugins)
    monkeypatch.setattr(service, "_fetch_remote_readme", fake_fetch_remote_readme)

    await service.get_market_plugin_readme(
        plugin_id="owner/astrbot_plugin_demo",
        proxy="https://gh-proxy.example.com/",
    )

    assert requested_urls == [
        "https://gh-proxy.example.com/"
        "https://raw.githubusercontent.com/owner/astrbot_plugin_demo/HEAD/README.md"
    ]


@pytest.mark.asyncio
async def test_market_readme_raises_when_no_readme_exists(monkeypatch) -> None:
    service = _empty_plugin_service()

    async def fake_get_online_plugins(**_kwargs):
        return _market_data(repo="https://github.com/owner/astrbot_plugin_demo"), None

    async def fake_fetch_remote_readme(_url: str):
        return None

    monkeypatch.setattr(service, "get_online_plugins", fake_get_online_plugins)
    monkeypatch.setattr(service, "_fetch_remote_readme", fake_fetch_remote_readme)

    with pytest.raises(PluginServiceError):
        await service.get_market_plugin_readme(plugin_id="owner/astrbot_plugin_demo")


@pytest.mark.asyncio
async def test_market_readme_rejects_non_github_repository(monkeypatch) -> None:
    service = _empty_plugin_service()

    async def fake_get_online_plugins(**_kwargs):
        return (
            _market_data(repo="https://git.example.com/owner/astrbot_plugin_demo"),
            None,
        )

    monkeypatch.setattr(service, "get_online_plugins", fake_get_online_plugins)

    with pytest.raises(PluginServiceError):
        await service.get_market_plugin_readme(plugin_id="owner/astrbot_plugin_demo")


@pytest.mark.asyncio
async def test_market_readme_rejects_unknown_entry(monkeypatch) -> None:
    service = _empty_plugin_service()

    async def fake_get_online_plugins(**_kwargs):
        return _market_data(repo="https://github.com/owner/astrbot_plugin_demo"), None

    monkeypatch.setattr(service, "get_online_plugins", fake_get_online_plugins)

    with pytest.raises(PluginServiceError):
        await service.get_market_plugin_readme(plugin_id="missing/plugin")
