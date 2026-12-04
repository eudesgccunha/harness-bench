"""The plan of a run: which trials the matrix of a config makes, in which order, and the id each one will have.
`run` and `hbench.api` share it."""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hbench.core.ids import trial_id
from hbench.core.models import Target
from hbench.runners import runner_for
from hbench.runners.base import HarnessRunner


@dataclass(frozen=True)
class Planned:
    """One trial of the matrix, before it runs."""

    task: Mapping[str, Any]
    harness: Mapping[str, Any]
    hname: str
    model: str
    rep: int
    runner: HarnessRunner
    price: Mapping[str, Any] | None


def planned_trials(cfg: Mapping[str, Any], only: Sequence[str] | None, reps: int) -> Iterator[Planned]:
    """Every trial of the matrix in run order: pairs, then tasks, then repetitions."""
    for pair in cfg["matrix"]:
        if only and pair["harness"] not in only:
            continue
        for task in cfg["tasks"]:
            for rep in range(1, reps + 1):
                yield planned_trial(cfg, pair, task, rep)


def planned_trial(cfg: Mapping[str, Any], pair: Mapping[str, Any], task: Mapping[str, Any], rep: int) -> Planned:
    """The trial of one matrix pair, one task and one repetition."""
    hname, model = pair["harness"], pair["model"]
    harness = cfg["harnesses"][hname]
    price = cfg.get("prices", {}).get(pair.get("price", model))
    return Planned(task, harness, hname, model, rep, runner_for(harness), price)


def planned_trial_id(run_id: str, planned: Planned) -> str:
    """The `trial_id` the trial will have in `trials.jsonl`: known before it runs, so resume can match it."""
    target = Target(harness=planned.hname, harness_version=planned.runner.version(), model=planned.model, params={})
    return trial_id(run_id, planned.task["id"], target.target_id, planned.rep)
