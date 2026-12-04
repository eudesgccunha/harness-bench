"""The config module: typed errors, env helpers and the hash of a run (`hbench/config.py`)."""

import json
import unittest
import unittest.mock
from pathlib import Path

import fixtures
from hbench import config, env, errors, net

ROOT = Path(__file__).resolve().parent.parent
# Hashes recorded before the module existed: a change here breaks `--resume` and `run-trial` of older runs.
SUITE_TASKS = "regression@1.0.0,examples-capability@1.0.0+dd35b0f231b6"
PINNED = {
    "config.example.json": "aa8b550ae43c720f3ae0ea2e886d942642b5b4f6bde9425306b4609cd4c65aeb",
    "config.litellm.example.json": "cb5feb2c737ef3c04283849772a41930b5311cf8f19e44490ba1a9fe05ae6b00",
}


def minimal(**extra: object) -> dict[str, object]:
    return {"tasks": [], "harnesses": {}, **extra}


class HashTest(unittest.TestCase):
    def test_hashes_of_the_example_configs_do_not_change(self) -> None:
        for name, digest in PINNED.items():
            with self.subTest(name):
                cfg = config.expand_suites(json.loads((ROOT / name).read_text()), ROOT)
                self.assertEqual(config.config_hash(cfg), digest)
                self.assertEqual(config.suite_version_of(cfg["tasks"]), SUITE_TASKS)


class ErrorTest(unittest.TestCase):
    def test_a_bad_setting_raises_the_message_the_cli_prints(self) -> None:
        cases = {
            "invalid cost_source 'x'": minimal(cost_source="x"),
            "litellm.api_key must name an environment variable": minimal(litellm={"api_key": "sk-1"}),
            "invalid recommend_within_pp -1": minimal(recommend_within_pp=-1),
            "sandbox: ": minimal(sandbox={"type": "nope"}),
            "sinks: ": minimal(sinks=[{"type": "nope"}]),
        }
        for message, cfg in cases.items():
            with self.subTest(message), self.assertRaises(errors.ConfigError) as caught:
                config.validate_config(cfg)
            self.assertIn(message, str(caught.exception))

    def test_an_insecure_url_raises(self) -> None:
        with self.assertRaisesRegex(errors.ConfigError, "judge.base_url must use https"):
            net.check_litellm_url("http://example.com", "judge.base_url")
        net.check_litellm_url("http://localhost:4000")

    def test_exit_on_config_error_exits_with_the_message(self) -> None:
        with self.assertRaises(SystemExit) as caught, errors.exit_on_config_error():
            raise errors.ConfigError("boom")
        self.assertEqual(caught.exception.code, "boom")


class WarningTest(unittest.TestCase):
    def test_an_ignored_hidden_tests_key_is_returned_as_a_warning(self) -> None:
        task = {"id": "t", "hidden_tests": "h", "graders": [{"type": "command", "command": "true"}]}
        warnings = config.validate_config(minimal(tasks=[task]))
        self.assertEqual(
            warnings, ["warning: task t sets 'hidden_tests' but its graders have no hidden_tests grader: ignored"]
        )


class PrintedWarningTest(unittest.TestCase):
    def test_validate_and_warn_prints_each_warning(self) -> None:
        task = {"id": "t", "hidden_tests": "h", "graders": [{"type": "command", "command": "true"}]}
        with fixtures.quiet() as out:
            config.validate_and_warn(minimal(tasks=[task]))
        self.assertIn("warning: task t sets 'hidden_tests'", out.getvalue())


class EnvTest(unittest.TestCase):
    def test_spend_keys_never_reach_the_base_env(self) -> None:
        cfg = {"env_passthrough": ["HB_SPEND"], "litellm": {"api_key": "${HB_SPEND}"}}
        with unittest.mock.patch.dict("os.environ", {"HB_SPEND": "secret"}):
            self.assertNotIn("HB_SPEND", env.base_env(cfg))
            self.assertEqual(env.expand_env("a-${HB_SPEND}"), "a-secret")


if __name__ == "__main__":
    unittest.main()
