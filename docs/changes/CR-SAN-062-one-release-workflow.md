# CR-SAN-062 — one `release.yml`, whose tests gate every publish

**Type:** feature (release CI)
**Priority:** High (the last step before release 0.5.0; owner, 2026-12-20)
**Depends on:** none (sequenced last in wave 20, after CR-SAN-059)
**Labels:** ci, release, packaging
**Wave:** 20 · **Release:** 0.5.0

**Status:** Pre-review: due — it changes the release contract with PyPI, TestPyPI and npm
(another project's surface). Scores 5.

**Author:** Antony John
**Co-author:** Vidushi-Sandesh (Mainline — Sandesh)

## Context

Sandesh publishes from two workflows, `publish-pypi.yml` and `publish-npm.yml`. The npm one runs
`tsc` and `bun test` before it packs; the PyPI one has never run the Python suite. It only builds,
runs `twine check` and runs the schema snapshot gate. So about 2,200 Python tests run only
locally, nothing checks the supported Python floor (3.10), and a broken `PKGBUILD` can ship. The
owner's other tools all release from one `release.yml`; Sandesh follows them (owner ruling,
2026-12-20, which also makes this a CR rather than a CI chore).

## Scope

### §S1 — one workflow

- `.github/workflows/release.yml` replaces `publish-pypi.yml` and `publish-npm.yml`, which are
  deleted. It keeps their triggers (`release: published`, `workflow_dispatch`, `pull_request`,
  `push` to `develop` and `main`), their environments (`pypi`, `testpypi`, `npm`), the OIDC
  permissions, the tag guard, the push-to-`main` `create-release` job, the TestPyPI rehearsal and
  its exact-version pin on `release/X.Y.Z` / `hotfix/X.Y.Z`, the npm dry run, and the
  `NPM_TOKEN` publish with provenance.

### §S2 — tests gate every publish

- **Python tests:** the full unittest suite on Python 3.10 and 3.14, from `pip install
  '.[dev,migrate,mcp]'`, with a temp `XDG_DATA_HOME`; plus the schema snapshot gate.
- **bun tests:** `bun install`, `tsc --noEmit`, `bun test` in `integrations/pi`.
- **Packaging lint:** an `archlinux:latest` container job installs `namcap`, `shellcheck` and
  Python and runs `tests/test_pkgbuild.py`, so neither lint test can skip in CI.
- Every build and publish job `needs` all three test jobs. A failing test stops every publish.
- The npm publish `needs` the PyPI publish: sandesh-pi 0.5.0 requires CLI 0.5.0 (CR-SAN-058), and
  the uvx fallback resolves the latest PyPI release.

### §S3 — every reference follows

- `scripts/release.sh`'s rehearsal runs `gh workflow run release.yml --ref <branch>` (one
  rehearsal covers both registries).
- `CLAUDE.md` names `release.yml` for the snapshot gate; `docs/RELEASING.md` (if it names the
  workflows) follows.

### §S4 — publisher settings (the owner's, before the merge)

- PyPI and TestPyPI trusted publishers for `sandesh-relay` are repointed from `publish-pypi.yml`
  to `release.yml` (environments unchanged). npm needs no change (token-based). The orchestrator
  tells the owner when; the rehearsal (AC3) runs only after the TestPyPI change.

## Acceptance criteria

Per AGENTS.md, no new unit test pins CI or release config. The existing pins are repointed (see
below); the new behaviour is proven by real workflow runs, linked in VERIFY's report.

- [ ] **AC1** — the existing workflow tests pass against `release.yml` (repointed, intent kept);
  `publish-pypi.yml` and `publish-npm.yml` no longer exist.
- [ ] **AC2** — a `workflow_dispatch` of `release.yml` on the feature branch runs all three test
  jobs green: the Python suite on both 3.10 and 3.14, the bun tests, and `test_pkgbuild` with 0
  skipped.
- [ ] **AC3** — that dispatch also runs the TestPyPI rehearsal and the npm dry run, both green,
  each after the test jobs.
- [ ] **AC4** — a broken `PKGBUILD` stops the release: a dispatch on a throwaway branch carrying a
  `shellcheck` error in `PKGBUILD` fails the packaging-lint job, and no build or publish job runs.
  The branch is deleted after.
- [ ] **AC5** — `scripts/release.sh`'s rehearsal names `release.yml`; full Python and bun gates
  green.

**Approved existing-test edits** (repoint, keep every assertion's intent): `tests/test_ci_migration_gate.py`,
`tests/test_migrate_global.py`, `tests/test_publish_npm_workflow.py`, `tests/test_publish_workflow.py`,
`tests/test_publish_pypi_workflow.py`, `tests/test_release_script.py`, `tests/test_releasing_doc.py`,
`tests/test_dev_hygiene.py`, `integrations/pi/src/workflow.test.ts`,
`integrations/pi/src/version_sync.test.ts`: each path or name `publish-pypi.yml` / `publish-npm.yml`
becomes `release.yml`; a job name a pin reads follows the new job's name.

## Estimated size

Medium — one workflow (~250 lines, mostly moved), a release.sh line, doc lines, ~175 mechanical
test repoints across 10 files, and three or four real CI runs.

## Risk

- A publish misconfigured in the merged workflow is found only at the release event. AC3's
  rehearsal exercises the TestPyPI and npm-dry-run paths first; the real PyPI publish shares
  TestPyPI's mechanics.
- The release event fails if the PyPI trusted publisher still names `publish-pypi.yml` (§S4).
- CI time grows by the Python suite (~7 min per Python version, in parallel).

## Non-goals

- npm Trusted Publishing (a later chore); branch protection; any change to what is published.
