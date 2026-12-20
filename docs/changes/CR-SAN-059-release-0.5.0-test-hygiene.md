# CR-SAN-059 — release 0.5.0 test hygiene

**Type:** chore (test hygiene)
**Priority:** Medium (the release's test-hygiene CR, sequenced last in its final wave)
**Depends on:** none (sequenced last in wave 20; no dependency edge, per the release rule)
**Labels:** tests, hygiene
**Wave:** 20 · **Release:** 0.5.0

**Status:** COMPLETED (2026-12-20) — merge approved by the owner. Pre-review: none — no trigger (test-only; no contract, hook or other project's
surface; its gap analysis needed no ruling). Re-scored 2 → 3 (the deferred notes below). Spec approved by the owner,
2026-12-20.

**Author:** Antony John
**Co-author:** Vidushi-Sandesh (Mainline — Sandesh)

## Context

Every release carries a test-hygiene CR, sequenced last in its final wave, so the wave has not
drained while it is open. This one sweeps the Python suite and the Pi extension's bun suite as
they stand after CR-SAN-061, CR-SAN-056, CR-SAN-057, CR-SAN-058 and CR-SAN-060, and the
`release.yml` CI chore (which now runs both suites, on Python 3.10 and 3.14).

## Scope

### §S1 — the sweep

- **Analyzer findings** on the test suites: the static-analysis and lint findings in `tests/` and
  in `integrations/pi/src/*.test.ts`, fixed or recorded with a reason.
- **Flaky, slow or network-bound tests:** the regression run's ten slowest tests are listed; any
  that waits on real time without needing to is bounded. No test reaches a network other than a
  local stub server.
- **Skips:** every skip and `skipIf` names its reason; a skip that no longer applies is removed.
- **Duplicated helpers:** the per-file CLI runners share one helper. The identical
  `run_cli(argv, env=None)` copies are in `test_axi_cli_format`, `test_axi_disclosure`,
  `test_axi_roundtrip_all_verbs`, `test_axi_search_fields`, `test_axi_verbs`,
  `test_inbox_with_body`, `test_unknown_project_refused` and `test_unregister_wait_wording`; the
  variants with other signatures (`test_axi_thread_as.run_cli_subprocess`,
  `test_lifecycle_e2e._run_cli`, `test_migrate._run_cli`) use the shared helper where it fits,
  else stay, named in the commit.
- **Network:** the only tests that reach beyond `localhost` are `tests/test_install.py`'s
  `pip install` of the package's dependencies from PyPI; they already skip with a reason when
  offline. They stay, named; every other test is hermetic.
- **Deferred notes** (gathered at this gap analysis, 2026-12-20):
  1. Leaked resources: a full run prints `ResourceWarning: unclosed database` and
     `unclosed file` from tests that do not close their SQLite connections or files (they made
     CR-SAN-057's warning test order-dependent). Each leaking test closes what it opens.
  2. `RUF100` (unused `noqa`) on the bootstrap imports of `tests/test_report_cli.py` and
     `tests/test_report_cli_inprocess.py`; the linter's E401/E702/I001 findings on the shared
     `_store_guard` bootstrap line, fixed in one form across the modules or recorded.
  3. `integrations/pi/src/axi_passthrough.test.ts`'s 320-character description guard loops over
     its own list of 12 verb tools; it covers every registered tool (17).
  4. `tests/test_store_guard.py` assumes the checkout is not under `/tmp`; it holds wherever the
     checkout lives (found by the CI chore's local simulation).
  5. Re-deferred, with reason: the flat `tests/` layout (the client records the tier as
     "unstated"), a structural move beyond a hygiene CR; pi-lens's pytest runner cannot run the
     unittest suite, an editor setting, not a test.

## Acceptance criteria

- [ ] **AC1** — no test in either suite reaches a host other than `localhost`, except
  `tests/test_install.py`'s named `pip install` tests, which skip with a reason when offline;
  every skip names its reason; a full run, with `PYTHONWARNINGS=default`, prints no
  `ResourceWarning` for an object a test (or a test helper) opened. Leaks whose opener is
  production code are listed for a follow-up, not fixed here (Non-goals): found at cycle 293,
  `migrate._backend()`'s connection, unclosed by `status()` / `rollback()`, and `notify.watch()`'s
  connection.
- [ ] **AC2** — one shared `run_cli` helper replaces the per-file copies, with every existing
  assertion kept; no test is weakened.
- [ ] **AC3** — the analyzer findings on the test suites are fixed, or each is recorded in the
  commit message with its reason.
- [ ] **AC4** — deferred notes 1–4 are fixed; note 5 is re-deferred with its reason.
- [ ] **AC5** — the full Python gate and the full `bun test` are green, with no test removed except
  a duplicate the commit names.

## Estimated size

Small — test-only edits.

## Risk

- Consolidating the CLI runners touches many test files; the suites must pass unchanged.

## Non-goals

- Any production code change; any new behaviour.
