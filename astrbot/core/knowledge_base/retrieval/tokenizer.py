"""Tokenization helpers shared by sparse retrieval indexes."""

import re
import unicodedata
from pathlib import Path
from re import Pattern

_TERM_PATTERN: Pattern[str] = re.compile(r"\w", re.UNICODE)

# Letters, marks and digits of scripts that put spaces between words: Latin with
# accents, Greek, Cyrillic, Hebrew, Arabic and Indic scripts, Georgian.
_SPACED_SCRIPT_CHARS = "".join(
    char
    for first, last in (
        ("\u00c0", "\u0dff"),
        ("\u10a0", "\u10ff"),
        ("\u1c80", "\u1fff"),
        ("\u2de0", "\u2dff"),
        ("\ua640", "\ua69f"),
    )
    for char in map(chr, range(ord(first), ord(last) + 1))
    if unicodedata.category(char)[0] in "LMN"
)
# Persian and Indic words can have a zero width (non-)joiner inside.
_SPACED_WORD_PATTERN: Pattern[str] = re.compile(
    f"(?<![a-zA-Z0-9{_SPACED_SCRIPT_CHARS}])"
    f"([a-zA-Z0-9]*[{_SPACED_SCRIPT_CHARS}]"
    f"(?:[\u200c\u200d]?[a-zA-Z0-9{_SPACED_SCRIPT_CHARS}])*)"
)


def load_stopwords(path: Path | str) -> set[str]:
    with Path(path).open(encoding="utf-8") as f:
        return {word.strip() for word in set(f.read().splitlines()) if word.strip()}


def tokenize_text(text: str, stopwords: set[str]) -> list[str]:
    import jieba

    tokens = []
    # jieba returns every character that is neither Chinese nor ASCII on its own, so
    # the words made of such letters, the odd parts here, are kept whole.
    for index, part in enumerate(_SPACED_WORD_PATTERN.split(text or "")):
        words = [unicodedata.normalize("NFC", part)] if index % 2 else jieba.cut(part)
        for token in words:
            token = token.strip()
            if not token or token in stopwords:
                continue
            if not _TERM_PATTERN.search(token):
                continue
            tokens.append(token)
    return tokens


def to_fts5_search_text(text: str, stopwords: set[str]) -> str:
    return " ".join(tokenize_text(text, stopwords))


def quote_fts5_token(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


def build_fts5_or_query(tokens: list[str]) -> str:
    quoted_tokens = [quote_fts5_token(token) for token in tokens if token]
    return " OR ".join(quoted_tokens)
