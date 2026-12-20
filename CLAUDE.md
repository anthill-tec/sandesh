# CLAUDE.md — Sandesh Project Context

Read this before changing anything. It captures the architecture, the **locked
design decisions** (don't re-litigate them without reason), the gotchas, and the
Wave-2 roadmap. The code is small and stdlib-only — pair this doc with the four
`.py` files and you have the whole picture.

---

## What Sandesh Is

**Sandesh** (संदेश — Sanskrit/Hindi for *message / dispatch*) is a tiny, **standalone,
multi-project messaging system for cooperating agent/orchestrator sessions**. It is a
SQLite-backed maildir + a blocking mailbox watcher. **Pure Python stdlib — no
third-party dependencies.**

### Origin & use case (why it exists)
It was extracted from a "Model-B" parallel-orchestration workflow: a **Mainline**
coordinator session plus worker **Track** sessions running in parallel. Those sessions
**cannot message each other directly**, and — critically — **re-invoking a *sleeping*
agent turn is only possible via the host's background-task mechanism** (e.g. Claude
Code's `run_in_background` tool, or Cron). A hook / MCP server / plain daemon *cannot*
push a turn into an idle session. Sandesh is the relay that works within that limit:

- a durable, queryable **mailbox** each session reads on demand, and
- a blocking **`notify` watcher** a session launches *in the background* so that when
  mail addressed to it arrives, the watcher exits → the host wakes the agent → it
  fetches.

Addresses **represent orchestrators** (`'Mainline - <Project>'`, `'Track <N> - <Project>'`),
but nothing is Claude-specific anymore — it's a general agent-messaging primitive.

---

## Project Classification: Standalone Python CLI tool (+ planned MCP server)

- Pure stdlib (`sqlite3`, `argparse`, `os`, `signal`, `uuid`, `socket`). No venv needed.
- **Source of truth = this repo.** The local install is a **`uv tool` install of the
  published PyPI release** (`sandesh-relay`) — update it with `uv tool upgrade sandesh-relay`
  after a release, NOT `./install.sh` (legacy from-source path). Repo edits reach the
  installed binary only through a PyPI release.
- Provenance note: an earlier, pre-standalone copy lived in the user's Claude dotfiles
  at `~/.claude/scripts/sandesh/` (it imported a Claude-specific `schedule_db`). That
  copy is **superseded** by this repo and should be removed from the dotfiles to avoid
  divergence.

---

## Status & Roadmap

- **Waves 1–8 — DONE** (through **v0.2.0**): the standalone CLI + `notify` watcher
  (Wave 1), the MCP server `sandesh-mcp` (Wave 2), packaging/PyPI workflow, the Pi
  extension (Wave 4), the schema-migration subsystem + installer auto-migrate (Wave 5,
  CR-SAN-017/018), **the global store** (Wave 6, CR-SAN-022..025 — one global DB,
  project tracker, cross-project grants, archive→tombstone lifecycle, install-assigned
  super-admin, MCP 9→11 tools), **inbox search** (Wave 7, CR-SAN-026..028 — composable
  filters incl. the `sender_project` proxy stream, FTS5 `search`/`reindex`, MCP
  11→12 tools), pre-release housekeeping (CR-SAN-029/030), and the **Pi catch-up**
  (Wave 8, CR-SAN-031/032 — wake `deliverAs: followUp` hardening, Pi 9→12-tool parity,
  ≥0.2.0 CLI session gate). Design contracts: `docs/research/PRD-global-store.md`,
  `PRD-inbox-search.md`, `PRD-pi-extension.md` §8 (all AGREED).
- **0.3.x–0.4.x:** published to PyPI (`sandesh-relay`), npm (`@anthill-tec/sandesh-pi`)
  and the MCP Registry; the AXI/TOON machine surface (`--format toon|json`); the Pi wake
  made tool-started (0.4.0); adopted by Model B and Crucible.
- **0.5.0 (wave 20):** reporting to Crucible (CR-SAN-056/057: `project.report_board`, the
  `store` identity, best-effort record POST after each send), `sandesh_report` in Pi with a
  CLI 0.5.0 minimum (CR-SAN-058), `sandesh-axi` (CR-SAN-060), the first-use store fix
  (CR-SAN-061), closed connection leaks (CR-SAN-063), test hygiene (CR-SAN-059), and one
  `release.yml` whose tests gate every publish. Design: `docs/research/DN-crucible-reporting.md`.
- **Next:** the candidates on the Crucible board and in the orchestrator's notes (AXI
  principle 7 for `sandesh-axi`; npm trusted publishing).

