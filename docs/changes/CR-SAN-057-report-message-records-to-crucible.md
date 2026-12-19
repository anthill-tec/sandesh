# CR-SAN-057 — every sent message's record is reported to its projects' Crucible boards

**Type:** feature
**Priority:** High (Crucible 1.1.0's actor timeline; Model B #1885, Crucible #1888 / #1891)
**Depends on:** CR-SAN-056
**Labels:** reporting, schema, migration, library
**Wave:** 20 · **Release:** 0.5.0
**Design reference:** [DN-crucible-reporting](../research/DN-crucible-reporting.md) D1, D3, D4
and "The agreed contract" (the source of truth for the record's shape)

**Status:** COMPLETED (2026-12-20) — merge approved by the owner. Pre-review: ran — it posts to another project's API (Crucible's
`/api/v2/messages`), and its gap analysis needed user rulings (one 1 s deadline; direct
connection); findings P1–P10 folded in. Re-scored 5 → 8. Spec approved by the owner,
2026-12-20.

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
- The id never changes after it is written. Rolling `0007` back drops it; applying `0007` again
  writes a new one, so the board sees later messages under a new store identity (a deliberate
  rollback only).
- CR-SAN-061's standing rule holds: `0007` changes the compared shape (a new table), and the
  creation path seeds the row as `0007` does. The migration generates the UUID in SQL (a v4 UUID
  built from `randomblob()`, version and variant bits set), so the standard-library placement
  replay runs it unchanged; the creation path may use `uuid.uuid4()`.
- `_SCHEMA` and `0007` declare exactly
  `CREATE TABLE store (id INTEGER PRIMARY KEY CHECK (id = 1), store_id TEXT NOT NULL)`, so
  placement compares equal shapes. `_create_if_empty` inserts the row inside the same
  transaction as the schema, so `connect()` and `build_store()` both get it and no concurrent
  creator sees the table without its row.
- The id is the canonical lowercase 36-character form (`str(uuid.uuid4())`); the SQL wraps
  `hex()` in `lower()`, sets the version nibble to `4` and takes the variant character from
  `89ab`.
- `sandesh/schema/current-schema.json` is regenerated with `dump_schema()` (it gains `store`).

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
- `sentAt` is `message.created_at` (UTC `datetime('now')`, read back after the commit) with the
  space replaced by `T` and `Z` appended.
- `recipients` are in the order `send()` inserted them: To then Cc, as `_expand_recipients`
  returns them (after the `all-tracks` expansion), each with its address's project and its role.
  They are taken from the list `send()` holds, or read `ORDER BY rowid`; the table's key would
  otherwise return them alphabetically.
- `from.project` and each recipient's `project` come from `_address_project()`.
- The record never contains the body, the body's path, or any text derived from the body.

### §S3 — delivery: after commit, one POST per board, 1 s, no retry

- A new stdlib-only module, `sandesh/report.py`, builds the record and posts it.
  `sandesh_db.send()` calls it after `con.commit()`, so `reply()` and every surface (CLI, MCP, Pi
  through the CLI) report. `sandesh_db` itself gains no HTTP code.
- The boards concerned are the distinct `report_board` values among the sender's project and every
  recipient's project, de-duplicated after normalisation (trailing `/` dropped, scheme and host
  lower-cased), so `http://h:1` and `http://h:1/` are one board. A project with no board
  contributes none.
- The reporter reads the boards first; when there are none it reads nothing else and makes no
  request. The record is built in the calling thread, from `con`; the threads receive only the
  bytes and a URL (a `sqlite3` connection refuses use from another thread).
- Each post closes its response and connection on every path (`with` / `finally`), and the thread
  body catches every exception, so neither a `ResourceWarning` nor `threading.excepthook` prints.
- Each board gets one `POST <board>/api/v2/messages` (a trailing `/` on the board URL is dropped),
  `Content-Type: application/json`, UTF-8. The posts run in daemon threads, one per board, and
  `send()` waits for them **at most 1 second in total**, name lookup included (owner ruling,
  2026-12-20): a post still running at the deadline is abandoned. Each request also carries a
  1-second socket timeout.
- The connection is direct: proxies named in the environment (`http_proxy`, `https_proxy`) are
  ignored (owner ruling, 2026-12-20). A board behind a proxy is a later CR.
- The board URL was validated when it was stored (CR-SAN-056 refuses whitespace and control
  characters anywhere in it); `report.py` still swallows a URL it cannot use.
- The answer is not read beyond its arrival. Every failure is swallowed: a refused or unreachable
  host, a timeout, any HTTP status (404 from a pre-1.1.0 board, 400, 5xx), a malformed URL, an
  error building the record, or any `sqlite3.Error` while finding the boards or the store id (a
  store without its `store` row, a test fixture on an older schema). Nothing is printed on stdout
  or stderr, so the CLI's envelopes are unchanged.
- `send()` returns the same message id, and the message is stored, whatever the report's outcome.

### §S4 — docs

- `docs/USER_GUIDE.md`: what each report carries, that the body is never sent, the 1 s best effort,
  and that a message sent while its board is down never reaches the timeline.
- `CLAUDE.md`: the `store` table, migrations through `0007`, and the reporting step in the send path.
- CR-SAN-056's interim "nothing is sent yet; the sending arrives in a later release" wording is
  replaced, wherever it appears (`docs/USER_GUIDE.md`, `README.md`, the MCP server's
  `instructions`, `sandesh/data/usage-scenarios.md`), by what now happens: the record (never the
  body) is sent to the board after each send, best effort.

## Acceptance criteria

All criteria run against a temp store (`XDG_DATA_HOME` in the process / subprocess env), and every
board is a local stub HTTP server on `127.0.0.1` that records each request.

