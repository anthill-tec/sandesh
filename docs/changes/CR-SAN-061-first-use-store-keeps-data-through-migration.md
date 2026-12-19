# CR-SAN-061 — a store created on first use keeps its data through its first migration

**Type:** bugfix
**Priority:** High (data loss in released code: 0.4.3 wipes every cross-project grant)
**Depends on:** CR-SAN-018, CR-SAN-036
**Labels:** migration, store, bugfix
**Wave:** 20 · **Release:** 0.5.0
**Design reference:** [PRD-db-migration](../research/PRD-db-migration.md) D4 (unchanged) and §7;
[PRD-provisioning-lifecycle](../research/PRD-provisioning-lifecycle.md) (lazy auto-migrate)
**Status:** COMPLETED (2026-12-19) — merge approved by the owner. Pre-review: ran — its gap
analysis needed user rulings (record at creation; no stamp, PRD D4 kept), and it scores 8.
Spec approved by the owner, 2026-12-19.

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
- **A store's tables**, for every rule in this CR, are Sandesh's own: every table except
  `sqlite_*`, `_yoyo*` and `yoyo*`. A store with none of them is **empty**, whether its file is
  missing, zero bytes, or holds only yoyo's tables (which `migrate.status()`, `apply()` or yoyo's
  lock create whenever they open a store).
- **Creation.** `_SCHEMA` runs only on an empty store, through one creation path that
  `connect()`, `migrate.apply()` and `sandesh init`'s no-`[migrate]` probe all use. Creation is
  atomic: another process never sees a store with some Sandesh tables built and others not. An
  existing store's schema is changed by the migrations alone. The creation path also writes any
  rows a migration seeds (for example CR-SAN-057's store id).
- **Recorded at creation.** When `[migrate]` is installed and the packaged migrations are in use
  (`SANDESH_MIGRATIONS_DIR` unset), a store just created has every packaged migration recorded
  as applied, without running any. The recording takes yoyo's lock and reads the record again
  inside it, recording only the ids not yet recorded. Fresh-store parity (`_SCHEMA` equals the
  fully migrated shape, already enforced by tests) is what makes this correct. Otherwise the new
  store stays unrecorded.
- **The shape** of a store, for this CR, is its Sandesh tables and their columns (as `PRAGMA
  table_info` reads them), its virtual tables (the FTS index included) and its indexes.
  `dump_schema()` and `migrate --check` keep their current definition, which excludes the FTS
  index.
- **Standing rule for every future migration:** each step must change this shape, so that
  placement can tell it from the step before. A step that would change only a constraint or only
  data is combined with a step that changes the shape, or the shape definition is widened in the
  same CR. AC10 enforces it across the whole chain.
- **Placement** of an unrecorded, non-empty store: the chain in use is applied step by step to an
  in-memory scratch database with the standard library (the migrations are plain SQL), and the
  store is placed at the one step whose shape it has. It is **unplaceable** when no step
  matches, more than one does, or a step fails on the scratch database.
- **Behind-detection** (`_store_is_behind()`, stdlib-only):
  - recorded: today's rule (a packaged migration is not in the applied list);
  - empty: not behind (the creation path builds it);
  - unrecorded and non-empty: shape equal to `_SCHEMA`'s (built in memory): current. Otherwise
    it is placed: placeable means behind, so it is auto-migrated with `[migrate]` installed, or
    `MigrationRequired` is raised without it, as for any behind store.
- **An unplaceable store** makes `connect()` and `apply()` raise a new `StoreShapeUnknown` error,
  with or without `[migrate]`, and change nothing. Its message names the store's path, says its
  shape matches no migration step, and points to `sandesh migrate --check` to see the difference;
  it never tells the user to install `[migrate]`. The CLI prints it as one `[sandesh]` line and
  exits non-zero, with no traceback.
- **Adoption** (`migrate.apply()`): an empty store goes through the creation path (built, then
  recorded). A placeable unrecorded store placed at step `k` has the migrations up to `k`
  recorded as applied without running, then the rest applied. A genuine pre-yoyo store places at
  `0001`, so this replaces today's baseline-only adoption.
- **Concurrency.** Placement, recording and applying, in `apply()` and in creation-time
  recording alike, run under yoyo's lock, and the store's recorded state is read again inside the
  lock, so concurrent callers (several watchers after an upgrade, or `sandesh init` beside a
  watcher) record and apply each step once.
- **Never replayed:** in every case, no migration runs on a store that already has its result.

### §S2 — docs

- `PRD-db-migration.md` §7 (and the line that describes baseline adoption): an unrecorded store
  is placed by its shape; a new store is recorded at creation when `[migrate]` is installed. D4 is
  unchanged.
- `CLAUDE.md`'s migration section: `_SCHEMA` builds new stores only, a new store is recorded at
  creation, an unrecorded store is placed by its shape, and the standing rule that every
  migration changes the compared shape and that the creation path writes any rows a migration
  seeds.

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
- [ ] **AC4** — placement fixtures (made-up shapes, since every released `_SCHEMA` from v0.2.0
  to v0.4.3 is already at the head shape), each unrecorded and with the AC1 data:
  - built from 0.4.3's `_SCHEMA` (a fixture): `apply()` places it at `0005`; nothing changes;
  - built at `0004`'s shape with no FTS index: `apply()` places it at `0004` and applies `0005`;
    the index exists and a search finds the message;
  - built at `0003`'s shape, with no `admin` table and no grant columns: the current `connect()`
    finds it behind and auto-migrates it to the head; `admin` is created by `0004`, not by
    `_SCHEMA` beforehand (which would leave a shape matching no step), and the data is kept.
- [ ] **AC5** — a genuine pre-yoyo store (baseline tables at `0001`'s shape, as
  `tests/test_install.py`'s fixture builds) migrates to the head as before.
- [ ] **AC6** — unplaceable stores, each left with its shape, rows and record unchanged: a
  `project` table with an extra column no migration adds; a custom migration chain
  (`SANDESH_MIGRATIONS_DIR`) whose step fails on the scratch database. For each, `apply()` and
  `connect()` raise `StoreShapeUnknown`, with and without `[migrate]`, and the message names no
  `[migrate]` install; a CLI subprocess (`sandesh --project Demo inbox --to "Mainline - Demo"`)
  exits non-zero with one `[sandesh]` line and no traceback.
- [ ] **AC7** — concurrency, each ending with every migration recorded once and no error:
  - two processes call `connect()` on the same missing store at once: the store is built once
    and both connections work;
  - two concurrent `apply()` calls on an unrecorded store;
  - one `connect()` and one `apply()` on the same missing store at once.
- [ ] **AC8** — CLI integration (real subprocesses): `sandesh --project Demo setup`, then the
  grant and a sent message, then `sandesh migrate --status`, `sandesh migrate` and `sandesh init`
  → the grant and the message are intact. `tests/test_migrate.py`'s partial-fail tests (a store
  set up first, then a custom chain with a failing step) still exit non-zero.
- [ ] **AC9** — docs pins: `CLAUDE.md` states that `_SCHEMA` builds new stores only, that a
  new store is recorded at creation, and the standing rule for migrations; `PRD-db-migration.md`
  §7 describes placement by shape. Full Python gate green.
- [ ] **AC10** — the chain is placeable: for each packaged migration `k`, a store built by
  applying `0001`–`k` to an empty database, unrecorded, is placed at exactly `k`. (A future step
  the shape cannot see makes this fail.)
- [ ] **AC11** — empty starting states, each with and without `[migrate]`, end as a working store
  with the AC1 data writable and, with `[migrate]`, every migration recorded (`mark` only) and
  none pending:
  - a missing store, then `sandesh init` (exit 0);
  - a missing store, then `sandesh migrate` (with `[migrate]`);
  - a missing store, then `migrate.status()`, then `connect()`;
  - a zero-byte `sandesh.db`, then `connect()`;
  - a store holding only yoyo's tables, then `connect()`.

**Approved existing-test edit:** `tests/test_provision_automigrate.py`'s
`test_ac7_fresh_store_has_no_yoyo_table` pins that a fresh store has no yoyo table. It becomes:
with `[migrate]` installed, a fresh store has every packaged migration recorded and none pending.
Its other AC7 tests (a second `connect()` raises nothing and works) pass unchanged.

**Approved existing-test edit (added in cycle 1, a gap-analysis miss):** in
`tests/test_migrate.py`, `MigrateBaselineAdoptionTest` (5 tests) and
`MigrateCheckPendingExitsNonZeroTest` (4 tests) build their "pre-yoyo" or "pending" store with
`setup()`, which assumed `connect()` leaves a new store unrecorded; AC1 records it. Their fixtures
build that store by hand at `0001`'s shape instead (as `tests/test_install.py`'s fixture does),
unrecorded. Every assertion is kept.

