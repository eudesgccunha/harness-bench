"""Environment references of a config (`${VAR}`) and the environment that commands get."""

import os
import re
from collections.abc import Mapping
from typing import Any

from hbench.errors import ConfigError
from hbench.sinks import sink_secret_vars


def expand_env(value: str) -> str:
    return re.sub(r"\$\{(\w+)\}", lambda m: os.environ.get(m.group(1), ""), value)


# Environment the agent and the setup/test commands get. Everything else (cloud
# credentials, tokens, SSH agent, the LiteLLM spend key) stays out unless a harness
# names it explicitly in its "env" block.
BASE_ENV = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ", "TMPDIR")


def env_var_names(value: str | None) -> set[str]:
    return set(re.findall(r"\$\{(\w+)\}", value or ""))


def base_env(cfg: Mapping[str, Any]) -> dict[str, str]:
    env = {k: os.environ[k] for k in BASE_ENV if k in os.environ}
    for k in cfg.get("env_passthrough", []):
        if k in os.environ:
            env[k] = os.environ[k]
    for k in spend_key_vars(cfg):
        env.pop(k, None)
    return env


def spend_key_vars(cfg: Mapping[str, Any]) -> set[str]:
    """The environment variables that hold a gateway key (LiteLLM spend key, judge key, the header values of the sinks):
    never given to an agent, always redacted."""
    judge = cfg.get("judge")
    judge_key = judge.get("api_key") if isinstance(judge, Mapping) else None
    return (
        env_var_names((cfg.get("litellm") or {}).get("api_key"))
        | env_var_names(judge_key if isinstance(judge_key, str) else None)
        | sink_secret_vars(cfg)
    )


def require_env_ref(value: object, name: str) -> None:
    """Raises `ConfigError` unless `value` is exactly one `${VAR}` reference. A key written into the config is not
    in the environment, so the redaction of logs and the filter of the agent's environment would never know it."""
    if not isinstance(value, str) or not re.fullmatch(r"\$\{\w+\}", value):
        raise ConfigError(
            f"{name} must name an environment variable, written exactly ${{VAR}}; "
            "a key written in the config is never redacted"
        )
