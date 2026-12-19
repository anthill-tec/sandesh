# CR-SAN-061 — a store created on first use keeps its data through its first migration

**Type:** bugfix
**Priority:** High (data loss in released code: 0.4.3 wipes every cross-project grant)
**Depends on:** CR-SAN-018, CR-SAN-036
**Labels:** migration, store, bugfix
**Wave:** 20 · **Release:** 0.5.0
**Design reference:** [PRD-db-migration](../research/PRD-db-migration.md) D4 (unchanged) and §7;
[PRD-provisioning-lifecycle](../research/PRD-provisioning-lifecycle.md) (lazy auto-migrate)
**Status:** Pre-review: due — its gap analysis needed user rulings (record at creation; no
stamp, PRD D4 kept), and it scores 8

**Author:** Antony John
**Co-author:** Vidushi-Sandesh (Mainline — Sandesh)

## Context

Found by CR-SAN-056's spec pre-review, widened by this CR's own, and confirmed in temp sandboxes
on 2026-12-19.

- `connect()` creates a missing store straight from `sandesh_db._SCHEMA`, which is already the
  latest shape, and records no migration. `_store_is_behind()` treats a store with no
  `_yoyo_migration` table as current, so nothing migrates it at that point.
- The first `migrate.apply()` on that store sees the four baseline tables, records only
  `0001-baseline` as applied, and **replays `0002`–`0005`** on a store that already has their
  shape. `apply()` runs from `sandesh init`, `sandesh migrate`, and the installer on every update.
- Of the replayed steps, `0002` and `0003` rebuild their tables copying every column and `0005`
  is `IF NOT EXISTS`, but `0004-xproj-grant` rebuilds `project` by copying five named columns, so
  the replay sets every `xproj_granted_at` / `xproj_granted_by` back to `NULL`. In the sandbox, a
  grant read `(granted, 'ops')` before `apply()` and `(NULL, NULL)` after.
- A **read-only** `migrate.status()` (`sandesh migrate --status`) on such a store creates yoyo's
  tables with no rows. `_store_is_behind()` then sees the table, so the next `connect()` of any
  `sandesh` call auto-migrates the store and wipes the grants (sandbox: `('ops',)` → `(None,)`).
- `connect()` also runs `_SCHEMA`'s `CREATE … IF NOT EXISTS` on an **existing** store before it
  checks whether the store is behind, and `sandesh init`'s no-`[migrate]` path does the same. A
  newer release opening an older first-use store therefore creates the newer tables but adds none
  of the newer columns, and never migrates it: CR-SAN-056's `report` would fail on the missing
  `report_board` column.
- Every later rebuild migration would lose its new columns to a replay, including CR-SAN-056's
  `project.report_board`.

A store reaches this state whenever its first `sandesh` call creates it, for example through the
`uvx` route or a plain `pip install`, before any `init` or `migrate`.

## Scope

### §S1 — a store is recorded at creation, never replayed, and placed by shape when unrecorded

Owner rulings, 2026-12-19: record at creation, place an unrecorded store by its shape; no
`PRAGMA user_version` stamp, so PRD-db-migration D4 stands (yoyo's applied list is the only
version tracker). The released migration files are not edited.

- **Recorded** means `_yoyo_migration` exists **and holds at least one applied row**. A store
  whose yoyo tables exist but are empty is **unrecorded**.
- **Creation.** `_SCHEMA` runs only when a store is created (its file has no tables yet), through
  one creation path that `connect()` and `sandesh init`'s no-`[migrate]` probe both use. Creation
  is atomic: another process never sees a store with some tables built and others not. An
  existing store's schema is changed by the migrations alone.
- **Recorded at creation.** When `[migrate]` is installed and the packaged migrations are in use
  (`SANDESH_MIGRATIONS_DIR` unset), a store just created has every packaged migration recorded
  as applied, without running any. Fresh-store parity (`_SCHEMA` equals the fully migrated shape,
  already enforced by tests) is what makes this correct. Otherwise the new store stays
  unrecorded.
- **The shape** of a store, for this CR, is its tables and their columns (as `PRAGMA
  table_info` reads them), its virtual tables (the FTS index included) and its indexes.
  `dump_schema()` and `migrate --check` keep their current definition, which excludes the FTS
  index.
- **Behind-detection** (`_store_is_behind()`, stdlib-only):
  - recorded: today's rule (a packaged migration is not in the applied list);
  - unrecorded, with tables: compares the store's shape with the shape `_SCHEMA` builds in an
    in-memory database. Equal: current. Different: behind, so it is auto-migrated with
    `[migrate]` installed, or `MigrationRequired` is raised without it, as for any behind store.
- **Adoption** (`migrate.apply()`), for an unrecorded store with tables: the store is placed at
  the migration whose shape it has. The shapes come from applying the chain in use step by step
  to a scratch database outside the store. Exactly one matching step `k`: migrations up to `k`
  are recorded as applied without running, then the rest are applied. No matching step, or more
  than one, or a step that fails on the scratch database: `apply()` refuses with an error naming
  the problem and changes nothing. A genuine pre-yoyo store matches `0001`, so this replaces
  today's baseline-only adoption.
- **Concurrency.** Placement, recording and applying run under yoyo's lock, and the store's
  recorded state is read again inside the lock, so concurrent `apply()` calls (several watchers
  after an upgrade) record and apply each step once.
