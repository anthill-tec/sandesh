# CR-SAN-059 — release 0.5.0 test hygiene

**Type:** chore (test hygiene)
**Priority:** Medium (the release's test-hygiene CR, sequenced last in its final wave)
**Depends on:** none (sequenced last in wave 20; no dependency edge, per the release rule)
**Labels:** tests, hygiene
**Wave:** 20 · **Release:** 0.5.0

**Author:** Antony John
**Co-author:** Vidushi-Sandesh (Mainline — Sandesh)

## Context

Every release carries a test-hygiene CR, sequenced last in its final wave, so the wave has not
drained while it is open. This one sweeps the Python suite and the Pi extension's bun suite as
they stand after CR-SAN-056, CR-SAN-057 and CR-SAN-058.

## Scope

### §S1 — the sweep

- **Analyzer findings** on the test suites: the static-analysis and lint findings in `tests/` and
  in `integrations/pi/src/*.test.ts`, fixed or recorded with a reason.
- **Flaky, slow or network-bound tests:** the regression run's ten slowest tests are listed; any
  that waits on real time without needing to is bounded. No test reaches a network other than a
  local stub server.
- **Skips:** every skip and `skipIf` names its reason; a skip that no longer applies is removed.
- **Duplicated helpers:** the per-file CLI runners (`run_cli` in the `tests/test_axi_*.py` files,
  each at cognitive complexity 30) share one helper.
- **Deferred notes:** the hygiene notes CR-SAN-056, CR-SAN-057 and CR-SAN-058 routed forward at
  their VERIFY, folded in at this CR's gap analysis.

## Acceptance criteria

- [ ] **AC1** — no test in either suite reaches a host other than `localhost`; every skip names its
  reason.
- [ ] **AC2** — one shared `run_cli` helper replaces the per-file copies, with every existing
  assertion kept; no test is weakened.
- [ ] **AC3** — the analyzer findings on the test suites are fixed, or each is recorded in the
  commit message with its reason.
- [ ] **AC4** — the deferred notes listed at this CR's gap analysis are each fixed or re-deferred
  with a reason.
- [ ] **AC5** — the full Python gate and the full `bun test` are green, with no test removed except
  a duplicate the commit names.

## Estimated size

Small — test-only edits.

## Risk

- Consolidating the CLI runners touches many test files; the suites must pass unchanged.

## Non-goals

- Any production code change; any new behaviour.
