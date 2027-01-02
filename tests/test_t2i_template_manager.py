import hashlib
import html
import os
import re
import stat
from pathlib import Path

import pytest
from jinja2.sandbox import SandboxedEnvironment

from astrbot.core.utils.t2i import template_manager
from astrbot.core.utils.t2i.network_strategy import NetworkRenderStrategy

LEGACY_TEMPLATE = "<html>\n<body>legacy default</body>\n</html>\n"
CURRENT_TEMPLATE = "<html>\n<body>current default</body>\n</html>\n"
CUSTOM_TEMPLATE = "<html>\n<body>customized by user</body>\n</html>\n"


def test_shiki_runtime_is_supplied_only_when_needed_and_outside_template() -> None:
    """Keep plain replies small and code templates cacheable."""
    prepare = NetworkRenderStrategy._prepare_template_sync
    base = (Path(template_manager.__file__).parent / "template/base.html").read_text(
        encoding="utf-8"
    )
    plain = {"text": "Some **Markdown** with `inline code`"}
    code = {"text": "```python\nprint(42)\n```"}
    assert prepare("{{ text }}", code) == ("{{ text }}", code)
    assert prepare(base, plain) == (base, plain)

    template, data = prepare(base, code)
    placeholder = (
        '<script id="astrbot-t2i-shiki-runtime">{{ shiki_runtime | safe }}</script>'
    )
    assert template == base.replace("</head>", f"{placeholder}</head>")
    runtime = data["shiki_runtime"]
    assert runtime.isascii() and "AstrBotT2IShiki" in runtime
    assert data["text"] == code["text"]

    explicit = "<script>{{ shiki_runtime | safe }}</script>"
    assert prepare(explicit, plain) == (explicit, {**plain, "shiki_runtime": runtime})

    # Caller-provided shiki_runtime must not override the trusted bundle,
    # and insertion inside a Jinja raw block must close/reopen the raw block.
    raw_tmpl = "{% raw %}<head></head>{% endraw %}AstrBotT2IShiki"
    raw_prepared, raw_data = prepare(
        raw_tmpl, {"text": "```py\n1\n```", "shiki_runtime": "alert(1)"}
    )
    assert f"{{% endraw %}}{placeholder}{{% raw %}}</head>" in raw_prepared
    assert raw_data["shiki_runtime"] == runtime


def test_default_template_preserves_soft_breaks_and_fits_display_math() -> None:
    """Verify the default template keeps Markdown and wide-math layout safe."""
    template_path = (
        Path(__file__).parents[1] / "astrbot/core/utils/t2i/template/base.html"
    )
    template = template_path.read_text(encoding="utf-8")

    paragraph_rule = re.search(r"\n    p \{(?P<body>.*?)\n    \}", template, re.DOTALL)
    math_rule = re.search(
        r"\n    \.katex-display \{(?P<body>.*?)\n    \}",
        template,
        re.DOTALL,
    )

    assert paragraph_rule is not None
    assert "white-space: normal;" in paragraph_rule.group("body")
    assert math_rule is not None
    assert "overflow-x: auto;" in math_rule.group("body")
    assert 'querySelectorAll(".katex-display")' in template
    assert "renderedWidth > availableWidth" in template


@pytest.mark.parametrize(
    "template_name",
    ["astrbot_powershell.html", "astrbot_vitepress.html", "base.html"],
)
def test_default_templates_render_bold_labels_directly_before_text(
    template_name: str,
) -> None:
    """Verify bundled templates tolerate bold labels followed by text without a space."""
    template_path = (
        Path(__file__).parents[1] / "astrbot/core/utils/t2i/template" / template_name
    )
    template = template_path.read_text(encoding="utf-8")

    template_manager.validate_template_content(template, strict=True)
    assert (
        'src="https://cdn.jsdelivr.net/npm/marked@16.4.2/lib/marked.umd.js"' in template
    )
    assert "emStrongMask(src)" in template


@pytest.mark.parametrize(
    "template_name", template_manager.TemplateManager.CORE_TEMPLATES
)
def test_markdown_source_preserves_literal_text(template_name: str) -> None:
    """The fallback must receive the whole reply, including HTML examples."""
    path = Path(template_manager.__file__).parent / "template" / template_name
    template = SandboxedEnvironment().from_string(path.read_text(encoding="utf-8"))
    text = "\n```html\n<textarea>&lt;tag&gt;</textarea>\n```\nEnd of reply"
    rendered = template.render(text=text, version="test")
    source = re.search(r"<textarea[^>]*>(.*?)</textarea>", rendered, re.DOTALL)
    assert source is not None
    # HTML parsing discards one newline immediately after the opening tag.
    assert html.unescape(source[1].removeprefix("\n")) == text


