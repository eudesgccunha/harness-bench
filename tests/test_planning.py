"""The plan of a run (`hbench/planning.py`): the order of the trials and their ids."""

import unittest

import fixtures
from hbench import planning
from hbench.core.ids import trial_id
from hbench.core.models import Target


def config() -> dict[str, object]:
    cfg = fixtures.fake_config({})
    cfg["tasks"] = [dict(fixtures.fizzbuzz_task(), id="a"), dict(fixtures.fizzbuzz_task(), id="b")]
    cfg["matrix"] = [{"harness": "claude", "model": "m1"}, {"harness": "codex", "model": "m2"}]
    return cfg


class PlanTest(unittest.TestCase):
    def test_the_order_is_pairs_then_tasks_then_repetitions(self) -> None:
        plan = [(p.hname, p.task["id"], p.rep) for p in planning.planned_trials(config(), None, 2)]
        self.assertEqual(
            plan,
            [(h, t, r) for h in ("claude", "codex") for t in ("a", "b") for r in (1, 2)],
        )

    def test_only_keeps_the_named_harnesses(self) -> None:
        self.assertEqual({p.hname for p in planning.planned_trials(config(), ["codex"], 1)}, {"codex"})

    def test_the_trial_id_is_the_one_of_the_contract(self) -> None:
        planned = next(planning.planned_trials(config(), None, 1))
        target = Target(harness="claude", harness_version=planned.runner.version(), model="m1", params={})
        self.assertEqual(planning.planned_trial_id("0" * 32, planned), trial_id("0" * 32, "a", target.target_id, 1))


if __name__ == "__main__":
    unittest.main()