---

## File Layout

```
sandesh/                         (this repo — source of truth)
├── sandesh/            the Python package (dist name: sandesh-relay; version from git tags via hatch-vcs)
│   ├── sandesh_db.py   the library: schema + all operations (no CLI, no I/O loop)
│   ├── cli.py          argparse CLI over the library (one binary, all subcommands; machine-mode
│   │                   `--format toon|json` shaping — --fields/--limit/--full, help[], home view)
│   ├── axi.py          the AXI envelope builder + toon/json serialisers + emit() (presentation only)
│   ├── _toon.py        VENDORED TOON codec (verbatim copy of the fleet's toon.py; never edit — re-vendor)
│   ├── _toon_provenance.py   TOON_SOURCE_SHA256 pin of the vendored codec (checked by tests/test_toon_vendor.py)
│   ├── notify.py       the blocking mailbox watcher (run() + a thin main; final AXI envelope in machine mode)
│   ├── mcp_server.py   the MCP adapter (13 tools; optional [mcp] extra)
│   ├── migrate.py      the yoyo-backed migration engine (optional [migrate] extra)
│   ├── migrations/     0001-baseline … 0006-project-report-board, 0007-store-identity (+ rollbacks)
│   ├── schema/current-schema.json   committed snapshot (CI gate: == migrate --dump-schema)
│   └── data/usage-scenarios.md      the sandesh://usage MCP resource content
├── integrations/pi/    the Pi extension (bun/TS; npm @anthill-tec/sandesh-pi; 17 tools + native wake)
├── install.sh          builds a venv at $XDG_DATA_HOME/sandesh/.venv, pip-installs [mcp,migrate],
│                       symlinks launchers, then migrate --all → consolidate → reindex → admin assign
├── tests/              65 test files (run against a temp store; no install needed)
│   ├── _store_guard.py the real-store guard (imported FIRST by every test module) + the TempStore mixin (CR-SAN-049)
│   ├── test_dev_hygiene.py  scans every test for the guard-first import + XDG_DATA_HOME in every subprocess env
│   └── golden/         pre-CR-SAN-047 human-mode stdout goldens (byte-identical human mode gate)
├── README.md / RELEASING.md / pyproject.toml
└── CLAUDE.md           (this file)

Installed (uv tool, from the PyPI release) + runtime data:
~/.local/share/uv/tools/sandesh-relay/   the installed package (uv-managed venv;
                                 entry points `sandesh`, `sandesh-mcp`)
~/.local/share/sandesh/          ($XDG_DATA_HOME/sandesh — runtime data, install-method-independent)
├── sandesh.db                   the ONE global DB (WAL) — all projects; address, message,
│                                message_recipient, notifier, project, admin (+ message_fts index)
└── projects/<project_id>/
    ├── messages/msg-<id>.md     message bodies (full absolute paths stored in the DB)
    └── sandesh.db.pre-global    legacy per-project DB, kept as backup after consolidation
~/.local/bin/sandesh             uv-managed shim (PATH entry; likewise sandesh-mcp)
```

---

## Architecture

### The store — XDG, one global DB, projectid-scoped
Every operation carries a **`project_id`**, but all projects share **ONE global
database** at `<data_home>/sandesh/sandesh.db` (WAL mode; `data_home` =
`$XDG_DATA_HOME` or `~/.local/share`). The `project` tracker table enrolls each
project; per-project body files live under
`<data_home>/sandesh/projects/<project_id>/messages/`. There is **no git/CWD
inference** — projectid is explicit (an MCP daemon has no CWD). The CLI accepts
`--project` (before *or* after the subcommand) or `$SANDESH_PROJECT`.
`sandesh_db.db_path()`/`connect()` open the global DB;
`sandesh_db.store_dir(project_id)` builds the body-folder path;
`sandesh_db.setup(project_id)` enrolls + provisions (idempotent; refuses a
tombstoned id).

