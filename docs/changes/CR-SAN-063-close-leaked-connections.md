# CR-SAN-063 — `migrate` and `notify` close the connections they open

**Type:** bugfix
**Priority:** Medium (found by CR-SAN-059; owner: fix before release 0.5.0)
**Depends on:** none
**Labels:** migrate, notify, resources
**Wave:** 20 · **Release:** 0.5.0

**Status:** COMPLETED (2026-12-20) — merge approved by the owner. Pre-review: none — no trigger (2 points; it touches no contract, hook or other
project's surface; its gap analysis needed no ruling). Spec approved by the owner, 2026-12-20.

**Author:** Antony John
**Co-author:** Vidushi-Sandesh (Mainline — Sandesh)

## Context

CR-SAN-059 made every test close what it opens. Two leaks remain, and both are in production
code: a full test run prints about 330 `ResourceWarning: unclosed database` lines from them.

- `migrate.status()` and `migrate.rollback()` open a yoyo backend (`_backend()`) and never close
  its connection. `apply()` and `record_created_store()` already close theirs. Every
  `sandesh migrate --status` / `--check` (and `check()`, which calls `status()`) leaks one
  SQLite connection; a long-lived process that calls them, such as an MCP server's
  auto-migration path, accumulates open connections.
- `notify.run()`'s `watch()` opens `con = sdb.connect()` and never closes it. Its `atexit` hook
  uses that connection to release the notifier row, so the connection lives until the process
  exits, and an in-process caller of `run()` keeps it open for good.

## Scope

### §S1 — `migrate`

- `status()` and `rollback()` close `backend.connection` on every path (`try/finally`, as
  `apply()` does), including when `rollback()` finds nothing to roll back and when a yoyo call
  raises.

### §S2 — `notify`

- When `watch()` returns, on every path (wake, timeout, dedup, not registered, tombstoned,
  evicted, an invalid address, a non-lock database error, a signal's `sys.exit`), it releases
  the notifier row it acquired (token-guarded, as today) and then closes its connection.
- The `atexit` hook stays as a safety net for an exit that bypasses `watch()`'s return; it does
  nothing once the release and close have run, and never touches a closed connection.
- What the watcher prints and returns, its exit codes, and the `listening` semantics are
  unchanged: the row is released before the process exits, as before, only earlier.

## Acceptance criteria

All criteria run against a temp store (`XDG_DATA_HOME`).

- [ ] **AC1** — after `migrate.status()`, `migrate.rollback()` (with a migration to roll back,
  and with none) and `migrate.check()`, the yoyo backend's connection is closed; a yoyo error
  raised inside `status()` still closes it.
- [ ] **AC2** — in process, after `notify.run()` returns on the wake, timeout, dedup and
  not-registered paths, the watcher's connection is closed, and after the paths that acquired
  the row, `addressbook` shows the address not listening; the return codes are unchanged.
- [ ] **AC3** — a real `sandesh notify … --format toon` process that wakes, and one that is
  signalled (`SIGTERM`), each leave the address not listening and print one envelope; with
  `PYTHONWARNINGS=default` its stderr carries no `ResourceWarning`.
- [ ] **AC4** — a full run of the Python suite with `PYTHONWARNINGS=default` prints no
  `ResourceWarning: unclosed database`. Full Python gate green.

**Approved existing-test edits:** none foreseen. `tests/test_axi_notify.py` patches
`sdb.connect` to raise and stubs `atexit.register`; `sdb.connect` raising leaves no connection to
close or row to release, so the new release-and-close must tolerate it. An existing test that
still needs an edit keeps its intent and is recorded here.

## Estimated size

Small — about 25 lines across `migrate.py` and `notify.py`; ~8 tests.

## Risk

- Releasing the notifier row at `watch()`'s return instead of at process exit: an in-process
  caller sees `listening: false` as soon as `run()` returns. No caller relies on the row
  outliving `run()`.

## Non-goals

- Any other change to `migrate` or `notify` behaviour; the MCP server's texts.