@pytest.mark.parametrize(
    ("user_content", "expected_content"),
    [
        pytest.param(None, CURRENT_TEMPLATE, id="missing-template"),
        pytest.param(LEGACY_TEMPLATE, CURRENT_TEMPLATE, id="legacy-template"),
        pytest.param(
            LEGACY_TEMPLATE.replace("\n", "\r\n"),
            CURRENT_TEMPLATE,
            id="legacy-template-crlf",
        ),
        pytest.param(CUSTOM_TEMPLATE, CUSTOM_TEMPLATE, id="custom-template"),
    ],
)
def test_initialize_user_templates_migrates_only_unmodified_defaults(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    user_content: str | None,
    expected_content: str,
) -> None:
    """Verify automatic migration preserves customized user templates.

    Args:
        monkeypatch: Pytest fixture used to isolate AstrBot paths and legacy hashes.
        tmp_path: Temporary directory used for built-in and user templates.
        user_content: Existing user template content, or None when it is missing.
        expected_content: Template content expected after manager initialization.
    """
    builtin_root = tmp_path / "astrbot-root"
    builtin_dir = builtin_root / "astrbot/core/utils/t2i/template"
    builtin_dir.mkdir(parents=True)
    (builtin_dir / "base.html").write_text(CURRENT_TEMPLATE, encoding="utf-8")

    data_root = tmp_path / "data"
    user_dir = data_root / "t2i_templates"
    if user_content is not None:
        user_dir.mkdir(parents=True)
        # Write exact bytes: text mode would translate line feeds to
        # os.linesep on Windows and corrupt the CRLF test case.
        (user_dir / "base.html").write_bytes(user_content.encode("utf-8"))

    legacy_hash = hashlib.sha256(LEGACY_TEMPLATE.encode()).hexdigest()
    monkeypatch.setattr(
        template_manager,
        "_LEGACY_CORE_TEMPLATE_HASHES",
        {"base.html": frozenset({legacy_hash})},
    )
    monkeypatch.setattr(
        template_manager,
        "get_astrbot_path",
        lambda: str(builtin_root),
    )
    monkeypatch.setattr(
        template_manager,
        "get_astrbot_data_path",
        lambda: str(data_root),
    )

    template_manager.TemplateManager()

    assert (user_dir / "base.html").read_text(encoding="utf-8") == expected_content


@pytest.mark.parametrize("failure", ["copy", "replace"])
def test_interrupted_migration_keeps_legacy_template_for_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str
) -> None:
    manager = template_manager.TemplateManager.__new__(template_manager.TemplateManager)
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    manager.builtin_template_dir = str(builtin)
    manager.user_template_dir = str(tmp_path)
    dst = tmp_path / "base.html"
    dst.write_bytes(LEGACY_TEMPLATE.encode())
    (builtin / dst.name).write_bytes(CURRENT_TEMPLATE.encode())
    legacy_hash = hashlib.sha256(LEGACY_TEMPLATE.encode()).hexdigest()
    monkeypatch.setattr(
        template_manager, "_LEGACY_CORE_TEMPLATE_HASHES", {dst.name: {legacy_hash}}
    )

    def interrupt(src: Path, target: Path) -> None:
        if failure == "copy":
            target.write_bytes(b"partial")
        else:
            assert src.parent == dst.parent
            assert src.read_bytes() == CURRENT_TEMPLATE.encode()
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        if failure == "copy":
            patch.setattr(template_manager.shutil, "copyfile", interrupt)
        else:
            patch.setattr(template_manager.os, "replace", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            manager._initialize_user_templates()

    assert dst.read_bytes() == LEGACY_TEMPLATE.encode()
    assert set(tmp_path.iterdir()) == {builtin, dst}
    manager._initialize_user_templates()
    assert dst.read_bytes() == CURRENT_TEMPLATE.encode()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permissions")
def test_migration_preserves_legacy_template_permissions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manager = template_manager.TemplateManager.__new__(template_manager.TemplateManager)
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    manager.builtin_template_dir = str(builtin)
    manager.user_template_dir = str(tmp_path)
    dst = tmp_path / "base.html"
    dst.write_bytes(LEGACY_TEMPLATE.encode())
    dst.chmod(0o644)
    (builtin / dst.name).write_bytes(CURRENT_TEMPLATE.encode())
    (builtin / dst.name).chmod(0o600)
    legacy_hash = hashlib.sha256(LEGACY_TEMPLATE.encode()).hexdigest()
    monkeypatch.setattr(
        template_manager, "_LEGACY_CORE_TEMPLATE_HASHES", {dst.name: {legacy_hash}}
    )

    manager._initialize_user_templates()

    assert dst.read_bytes() == CURRENT_TEMPLATE.encode()
    assert stat.S_IMODE(dst.stat().st_mode) == 0o644
    assert set(tmp_path.iterdir()) == {builtin, dst}
