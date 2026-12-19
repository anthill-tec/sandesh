# CR-SAN-061 — a store created on first use keeps its data through its first migration

**Type:** bugfix
**Priority:** High (data loss in released code: 0.4.3 wipes every cross-project grant)
**Depends on:** CR-SAN-018, CR-SAN-036
**Labels:** migration, store, bugfix
**Wave:** 20 · **Release:** 0.5.0
**Design reference:** [PRD-db-migration](../research/PRD-db-migration.md);
[PRD-provisioning-lifecycle](../research/PRD-provisioning-lifecycle.md) (lazy auto-migrate)
**Status:** Pre-review: due — its gap analysis needed a user ruling (the mechanism: stamp + adopt
by shape)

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
- `connect()` also runs `_SCHEMA`'s `CREATE … IF NOT EXISTS` on an **existing** store before it
  checks whether the store is behind. A newer release opening an older first-use store therefore
  creates the newer tables but adds none of the newer columns, and, since the store has no
  migration record, never migrates it: CR-SAN-056's `report` would fail on the missing
  `report_board` column.

A store reaches this state whenever its first `sandesh` call creates it, for example through the
`uvx` route or a plain `pip install`, before any `init` or `migrate`.

## Scope

### §S1 — a store is never replayed, and an unrecorded store is placed by its stamp or its shape

Owner ruling, 2026-12-19: stamp + adopt by shape. The released migrations are not edited.

- **`_SCHEMA` builds new stores only.** `connect()` runs `_SCHEMA` only when it creates the store
  (the file has no tables yet). An existing store's schema is changed by the migrations alone.
- **The stamp.** A store `connect()` creates is stamped with the migration head it was built at:
  `PRAGMA user_version` = the numeric prefix of the newest packaged migration (`5` for
  `0005-message-fts`). The stamp is stdlib-only and needs no `[migrate]` extra.
- **Behind-detection** (`_store_is_behind()`), for a store with no migration record:
  - stamped: behind exactly when its stamp is older than the newest packaged migration;
  - unstamped (`user_version` 0) with tables: behind, so that it is adopted. With `[migrate]`
    installed it is auto-migrated, as a recorded store that is behind already is; without it,
    `MigrationRequired` is raised, as today.
  A store with a migration record keeps today's rule.
- **Adoption** (`migrate.apply()`), for a store with no migration record:
  - stamped `k`: the migrations up to `k` are recorded as applied without running, then the rest
    are applied;
  - unstamped: the store is placed at the newest migration whose shape it has. The shapes are
    found by applying the chain step by step to a scratch database outside the store, and the
    comparison covers every table, the FTS index included. The migrations up to that one are
    recorded without running, then the rest are applied. This covers a genuine pre-yoyo store too
    (it matches `0001`), which replaces today's baseline-only adoption;
  - a shape that matches no step: `apply()` refuses with an error naming the problem, and changes
    nothing.
- **Never replayed:** in every case, no migration runs on a store that already has its result.

### §S2 — docs

- `CLAUDE.md`'s migration section states the stamp, that `_SCHEMA` builds new stores only, and
  how an unrecorded store is adopted.

## Acceptance criteria

All criteria run against a temp store (`XDG_DATA_HOME` set in the process / subprocess env).

- [ ] **AC1** — a first-use store: `connect()` creates the store, and its `user_version` is the
  newest packaged migration's number. Then an active project with a cross-project grant, an
  archived project, addresses, a message with a body file, a read receipt and a registered admin
  are written. `migrate.apply()` then leaves every row and every column value unchanged (grants
  included), and `migrate.status()` shows every migration applied and none pending.
- [ ] **AC2** — older first-use stores, unstamped, no migration record, the AC1 data in each:
  - built from 0.4.3's `_SCHEMA` (a test fixture): `apply()` places it at `0005` and leaves
    every row and column value unchanged;
  - built at `0004`'s shape with no FTS index: `apply()` places it at `0004`, applies `0005`, the
    index exists afterwards, and a search finds the message;
  - opened by the current `connect()` first: it is detected behind and, with `[migrate]`
    installed, auto-migrated with the data kept; no table is created by `_SCHEMA` on it first.
- [ ] **AC3** — behind-detection: a store `connect()` just created is not behind; the same store
  with its stamp set one lower (as if a newer migration had shipped since) is behind, and
  `apply()` then runs only the newest migration, recording the rest without running them.
- [ ] **AC4** — a genuine pre-yoyo store (baseline tables at `0001`'s shape, as
  `tests/test_install.py`'s fixture builds) migrates to the head as before; the existing
  migration tests pass unchanged.
- [ ] **AC5** — a store whose shape matches no migration step (a `project` table with an extra
  column no migration adds): `apply()` refuses with an error, and the store's shape, rows and
  migration record are unchanged.
- [ ] **AC6** — CLI integration (real subprocesses): `sandesh --project Demo setup`, then the
  grant and a sent message, then `sandesh migrate` (and, in a fresh temp store, `sandesh init`)
  → the grant and the message are intact.
- [ ] **AC7** — docs pin: `CLAUDE.md` states the stamp and that `_SCHEMA` builds new stores only.
  Full Python gate green.

**Existing tests:** none is pre-approved for editing. The suites that build an unrecorded store
by hand (`tests/test_install.py`, `tests/test_consolidation.py`, `tests/test_consolidate_skip.py`)
and `tests/test_provision_automigrate.py`'s AC7 fresh-store tests must pass unchanged. A test
that pins *when* a hand-built store migrates, or the output of that moment, is raised to the
orchestrator before it is edited.

**VERIFY audit (not a test):** `connect()` runs `_SCHEMA` only on a store with no tables; no
path in `apply()` runs a migration on a store that already has its result; the released
migration files are byte-for-byte unchanged.

## Estimated size

Medium — the stamp and the `_SCHEMA` guard in `connect()`; behind-detection; shape-placing
adoption in `migrate.py`; a 0.4.3 schema fixture; ~15 tests.

## Risk

- It changes how every store's migration state is recorded, on the store every project on a
  machine shares. AC1, AC2, AC4 and AC5 pin each starting shape.
- An unstamped first-use store is now auto-migrated at its first connect under the new code; on
  an install without `[migrate]`, that connect raises `MigrationRequired`, as any behind store
  already does.
- Grants already lost on a machine are not restored; the admin grants them again.

## Non-goals

- Restoring data an earlier replay already wiped.
- Any new migration (CR-SAN-056 adds `0006`).
