"""Classify how an agent process ended (ADR 0014).

Unknown causes of failure are `HARNESS_CRASH`, never an infra reason: only a recognised
provider/rate-limit signature may mark a trial as an infra error.
"""

import re

from hbench.core.models import TerminationReason

STDOUT_TAIL_CHARS = 4096  # an agent's stdout is long and quotes code and ids: only its end can carry the failure

# Numeric HTTP codes are read from stderr only, as whole words: in stdout they are token counts and ids.
RATE_LIMIT_CODES = re.compile(r"\b429\b")
PROVIDER_CODES = re.compile(r"\b50[234]\b")
RATE_LIMIT_PHRASES = re.compile(r"too many requests|rate[ _-]limit|quota")
PROVIDER_PHRASES = re.compile(
    r"bad gateway|gateway time-?out|service unavailable|overloaded|connection reset"
)
CONTEXT_PHRASES = re.compile(r"context length|context window|maximum context")


def classify_agent(
    rc: int,
    timed_out: bool,
    stdout: str,
    stderr: str,
    hint: TerminationReason | None = None,
) -> TerminationReason:
    """Why the agent process ended: timeout, runner hint, clean exit, text markers, else crash."""
    if timed_out:
        return TerminationReason.AGENT_TIMEOUT
    if hint is not None:
        return hint
    if rc == 0:
        return TerminationReason.NONE
    err = stderr.lower()
    text = f"{err}\n{stdout[-STDOUT_TAIL_CHARS:].lower()}"
    for codes, phrases, reason in (
        (RATE_LIMIT_CODES, RATE_LIMIT_PHRASES, TerminationReason.RATE_LIMIT),
        (PROVIDER_CODES, PROVIDER_PHRASES, TerminationReason.PROVIDER_ERROR),
        (None, CONTEXT_PHRASES, TerminationReason.CONTEXT_OVERFLOW),
    ):
        if (codes is not None and codes.search(err)) or phrases.search(text):
            return reason
    return TerminationReason.HARNESS_CRASH
