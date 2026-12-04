"""`reconcile` rewrites result files while other workers may be appending to them."""

import argparse
import json
import os
import tempfile
import threading
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import fixtures
import harness_bench as hb
from hbench import results
from hbench.results import apply_gateway_costs, locked_append, rewrite_locked
from test_core_models import trial

LATE = '{"late": true}\n'


def append_in_thread(path: Path) -> threading.Thread:
    """Start a writer that has to wait for the lock, and give it time to open the file."""
    writer = threading.Thread(target=locked_append, args=(path, LATE))
    writer.start()
    writer.join(timeout=0.3)
    return writer


class ReconcileTests(unittest.TestCase):
    def test_a_row_appended_while_the_spend_logs_are_read_is_kept(self) -> None:
        base = fixtures.tmpdir(self)
        (base / "results").mkdir()
        path = base / "results" / "results.jsonl"
        fixtures.write_rows(path, fixtures.run_row())

        def fetch(*args: Any) -> list[dict[str, Any]]:
            locked_append(path, json.dumps(fixtures.run_row(run_tag="late")) + "\n")
            return [{"request_tags": ["tag-1"], "spend": 1.0}]

        cfg = {"litellm": {"base_url": "http://127.0.0.1:1", "api_key": "${HB_TEST_LITELLM_KEY}"}}
        with mock.patch.dict(os.environ, {"HB_TEST_LITELLM_KEY": "k"}), mock.patch.object(hb, "litellm_rows", fetch):
            with fixtures.quiet():
                hb.cmd_reconcile(argparse.Namespace(cost_source=None), cfg, base)

        tags = [json.loads(line)["run_tag"] for line in path.read_text().splitlines()]
        self.assertEqual(tags, ["tag-1", "late"])


class RewriteTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def test_a_row_appended_during_a_rewrite_is_kept(self) -> None:
        path = self.out / "results.jsonl"
        path.write_text('{"first": 1}\n')
        writers: list[threading.Thread] = []

        def change(text: str) -> str:
            writers.append(append_in_thread(path))
            return text.replace("1", "2")

        rewrite_locked(path, change)
        writers[0].join(timeout=5)

        self.assertEqual(path.read_text(), '{"first": 2}\n' + LATE)

    def test_a_trial_appended_while_costs_are_applied_is_kept(self) -> None:
        path = self.out / ("a" * 32) / "trials.jsonl"
        path.parent.mkdir()
        old = trial(trace_id="tag-1")
        path.write_text(json.dumps(old.to_dict()) + "\n")
        writers: list[threading.Thread] = []
        real = results._rewritten

        def slow(*args: Any) -> Any:
            done = real(*args)
            writers.append(append_in_thread(path))
            return done

        with mock.patch.object(results, "_rewritten", slow):
            self.assertEqual(apply_gateway_costs(self.out, {"tag-1": 0.5}), 1)
        writers[0].join(timeout=5)

        lines: Sequence[str] = path.read_text().splitlines()
        self.assertEqual((len(lines), lines[-1] + "\n"), (2, LATE))


if __name__ == "__main__":
    unittest.main()
