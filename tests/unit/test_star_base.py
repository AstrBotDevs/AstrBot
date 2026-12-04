"""Tests for astrbot.core.star.base module."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


class TestStarBase:
    """Test cases for the Star base class."""

    def test_star_init_logs_plugin_level(self):
        """Test that Star initialization reports the effective plugin level."""
        from astrbot.core.star import Star

        mock_context = MagicMock()
        plugin_logger = MagicMock(spec=logging.Logger)
        plugin_logger.getEffectiveLevel.return_value = logging.WARNING

        class TestLevelStar(Star):
            name = "test_level_star"
            author = "test_author"

        with (
            patch(
                "astrbot.core.star.base.LogManager.get_plugin_logger",
                return_value=plugin_logger,
            ),
            patch("astrbot.core.star.base.logger") as core_logger,
        ):
            TestLevelStar(context=mock_context)

        core_logger.info.assert_called_once_with(
            "Plugin %s log level: %s.",
            "test_level_star",
            "WARNING",
        )

    @pytest.mark.asyncio
    async def test_text_to_image_with_config(self):
        """Test text_to_image resolves template and endpoint from the config."""
        from astrbot.core.star import Star

        mock_context = MagicMock()
        mock_context.get_config.return_value = {
            "t2i_active_template": "default_template",
            "t2i_endpoint": "http://ep",
        }
        mock_context.html_renderer.render_t2i = AsyncMock(
            return_value="http://example.com/image.png"
        )

        class TestStar(Star):
            name = "test_star"
            author = "test_author"

        star = TestStar(context=mock_context)

        result = await star.text_to_image(
            "test text", return_url=True, umo="qq:group:1"
        )

        mock_context.get_config.assert_called_once_with("qq:group:1")
        mock_context.html_renderer.render_t2i.assert_called_once_with(
            "test text",
            return_url=True,
            template_name="default_template",
            endpoint="http://ep",
        )
        assert result == "http://example.com/image.png"

    @pytest.mark.asyncio
    async def test_text_to_image_without_config(self):
        """Test text_to_image falls back to the default template without config."""
        from astrbot.core.star import Star

        mock_context = MagicMock()
        mock_context.get_config.return_value = None
        mock_context.html_renderer.render_t2i = AsyncMock(
            return_value="http://example.com/image.png"
        )

        class TestStar(Star):
            name = "test_star"
            author = "test_author"

        star = TestStar(context=mock_context)

        result = await star.text_to_image("test text", return_url=False)

        mock_context.html_renderer.render_t2i.assert_called_once_with(
            "test text",
            return_url=False,
            template_name=None,
            endpoint=None,
        )
        assert result == "http://example.com/image.png"

    @pytest.mark.asyncio
    async def test_text_to_image_explicit_template_takes_precedence(self):
        """Test an explicit template wins over the config template."""
        from astrbot.core.star import Star

        mock_context = MagicMock()
        mock_context.get_config.return_value = {
            "t2i_active_template": "default_template",
            "t2i_endpoint": "http://ep",
        }
        mock_context.html_renderer.render_t2i = AsyncMock(
            return_value="http://example.com/image.png"
        )

        class TestStar(Star):
            name = "test_star"
            author = "test_author"

        star = TestStar(context=mock_context)

        await star.text_to_image("test text", template_name="mine", umo="qq:group:1")

        mock_context.html_renderer.render_t2i.assert_called_once_with(
            "test text",
            return_url=True,
            template_name="mine",
            endpoint="http://ep",
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "callback_base",
        [
            "https://files.example",
            "https://files.example/",
            "https://files.example/proxy/",
            "https://files.example/proxy%3Fname%23image/",
        ],
    )
    async def test_text_to_image_local_fallback_returns_reusable_url(
        self, tmp_path, monkeypatch, callback_base
    ):
        """Register local output only at the public URL-request boundary."""
        from urllib.parse import urlsplit

        import astrbot.core.star.base as star_base
        from astrbot.core.file_token_service import FileTokenService

        service = FileTokenService()
        monkeypatch.setattr(star_base, "file_token_service", service, raising=False)
        image_file = tmp_path / "rendered.jpg"
        image_file.write_bytes(b"fixture image bytes")
        context = MagicMock()
        context.get_config.return_value = {
            "callback_api_base": callback_base,
            "t2i_endpoint": "https://render.example",
        }
        context.html_renderer.render_t2i = AsyncMock(return_value=str(image_file))
        result = await star_base.Star(context).text_to_image(
            "fixture", return_url=True, umo="qq:group:10388"
        )
        assert result.startswith(f"{callback_base.rstrip('/')}/api/file/")
        token = urlsplit(result).path.rsplit("/", 1)[-1]
        assert await service.handle_file(token) == str(image_file)
        assert await service.handle_file(token) == str(image_file)
        assert service.staged_files[token][2] is False
        assert service.default_timeout == 300
        context.get_config.assert_called_once_with("qq:group:10388")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "callback_base",
        [
            None,
            "",
            "files.example",
            "file:///tmp",
            "https://",
            "https://[invalid",
            "https://files.example?key=private",
            "https://files.example/#fragment",
            "https://files.example?",
            "https://files.example#",
            "https://files.example?#",
            "https://files.example/proxy/?",
            "https://files.example/proxy/#",
            "https://files.example/proxy/?#",
            "https://files.example:bad",
            "https://files.example:0",
            "https://files.example:65536",
            "https://files. example",
            42,
        ],
    )
    async def test_text_to_image_local_url_requires_valid_callback_base(
        self, tmp_path, monkeypatch, callback_base
    ):
        """Explain a missing or invalid public base instead of returning a path."""
        import astrbot.core.star.base as star_base
        from astrbot.core.file_token_service import FileTokenService

        service = FileTokenService()
        monkeypatch.setattr(star_base, "file_token_service", service, raising=False)
        image_file = tmp_path / "rendered.jpg"
        image_file.write_bytes(b"fixture image bytes")
        context = MagicMock()
        context.get_config.return_value = {"callback_api_base": callback_base}
        context.html_renderer.render_t2i = AsyncMock(return_value=str(image_file))
        with pytest.raises(
            RuntimeError, match="callback_api_base.*return_url=False"
        ) as exc_info:
            await star_base.Star(context).text_to_image("fixture", return_url=True)
        assert "private" not in str(exc_info.value)
        assert not service.staged_files

    @pytest.mark.asyncio
    @pytest.mark.parametrize("result", ["https://render.example/image.jpg", "/tmp/local.jpg"])
    async def test_text_to_image_preserves_remote_urls_and_path_requests(
        self, monkeypatch, result
    ):
        """Avoid file registration for remote success or explicit path requests."""
        import astrbot.core.star.base as star_base

        service = MagicMock()
        service.register_file = AsyncMock()
        monkeypatch.setattr(star_base, "file_token_service", service, raising=False)
        context = MagicMock()
        context.get_config.return_value = None
        context.html_renderer.render_t2i = AsyncMock(return_value=result)
        return_url = result.startswith("https://")
        assert (
            await star_base.Star(context).text_to_image("fixture", return_url=return_url)
            == result
        )
        service.register_file.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_text_to_image_local_url_missing_file_fails(self, tmp_path, monkeypatch):
        """Do not construct a broken capability URL for a missing rendered file."""
        import astrbot.core.star.base as star_base
        from astrbot.core.file_token_service import FileTokenService

        service = FileTokenService()
        monkeypatch.setattr(star_base, "file_token_service", service, raising=False)
        context = MagicMock()
        context.get_config.return_value = {"callback_api_base": "https://files.example"}
        context.html_renderer.render_t2i = AsyncMock(
            return_value=str(tmp_path / "missing.jpg")
        )
        with pytest.raises(FileNotFoundError):
            await star_base.Star(context).text_to_image("fixture", return_url=True)
        assert not service.staged_files

    @pytest.mark.asyncio
    async def test_html_render(self):
        """Test html_render passes the config endpoint to the renderer."""
        from astrbot.core.star import Star

        mock_context = MagicMock()
        mock_context.get_config.return_value = {"t2i_endpoint": "http://ep"}
        mock_context.html_renderer.render_custom_template = AsyncMock(
            return_value="http://example.com/rendered.png"
        )

        class TestStar(Star):
            name = "test_star"
            author = "test_author"

        star = TestStar(context=mock_context)

        result = await star.html_render(
            "<html>{{ data }}</html>",
            {"data": "test"},
            return_url=True,
        )

        mock_context.html_renderer.render_custom_template.assert_called_once_with(
            "<html>{{ data }}</html>",
            {"data": "test"},
            return_url=True,
            options=None,
            endpoint="http://ep",
        )
        assert result == "http://example.com/rendered.png"


class TestStarMetadataPluginId:
    """Tests for StarMetadata.plugin_id derived view.

    Regression: previously `plugin_id` was set in `__post_init__`, which only
    fires at dataclass construction. The plugin load flow constructs
    StarMetadata empty (no name/author) and fills them via attribute
    assignment later, so `plugin_id` stayed None and crashed the downstream
    `plugin_id.split("/")`. Now it's a property recomputed on every access.
    """

    @pytest.mark.parametrize(
        ("kwargs", "expected"),
        [
            ({}, "unknown/unknown"),
            ({"name": "Hello", "author": "AstrBot"}, "astrbot/hello"),
            ({"name": "A/B", "author": "C"}, "c/a_b"),
            ({"name": "OnlyName"}, "unknown/onlyname"),
            ({"author": "OnlyAuthor"}, "onlyauthor/unknown"),
        ],
    )
    def test_plugin_id_formatting(self, kwargs, expected):
        from astrbot.core.star.star import StarMetadata

        assert StarMetadata(**kwargs).plugin_id == expected

    def test_plugin_id_recomputes_after_attribute_updates(self):
        from astrbot.core.star.star import StarMetadata

        metadata = StarMetadata()
        metadata.name = "A"
        metadata.author = "B"
        assert metadata.plugin_id == "b/a"

        metadata.name = "new"
        assert metadata.plugin_id == "b/new"
