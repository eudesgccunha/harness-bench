"""Parse human duration strings."""

import re

_PATTERN = re.compile(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")
_SECONDS = (86400, 3600, 60, 1)


def parse_duration(text: str) -> int:
    """Return the number of seconds in a duration such as '1h30m' or '45s'.

    Units are d, h, m and s, each at most once, largest first. Raise
    ValueError for anything else, including an empty string.
    """
    match = _PATTERN.fullmatch(text)
    if not text or match is None:
        msg = f"invalid duration: {text!r}"
        raise ValueError(msg)
    return sum(int(part) * unit for part, unit in zip(match.groups(), _SECONDS, strict=True) if part)