- **Never replayed:** in every case, no migration runs on a store that already has its result.

### §S2 — docs

- `PRD-db-migration.md` §7 (and the line that describes baseline adoption): an unrecorded store
  is placed by its shape; a new store is recorded at creation when `[migrate]` is installed. D4 is
  unchanged.
- `CLAUDE.md`'s migration section: `_SCHEMA` builds new stores only, a new store is recorded at
  creation, and an unrecorded store is placed by its shape.

## Acceptance criteria

All criteria run against a temp store (`XDG_DATA_HOME` set in the process / subprocess env).
"The AC1 data" is: an active project with a cross-project grant, an archived project, addresses,
a message with a body file, a read receipt and a registered admin.

- [ ] **AC1** — creation with `[migrate]`: `connect()` creates the store and records every
  packaged migration as applied, running none (`_yoyo_log` shows only `mark` entries);
  `status()` shows none pending. The AC1 data is written; `apply()` then changes no row and no
  column value.
- [ ] **AC2** — creation without `[migrate]` (yoyo made unimportable): the new store has no
  record; a second `connect()` finds it current and raises nothing; `sandesh init` exits 0. With
  `[migrate]` back, `apply()` places it at the head, records the chain without running it, and
  the AC1 data written before is unchanged.
- [ ] **AC3** — the reported replay: an unrecorded first-use store with the AC1 data, then
  `migrate.status()` (which leaves yoyo's tables empty), then `connect()`: every row and column
  value is unchanged, and `_yoyo_log` shows `mark` entries only.
- [ ] **AC4** — older unrecorded stores, each with the AC1 data:
  - built from 0.4.3's `_SCHEMA` (a fixture): `apply()` places it at `0005`; nothing changes;
  - built at `0004`'s shape with no FTS index: `apply()` places it at `0004` and applies `0005`;
    the index exists and a search finds the message;
  - built at `0003`'s shape, with no `admin` table and no grant columns: the current `connect()`
    finds it behind and auto-migrates it to the head; `admin` is created by `0004`, not by
    `_SCHEMA` beforehand (which would leave a shape matching no step), and the data is kept.
- [ ] **AC5** — a genuine pre-yoyo store (baseline tables at `0001`'s shape, as
  `tests/test_install.py`'s fixture builds) migrates to the head as before.
- [ ] **AC6** — refusals, each leaving the store's shape, rows and record unchanged: a `project`
  table with an extra column no migration adds (no step matches); a custom migration chain
  (`SANDESH_MIGRATIONS_DIR`) whose step fails on the scratch database.
- [ ] **AC7** — concurrency: two processes call `connect()` on the same missing store at once:
  the store is built once, both connections work, and the chain is recorded once (one row per
  migration). Two concurrent `apply()` calls on an unrecorded store record and apply each step
  once.
- [ ] **AC8** — CLI integration (real subprocesses): `sandesh --project Demo setup`, then the
  grant and a sent message, then `sandesh migrate --status`, `sandesh migrate` and `sandesh init`
  → the grant and the message are intact. `tests/test_migrate.py`'s partial-fail tests (a store
  set up first, then a custom chain with a failing step) still exit non-zero.
- [ ] **AC9** — docs pins: `CLAUDE.md` states that `_SCHEMA` builds new stores only and that a
  new store is recorded at creation; `PRD-db-migration.md` §7 describes placement by shape. Full
  Python gate green.

**Approved existing-test edit:** `tests/test_provision_automigrate.py`'s
`test_ac7_fresh_store_has_no_yoyo_table` pins that a fresh store has no yoyo table. It becomes:
with `[migrate]` installed, a fresh store has every packaged migration recorded and none pending.
Its other AC7 tests (a second `connect()` raises nothing and works) pass unchanged.

**Other existing tests:** none is pre-approved. The suites that build stores by hand
(`tests/test_install.py`, `tests/test_consolidation.py`, `tests/test_consolidate_skip.py`) and
the migration suites must pass unchanged. A test that pins *when* a store migrates, or the output
of that moment, is raised to the orchestrator before it is edited.

**VERIFY audit (not a test):** `_SCHEMA` runs only on a store with no tables, through the one
creation path; no path in `apply()` runs a migration on a store that already has its result; the
released migration files are byte-for-byte unchanged; nothing writes `PRAGMA user_version`.

## Estimated size

Medium–large — the creation path and recording in `sandesh_db.py`; behind-detection;
shape-placing adoption under yoyo's lock in `migrate.py`; `sandesh init`'s probe; fixtures for
the 0.4.3, 0004 and 0003 shapes; ~20 tests; PRD and `CLAUDE.md` edits.

## Risk

- It changes how every store's migration state is recorded, on the store every project on a
  machine shares. AC1–AC6 pin each starting shape.
- An unrecorded store whose shape differs from `_SCHEMA` is now auto-migrated at its first
  connect under the new code; without `[migrate]`, that connect raises `MigrationRequired`, as
  any behind store already does.
- The suite creates many stores with `setup()`; recording at creation adds one yoyo `mark` per
  store, without a scratch replay.
- Grants already lost on a machine are not restored; the admin grants them again.

## Non-goals

- Restoring data an earlier replay already wiped.
- Any new migration (CR-SAN-056 adds `0006`, CR-SAN-057 adds `0007`).
- Editing a released migration file.
