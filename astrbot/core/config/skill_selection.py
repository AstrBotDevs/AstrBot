"""Profile selection of local and plugin skill resources."""

import re

# ResourceRef.key encodes each path segment with urllib.parse.quote(safe="").
_MEMBER = r"(?:[a-zA-Z0-9_.~-]|%[0-9A-F]{2})+"
_SKILL_KEY = re.compile(rf"(?:plugin/{_MEMBER}/)?skills/{_MEMBER}")


def validate_skill_set(selection: object) -> set[str] | None:
    """Return selected resource keys, or None for inherited availability.

    Raises:
        ValueError: If the selection mixes the wildcard with keys or contains
            duplicate or invalid resource keys.
    """
    if selection == ["*"]:
        return None
    if not isinstance(selection, list) or not all(
        isinstance(key, str) and _SKILL_KEY.fullmatch(key) for key in selection
    ):
        raise ValueError(
            'skill_set must be ["*"] or a list of local or plugin skill keys.'
        )
    keys = set(selection)
    if len(keys) != len(selection):
        raise ValueError("skill_set cannot contain duplicate keys.")
    return keys
