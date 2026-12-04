"""Text made safe: secrets redacted, names fit for a path."""

import re
from collections.abc import Iterable

SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]")


def safe(s: object) -> str:
    """Filesystem-safe fragment: no separators, no leading dots."""
    return SAFE_NAME.sub("_", str(s)).lstrip(".") or "_"


def redact(text: str, secrets: Iterable[str]) -> str:
    for s in secrets:
        if s and len(s) >= 8:
            text = text.replace(s, "***REDACTED***")
    return text
