import pytest

from astrbot.core.utils.image_ref_utils import is_supported_image_ref


@pytest.mark.parametrize(
    "image_ref",
    [
        "http://example.com/a",
        "https://example.com/a",
        "base64://iVBORw0KGgo=",
        "HTTP://EXAMPLE.COM/A",
        "HtTpS://Example.com/a.PNG",
        "BaSe64://" + "A" * 400_000,
        "http://",
        "https://",
        "base64://",
        "https://例え.jp/a",
        "http://example.com/a,extra",
        "base64:// payload",
    ],
)
def test_is_supported_image_ref_accepts_scheme_prefixes(image_ref: str):
    assert is_supported_image_ref(image_ref) is True


@pytest.mark.parametrize(
    "image_ref",
    [
        "http:/",
        "https:/example",
        "base64:/abcd",
        "data:image/png;base64,AAAA",
        "DATA:IMAGE/PNG;BASE64,AAAA",
        " http://example.com/a",
        "ftp://example.com/a",
        "photo",
        "notes.txt",
        "/nonexistent/missing",
        "İhttp://example.com/a",
        "httpİ://example.com/a",
    ],
)
def test_is_supported_image_ref_rejects_non_matching_refs(image_ref: str):
    assert is_supported_image_ref(image_ref) is False


@pytest.mark.parametrize(
    ("image_ref", "expected"),
    [
        ("/nonexistent/photo.PNG", True),
        ("/nonexistent/photo.txt", False),
        ("file:///nonexistent/photo.webp", True),
        ("file:///nonexistent/notes.txt", False),
    ],
)
def test_is_supported_image_ref_extension_branch_unchanged(
    image_ref: str, expected: bool
):
    assert is_supported_image_ref(image_ref) is expected


def test_extensionless_local_file_branch_is_root_scoped(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    inside = root / "image_without_extension"
    inside.write_bytes(b"image")
    outside = tmp_path / "outside"
    outside.write_bytes(b"image")
    flags = {
        "allow_extensionless_existing_local_file": True,
        "extensionless_local_roots": [str(root)],
    }

    assert is_supported_image_ref(str(inside), **flags) is True
    assert is_supported_image_ref(str(inside)) is False
    assert is_supported_image_ref(str(outside), **flags) is False
    assert is_supported_image_ref(str(tmp_path / "missing"), **flags) is False
