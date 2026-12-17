from astrbot.core.utils.image_ref_utils import is_supported_image_ref


def test_supported_image_ref_schemes_are_case_insensitive() -> None:
    for ref in (
        "http://example.com/a",
        "HTTPS://Example.com/a.PNG",
        "BaSe64://" + "A" * 400_000,
    ):
        assert is_supported_image_ref(ref) is True
    for ref in (
        "http:/",
        "https:/example",
        "base64:/abcd",
        "data:image/png;base64,AAAA",
        "İhttp://example.com/a",
        "notes.txt",
    ):
        assert is_supported_image_ref(ref) is False
