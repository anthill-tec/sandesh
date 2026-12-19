# CR-SAN-061 — a store created on first use keeps its data through its first migration

**Type:** bugfix
**Priority:** High (data loss in released code: 0.4.3 wipes every cross-project grant)
**Depends on:** CR-SAN-018, CR-SAN-036
**Labels:** migration, store, bugfix
**Wave:** 20 · **Release:** 0.5.0
**Design reference:** [PRD-db-migration](../research/PRD-db-migration.md);
[PRD-provisioning-lifecycle](../research/PRD-provisioning-lifecycle.md) (lazy auto-migrate)

**Author:** Antony John
**Co-author:** Vidushi-Sandesh (Mainline — Sandesh)

## Context

Found by CR-SAN-056's spec pre-review and confirmed in a temp sandbox on 2026-12-19.

- `connect()` creates a missing store straight from `sandesh_db._SCHEMA`, which is already the
  latest shape, and records no migration. `_store_is_behind()` treats a store with no
  `_yoyo_migration` table as current, so nothing migrates it at that point.
- The first `migrate.apply()` on that store sees the four baseline tables, records only
  `0001-baseline` as applied, and **replays `0002`–`0005`** on a store that already has their
  shape. `apply()` runs from `sandesh init`, `sandesh migrate`, and the installer on every update.
- `0004-xproj-grant` rebuilds `project` by copying five named columns, so the replay sets every
  `xproj_granted_at` / `xproj_granted_by` back to `NULL`. In the sandbox, a grant read
  `(granted, 'ops')` before `apply()` and `(NULL, NULL)` after.
- Every later rebuild migration would lose its new columns the same way, including CR-SAN-056's
  `project.report_board`.

A store reaches this state whenever its first `sandesh` call creates it, for example through the
`uvx` route or a plain `pip install`, before any `init` or `migrate`.

## Scope

### §S1 — a store already at a migration's shape is never replayed

- `migrate.apply()` never replays, on a store, a migration whose result that store already has.
- A store `connect()` creates records the migration chain as applied, so it is never later read
  as a pre-yoyo store.
- A store that already exists with no migration record (created by any earlier release on first
  use) is adopted at the migration its shape matches. Only the migrations after that are applied,
  and every existing row and column value is kept.
- A genuine pre-yoyo store (the four baseline tables, at `0001`'s shape) still migrates as today.
- The mechanism is decided at this CR's gap analysis.

### §S2 — docs

- `CLAUDE.md`'s migration section states how a first-use store is recorded and adopted.

## Acceptance criteria

All criteria run against a temp store (`XDG_DATA_HOME` set in the process / subprocess env).

- [ ] **AC1** — a first-use store: `connect()` creates the store; then an active project with a
  cross-project grant, an archived project, addresses, a message with a body file, a read
  receipt and a registered admin are written. `migrate.apply()` then leaves every row and every
  column value unchanged (grants included), and `migrate.status()` shows every migration applied
  and none pending.
- [ ] **AC2** — an older first-use store: a store built from the previous release's `_SCHEMA`
  (0.4.3's, kept as a test fixture), with no migration record and the same data as AC1, is
  brought to the current shape by `apply()` with every row and column value kept, and
  `status()` shows nothing pending.
- [ ] **AC3** — `connect()` on a new store, then `_store_is_behind()`, is `False`, and a
  later-added migration is then detected as pending (the store is no longer read as "current
  forever").
- [ ] **AC4** — a genuine pre-yoyo store (baseline tables at `0001`'s shape, as
  `tests/test_install.py`'s fixture builds) migrates to the head exactly as before; the existing
  migration tests pass unchanged.
- [ ] **AC5** — CLI integration (real subprocesses): `sandesh --project Demo setup`, then the
  grant and a sent message, then `sandesh migrate` (and, in a fresh temp store, `sandesh init`)
  → the grant and the message are intact.
- [ ] **AC6** — docs pin: `CLAUDE.md` states that a first-use store records its migrations. Full
  Python gate green.

## Estimated size

Small–medium — the adoption logic in `migrate.py` and `connect()`; a 0.4.3 schema fixture;
~10 tests.

## Risk

- It changes how every store's migration state is recorded, on the store every project on a
  machine shares. AC1, AC2 and AC4 pin the three starting shapes.
- Grants already lost on a machine are not restored; the admin grants them again.

## Non-goals

- Restoring data an earlier replay already wiped.
- Any new migration (CR-SAN-056 adds `0006`).
