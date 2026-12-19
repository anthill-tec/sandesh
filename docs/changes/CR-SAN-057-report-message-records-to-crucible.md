# CR-SAN-057 — every sent message's record is reported to its projects' Crucible boards

**Type:** feature
**Priority:** High (Crucible 1.1.0's actor timeline; Model B #1885, Crucible #1888 / #1891)
**Depends on:** CR-SAN-056
**Labels:** reporting, schema, migration, library
**Wave:** 20 · **Release:** 0.5.0
**Design reference:** [DN-crucible-reporting](../research/DN-crucible-reporting.md) D1, D3, D4
and "The agreed contract" (the source of truth for the record's shape)

**Author:** Antony John
**Co-author:** Vidushi-Sandesh (Mainline — Sandesh)

## Context

CR-SAN-056 lets a project name the Crucible board it reports to. This CR does the reporting: once a
message is committed, Sandesh posts its record (never its body) to each board concerned. Crucible
agreed the endpoint on #1891.

## Scope

### §S1 — the store's identity

- Migration `0007-store-identity.sql` (+ `.rollback.sql`) adds a single-row `store` table holding
  `store_id TEXT NOT NULL`, a UUID (version 4) the migration generates. A store that already exists
  gets one at migration; a fresh store gets one at creation. `sandesh_db._SCHEMA` creates the same
  table, and the fresh store's row is written when the store is created.
- The id never changes after it is written.

### §S2 — the record

Built from the committed message, exactly in the contract's shape:

```json
{
  "version": 1,
  "store": "<store_id>",
  "id": 1890,
  "inReplyTo": 1888,
  "sentAt": "2026-12-19T03:22:56Z",
  "kind": "reply",
  "subject": "…",
  "from": { "address": "Mainline - Sandesh", "project": "Sandesh" },
  "recipients": [
    { "address": "Mainline - Crucible", "project": "Crucible", "role": "to" }
  ]
}
```

- `inReplyTo` is omitted when `in_reply_to` is null; `kind` is omitted when the message has none.
- `sentAt` is `message.created_at` (UTC) as ISO-8601 ending in `Z`.
- `recipients` are the stored `message_recipient` rows, in stored order (after the `all-tracks`
  expansion), each with its address's project and its role.
- The record never contains the body, the body's path, or any text derived from the body.

### §S3 — delivery: after commit, one POST per board, 1 s, no retry

- A new stdlib-only module, `sandesh/report.py`, builds the record and posts it.
  `sandesh_db.send()` calls it after `con.commit()`, so `reply()` and every surface (CLI, MCP, Pi
  through the CLI) report. `sandesh_db` itself gains no HTTP code.
- The boards concerned are the distinct `report_board` values among the sender's project and every
  recipient's project. A project with no board contributes none; when none has one, no request is
  made.
- Each board gets one `POST <board>/api/v2/messages` (a trailing `/` on the board URL is dropped),
  `Content-Type: application/json`, UTF-8, with a 1-second timeout, posted one after another.
- The answer is not read beyond its arrival. Every failure is swallowed: a refused or unreachable
  host, a timeout, any HTTP status (404 from a pre-1.1.0 board, 400, 5xx), a malformed URL, or an
  error building the record. Nothing is printed on stdout or stderr, so the CLI's envelopes are
  unchanged.
- `send()` returns the same message id, and the message is stored, whatever the report's outcome.

### §S4 — docs

- `docs/USER_GUIDE.md`: what each report carries, that the body is never sent, the 1 s best effort,
  and that a message sent while its board is down never reaches the timeline.
- `CLAUDE.md`: the `store` table, migrations through `0007`, and the reporting step in the send path.

## Acceptance criteria

All criteria run against a temp store (`XDG_DATA_HOME` in the process / subprocess env), and every
board is a local stub HTTP server on `127.0.0.1` that records each request.

- [ ] **AC1** — store identity: a migrated `0006` store gains a `store` row whose `store_id` is a
  valid UUID; a fresh store has one too; the id is the same across two connections and across
  process restarts; the rollback removes the table.
- [ ] **AC2** — the record: with project `Demo` reporting to stub A, a `send` from `Mainline - Demo`
  to `Track 1 - Demo` (To) and `Track 2 - Demo` (Cc), kind `request`, subject `S`, body `SECRET-BODY`,
  makes exactly one `POST /api/v2/messages` to A whose JSON is the §S2 shape: `version` 1, `store` =
  the store id, `id` = the returned id, no `inReplyTo`, `sentAt` matching
  `^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$` and equal to the stored `created_at`, `kind` `request`,
  `subject` `S`, `from` and both recipients with projects and roles in order. The raw request body
  does not contain `SECRET-BODY` or the body's file path.
- [ ] **AC3** — `reply()` to that message reports `inReplyTo` = the parent id and `kind` `reply`; a
  `send` with no kind has no `kind` key; an `all-tracks` send reports the expanded recipients.
- [ ] **AC4** — boards: reporting off for every party → no request at all. Cross-project (granted):
  sender's project on stub A, recipient's on stub B → one POST to each with the same record; both
  projects on A → exactly one POST to A. A board URL with a trailing `/` posts to
  `/api/v2/messages`, not `//api/…`.
- [ ] **AC5** — best effort, each with the message stored and the same id returned:
  - a stub answering 404, 400 or 500 → `send` succeeds;
  - a board on a closed localhost port → `send` succeeds;
  - a stub that holds the request for 3 s → `send` returns in under 2 s;
  - with the CLI in `--format toon`, each of these leaves stdout a single valid envelope and stderr
    empty.
- [ ] **AC6** — wiring (real processes): `sandesh --format toon send …` and `sandesh --format toon
  reply …` run as subprocesses each reach the stub with the §S2 record; the MCP server's
  `sandesh_send` tool (production server, as in `test_mcp_e2e.py`) reaches it too.
- [ ] **AC7** — docs pins: `docs/USER_GUIDE.md` states that the body is never reported and that the
  report is best effort; `CLAUDE.md` lists migration `0007` and the `store` table. Full Python gate
  green.

**VERIFY audit (not a test):** `sandesh_db.send()` calls the reporter only after `con.commit()`;
`report.py` imports only the standard library; no code path writes to stdout or stderr on a failed
report.

## Estimated size

Medium — a migration pair, ~90 lines in a new `sandesh/report.py`, a few lines in `sandesh_db.py`;
~20 tests with a stub server; doc edits.

## Risk

- A send to a project whose board is unreachable takes up to 1 s longer per such board.
- A second schema migration in one release; both are auto-applied by the installer.
- Tests start real local HTTP servers; each binds an ephemeral port on `127.0.0.1` and is shut down
  in teardown.

## Non-goals

- A spool, retry or backlog (DN D1); reporting any event but a sent message; reading the board's
  answer beyond its arrival; authentication (the board has none today).
