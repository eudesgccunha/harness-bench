# Contributing to harness-bench

Thanks for your interest. harness-bench measures **cost per solved task** for coding-agent harnesses and models. Bug reports, reproducible failures and small, well-tested changes are the most useful contributions.

## How to propose a change

1. **Search** the open and closed issues first.
2. **Open an issue** for anything bigger than a small fix, and wait for a maintainer to agree on the approach before you write code. Use the issue form for a bug or an idea. Questions go to [Discussions](https://github.com/eudesgccunha/harness-bench/discussions).
3. **Fork** the repository and branch from `develop`.
4. **Open the pull request against `develop`**, never against `main`. `main` receives release pull requests only.
5. A maintainer reviews every pull request. Nothing is merged without maintainer approval, and CI from a fork runs only after a maintainer approves it.

## What fits

- Bug fixes and parser fixes for a harness CLI whose output format changed.
- New harness parsers, importers, graders, sandboxes and sinks, as described in [AGENTS.md](AGENTS.md).
- Tests, docs and corrections.

A new top-level feature needs an issue and a maintainer's agreement first. Decisions are recorded in `docs/adr/`.

## Set up and check

You need Python 3.12 and [uv](https://docs.astral.sh/uv/). The runtime has no third-party dependencies, and a change must not add one.

```bash
make sync
make check
```

`make check` must pass. It runs ruff, mypy (strict), bandit, actionlint, the test suite with 100% coverage and a check that `HARNESS_BENCH.md` is up to date. Add tests for new code instead of lowering coverage.

## Rules

- Read [AGENTS.md](AGENTS.md). It holds the engine's security rules: untrusted agent and task code, no network except the documented calls, unknown cost is `None`, never `0`. A change to `cmd_run` must keep every defense, and a new defense gets a new case in `tests/smoke.py`.
- `HARNESS_BENCH.md` is generated. Edit `scripts/build_md.py` and regenerate the file.
- Regenerate goldens (`HB_UPDATE_GOLDEN=1`) only for an intended behavior change, and say so in the pull request.
- Everything in English: docs, report, CLI messages, code and comments.
- Never commit `config*.json` (except the examples), `results*/`, `.cache/`, secrets, internal URLs or real agent output.
- Keep a pull request focused. Do not mix unrelated changes.

## Sign your commits (DCO)

Contributors from outside the project sign every commit. Maintainers (listed in [CODEOWNERS](.github/CODEOWNERS)) do not need to.

A signed commit carries a `Signed-off-by` line with your name and email. By adding it you certify the [Developer Certificate of Origin 1.1](https://developercertificate.org/): you wrote the change, or you have the right to submit it under the project license.

```bash
git commit -s                       # adds the line
git rebase --signoff origin/develop # adds it to the commits of your branch
```

Only a person can certify. If an agent wrote the commit, review it and sign it off yourself. CI does not check the line; a maintainer does in review.

## Changelog

A change that a user can notice gets a line under "Unreleased" in [CHANGELOG.md](CHANGELOG.md).

## Releases

A maintainer makes a release:

1. On `develop`, set the version in `harness_bench.py` (`VERSION`) and `pyproject.toml`, run `uv lock`, and move the "Unreleased" lines of the changelog under `## X.Y.Z (date)`. `tests/test_release.py` checks that the three agree.
2. Open a pull request from `develop` to `main` and merge it.
3. Tag the merge commit on `main` and publish the release:

```bash
git switch main && git pull --ff-only
git tag -a vX.Y.Z -m "harness-bench X.Y.Z"
git push origin vX.Y.Z
gh release create vX.Y.Z --verify-tag --title "vX.Y.Z" --notes-file <(awk '/^## X.Y.Z /{f=1;next} /^## /{f=0} f' CHANGELOG.md)
```

For a release candidate, the version is `X.Y.ZrcN` ([PEP 440](https://peps.python.org/pep-0440/)), the tag is `vX.Y.Z-rcN`, the changelog heading is `## X.Y.ZrcN (pre-release, date)` and `gh release create` also gets `--prerelease`.

A published tag is not moved. A fix gets a new version.

## Conduct

Participation follows the [Code of Conduct](CODE_OF_CONDUCT.md).

## Using AI to write a contribution

AI assistance is fine. Submitting what you do not understand is not. You must be able to explain what your change does and how it fits the rest of the system, or the pull request will be closed.

- State in the pull request whether an agent wrote part of it, and which model and harness.
- Write the summary in your own words.
- Open a pull request only for a problem you hit or for work a maintainer asked for. Do not batch pull requests from a list of issues.
- Keep issues short: one problem per issue, with the steps to reproduce first.

## Licensing

By contributing you agree that your contribution is licensed under the project [license](LICENSE).

## Security

Do not open a public issue for a vulnerability. See [SECURITY.md](SECURITY.md).