### Tables (`sandesh_db._SCHEMA`)
| table | holds |
|---|---|
| `address` | the **addressbook** — durable identities, PK `address` (rejects dupes), `active` soft-delete, `project` (the address's `<Project>` part — the exact-match scoping key) |
| `message` | the **envelope** — `subject` (NOT NULL), `kind`, `in_reply_to`, `body_path` (NULL = subject-only; else a FULL absolute path) |
| `message_recipient` | **per-message addressees** — (`message_id`, `recipient`, `role` to/cc, `read_at`); PK `(message_id, recipient)` |
| `notifier` | **per-session watcher liveness** — PK `recipient`, `pid`, `token` (uuid/launch), `heartbeat_at`, `tombstone` |
| `project` | the **project tracker** — PK `project_id`, `state` (CHECK `active`\|`archived`\|`tombstoned`), `created_at`/`archived_at`/`tombstoned_at`, `report_board` (the Crucible board URL the project reports to; NULL = off — CR-SAN-056) |
| `store` | the **store's identity** — one row (`CHECK (id = 1)`), `store_id` (the store's lasting random UUID, written once by 0007; tells this store's reported records apart — CR-SAN-057) |

### Modules
- **`sandesh_db.py`** — the entire model + operations. Stateless functions taking a
  `con` (sqlite connection) and, where bodies are involved, a `store` dir. No printing,
  no loops. This is what the CLI and (future) MCP server both call. After `send()`
  commits, it reports the message's record (never the body) to its projects' boards.
- **`report.py`** — the reporter `send()` calls after its commit (CR-SAN-057): stdlib-only,
  one `POST <board>/api/v2/messages` per board, a direct connection, at most 1 s in total;
  it swallows every failure, so a report never changes what `send()` returns.
- **`cli.py`** — argparse front end. `_ctx(args)` → `(project, store, con)`. Address
  defaults: `--from`/`--to` → `$SANDESH_ADDRESS` → `$WF_TRACK`.
- **`notify.py`** — `run(project_id, address, timeout)` is the blocking poll loop;
  `main()` is the `sandesh notify` entry. Interval from `$SANDESH_POLL_SECONDS`
  (default 10, floor 3).

---

## Locked semantics (the design — change only with reason)

1. **To wakes / Cc silent.** Both `to` and `cc` get `message_recipient` rows and are
   read by `fetch`; the difference is the **wake**: `notify` polls
   `unread_to()` = `role='to' AND read_at IS NULL`. Cc is delivered + readable but
   never wakes — it's swept up on the recipient's next `fetch`. Conserves agent turns.
2. **`all-tracks` broadcast — sender-project-scoped.** A reserved recipient keyword;
   `send` expands it to all **active** addresses **in the sender's project**, minus the
   sender. Per-recipient rows mean every recipient's watcher fires on its own row (the
   sender gets none). *Re-opened by design (CR-SAN-022):* the original wording relied on
   per-project stores for isolation; `docs/research/PRD-global-store.md` (AGREED
   2026-06-11) replaced those with the single global DB, so the scoping is now explicit
   via `address.project` — and **cross-project messaging requires the admin's
   per-project grant** (CR-SAN-023): `sandesh grant --cross-project --project <id>
   --by <admin>` — one-time, inherited by every participant of the granted project,
   revoked project-wide (`revoke --cross-project`). Without it, `send` to a foreign
   project fails with `cross-project sending not approved for project '<id>' — ask the
   Sandesh admin`. The `all-tracks` broadcast stays sender-project-scoped regardless of
   grant.
3. **Per-recipient read.** `read_at` lives on `message_recipient`, not `message` — a
   broadcast/cc stays unread for the others after one reads it.
