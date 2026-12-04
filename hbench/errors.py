"""The typed error of a bad config. Library code raises it; the engine turns it into the exit the CLI shows."""

import contextlib
import sys
from collections.abc import Iterator


class ConfigError(Exception):
    """A setting is missing or invalid. The message is the one the CLI prints."""


@contextlib.contextmanager
def exit_on_config_error() -> Iterator[None]:
    """Exit with the message of a `ConfigError`: how a command reports it."""
    try:
        yield
    except ConfigError as e:
        sys.exit(str(e))
