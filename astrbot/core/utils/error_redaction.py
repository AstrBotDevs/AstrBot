import re

_SECRET_KEYS = (
    r"(?:api[-_]?key|access[-_]?token|auth[-_]?token|refresh[-_]?token|session[-_]?id|secret|password)"
)

# The value alternative honours backslash escapes so a secret containing an
# escaped quote is masked whole instead of leaking everything after it.
_JSON_FIELD_PATTERN = re.compile(
    rf"(?i)(?P<prefix>(?P<kq>['\"]){_SECRET_KEYS}(?P=kq)\s*:\s*)"
    rf"(?:(?P<vq>['\"])(?:\\.|(?!(?P=vq))[^\\])+(?P=vq)|-?\d[\d.]*)"
)
_AUTH_JSON_FIELD_PATTERN = re.compile(
    r"(?i)(?P<prefix>(?P<kq>['\"])authorization(?P=kq)\s*:\s*)(?P<vq>['\"])bearer\s+[^'\"]+(?P=vq)"
)
_QUERY_FIELD_PATTERN = re.compile(
    rf"(?i)(?P<prefix>{_SECRET_KEYS}\s*=\s*)(?P<value>[^&'\"\s]+)"
)
_QUERY_PARAM_PATTERN = re.compile(
    r"(?i)(?P<prefix>[?&](?:api_?key|key|access_?token|auth_?token)=)(?P<value>[^&'\"\s]+)"
)
# Mask the entire value even when a provider echoes a token with embedded "=".
_BEARER_TOKEN = r"[A-Za-z0-9._~+/=-]+"
_AUTH_HEADER_PATTERN = re.compile(
    rf"(?i)(?P<prefix>\bauthorization\s*:\s*bearer\s+){_BEARER_TOKEN}"
)
_BEARER_PATTERN = re.compile(rf"(?i)(?P<prefix>\bbearer\s+){_BEARER_TOKEN}")
_SK_PATTERN = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")
# Header-style fields ("x-api-key: ...", "api_key: ...") echo back in
# provider errors just as often as JSON bodies do.
_HEADER_FIELD_PATTERN = re.compile(
    rf"(?i)(?P<prefix>\b(?:x-)?{_SECRET_KEYS}\s*:\s*)(?P<value>[^\s,'\"]+)"
)
_BASIC_AUTH_PATTERN = re.compile(
    r"(?i)(?P<prefix>\bauthorization\s*:\s*basic\s+)(?P<value>[^\s,'\"]+)"
)
# Credentials embedded in a URL ("https://user:pass@host/...") survive every
# field-based pattern above.
_URL_USERINFO_PATTERN = re.compile(
    r"(?P<prefix>://[^/\s:@]+:)(?P<value>[^/\s@]+)(?P<suffix>@)"
)



def _redact_json_field(match: re.Match[str]) -> str:
    quote = match.group("vq") or ""
    return f"{match.group('prefix')}{quote}[REDACTED]{quote}"


def _redact_auth_json_field(match: re.Match[str]) -> str:
    quote = match.group("vq")
    return f"{match.group('prefix')}{quote}Bearer [REDACTED]{quote}"


def _redact_prefixed_value(match: re.Match[str]) -> str:
    return f"{match.group('prefix')}[REDACTED]"


def _redact_bearer_token(match: re.Match[str]) -> str:
    return f"{match.group('prefix')}[REDACTED]"


def _redact_json_like(text: str) -> str:
    text = _JSON_FIELD_PATTERN.sub(_redact_json_field, text)
    return _AUTH_JSON_FIELD_PATTERN.sub(_redact_auth_json_field, text)


def _redact_query_like(text: str) -> str:
    text = _QUERY_FIELD_PATTERN.sub(_redact_prefixed_value, text)
    return _QUERY_PARAM_PATTERN.sub(_redact_prefixed_value, text)


def _redact_tokens(text: str) -> str:
    text = _AUTH_HEADER_PATTERN.sub(_redact_bearer_token, text)
    text = _BASIC_AUTH_PATTERN.sub(_redact_prefixed_value, text)
    text = _BEARER_PATTERN.sub(_redact_bearer_token, text)
    text = _HEADER_FIELD_PATTERN.sub(_redact_prefixed_value, text)
    text = _URL_USERINFO_PATTERN.sub(
        lambda match: f"{match.group('prefix')}[REDACTED]{match.group('suffix')}",
        text,
    )
    return _SK_PATTERN.sub("[REDACTED]", text)


def redact_sensitive_text(text: str) -> str:
    text = _redact_json_like(text)
    text = _redact_tokens(text)
    return _redact_query_like(text)


def safe_error(
    prefix: str,
    error: Exception | BaseException | str,
    *,
    redact: bool = True,
) -> str:
    try:
        text = str(error)
    except Exception:
        try:
            text = repr(error)
        except Exception:
            text = "<unprintable error>"
    if redact:
        text = redact_sensitive_text(text)
    return prefix + text