4. **Subject-only ⟷ file-body.** `subject` is mandatory (the minimal content). No
   `--body`/`--body-file` ⇒ `body_path` NULL, **no file written**. With a body, it's an
   md file under `messages/`, and the DB stores its **full absolute path**.
5. **Keep history; read=seen is the only signal.** Nothing is deleted. `read_at`
   (per recipient, on `message_recipient`) is the sole "seen" signal — there is no
   `message.status` disposition machine (no open/actioned/closed). A request stays
   visible in history; whether it has been *acted on* is conveyed by replies, not a
   status column. (CR-SAN-017 0002 dropped `message.status`; new≡migrated stores have
   no status column.) **Lifecycle exception (CR-SAN-024):** `archive` still deletes
   nothing (read-only, reversible), but `tombstone` is the deliberate, admin-only
   exception — it purges the project's *internal* messages + recipient rows and
   deletes its body folder (cross-project envelopes survive; their bodies are lost).
   Standard reads then hide the tombstoned project's traffic: `inbox`/`fetch` filter
   it out, and `thread` renders the exact warning `incomplete chain — message(s)
   removed (project tombstoned)` where a chain passes through purged nodes.
6. **Reply threading.** `message.in_reply_to` links a reply to its parent; `reply`
   defaults `to`=parent's sender and subject=`Re: …` (no `Re: Re:`). `thread` walks the
   chain. `fetch` shows `↳ re #N "<parent subject>"`. (`reply` has no `--resolves`
   flag — see #5.)
7. **Crash-safe liveness.** `notifier_live()` treats a row as dead if its `pid` is gone
   OR `heartbeat_at` is older than `HEARTBEAT_STALE_SECS` (60). A clean exit removes the
   row (token-guarded); a SIGKILL leaves a stale row the next `notifier_acquire()` reaps.
   This is the self-heal that compensates for unreliable shutdown hooks.
8. **Cooperative tombstone eviction.** You can't cross-session-kill another's watcher.
   `notifier_tombstone(recipient)` sets a flag the watcher sees on its next poll →
   it self-terminates (exit 3). `unregister` of a *live* address tombstones first,
   waits up to two poll intervals for the watcher to exit, then soft-deletes (CR-SAN-055);
   it returns `('tombstoned', pid)` — address left active — only when the watcher outlives
   that wait.
   **Terminology (two concepts, one word):** the `notifier.tombstone` column here is the
   *per-watcher cooperative-shutdown flag*; the project lifecycle state `tombstoned`
   (CR-SAN-024, see #5) is the *permanent retirement of a whole project*. They are
   unrelated mechanisms — `archive`/`tombstone` merely *use* the per-watcher flag to
   evict live watchers before changing the project state.
9. **Removal authorization.** `Mainline` may unregister anyone; any address may
   unregister itself. (Honor-system; all-local cooperative orchestrators.)
10. **Validated address format** — `'<Orchestrator> - <Project>'`, regex
    `^(Mainline|Track \d+) - [A-Za-z][A-Za-z0-9_]*$`, and the `<Project>` part must equal
    the `project_id`. Caught at `register` and `send`. (Extend the orchestrator
    alternation in `ADDRESS_RE` if new roles appear.)

---

## The wake mechanism (the most important constraint)

Re-invoking a **sleeping** agent turn is **exclusive to the host's background-task
mechanism** (Claude Code's `run_in_background` tool; or Cron/scheduled wakeups). Verified
against the Claude Code hooks docs:
- `SessionStart`/`SessionEnd` hooks exist, but a hook-spawned process **cannot wake the
  agent**, and `SessionEnd` is unreliable on crash/SIGKILL.
- An MCP server **cannot** push a turn into an idle session either.

**Therefore:** the `notify` watcher must be launched by the agent via its background-task
tool (which is what re-invokes it on exit). MCP (Wave 2) replaces the *verbs* (send/
fetch/…), **not** the wake. Keep `notify` as a standalone process. This is *why* the
liveness table is crash-safe rather than relying on a shutdown hook.

---

## How to run

Three entry points: `sandesh` (the CLI, human text by default), `sandesh-axi` (the
agent entry point: the same CLI, TOON by default, hints naming `sandesh-axi`) and
`sandesh-mcp` (the MCP server).

```bash
# tests (no install needed — run against a temp store; per-file, discovery is broken)
.venv/bin/python tests/<test_file>.py    # PYTHONPATH=. optional — each test carries its own bootstrap
# dev venv: pip install -e '.[mcp,migrate,dev]'   ([dev] = twine>=7 / packaging>=26.3 / build /
#                                                  xmlrunner / coverage — the same floors CI uses)

# install / update the local tool from the published PyPI release (uv tool)
uv tool install 'sandesh-relay[mcp,migrate]'   # first install
uv tool upgrade sandesh-relay                  # update after each release
# LEGACY from-source path (venv + migrate/consolidate/reindex + admin assign):
# SANDESH_ADMIN=<name> ./install.sh

# use (installed launcher; ~/.local/bin must be on PATH, else call by full path)
sandesh setup --project Demo
sandesh --project Demo register --address "Mainline - Demo" --kind mainline
sandesh --project Demo send --from "Track 1 - Demo" --to "Mainline - Demo" --subject "ping"
sandesh --project Demo notify --to "Mainline - Demo"     # blocks; run in background
sandesh --project Demo fetch  --to "Mainline - Demo"
sandesh-axi --project Demo fetch --to "Mainline - Demo"  # agent entry: same CLI, TOON by default

# project lifecycle (CR-SAN-024) — two-tier authz, all three accept --dry-run
sandesh archive   --project Demo --by "Mainline - Demo"   # read-only, reversible (own Mainline)
sandesh unarchive --project Demo --by "Mainline - Demo"   # back to active (own Mainline)
sandesh tombstone --project Demo --by <admin> --yes       # PERMANENT; archived-only;
                                                          # ONLY the install-assigned super-admin;
                                                          # interactive confirm unless --yes
sandesh tombstone --project Demo --by <admin> --dry-run   # purge counts, writes nothing
sandesh report --project Demo --by "Mainline - Demo" --board http://localhost:3849  # own Mainline
sandesh report --project Demo --by "Mainline - Demo" --off  # reporting off (the default)
sandesh report --project Demo                             # read back (anyone)
```
Env: `$SANDESH_PROJECT`, `$SANDESH_ADDRESS` (caller's own address),
`$SANDESH_POLL_SECONDS`. `notify` exit codes: `0` mail / `2` timeout / `3` tombstoned /
`4` evicted / `5` dedup / `1` error.

### Model-B usage pattern (how an orchestrator uses it)
Each session, at start: ensure its address is registered, then launch
`sandesh --project <P> notify --to "<self>"` **via the host's run_in_background tool**.
On wake (exit 0) → `sandesh fetch --to "<self>"` → act → relaunch `notify`. Send with
`send`/`reply`. On exit-3 (tombstoned) do **not** relaunch.

---

## Gotchas (learned while building — don't rediscover them)

- **argparse `--project` in both positions:** the shared `--project` (on the parent and
  every subparser via `parents=[common]`) uses `default=argparse.SUPPRESS` so an absent
  one doesn't clobber the value given in the other position. Removing SUPPRESS breaks
  `sandesh --project X <cmd>`.
- **SQLite has no real BOOLEAN.** `active`/`tombstone` are declared `BOOLEAN` (readable)
  but stored as integers `0`/`1`; `sqlite3` returns ints, so compare truthily
  (`if row["tombstone"]:`), never `is True`. (`TRUE`/`FALSE` literals work since 3.23.)
- **Body paths are absolute.** `send` stores the full path; `fetch` opens it directly
  (with a legacy relative-path fallback under `store`).
- **`store` vs `con`.** Functions that touch body files take a `store` dir; pure-DB
  functions take only `con`. Keep that split.
- **`sqlite_sequence`** appears once any AUTOINCREMENT table exists — it's sqlite-internal,
  harmless.
- **The launcher** resolves its own real path via `readlink -f`, so it works through the
  `~/.local/bin/sandesh` symlink. Don't hardcode the install path.
- **Schema changes ship via the migration subsystem.** Don't hand-evolve a store's schema —
  add a migration. The `sandesh migrate` CLI command (gated behind the optional **`[migrate]`**
  extra — `yoyo` + `jsonschema`) applies pending migrations; `--status`/`--rollback`/`--check`
  inspect and reverse them. On update the installer **auto-migrates** the global DB
  (`install.sh` runs `sandesh migrate --all`), and the committed
  `sandesh/schema/current-schema.json` snapshot must stay in sync with `migrations/` — the CI
  gate in `release.yml` (the `build-pypi` job) asserts `migrate --dump-schema` equals that
  snapshot.
- **A store is recorded at creation, and placed by its shape when unrecorded** (CR-SAN-061).
  `_SCHEMA` builds new stores only: it runs on an *empty* store (no Sandesh tables), atomically,
  through the one creation path `connect()`, `migrate.apply()` and `init`'s no-`[migrate]` probe
  share; an existing store's schema is changed by the migrations alone. With `[migrate]`
  installed (and `SANDESH_MIGRATIONS_DIR` unset) a new store is recorded at creation — every
  packaged migration marked applied, none run. An unrecorded store (no `_yoyo_migration` row)
  is placed by its shape — its Sandesh tables and columns, virtual tables (FTS included) and
  indexes — against the chain replayed with the standard library on an in-memory scratch DB:
  steps up to the match are marked, the rest applied. A store no step (or more than one) matches
  raises `StoreShapeUnknown` and is left untouched. **Standing rule for every migration:** each
  one changes the compared shape (a constraint- or data-only step is folded into a shape-changing
  one), and the creation path seeds any rows a migration seeds, so a new store equals a migrated
  one.
- **`migrate` no longer accepts `--project`** (CR-SAN-022): the global DB is the single
  migration target, so the subcommand has no per-project routing — `sandesh migrate
  --project X` is a CLI error.
- **`setup` of a tombstoned project refuses** (PRD O1): the tracker row is terminal; the
  raised error message contains `retired (tombstoned)` and the row is left unchanged.
- **Legacy per-project stores are auto-consolidated by the installer.** `install.sh` runs
  `sandesh consolidate` (stdlib-only, idempotent) after the migrate block: it imports each
  `projects/<id>/sandesh.db` into the global DB (ids remapped, reply chains relinked,
  body files unmoved), enrolls the project, and keeps the legacy file as
  `sandesh.db.pre-global`.
- **The super-admin is NOT an address.** A single-row `admin` table (`CHECK (id = 1)`)
  holds the Sandesh admin's name — never messageable, registrable, or listable. It is
  assigned ONLY at install time via `$SANDESH_ADMIN` (an inline venv-python call in
  `install.sh`); there is deliberately NO CLI or MCP surface to create/change it, and a
  different-name re-assign is refused (`refusing to silently re-assign`).
- **`register` requires enrollment.** Registering into a project with no tracker row
  fails with `unknown project '<id>'` — run `setup` first (it enrolls the project).
- **Notifier writes are lock-contention-hardened (CR-SAN-043).** WAL serializes *writers*,
  so under heavy co-tenant CPU load (e.g. a full Rust build saturating all cores) a
  notifier write could lose the lock and surface `sqlite3.OperationalError: database is
  locked`, killing the watcher (exit 1) and flapping `listening`. Three layers now absorb
  it: `connect()` sets `PRAGMA busy_timeout=BUSY_TIMEOUT_MS` (30 s) on every connection so
  SQLite blocks-and-retries internally; the five `notifier_*` writes wrap their
  execute+commit in `_retry_locked` (bounded jittered backoff — safe because the writes are
  idempotent); and `notify.run()` catches `is_locked_error` from the startup acquire and the
  poll loop, retrying on the poll cadence (bounded by the deadline → exit 2) instead of
  crashing. Non-lock `OperationalError`s still propagate. `busy_timeout` is a per-connection
  pragma (NOT schema) — no migration.
- **`--format` is presentation-only and shares the `--project` idiom (CR-SAN-047).**
  `--format {human,toon,json}` lives on a `fmt_common` parent (`default=argparse.SUPPRESS`) that
  the `common` parent inherits and that the eleven project-free/own-`--project` verbs (search, grant,
  revoke, archive, unarchive, report, tombstone, migrate, consolidate, reindex, init) take directly, so it
  works before *or* after EVERY verb (resolved `args.format` → `$SANDESH_FORMAT` → `human`);
  removing SUPPRESS breaks one position, exactly as for `--project`. Machine-mode **usage
  errors** (unknown flag/verb, bad `--fields`, missing subcommand) are handled by a
  **pre-scan** of argv + `$SANDESH_FORMAT` *before* argparse runs, and `_Parser.error` is
  overridden so argparse errors become `ok:false error help[]` envelopes on stdout (exit 2) —
  human mode keeps argparse's usage on stderr. **`sandesh_db` stays pure**: ALL AXI shaping
  (envelope, `--fields`/`--limit` slicing, 500-char body truncation + `--full`, `help[]`
  templates, the home view, idempotent `result: already|absent`) lives in `cli.py`/`axi.py`;
  `notify.py` only emits its final envelope. The TOON codec is **VENDORED** (`_toon.py`, a
  verbatim copy of the fleet's `toon.py`, provenance-pinned by `_toon_provenance.py` +
  `tests/test_toon_vendor.py` hashing the file minus its header) — **never edit it**; to
  pick up an upstream change, re-vendor the whole file and re-pin `TOON_SOURCE_SHA256`.
- **The global store is shared by every project on the machine — tests/probes/agents MUST
  never write it (CR-SAN-049).** `tests/_store_guard.py` (imported first by every test module,
  with a self-contained bootstrap line) re-points `XDG_DATA_HOME` to a per-process tmpfs dir
  (`/tmp/sandesh-tests-*`, atexit-cleaned) unless the incoming value is already temp-rooted.
  Per-test stores: use the `TempStore` mixin (setUp/tearDown, `self.connect()` tracked and closed). Subprocess tests
  spawning `sandesh` pass `env={..., "XDG_DATA_HOME": <temp>}` explicitly;
  `tests/test_dev_hygiene.py` scans for both rules. A manual probe must set the env INSIDE the
  subprocess env / `os.environ`, never as a shell prefix (tool wrappers can drop it — that is
  how a stray `Demo` project once landed in the real store).

---

## The MCP server (shipped — Wave 2 + 6 + 7)

`sandesh/mcp_server.py` (FastMCP, stdio; the optional **`[mcp]`** extra) exposes **13 tools**:
setup, register, unregister, addressbook, send, reply, inbox, fetch, thread (Wave 2),
archive, unarchive (Wave 6 — tombstone/grant/revoke/admin are NEVER exposed), search
(Wave 7), and report (CR-SAN-056 — a project's report board). Inbox/fetch carry the six filter params; `project_id` is optional everywhere it
can be derived (and accepted-but-unused on the recipient-keyed tools). Errors map
`ValueError`/`PermissionError` → `ToolError`. **The wake is NOT in MCP** — `notify` stays a
background process (the agent's host re-invokes it; see the wake section above). The Pi
extension (`integrations/pi/`) exposes 17 tools over the CLI, with a native
wake loop (`sendUserMessage(…, {deliverAs:"followUp"})`) and a minimum-CLI-version session gate (`MIN_CLI_VERSION` in `integrations/pi/src/index.ts`).

---

## Conventions

- **Git:** the user works git-flow style (feature branches off `develop`).
  **Commit/push only when asked; branch before committing on the default branch.**
- **Commit messages: NEVER add Claude attribution** ("Generated with Claude",
  "Co-Authored-By: Claude"). Clean, technical messages only.
- **New dependency?** The core's whole virtue is stdlib-only — runtime deps live ONLY
  behind the optional extras (`[mcp]` = the MCP SDK; `[migrate]` = yoyo + jsonschema);
  adding one is a deliberate decision; read the real upstream API first.
- Keep `sandesh_db.py` pure (model + ops, no printing/looping); presentation in `cli.py`,
  the loop in `notify.py`, the MCP protocol in `mcp_server.py`.
```