- [ ] **AC1** — store identity: a migrated `0006` store gains a `store` row whose `store_id` is a
  valid UUID; a fresh store has one too; for both, `str(uuid.UUID(s)) == s` and
  `uuid.UUID(s).version == 4`; the id is the same across two connections and across process
  restarts; a fresh store created by two processes at once has exactly one row; the rollback
  removes the table.
- [ ] **AC2** — the record: with project `Demo` reporting to stub A, a `send` from `Mainline - Demo`
  to `Track 1 - Demo` (To) and `Track 2 - Demo` (Cc), kind `request`, subject `S`, body `SECRET-BODY`,
  makes exactly one `POST /api/v2/messages` to A whose JSON is the §S2 shape: `version` 1, `store` =
  the store id, `id` = the returned id, no `inReplyTo`, `sentAt` matching
  `^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$` and equal to the stored `created_at` after the §S2
  conversion, `kind` `request`, `subject` `S`, `from` and both recipients with projects and roles
  in order. The raw request body does not contain `SECRET-BODY` or the body's file path. A send To
  `Track 2 - Demo` and Cc `Track 1 - Demo` reports `Track 2` first. A subject `Ünïcode — ✓`
  round-trips through the decoded JSON.
- [ ] **AC3** — `reply()` to that message reports `inReplyTo` = the parent id and `kind` `reply`; a
  `send` with no kind has no `kind` key; an `all-tracks` send reports the expanded recipients.
- [ ] **AC4** — boards: reporting off for every party → no request at all. Cross-project (granted):
  sender's project on stub A, recipient's on stub B → one POST to each with the same record; both
  projects on A → exactly one POST to A. A board URL with a trailing `/` posts to
  `/api/v2/messages`, not `//api/…`. Project A on `http://127.0.0.1:P` and project B on
  `http://127.0.0.1:P/` → exactly one POST. With `http_proxy` and `HTTP_PROXY` set to an
  unreachable proxy in the environment, the stub still receives the POST.
- [ ] **AC5** — best effort, each with the message stored and the same id returned:
  - a stub answering 404, 400 or 500 → `send` succeeds;
  - a board on a closed localhost port → `send` succeeds;
  - three stubs (three boards) that each hold the request for 3 s → the in-process
    `sandesh_db.send()` returns in under 2 s, measured with `time.monotonic()` around the call
    (posting in turn, or a deadline per board, takes at least 3 s);
  - a store whose `store` row is deleted, with a board set → `send` succeeds and no request is
    made;
  - with the CLI in `--format toon` and `PYTHONWARNINGS=default` in its env, each of these leaves
    stdout a single valid envelope and stderr holding only `send`'s own human line (the
    machine-mode contract of CR-SAN-047 §S3): the report adds nothing to either;
  - in process, a send to a board answering 500 records no `ResourceWarning`.
- [ ] **AC6** — wiring (real processes): `sandesh --format toon send …` and `sandesh --format toon
  reply …` run as subprocesses each reach the stub with the §S2 record; the MCP server's
  `sandesh_send` tool (production server, as in `test_mcp_e2e.py`) reaches it too.
- [ ] **AC7** — docs pins: `docs/USER_GUIDE.md` states that the body is never reported and that the
  report is best effort; `CLAUDE.md` lists migration `0007` and the `store` table. Full Python gate
  green.

**VERIFY audit (not a test):** `sandesh_db.send()` calls the reporter only after `con.commit()`;
`report.py` imports only the standard library; no code path writes to stdout or stderr on a failed
report; the wait is one deadline over every board.

**Approved existing-test edits:**

- `tests/test_report_docs.py` (owner ruling, 2026-12-20): the two pins that the MCP `instructions`
  and the `sandesh_report` usage row say "later release" are inverted: each asserts the text no
  longer says "later release" and does say the record is sent to the board, best effort, never
  the body.

- `tests/test_migration_0006.py` (owner ruling, 2026-12-20; missed by the gap analysis):
  `Migration0006RecordedStoreAt0005Test.test_apply_keeps_every_other_table_and_value` and
  `Migration0006UnrecordedReleasedStoreTest.test_apply_on_released_store_adds_null_board_and_keeps_every_value`
  migrate to the head and compare every table; `0007`'s `store` table reads as unexpected. They
  compare only the tables the store held before (the `_data(..., only=...)` pattern of
  `test_store_placement`). Every value check is kept.

The delta gap analysis (2026-12-20) checked the tests that assume the newest migration
(`test_store_placement`, `test_fts_index`, `test_provision_automigrate`, `test_report_docs`); each
names its step or rolls back until it. Any other edit found is escalated.

## Estimated size

Medium — a migration pair, ~90 lines in a new `sandesh/report.py`, a few lines in `sandesh_db.py`;
~20 tests with a stub server; doc edits.

## Risk

- A send to a project whose board is unreachable takes up to 1 s longer, however many boards.
- A board named by a hostname whose name lookup hangs: `send()` still returns within 1 s, but the
  posting thread lives for as long as the system resolver takes (often 10–30 s), since a socket
  timeout does not cover `getaddrinfo`. In a long-running MCP server such threads can pile up,
  bounded by the sends made meanwhile, and clear themselves. A board on `localhost` or an IP
  address is unaffected (VERIFY V3; a later CR may bound the lookup).
- A second schema migration in one release; both are auto-applied by the installer.
- Tests start real local HTTP servers; each binds an ephemeral port on `127.0.0.1` and is shut down
  in teardown.

## Non-goals

- Messages imported from a legacy store (`import_legacy_store`) are not reported.
- A spool, retry or backlog (DN D1); reporting any event but a sent message; reading the board's
  answer beyond its arrival; authentication (the board has none today).
