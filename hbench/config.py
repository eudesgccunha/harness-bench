"""The config of a benchmark: suites expanded into tasks, validation, the sandbox and sinks it names, and the hash
that ties a run to it. A config stays a validated `Mapping`, so the hash covers it as written."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from hbench import execution, report, textsafe
from hbench.core.ids import sha256_json
from hbench.env import base_env, env_var_names, expand_env, require_env_ref, spend_key_vars
from hbench.errors import ConfigError
from hbench.graders import grade_plan
from hbench.net import check_litellm_url
from hbench.runners import runner_for
from hbench.sandboxes import Sandbox, sandbox_for
from hbench.sinks import sinks_for
from hbench.sinks.base import Sink
from hbench.suites import SUITE_ONLY_KEYS, SUITE_PATH_KEYS, Suite, SuiteError, load_suite, suite_tasks


def check_cost_source(name: str) -> None:
    if name not in report.COST_SOURCES:
        raise ConfigError(f"invalid cost_source {name!r}: use one of {', '.join(report.COST_SOURCES)}")


def report_options(cfg: Mapping[str, Any]) -> tuple[float, float]:
    """`(recommend_within_pp, target_ci_width)` from the config, validated; raises `ConfigError` naming the key."""
    pp = cfg.get("recommend_within_pp", 5)
    width = cfg.get("target_ci_width", 0.2)
    if isinstance(pp, bool) or not isinstance(pp, int | float) or not 0 <= pp <= 100:
        raise ConfigError(f"invalid recommend_within_pp {pp!r}: use a number from 0 to 100")
    if isinstance(width, bool) or not isinstance(width, int | float) or not 0 < width <= 1:
        raise ConfigError(f"invalid target_ci_width {width!r}: use a number above 0 and up to 1")
    return pp, width


def load_config_suites(cfg: Mapping[str, Any], base: Path) -> list[Suite]:
    """The suites listed in the config's `suites` key (directories relative to the config).
    Raises `SuiteError` naming the entry and the problem."""
    entries = cfg.get("suites", [])
    if not isinstance(entries, list) or not all(isinstance(e, str) for e in entries):
        raise SuiteError("suites must be a list of suite directories")
    loaded = []
    for entry in entries:
        try:
            loaded.append(load_suite(base / entry))
        except SuiteError as e:
            raise SuiteError(f"suite {entry}: {e}") from e
    return loaded


def check_config_tasks(cfg: Mapping[str, Any]) -> None:
    """Raises `ConfigError` when a config task carries a key only a suite task has: the engine reads `suite` to tell
    suite tasks (someone else's data, with a narrower git policy) from the user's own.
    A config task must not set it."""
    for task in cfg.get("tasks", []):
        reserved = sorted(SUITE_ONLY_KEYS & task.keys())
        if reserved:
            raise ConfigError(
                f"task {task.get('id')!r}: key(s) {', '.join(reserved)} are reserved for suite tasks; remove them"
            )


def expand_suites(cfg: Mapping[str, Any], base: Path) -> Mapping[str, Any]:
    """`cfg` with the tasks of its suites appended to `tasks`. A config without `suites` is returned as it is.
    A task id used twice (two suites of one name, or a config task with the id of a suite task) exits naming both."""
    check_config_tasks(cfg)
    try:
        suites = load_config_suites(cfg, base)
    except SuiteError as e:
        raise ConfigError(str(e)) from None
    if not suites:
        return cfg
    tasks = list(cfg.get("tasks", []))
    origin = {task["id"]: "config tasks" for task in tasks}
    for suite in suites:
        for task in suite_tasks(suite):
            if task["id"] in origin:
                raise ConfigError(
                    f"duplicate task id {task['id']!r}: defined in {origin[task['id']]} and in suite {suite.path}"
                )
            origin[task["id"]] = f"suite {suite.path}"
            tasks.append(task)
    return {**cfg, "tasks": tasks}


def valid_task_id(task: Mapping[str, Any]) -> bool:
    """A config task id is one safe name. A suite task id is `<suite>/<task>`, each part a safe name."""
    task_id = str(task["id"])
    parts = task_id.split("/") if "suite" in task else [task_id]
    if "suite" in task and (len(parts) != 2 or not all(parts)):
        return False
    return not any(textsafe.SAFE_NAME.search(part) or part.startswith(".") for part in parts)


JUDGE_KEYS = frozenset({"base_url", "api_key", "model", "timeout", "max_artifact_bytes", "calibration", "redactor"})


JUDGE_TIMEOUT = 120


JUDGE_MAX_ARTIFACT_BYTES = 200_000


def uses_judge(cfg: Mapping[str, Any]) -> bool:
    """Whether a task of `cfg` has an `llm_rubric` grader, the only reason the engine ever calls the judge."""
    return any(
        isinstance(grader, Mapping) and grader.get("type") == "llm_rubric"
        for task in cfg.get("tasks", [])
        for grader in (task.get("graders") if isinstance(task.get("graders"), list) else [])
    )


def _judge_text(section: Mapping[str, Any], key: str) -> str:
    """The required string `judge.<key>` with its `${VAR}` references expanded, which must not be empty."""
    value = section.get(key)
    if not isinstance(value, str) or not value:
        raise ConfigError(f"judge.{key} must be a non-empty string")
    expanded = expand_env(value)
    if not expanded:
        names = ", ".join(sorted(env_var_names(value))) or "the value"
        raise ConfigError(f"judge.{key} is empty: set the environment variable {names}")
    return expanded


def validate_judge(cfg: Mapping[str, Any]) -> None:
    """`check_judge_section`, but only for a config with an `llm_rubric` task: without one the engine never reads
    the section."""
    if uses_judge(cfg):
        check_judge_section(cfg)


def check_judge_section(cfg: Mapping[str, Any]) -> None:
    """Raises `ConfigError` unless the `judge` section of `cfg` is complete and its URL passes the rule
    of `check_litellm_url`."""
    section = cfg.get("judge")
    if not isinstance(section, Mapping):
        raise ConfigError(
            "the config needs a 'judge' object with base_url, api_key and model (llm_rubric and judge calibrate use it)"
        )
    unknown = sorted(set(section) - JUDGE_KEYS)
    if unknown:
        raise ConfigError(f"judge: unknown key(s) {', '.join(unknown)}")
    check_litellm_url(_judge_text(section, "base_url"), "judge.base_url")
    require_env_ref(section.get("api_key"), "judge.api_key")
    _judge_text(section, "api_key")
    if not isinstance(section.get("model"), str) or not section["model"]:
        raise ConfigError("judge.model must be a non-empty string")
    timeout = section.get("timeout", JUDGE_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, int | float) or timeout <= 0:
        raise ConfigError(f"judge.timeout must be a number of seconds above 0, got {timeout!r}")
    limit = section.get("max_artifact_bytes", JUDGE_MAX_ARTIFACT_BYTES)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ConfigError(f"judge.max_artifact_bytes must be a whole number above 0, got {limit!r}")
    for key in ("calibration", "redactor"):
        if key in section and (not isinstance(section[key], str) or not section[key]):
            raise ConfigError(f"judge.{key} must be a non-empty string")


def validate_config(cfg: Mapping[str, Any]) -> list[str]:
    """Raises `ConfigError` for the first problem of an expanded config. Returns the warning lines to print."""
    warnings: list[str] = []
    check_cost_source(cfg.get("cost_source", "auto"))
    if cfg.get("litellm"):
        require_env_ref(cfg["litellm"].get("api_key"), "litellm.api_key")
    report_options(cfg)
    file_names: dict[str, str] = {}
    for task in cfg["tasks"]:
        if not valid_task_id(task):
            raise ConfigError(f"invalid task id {task['id']!r}: use only letters, digits, _ . - (no leading dot)")
        if file_names.setdefault(textsafe.safe(task["id"]), task["id"]) != task["id"]:
            other = file_names[textsafe.safe(task["id"])]
            raise ConfigError(f"task ids {other!r} and {task['id']!r} would share the same file names")
        for field in ("repo", "ref"):
            if str(task.get(field, "")).startswith("-"):
                raise ConfigError(f"task {task['id']}: {field} must not start with '-'")
        for p in task.get("protected_paths", []):
            if Path(p).is_absolute() or ".." in Path(p).parts:
                raise ConfigError(f"task {task['id']}: protected path {p!r} must be relative, without '..'")
        try:
            grade_plan(task)
        except ValueError as e:
            raise ConfigError(f"task {task['id']}: {e}") from None
        if (
            task.get("hidden_tests")
            and "graders" in task
            and not any(g.get("type") == "hidden_tests" for g in task["graders"])
        ):
            warnings.append(
                f"warning: task {task['id']} sets 'hidden_tests' but its graders have no hidden_tests grader: ignored"
            )
    for name, harness in cfg["harnesses"].items():
        if textsafe.SAFE_NAME.search(name):
            raise ConfigError(f"invalid harness name {name!r}")
        try:
            runner_for(harness)
        except ValueError as e:
            raise ConfigError(f"harness {name}: {e}") from None
    validate_judge(cfg)
    make_sandbox(cfg)  # raises `ConfigError` for a bad `sandbox` section (a tag instead of a digest, bad limits)
    make_sinks(cfg, Path())  # likewise for `sinks`; building a sink does no I/O, so the base only matters to `run`
    leaked = spend_key_vars(cfg) & (
        set(cfg.get("env_passthrough", []))
        | {v for h in cfg["harnesses"].values() for val in h.get("env", {}).values() for v in env_var_names(val)}
    )
    if leaked:
        raise ConfigError(f"LiteLLM spend key {sorted(leaked)} must not be passed to agents")
    return warnings


def validate_and_warn(cfg: Mapping[str, Any]) -> None:
    """`validate_config`, printing its warnings."""
    for warning in validate_config(cfg):
        print(warning)


def make_sandbox(cfg: Mapping[str, Any]) -> Sandbox:
    """The sandbox of the config (ADR 0010); raises `ConfigError` when its section is invalid. Its helper commands
    (`docker rm`) go through `run_proc` with the env allowlist, like every other command."""
    try:
        return sandbox_for(cfg, execution.run_proc, base_env(cfg))
    except ValueError as e:  # SandboxError and PluginError
        raise ConfigError(f"sandbox: {e}") from None


def make_sinks(cfg: Mapping[str, Any], base: Path) -> list[Sink]:
    """The sinks of the config (ADR 0011); raises `ConfigError` when a `sinks` entry is invalid."""
    try:
        return sinks_for(cfg, base)
    except ValueError as e:  # SinkError and PluginError
        raise ConfigError(f"sinks: {e}") from None


def config_hash(cfg: Mapping[str, Any]) -> str:
    """The hash of the config as written (`${VAR}` references, not values; suite tasks left out)."""
    return sha256_json({**cfg, "tasks": [t for t in cfg["tasks"] if "suite" not in t]})


def stable_task(task: Mapping[str, Any]) -> dict[str, Any]:
    """`task` as it enters the hash of a run. A suite task's directories are relative to its suite directory, so the
    hash does not depend on the checkout path. A git URL stays as it is."""
    if "suite" not in task:
        return dict(task)
    root = Path(task["suite_dir"])
    stable = {k: v for k, v in task.items() if k != "suite_dir"}
    for key in SUITE_PATH_KEYS:
        if key in stable and Path(stable[key]).is_relative_to(root):
            stable[key] = Path(stable[key]).relative_to(root).as_posix()
    return stable


def suite_version_of(tasks: Sequence[Mapping[str, Any]]) -> str:
    """What `RunInfo.suite_version` records: the hash of the tasks, led by `name@version,...` when suites ran."""
    labels = list(dict.fromkeys(t["suite_label"] for t in tasks if "suite" in t))
    digest = sha256_json([stable_task(t) for t in tasks])[:12]
    return f"{','.join(labels)}+{digest}" if labels else digest
