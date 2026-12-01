"""Parse human duration strings."""


def parse_duration(text: str) -> int:
    """Return the number of seconds in a duration such as '1h30m' or '45s'.

    Units are d, h, m and s, each at most once, largest first. Raise
    ValueError for anything else, including an empty string.
    """
    raise NotImplementedError
