# CR-SAN-056 — a project names the Crucible board it reports to

**Type:** feature
**Priority:** High (the setting CR-SAN-057 reads; asked for by Model B #1885 and Crucible #1888)
**Depends on:** CR-SAN-022, CR-SAN-024
**Labels:** schema, migration, cli, mcp, reporting
**Wave:** 20 · **Release:** 0.5.0
**Design reference:** [DN-crucible-reporting](../research/DN-crucible-reporting.md) D2
**Status:** Pre-review: due — its gap analysis needed a user ruling (`report` joins the lifecycle
verbs: an explicit project, no `$SANDESH_PROJECT` fallback)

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
- The migration uses the house 12-step rebuild, as `0004` does, not `ALTER TABLE … ADD COLUMN`: a
  fresh store already has the column, so applying `0006` to it must be harmless. The rebuild
  carries every existing `project` column and row unchanged (state, timestamps, the cross-project
  grant columns). The rollback rebuilds `project` without the column, again keeping every row.
- `sandesh_db._SCHEMA` gains the same column, so a fresh store and a migrated store have the same
  `project` table.
- The committed snapshot `sandesh/schema/current-schema.json` is regenerated with
  `dump_schema()`.

### §S2 — library: set, clear and read the board

- `set_report_board(con, project_id, by, board)`:
  - `by` must be the project's own Mainline (`Mainline - <project_id>`), as for `archive`;
  - the project must exist and be `active`;
  - `board` must be an absolute `http` or `https` URL with a host; anything else is refused with an
    error naming the requirement, and the setting is unchanged;
  - returns `already` when the stored value equals `board`, else stores it and returns `set`.
- `clear_report_board(con, project_id, by)`: the same `by` and project guards; returns `absent`
  when nothing is stored, else clears it and returns `cleared`.
- `report_board(con, project_id)`: the stored URL or `None`, for any caller; an unknown project is
  refused as other read verbs refuse it.

### §S3 — CLI: `sandesh report`

- `report` is a lifecycle verb: its `--project` is required on the verb itself, as for `archive`,
  with no `$SANDESH_PROJECT` fallback (owner ruling, 2026-12-19).
- `sandesh report --project P --by "Mainline - P" --board <url>` sets; `--off` clears; `--board`
  and `--off` are mutually exclusive.
- `sandesh report --project P`, with neither, reads back: any caller, no `--by`.
- Machine mode (`--format toon|json`) returns the AXI envelope `verb: report` with `project`,
  `board` (the URL, or `null` when off) and, after a write, `result: set|already|cleared|absent`.
  An idempotent write (`already`, `absent`) exits 0. Refusals are `ok:false` envelopes with `error`
  and `help[]`, as the other lifecycle verbs are.
- Human mode prints one line naming the project and its board, or that reporting is off.

### §S4 — MCP: `sandesh_report`

- A `sandesh_report` tool with `project_id` (required, no `$SANDESH_PROJECT` fallback), `by`
  (optional for a read), `board` (optional) and `off` (optional), calling the same library
  functions; errors map as the other mutating tools map them. The server lists 13 tools.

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
  - applying the migrations to a fresh store (which already has the column) succeeds and leaves
    its `project` rows unchanged;
  - rolling back `0006` removes the column and keeps every row and its other columns;
  - a fresh store's `project` table and a migrated store's have the same columns, and
    `dump_schema()` on a fully migrated store equals the committed `current-schema.json`.
- [ ] **AC2** — library: `set_report_board(con, "Demo", "Mainline - Demo", "http://localhost:3849")`
  returns `set` and `report_board(con, "Demo")` returns that URL; the same call again returns
  `already`; `clear_report_board` returns `cleared`, then `absent`; `report_board` then returns
  `None`.
- [ ] **AC3** — library refusals, each leaving the stored value unchanged:
  - `by` = `Track 1 - Demo`, or `Mainline - Other` → refused, naming `Mainline - Demo`;
  - an archived or tombstoned project → refused;
  - `board` = `localhost:3849`, `ftp://host/x`, `http://`, or `""` → refused, naming the `http(s)`
    requirement.
- [ ] **AC4** — CLI integration (real subprocess): `--format toon` set, read-back, idempotent set,
  `--off` and idempotent `--off` each exit 0 with the envelope of §S3 (`board` and `result` as
  above); `--board` with `--off` is a usage error; `report` with no `--project` is a usage error
  even when `$SANDESH_PROJECT` is set; a refused `by` exits non-zero with an `ok:false` envelope
  whose `error` names `Mainline - Demo`. Human mode prints the board, then "off".
- [ ] **AC5** — MCP integration: `sandesh_report` sets, reads and clears the board through the
  production server's tool, and a refused `by` returns the mapped error; its `project_id` is
  required; the server lists 13 tools, including `sandesh_report`.
- [ ] **AC6** — docs pins: `docs/USER_GUIDE.md` mentions `sandesh report`, that reporting is off by
  default, and that the body is never reported; `CLAUDE.md` lists migration `0006`; the MCP
  server's `instructions` and `sandesh://usage` name `sandesh_report`. Full Python gate green.

**Approved existing-test edits:**

- `tests/test_fts_index.py`: its `_rollback` helper rolls back until `0005-message-fts` is pending,
  as `tests/test_migration_0004.py` already does for `0004`, instead of one `rollback()` that
  assumes `0005` is the newest migration. Every assertion is kept.
- `tests/test_mcp_lifecycle_tools.py` and `tests/test_mcp_prompts.py`: the exact tool count rises
  from 12 to 13, and the expected name set gains `sandesh_report`.

## Estimated size

Small–medium — a migration pair, ~60 lines across `sandesh_db.py`, `cli.py`, `mcp_server.py`;
~15 tests; short doc edits.

## Risk

- A schema migration: the installer auto-migrates the global store on update, and the rollback
  must be exact.
- A rebuild migration on the shared global store: a missed column would drop data on every
  machine that upgrades. AC1 pins every existing column through the migration and the rollback.

## Non-goals

- Sending any report (CR-SAN-057); the Pi tool (CR-SAN-058).
- A global or environment-variable board setting (DN D2 rules it out).
- Checking that the board answers when it is set.
