# CR-SAN-065 — Python 3.14 is the floor

**Type:** feature (packaging; breaking for Python < 3.14)
**Priority:** Medium (owner, 2026-12-21: 3.14 is the baseline of every Model B tool)
**Depends on:** none
**Labels:** packaging, ci, python
**Wave:** 22 · **Release:** 0.6.0

**Status:** COMPLETED (2026-12-21) — merge approved by the owner. Pre-review: none — no trigger (2 points; no contract, hook or other project's
surface; its gap analysis needed no ruling). Spec approved by the owner, 2026-12-21.

**Author:** Antony John
**Co-author:** Vidushi-Sandesh (Mainline — Sandesh)

## Context

`sandesh-relay` declares `requires-python = ">=3.10"`, so the release workflow tests on both 3.10
and 3.14, and the tests carry a `tomli` fallback for 3.10. Every Model B tool now has Python 3.14
as its baseline; Sandesh follows. Raising the floor changes what pip lets users install, so it
ships as a minor release, 0.6.0.

## Scope

### §S1 — the package declares 3.14

- `pyproject.toml`: `requires-python = ">=3.14"`; the trove classifiers name `3`, `3 :: Only` and
  `3.14` only (3.10–3.13 removed); the `tomli; python_version < '3.11'` dev dependency is removed.
- `install.sh` checks `python3` is 3.14 or newer before it builds the venv, and otherwise stops
  with a message naming the floor (instead of pip's resolution error).

### §S2 — CI tests 3.14 only

- `.github/workflows/release.yml`'s `test-python` runs on Python 3.14 alone (no matrix), and its
  comment about `tomli` on 3.10 goes. `RELEASING.md`'s job table says 3.14.

### §S3 — the code and tests drop the 3.10 compatibility

- The `try: import tomllib / except: import tomli as tomllib` fallbacks in `tests/test_pyproject.py`,
  `tests/test_version_scheme.py`, `tests/test_migrate.py` and `tests/test_dev_hygiene.py` become a
  plain `import tomllib`, and their "3.10" comments go.
- Docs that state the supported Python (README, `docs/INSTALL.md`, `AGENTS.md`) say 3.14.

## Acceptance criteria

- [ ] **AC1** — `requires-python` is `>=3.14`; the classifiers include `3.14` and no 3.10–3.13; no
  dev dependency is conditional on a Python below 3.14.
- [ ] **AC2** — `install.sh` run with a `python3` older than 3.14 (a stub on `PATH` reporting
  3.12) exits non-zero before creating the venv, naming 3.14; with 3.14 it proceeds as today.
- [ ] **AC3** — `release.yml`'s `test-python` job runs one Python, 3.14; the existing workflow
  tests pass against it.
- [ ] **AC4** — no test or module under `tests/` and `sandesh/` imports `tomli`; full Python gate
  green on 3.14.

**Approved existing-test edits:** `tests/test_pyproject.py`'s `test_requires_python_gte_310` and its
3.10–3.13 classifier pins move to the new floor (`>=3.14`, the `3.14` classifier present, 3.10–3.13
absent); the four `tomllib`/`tomli` fallbacks become `import tomllib`. Intent kept: the package
declares and is classified for exactly the Pythons it supports.

## Estimated size

Small — a few metadata lines, one workflow line, an install.sh check, four imports, doc lines.

## Risk

- A user on Python < 3.14 can no longer install 0.6.0; pip keeps them on 0.5.x. The 0.6.0
  release note says so, with the upgrade path (`uv python install 3.14`, then reinstall).

## Non-goals

- Using 3.14-only language features; any behaviour change.
