"""Classify how an agent process ended (ADR 0014).

Unknown causes of failure are `HARNESS_CRASH`, never an infra reason: only a recognised
provider/rate-limit signature may mark a trial as an infra error.
"""

from hbench.core.models import TerminationReason

RATE_LIMIT_MARKERS: tuple[str, ...] = ("429", "rate limit", "rate_limit", "quota")
PROVIDER_MARKERS: tuple[str, ...] = (
    "502",
    "503",
    "504",
    "overloaded",
    "connection reset",
    "service unavailable",
)
CONTEXT_MARKERS: tuple[str, ...] = ("context length", "context window", "maximum context")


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
    text = f"{stderr}\n{stdout}".lower()
    for markers, reason in (
        (RATE_LIMIT_MARKERS, TerminationReason.RATE_LIMIT),
        (PROVIDER_MARKERS, TerminationReason.PROVIDER_ERROR),
        (CONTEXT_MARKERS, TerminationReason.CONTEXT_OVERFLOW),
    ):
        if any(marker in text for marker in markers):
            return reason
    return TerminationReason.HARNESS_CRASH