**Approved existing-test edit (added in cycle 1's regression, a gap-analysis miss):**
`tests/test_axi_disclosure.py`'s `test_status_on_schema_behind_store_does_not_migrate_it` makes a
store "behind" by creating an empty `_yoyo_migration` on a store `connect()` built; under AC1
that store is already recorded, and an empty record would make it unrecorded rather than behind.
Its fixture makes the recorded store behind by deleting the newest packaged migration's row, and
its assertion checks that `status` leaves the applied count unchanged (the same intent: status
never migrates).

**Other existing tests:** none is pre-approved. The suites that build stores by hand
(`tests/test_install.py`, `tests/test_consolidation.py`, `tests/test_consolidate_skip.py`) and
the migration suites must pass unchanged. A test that pins *when* a store migrates, or the output
of that moment, is raised to the orchestrator before it is edited.

**VERIFY audit (not a test):** `_SCHEMA` runs only on a store with no tables, through the one
creation path; no path in `apply()` runs a migration on a store that already has its result; the
released migration files are byte-for-byte unchanged; nothing writes `PRAGMA user_version`;
placement's scratch replay imports no yoyo, so it runs without `[migrate]`.

## Estimated size

Medium–large — the creation path and recording in `sandesh_db.py`; behind-detection;
shape-placing adoption under yoyo's lock in `migrate.py`; `sandesh init`'s probe; fixtures for
the 0.4.3, 0004 and 0003 shapes; ~20 tests; PRD and `CLAUDE.md` edits.

## Risk

- It changes how every store's migration state is recorded, on the store every project on a
  machine shares. The real starting states are a missing or empty store (AC11), a store at the
  head shape (AC1–AC3) and a pre-yoyo store (AC5); AC4 and AC10 are placement fixtures.
- An unrecorded store whose shape differs from `_SCHEMA` is now auto-migrated at its first
  connect under the new code; without `[migrate]`, that connect raises `MigrationRequired`, as
  any behind store already does.
- A store that works today but matches no step (a hand-added column or table) becomes unusable
  under the new code, with `StoreShapeUnknown` naming the problem, where today it is silently
  replayed on.
- The suite creates many stores with `setup()`; recording at creation adds one yoyo `mark` per
  store, without a scratch replay.
- Grants already lost on a machine are not restored; the admin grants them again.

## Non-goals

- Restoring data an earlier replay already wiped.
- Any new migration (CR-SAN-056 adds `0006`, CR-SAN-057 adds `0007`).
- Editing a released migration file.
