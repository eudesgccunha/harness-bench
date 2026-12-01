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

    def test_hint_none_is_respected_as_before(self) -> None:
        self.assertIs(classify_agent(1, False, "", "429", hint=T.NONE), T.NONE)

    def test_probe_strings_early_in_a_long_stdout_are_a_crash(self) -> None:
        pad = "x" * 5000
        for probe in (
            '{"usage":{"input_tokens":14290}}',
            "session_id: 9f3a503bc1",
            "implemented the rate_limit middleware",
        ):
            with self.subTest(probe=probe):
                self.assertIs(classify_agent(1, False, probe + pad, ""), T.HARNESS_CRASH)

    def test_phrase_in_the_stdout_tail_classifies(self) -> None:
        self.assertIs(classify_agent(1, False, "x" * 5000 + " rate limit exceeded", ""), T.RATE_LIMIT)
        self.assertIs(classify_agent(1, False, "x" * 5000 + " Service Unavailable", ""), T.PROVIDER_ERROR)

    def test_numeric_code_classifies_from_stderr_only(self) -> None:
        self.assertIs(classify_agent(1, False, "", "error 429"), T.RATE_LIMIT)
        self.assertIs(classify_agent(1, False, "", "got 502"), T.PROVIDER_ERROR)
        self.assertIs(classify_agent(1, False, "status 429", ""), T.HARNESS_CRASH)
        self.assertIs(classify_agent(1, False, "status 503", ""), T.HARNESS_CRASH)

    def test_numeric_code_is_word_bounded(self) -> None:
        self.assertIs(classify_agent(1, False, "", "id 14290 and 5029"), T.HARNESS_CRASH)

    def test_rate_limit_beats_provider(self) -> None:
        self.assertIs(classify_agent(1, False, "", "503 and too many requests"), T.RATE_LIMIT)

    def test_each_category_from_stdout_and_stderr(self) -> None:
        for text, reason in (
            ("too many requests", T.RATE_LIMIT),
            ("bad gateway", T.PROVIDER_ERROR),
            ("gateway time-out", T.PROVIDER_ERROR),
            ("connection reset by peer", T.PROVIDER_ERROR),
            ("context window exceeded", T.CONTEXT_OVERFLOW),
        ):
            with self.subTest(text=text):
                self.assertIs(classify_agent(1, False, text, ""), reason)
                self.assertIs(classify_agent(1, False, "", text), reason)

    def test_upper_case(self) -> None:
        self.assertIs(classify_agent(1, False, "", "RATE LIMIT"), T.RATE_LIMIT)
        self.assertIs(classify_agent(1, False, "OVERLOADED", ""), T.PROVIDER_ERROR)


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
