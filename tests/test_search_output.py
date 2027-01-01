from astrbot.core.astr_agent_runtime.computer.search_output import (
    MAX_SEARCH_GROUP_BYTES,
    MAX_SEARCH_OUTPUT_BYTES,
    bounded_join,
)


def test_bounded_join_caps_context_group_bytes():
    chunk = "".join(f"line {i} " + "x" * 200 + "\n" for i in range(2000))

    content, truncated = bounded_join(
        (chunk,), max_groups=1, has_context=True, chunks_are_files=True
    )

    assert truncated is True
    assert len(content.encode()) <= MAX_SEARCH_GROUP_BYTES + 3


def test_bounded_join_caps_total_output_bytes():
    chunks = [
        f"file{i}:1:" + "x" * 900 + "\n" for i in range(2000)
    ]

    content, truncated = bounded_join(chunks, max_groups=0, has_context=False)

    assert truncated is True
    assert len(content.encode()) <= MAX_SEARCH_OUTPUT_BYTES
