"""Tests for the plugin-facing helpers exposed by ``astrbot.api.util``."""

import astrbot
from astrbot.api import util


def test_get_astrbot_version_matches_package_version() -> None:
    """Keep the public version getter aligned with the package version."""
    version = util.get_astrbot_version()

    assert isinstance(version, str)
    assert version == astrbot.__version__
    assert not version.startswith("v")
    assert "get_astrbot_version" in util.__all__
