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
