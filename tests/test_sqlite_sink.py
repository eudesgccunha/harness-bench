"""The `sqlite` sink and the reference SQL of `docs/sql` (ADR 0011, decisions 3 and 9)."""

import dataclasses
import re
import sqlite3
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import fixtures
from hbench.core.models import GraderResult, TerminationReason, TrialStatus
from hbench.sinks.base import SinkError
from hbench.sinks.sqlite import SCHEMA_PATH, SqliteSink
from sink_helpers import make_info, make_trial, with_usage

SCORECARD = Path(__file__).resolve().parent.parent / "docs" / "sql" / "scorecard.sql"


def queries() -> dict[str, str]:
    """The named queries of `scorecard.sql`: the text after each `-- name:` line up to its semicolon."""
    found = re.findall(r"^-- name: (\w+)\n(.*?;)\n", SCORECARD.read_text(), flags=re.S | re.M)
    return {name: "\n".join(line for line in body.splitlines() if not line.startswith("--")) for name, body in found}


class SqliteTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = fixtures.tmpdir(self)
        self.path = self.dir / "sub" / "bench.sqlite"
        self.sink = SqliteSink(self.path)

    def db(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path)
        self.addCleanup(con.close)
        return con

    def count(self, table: str) -> int:
        return int(self.db().execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


class SqliteSinkTests(SqliteTestCase):
    def test_open_creates_the_tables_of_the_reference_schema_and_the_run_row(self) -> None:
        self.sink.open(make_info(finished=False))
        names = {r[0] for r in self.db().execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertEqual(names, {"runs", "trials", "grader_results"})
        self.assertEqual(
            self.db().execute("SELECT run_id, finished_at, sandbox, sandboxed FROM runs").fetchall(),
            [(make_info().run_id, None, "local-tmp", 1)],
        )

    def test_a_trial_is_one_row_with_its_graders_and_the_run_is_finished_on_close(self) -> None:
        trial = dataclasses.replace(
            make_trial(),
            graders=(
                GraderResult(grader="hidden_tests", grader_version="1", passed=True),
                GraderResult(grader="llm_rubric", grader_version="2", passed=False, score=0.25, judge="j-1"),
            ),
        )
        self.sink.open(make_info(finished=False))
        self.sink.write(trial)
        self.sink.close(make_info())
        row = (
            self.db()
            .execute(
                "SELECT target_id, status, passed, input_tokens, tool_calls, cost_usd, cost_source, run_tag FROM trials"
            )
            .fetchone()
        )
        self.assertEqual(row, ("claude/fix", "passed", 1, 100, 3, 0.5, "gateway", trial.trace_id))
        self.assertEqual(
            self.db()
            .execute("SELECT position, grader, passed, score, judge FROM grader_results ORDER BY position")
            .fetchall(),
            [(0, "hidden_tests", 1, None, None), (1, "llm_rubric", 0, 0.25, "j-1")],
        )
        self.assertIsNotNone(self.db().execute("SELECT finished_at FROM runs").fetchone()[0])

    def test_sending_a_trial_again_updates_it_and_never_duplicates_it(self) -> None:
        trial = make_trial()
        self.sink.open(make_info())
        self.sink.write(trial)
        self.sink.write(dataclasses.replace(trial, status=TrialStatus.FAILED))
        self.sink.close(make_info())
        self.sink = SqliteSink(self.path)  # a replay opens the same file again
        self.sink.open(make_info())
        self.sink.write(trial)
        self.sink.close(make_info())
        self.assertEqual((self.count("runs"), self.count("trials"), self.count("grader_results")), (1, 1, 1))
        self.assertEqual(self.db().execute("SELECT status, passed FROM trials").fetchall(), [("passed", 1)])

    def test_unknown_costs_tokens_and_tool_calls_stay_null(self) -> None:
        unparsed = with_usage(make_trial(cost=None), parsed=False, input_tokens=0, output_tokens=0, tool_calls=None)
        self.sink.open(make_info())
        self.sink.write(unparsed)
        self.sink.close(make_info())
        columns = "usage_parsed, input_tokens, output_tokens, turns, tool_calls, cost_usd, cost_gateway, cost_source"
        row = self.db().execute(f"SELECT {columns} FROM trials").fetchone()
        self.assertEqual(row, (0, None, None, None, None, None, None, "unknown"))

    def test_sql_like_text_in_a_field_is_data(self) -> None:
        nasty = "x'); DROP TABLE trials;--"
        self.sink.open(make_info())
        self.sink.write(make_trial(task_id=nasty))
        self.sink.close(make_info())
        self.assertEqual(self.db().execute("SELECT task_id FROM trials").fetchall(), [(nasty,)])
        self.assertEqual(self.count("grader_results"), 1)

    def test_write_before_open_is_an_error(self) -> None:
        with self.assertRaises(SinkError):
            self.sink.write(make_trial())

    def test_a_missing_schema_file_is_a_sink_error(self) -> None:
        with mock.patch("hbench.sinks.sqlite.SCHEMA_PATH", self.dir / "none.sql"), self.assertRaises(SinkError) as cm:
            self.sink.open(make_info())
        self.assertIn("cannot read the schema", str(cm.exception))

    def test_the_runtime_schema_is_in_the_package(self) -> None:
        self.assertEqual(SCHEMA_PATH.parts[-3:], ("hbench", "sinks", "schema.sql"))

    def test_the_reference_schema_in_the_docs_is_the_same_file(self) -> None:
        docs = fixtures.ROOT / "docs" / "sql" / "schema.sql"
        self.assertEqual(docs.read_text(), SCHEMA_PATH.read_text())


class TerminationReasonTests(SqliteTestCase):
    def reasons(self) -> dict[str, str | None]:
        return dict(self.db().execute("SELECT task_id, termination_reason FROM trials"))

    def test_sqlite_stores_termination_reason(self) -> None:
        errored = make_trial(task_id="a", status=TrialStatus.ERROR, termination_reason=TerminationReason.RATE_LIMIT)
        self.sink.open(make_info())
        self.sink.write(errored)
        self.sink.write(make_trial(task_id="b"))
        self.sink.close(make_info())
        self.assertEqual(self.reasons(), {"a": "rate_limit", "b": None})

    def test_sqlite_adds_column_to_existing_database(self) -> None:
        old_schema = SCHEMA_PATH.read_text().replace(",\n    termination_reason TEXT", "")
        self.assertNotIn("termination_reason", old_schema)
        self.path.parent.mkdir(parents=True)
        con = sqlite3.connect(self.path)
        con.executescript(old_schema)
        con.execute("INSERT INTO runs VALUES ('old', 't', NULL, '0', 'c', 's', 'local-tmp', 1, '1.5.0')")
        con.execute(
            "INSERT INTO trials (trial_id, run_id, task_id, suite_version, harness, harness_version, model, target_id,"
            " rep, status, passed, latency_s, started_at, sandboxed, usage_parsed, cost_source)"
            " VALUES ('t0', 'old', 'x', 's', 'h', '1', 'm', 'h/m', 1, 'passed', 1, 1.0, 't', 1, 0, 'unknown')"
        )
        con.commit()
        con.close()
        self.sink.open(make_info())
        self.sink.write(make_trial(status=TrialStatus.ERROR, termination_reason=TerminationReason.AGENT_TIMEOUT))
        self.sink.close(make_info())
        self.assertEqual(self.count("trials"), 2)
        old = self.db().execute("SELECT termination_reason FROM trials WHERE trial_id = 't0'").fetchone()
        self.assertEqual(old, (None,))
        self.assertEqual(list(self.reasons().values()), [None, "agent_timeout"])
        self.sink = SqliteSink(self.path)  # opening a database that already has the column changes nothing
        self.sink.open(make_info())
        self.sink.close(make_info())

    def test_a_rerun_that_turns_an_error_into_a_pass_leaves_the_latest_record(self) -> None:
        errored = make_trial(
            status=TrialStatus.ERROR,
            termination_reason=TerminationReason.RATE_LIMIT,
            graders=(
                GraderResult(grader="a", grader_version="1", passed=False),
                GraderResult(grader="b", grader_version="1", passed=False),
            ),
        )
        passed = dataclasses.replace(make_trial(), trial_id=errored.trial_id)
        self.sink.open(make_info())
        self.sink.write(errored)
        self.sink.write(passed)
        self.sink.close(make_info())
        self.assertEqual(
            self.db().execute("SELECT status, passed, termination_reason FROM trials").fetchall(),
            [("passed", 1, None)],
        )
        self.assertEqual(self.db().execute("SELECT grader FROM grader_results").fetchall(), [("hidden_tests",)])


class Racing:
    """A connection whose column check misses the column that is already there, as when another process just added
    it. With `alter_error`, the ALTER fails with that error instead."""

    def __init__(self, db: sqlite3.Connection, alter_error: str | None = None) -> None:
        self.db = db
        self.alter_error = alter_error

    def __enter__(self) -> sqlite3.Connection:
        return self.db.__enter__()

    def __exit__(self, *exc: Any) -> Any:
        return self.db.__exit__(*exc)

    def execute(self, sql: str, *params: Any) -> sqlite3.Cursor:
        if sql.startswith("PRAGMA table_info"):
            sql = "SELECT 1, 2 WHERE 0"
        elif sql.startswith("ALTER") and self.alter_error:
            raise sqlite3.OperationalError(self.alter_error)
        return self.db.execute(sql, *params)

    def __getattr__(self, name: str) -> object:
        return getattr(self.db, name)


class MigrationRaceTests(SqliteTestCase):
    def test_a_column_added_by_another_process_is_not_an_error(self) -> None:
        real_connect = sqlite3.connect
        with mock.patch.object(sqlite3, "connect", lambda *a, **k: Racing(real_connect(*a, **k))):
            self.sink.open(make_info())
        self.sink.close(make_info())
        self.assertEqual(self.count("runs"), 1)

    def test_any_other_migration_error_is_raised(self) -> None:
        real_connect = sqlite3.connect
        with (
            mock.patch.object(sqlite3, "connect", lambda *a, **k: Racing(real_connect(*a, **k), "database is locked")),
            self.assertRaisesRegex(sqlite3.OperationalError, "locked"),
        ):
            self.sink.open(make_info())

    def test_opening_twice_keeps_the_column_once(self) -> None:
        for _ in range(2):
            self.sink.open(make_info())
            self.sink.close(make_info())
        columns = [r[1] for r in self.db().execute("PRAGMA table_info(trials)")]
        self.assertEqual(columns.count("termination_reason"), 1)


class ScorecardTests(SqliteTestCase):
    """Two targets, two tasks, two reps each. `good` always passes at $0.5 a trial; `flaky` passes `a` once and never
    `b`, and the cost of one of its trials is unknown."""

    def setUp(self) -> None:
        super().setUp()
        self.sink.open(make_info())
        for task in ("a", "b"):
            for rep in (1, 2):
                self.sink.write(make_trial(task_id=task, harness="good", rep=rep))
        flaky = (
            ("a", 1, TrialStatus.PASSED, 1.0),
            ("a", 2, TrialStatus.FAILED, 1.0),
            ("b", 1, TrialStatus.FAILED, None),
            ("b", 2, TrialStatus.FAILED, 1.0),
        )
        for task, rep, status, cost in flaky:
            self.sink.write(make_trial(task_id=task, harness="flaky", rep=rep, status=status, cost=cost))
        self.sink.close(make_info())

    def run_query(self, name: str) -> dict[str, tuple[object, ...]]:
        rows = self.db().execute(queries()[name]).fetchall()
        return {r[0]: tuple(r[1:]) for r in rows}

    def test_every_query_of_the_file_is_found_and_runs(self) -> None:
        self.assertEqual(set(queries()), {"pass_rate", "pass_hat_k", "cost_per_success"})

    def test_an_error_trial_is_left_out_of_every_query(self) -> None:
        before = {name: self.run_query(name) for name in queries()}
        sink = SqliteSink(self.path)
        sink.open(make_info())
        sink.write(make_trial(task_id="c", harness="good", rep=1, status=TrialStatus.ERROR, cost=9.0))
        sink.write(make_trial(task_id="c", harness="flaky", rep=1, status=TrialStatus.ERROR, cost=9.0))
        sink.close(make_info())
        self.assertEqual({name: self.run_query(name) for name in queries()}, before)

    def test_pass_rate(self) -> None:
        self.assertEqual(self.run_query("pass_rate"), {"good/fix": (4, 4, 1.0), "flaky/fix": (4, 1, 0.25)})

    def test_pass_hat_k_counts_the_tasks_that_passed_on_every_rep(self) -> None:
        self.assertEqual(self.run_query("pass_hat_k"), {"good/fix": (2, 2, 1.0), "flaky/fix": (2, 0, 0.0)})

    def test_cost_per_success_is_unknown_when_any_cost_is_unknown_and_never_zero(self) -> None:
        result = self.run_query("cost_per_success")
        self.assertEqual(result["good/fix"], (4, 2.0, 0.5))
        self.assertEqual(result["flaky/fix"], (1, None, None))

    def test_a_target_with_an_unknown_cost_sorts_last_never_cheapest(self) -> None:
        rows = self.db().execute(queries()["cost_per_success"]).fetchall()
        self.assertEqual([r[0] for r in rows], ["good/fix", "flaky/fix"])

    def test_cost_per_success_is_null_when_nothing_was_solved(self) -> None:
        con = self.db()
        con.execute("UPDATE trials SET passed = 0, cost_usd = 1.0")
        self.assertEqual(con.execute(queries()["cost_per_success"]).fetchall()[0][1:], (0, 4.0, None))
