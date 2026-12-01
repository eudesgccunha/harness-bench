# Security policy

## Reporting a vulnerability

Do not open a public issue for a security problem.

Report it privately through GitHub: open the **Security** tab of this repository and choose **Report a vulnerability**. Include what you found, how to reproduce it and what you think the impact is. Expect an acknowledgement within a week. The project is maintained by one person, so fixes are best effort.

## Supported versions

Only the latest commit on `develop` and the latest release on `main` are supported.

## Scope

harness-bench runs coding agents against task repositories. It treats both as **untrusted**. Reports about these are in scope:

- An escape from the workdir, the sandbox or the environment allowlist.
- A way for an agent or a task to change the diff, the grading or the recorded result.
- A secret, an internal URL or agent content that reaches `trials.jsonl`, `run.json`, a sink or a log.
- A network call that the documented rules do not allow.

Without the `docker` sandbox, process isolation is best effort. See `AGENTS.md`.

## Not in scope

The behavior of the harness CLIs, LiteLLM or Docker themselves.
