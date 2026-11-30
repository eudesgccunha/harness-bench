import unittest
from pathlib import Path

from hbench.core.models import INFRA_REASONS, TerminationReason
from hbench.runners.base import HarnessRunner, TemplateRunner
from hbench.termination import classify_agent

T = TerminationReason


class ClassifyAgentTest(unittest.TestCase):
    def test_timeout_wins(self) -> None:
        self.assertIs(classify_agent(1, True, "429", ""), T.AGENT_TIMEOUT)

    def test_clean_exit_is_none(self) -> None:
        self.assertIs(classify_agent(0, False, "", ""), T.NONE)

    def test_rate_limit_text(self) -> None:
        self.assertIs(classify_agent(1, False, "", "HTTP 429 Too Many Requests"), T.RATE_LIMIT)

    def test_provider_text(self) -> None:
        self.assertIs(classify_agent(1, False, "", "503 Service Unavailable"), T.PROVIDER_ERROR)

    def test_context_overflow_text(self) -> None:
        self.assertIs(classify_agent(1, False, "maximum context length exceeded", ""), T.CONTEXT_OVERFLOW)

    def test_unknown_nonzero_is_harness_crash_not_infra(self) -> None:
        reason = classify_agent(2, False, "boom", "")
        self.assertIs(reason, T.HARNESS_CRASH)
        self.assertNotIn(reason, INFRA_REASONS)

    def test_hint_overrides_text(self) -> None:
        reason = classify_agent(1, False, "", "429 rate limit", hint=T.MALFORMED_OUTPUT)
        self.assertIs(reason, T.MALFORMED_OUTPUT)


class TerminationHintTest(unittest.TestCase):
    def test_template_runner_hint_is_none(self) -> None:
        runner = TemplateRunner({"command": ["x"], "parser": "p"}, lambda _s: None)
        self.assertIsNone(runner.termination_hint("", "", 1))

    def test_runner_without_hint_still_satisfies_protocol(self) -> None:
        class Plain:
            name = "plain"

            def prepare(self, workdir: Path) -> None: ...
            def command(self, model: str, prompt: str) -> list[str]:
                return []

            def parse_usage(self, stdout: str) -> None:
                return None

            def version(self) -> str:
                return "1"

        self.assertIsInstance(Plain(), HarnessRunner)


if __name__ == "__main__":
    unittest.main()
