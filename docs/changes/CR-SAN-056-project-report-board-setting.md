# CR-SAN-056 — a project names the Crucible board it reports to

**Type:** feature
**Priority:** High (the setting CR-SAN-057 reads; asked for by Model B #1885 and Crucible #1888)
**Depends on:** CR-SAN-022, CR-SAN-024, CR-SAN-061 (a first-use store must not replay migrations)
**Labels:** schema, migration, cli, mcp, reporting
**Wave:** 20 · **Release:** 0.5.0
**Design reference:** [DN-crucible-reporting](../research/DN-crucible-reporting.md) D2
**Status:** COMPLETED (2026-12-20) — merge approved by the owner. Pre-review: ran — its gap analysis needed a user ruling (`report` joins the lifecycle
verbs: an explicit project, no `$SANDESH_PROJECT` fallback). Spec approved by the owner,
2026-12-19.

**Author:** Antony John
**Co-author:** Vidushi-Sandesh (Mainline — Sandesh)

## Context

Sandesh 0.5.0 reports each message's record to a Crucible board (DN-crucible-reporting). A send
knows only its `--project`, not the project's directory, so the board a project reports to is held
by Sandesh itself, in its project tracker. This CR adds that setting and the verb that sets it. It
reports nothing: the reporting is CR-SAN-057.

## Scope

### §S1 — schema: `project.report_board`

- Migration `0006-project-report-board.sql` (+ `.rollback.sql`) adds a nullable `report_board TEXT`
  column to `project`. `NULL` means reporting is off. Every existing project migrates to `NULL`.
- The migration is `ALTER TABLE project ADD COLUMN report_board TEXT`. CR-SAN-061 (merged)
  guarantees no migration runs on a store that already has its result (a new store is recorded at
  creation; an unrecorded store is placed by its shape), so `0006` only ever runs on a store
  without the column, and it copies no data. It changes the compared shape, as CR-SAN-061's
  standing rule requires. The rollback rebuilds `project` without the column by the house 12-step
  rebuild (as `0004`'s rollback does), keeping every row and every other column; `DROP COLUMN` is
  not used, since the supported Pythons may ship SQLite older than 3.35.
- `sandesh_db._SCHEMA` gains the same column, so a fresh store and a migrated store have the same
  `project` table.
- The committed snapshot `sandesh/schema/current-schema.json` is regenerated with
  `dump_schema()`.

### §S2 — library: set, clear and read the board

- `set_report_board(con, project_id, by, board)`:
  - `by` must be the project's own Mainline (`Mainline - <project_id>`), as for `archive`;
  - the project must exist and be `active`;
  - `board` must be an absolute `http` or `https` URL (the scheme in any case) with a host, and
    may carry a port and a path. It is refused when it has a query, a fragment, user info, or
    leading or trailing whitespace, since CR-SAN-057 appends `/api/v2/messages` to it. A refusal
    names the requirement and leaves the setting unchanged. The URL is stored as given;
  - returns `already` when the stored value equals `board`, else stores it and returns `set`.
- `clear_report_board(con, project_id, by)`: the same `by` and project guards; returns `absent`
  when nothing is stored, else clears it and returns `cleared`.
- An unknown project is refused by set and clear with the `_require_active_project` error, and by
  the read with `require_known_project`'s error, which names the known projects.
- `report_board(con, project_id)`: the stored URL or `None`, for any caller, whatever the
  project's state; an archived or tombstoned project's stored board is still read back.

### §S3 — CLI: `sandesh report`

- `report` is a lifecycle verb: its `--project` is required on the verb itself, as for `archive`,
  with no `$SANDESH_PROJECT` fallback (owner ruling, 2026-12-19).
- `sandesh report --project P --by "Mainline - P" --board <url>` sets; `--off` clears; `--board`
  and `--off` are mutually exclusive.
- `sandesh report --project P`, with neither, reads back: any caller, no `--by`.
- Argument combinations, each refused as a usage error (exit 2):
  - `--board` with `--off`;
  - `--board` or `--off` without `--by`;
  - `--by` without `--board` or `--off`;
  - no `--project`, even when `$SANDESH_PROJECT` is set.
- Machine mode (`--format toon|json`) returns the AXI envelope `verb: report` with `project`,
  `board` (the URL, or `null` when off) and, after a write, `result: set|already|cleared|absent`.
  An idempotent write (`already`, `absent`) exits 0. A usage error is an `ok:false` envelope with
  `error` and `help[]`, exit 2; a library refusal is an `ok:false` envelope with `error` and
  `help[]`, as the other lifecycle verbs give.
- Human mode prints one line naming the project and its board, or that reporting is off.

### §S4 — MCP: `sandesh_report`

- A `sandesh_report` tool with `project_id` (required, no `$SANDESH_PROJECT` fallback), `by`
  (optional for a read), `board` (optional) and `off` (optional), calling the same library
  functions. The server lists 13 tools.
- It returns the same fields as the CLI envelope, as a structured result: `project`, `board` (the
  URL or `null`) and, after a write, `result`.
- The CLI's argument combinations are refused with a `ToolError`: `board` with `off`, a write
  without `by`, and `by` with neither `board` nor `off`. Library refusals map to a `ToolError` as
  the other mutating tools map them.

### §S5 — docs

- `docs/USER_GUIDE.md`: what reporting is, that it is off by default, how a project's Mainline
  turns it on and off, and that a message's body is never reported.
- `CLAUDE.md`: the `project` table's new column, and the migration list through `0006`.
- The MCP server's `instructions` and its `sandesh://usage` resource name `sandesh_report`.

## Acceptance criteria

All criteria run against a temp store (`XDG_DATA_HOME` in the process / subprocess env).

- [ ] **AC1** — migration:
  - a store at `0005` with an active project, an archived project and a cross-project grant
    migrates to `0006`; every project row reads `report_board IS NULL`, and its state, timestamps
    and grant columns are unchanged;
  - a first-use store (created by `connect()`, never migrated) with a board and a cross-project
    grant both set keeps both through `migrate.apply()` (with CR-SAN-061 in place);
  - rolling back `0006` removes the column and keeps every row and its other columns (the grant
    columns and state included);
  - an unrecorded store at `0005`'s shape (0.4.3's `_SCHEMA`) is placed at `0005` and `0006` runs
    on it (`mark` for `0001`–`0005`, `apply` for `0006`), every earlier column value kept;
  - a fresh store's `project` table and a migrated store's have the same columns, and
    `dump_schema()` on a fully migrated store equals the committed `current-schema.json`.
- [ ] **AC2** — library: `set_report_board(con, "Demo", "Mainline - Demo", "http://localhost:3849")`
  returns `set` and `report_board(con, "Demo")` returns that URL; the same call again returns
  `already`; `clear_report_board` returns `cleared`, then `absent`; `report_board` then returns
  `None`. `HTTPS://board.example:8443/crucible` and a URL with a trailing `/` are accepted and
  stored as given. After the project is archived, `report_board` still returns its stored URL.
- [ ] **AC3** — library refusals, each leaving the stored value unchanged:
  - `by` = `Track 1 - Demo`, or `Mainline - Other` → refused, naming `Mainline - Demo`;
  - an archived or tombstoned project → refused;
  - an unknown project → refused by set and clear; `report_board` refuses it with an error naming
    the known projects;
  - `board` = `localhost:3849`, `ftp://host/x`, `http://`, `""`, `http://h/?x=1`, `http://h/#f`,
    `http://u@h/`, or `" http://h"` → refused, naming the requirement.
- [ ] **AC4** — CLI integration (real subprocess): `--format toon` set, read-back, idempotent set,
  `--off` and idempotent `--off` each exit 0 with the envelope of §S3 (`board` and `result` as
  above). Under `--format toon`, each §S3 argument combination (including a missing `--project`
  with `$SANDESH_PROJECT` set) exits 2 with an `ok:false` envelope carrying `error` and `help[]`.
  A refused `by` exits non-zero with an `ok:false` envelope whose `error` names
  `Mainline - Demo`. Human mode prints the board, then "off".
- [ ] **AC5** — MCP integration, through the production server's tool: a read returns `board` as
  the URL, then `null` once cleared; each write returns `result` (`set`, `already`, `cleared`,
  `absent`); `board` with `off`, a write without `by`, and `by` alone each raise a `ToolError`; a
  refused `by` returns the mapped error; `project_id` is required; the server lists 13 tools,
  including `sandesh_report`.
- [ ] **AC6** — docs pins: `docs/USER_GUIDE.md` mentions `sandesh report`, that reporting is off by
  default, and that the body is never reported; `CLAUDE.md` lists migration `0006`; the MCP
  server's `instructions` and `sandesh://usage` name `sandesh_report`. Full Python gate green.

**Approved existing-test edits:**

- `tests/test_fts_index.py`: its `_rollback` helper rolls back until `0005-message-fts` is pending,
  as `tests/test_migration_0004.py` already does for `0004`, instead of one `rollback()` that
  assumes `0005` is the newest migration. Its two "exactly 5 migrations applied" assertions
  (around lines 316 and 611) become "every packaged migration applied" (the count of
  `migrate.migrations_dir()`'s forward migrations), keeping their five `assertIn` checks. Every
  other assertion is kept.
- The six files that pin exactly 12 MCP tools: `tests/test_mcp_lifecycle_tools.py`,
  `tests/test_mcp_prompts.py`, `tests/test_mcp_search_surface.py`,
  `tests/test_mcp_thread_requester.py`, `tests/test_init_check.py` and
  `tests/test_init_command.py`. The exact count rises from 12 to 13, and every expected name set
  gains `sandesh_report`.
- `tests/test_store_placement.py` (CR-SAN-061): `UnrecordedStoreAtReleasedSchemaPlacementTest`
  assumes 0.4.3's `_SCHEMA` is the head shape. With `0006` it is `0005`'s shape: its placement
  assertion becomes "placed at `0005-message-fts`, `0006` applied, none pending", and its data
  check compares only the tables and columns the store held before (as the 0004 test in the same
  module already does). The module docstring follows.
- `tests/test_provision_automigrate.py`: `_make_behind_store` makes the store truly behind by
  rolling back the newest migration (`rollback_until`, as the `test_fts_index` edit does) instead
  of deleting its `_yoyo_migration` row and keeping its schema effect, a state CR-SAN-061 rules
  out for a real store. Both `AC1LazyMigrateAppliesTest` assertions are kept unchanged.
- `tests/test_axi_roundtrip_all_verbs.py`: `_VERB_ARGV` (and its setup, if needed) gains a
  `report --project <P>` case, since `report` joins `cli.AXI_FN` (owner ruling, 2026-12-19).
  Every assertion is kept.

## Estimated size

Small–medium — a migration pair, ~60 lines across `sandesh_db.py`, `cli.py`, `mcp_server.py`;
~15 tests; short doc edits.

## Risk

- A schema migration: the installer auto-migrates the global store on update, and the rollback
  must be exact.
- The rollback rebuilds `project` on the shared global store: a missed column would drop data.
  AC1 pins every existing column through the rollback.

## Non-goals

- Sending any report (CR-SAN-057); the Pi tool (CR-SAN-058).
- A global or environment-variable board setting (DN D2 rules it out).
- Checking that the board answers when it is set.
