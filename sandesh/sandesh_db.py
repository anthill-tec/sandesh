"""sandesh_db.py — Sandesh: a standalone inter-orchestrator messaging store.

'Sandesh' (संदेश, Sanskrit/Hindi: *message / dispatch*) is a SQLite-backed maildir
for cooperating agent/orchestrator sessions. It is **standalone** (pure Python
stdlib — no third-party deps) and **multi-project**: all projects share ONE
global DB (WAL) under the XDG data dir; every call carries a `project_id` that
scopes it (enrolled in the `project` tracker table) and routes body files to
that project's folder.

  <data_home>/sandesh/sandesh.db                                 (the ONE global DB, WAL — all projects;
                                                                  data_home = $XDG_DATA_HOME or ~/.local/share)
  <data_home>/sandesh/projects/<project_id>/                     (per-project body folder)
  <data_home>/sandesh/projects/<project_id>/messages/msg-<id>.md

`body_path` is stored as a FULL absolute path.

Model — five tables:
  address            the addressbook (durable identity; '<Orchestrator> - <Project>')
  message            the envelope (subject REQUIRED; body_path NULL = subject-only)
  message_recipient  per-message addressees (role 'to'/'cc' + per-recipient read_at)
  notifier           per-session poller liveness (pid/token/heartbeat/tombstone)
  project            the project tracker (state: active | archived | tombstoned)

Semantics:
  - To wakes / Cc silent     notify fires only on role='to'; fetch pulls to+cc.
  - all-tracks broadcast      expands to the sender's project's active addresses
                               minus the sender (never crosses projects).
  - cross-project grant        sends to another project need the admin's per-project
                               grant (grant_xproj/revoke_xproj); denied otherwise.
  - per-recipient read         read_at lives on message_recipient, not the message.
  - keep history              nothing deleted; read_at (per recipient) is the only "seen" signal.
  - subject-only               body_path NULL → the subject IS the content.
  - reply threading            message.in_reply_to links a reply to its parent.
  - crash-safe liveness        notifier reaped via dead-pid / stale-heartbeat.
  - cooperative eviction       tombstone flag → the poller self-terminates.
  - validated addresses        '<Orchestrator> - <Project>'; project must match project_id.
"""

import os
import re
import shutil
import random
import sqlite3
import sys
import time
import unicodedata
import urllib.parse
import uuid

DB_FILE = "sandesh.db"
MESSAGES_DIR = "messages"
HEARTBEAT_STALE_SECS = 60             # a notifier silent longer than this is presumed dead
POLL_FLOOR_SECS = 3                   # minimum watcher poll interval (seconds)
DEFAULT_POLL_SECS = 10                # default watcher poll interval (seconds)
BUSY_TIMEOUT_MS = 30000               # CR-SAN-043: SQLite block-and-retry window under writer
                                      # contention (WAL serializes writers); generous because a
                                      # CPU-saturating co-tenant can starve a commit for seconds
LOCK_RETRY_ATTEMPTS = 6               # CR-SAN-043: max tries for a locked write before re-raising
BROADCAST = "all-tracks"              # reserved recipient keyword (not a real address)

_PROJECT = r"[A-Za-z][A-Za-z0-9_]*"   # CR-SAN-045: the ONE <Project> grammar source
PROJECT_RE = re.compile(rf"^{_PROJECT}$")
ADDRESS_RE = re.compile(rf"^(?P<orch>Mainline|Track \d+) - (?P<proj>{_PROJECT})$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS address (
    address       TEXT PRIMARY KEY,                 -- '<Orchestrator> - <Project>'  (unique → rejects dupes)
    kind          TEXT,                             -- 'mainline' | 'track'
    display_name  TEXT,
    active        BOOLEAN NOT NULL DEFAULT TRUE,    -- soft-delete (history-safe)
    registered_at TEXT NOT NULL DEFAULT (datetime('now')),
    registered_by TEXT,
    project       TEXT                              -- the address's <Project> part (exact-match scoping key)
);
CREATE TABLE IF NOT EXISTS message (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    from_addr   TEXT NOT NULL,
    subject     TEXT NOT NULL,                      -- always present (the minimal content)
    kind        TEXT,                               -- request | directive | fyi | reply
    in_reply_to INTEGER REFERENCES message(id),     -- thread link (NULL = top-level)
    body_path   TEXT,                               -- NULL = subject-only; else FULL path to messages/msg-<id>.md
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS message_recipient (
    message_id INTEGER NOT NULL REFERENCES message(id),
    recipient  TEXT NOT NULL,
    role       TEXT NOT NULL DEFAULT 'to',          -- 'to' (wakes) | 'cc' (silent)
    read_at    TEXT,                                -- NULL = unread (per recipient!)
    PRIMARY KEY (message_id, recipient)
);
CREATE TABLE IF NOT EXISTS notifier (
    recipient    TEXT PRIMARY KEY,                  -- one live poller per address (dedup key)
    pid          INTEGER,
    token        TEXT,                              -- uuid per launch (guards PID reuse)
    host         TEXT,
    started_at   TEXT NOT NULL DEFAULT (datetime('now')),
    heartbeat_at TEXT NOT NULL DEFAULT (datetime('now')),
    tombstone    BOOLEAN NOT NULL DEFAULT FALSE     -- 1 = shutdown requested (cooperative eviction)
);
CREATE TABLE IF NOT EXISTS project (
    project_id    TEXT PRIMARY KEY,
    state         TEXT NOT NULL DEFAULT 'active'
                  CHECK (state IN ('active','archived','tombstoned')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    archived_at   TEXT,
    tombstoned_at TEXT,
    xproj_granted_at TEXT,                              -- NULL = cross-project not granted
    xproj_granted_by TEXT,                              -- admin identity that granted it
    report_board  TEXT                                  -- NULL = no report board set (0006)
);
CREATE TABLE IF NOT EXISTS admin (
    id          INTEGER PRIMARY KEY CHECK (id = 1),     -- single row, enforced
    name        TEXT NOT NULL,
    assigned_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE VIRTUAL TABLE IF NOT EXISTS message_fts USING fts5(subject, body);
CREATE TABLE store (id INTEGER PRIMARY KEY CHECK (id = 1), store_id TEXT NOT NULL);  -- the store's identity (0007)
"""


# --------------------------------------------------------------------------- #
# store location + connection + provisioning

def data_home():
    """XDG data home — $XDG_DATA_HOME or ~/.local/share."""
    return os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")


def root_dir():
    """The Sandesh root — <data_home>/sandesh (holds app/, bin/, projects/)."""
    return os.path.join(data_home(), "sandesh")


def store_dir(project_id):
    """A project's data store dir — <data_home>/sandesh/projects/<project_id>/."""
    if not project_id:
        raise ValueError("project_id is required")
    return os.path.join(root_dir(), "projects", project_id)


def db_path():
    """The global Sandesh DB file — <data_home>/sandesh/sandesh.db."""
    return os.path.join(root_dir(), DB_FILE)


class MigrationRequired(Exception):
    """Raised by connect() when the store is schema-behind but the [migrate] extra
    is absent, so the lazy auto-heal cannot run.

    connect() is library code (the notify poll loop, the MCP server) — it must
    RAISE this (not sys.exit) so the caller can decide how to surface it. The CLI
    top-level maps it to a friendly non-zero exit. The message carries an
    install-method-appropriate remediation command (see install_method_hint())."""


class StoreShapeUnknown(Exception):
    """An unrecorded, non-empty store whose shape matches no step of the chain in
    use (CR-SAN-061 §S1, "An unplaceable store"): `connect()` and
    `migrate.apply()` raise it, with or without the [migrate] extra, and change
    nothing. The message names the store's path and points to
    `sandesh migrate --check`; installing [migrate] would not help, so it never
    advises it."""


def store_shape_unknown(path):
    """The `StoreShapeUnknown` error for the store at `path`."""
    return StoreShapeUnknown(
        f"Sandesh store {path} cannot be migrated: its shape matches no migration "
        "step. Run `sandesh migrate --check` to see the difference."
    )


class AlreadyRegistered(ValueError):
    """register() of an address that is already active (CR-SAN-047 §S1b).
    A ValueError subclass so the MCP ValueError → ToolError mapping and the
    human-mode exit 1 are unchanged; machine mode maps it to result:already."""


class AlreadyInState(ValueError):
    """archive()/unarchive() of a project that is not in the required source
    state (CR-SAN-047 §S1b). Same ValueError base + message as before; machine
    mode maps it to result:already when the project IS in the target state."""


def install_method_hint(executable=None):
    """Best-effort install-method remediation string for the [migrate] extra,
    inferred from the running interpreter's path.

    - a uv-tool install (executable under .../uv/tools/) → a `uv tool install --with`
      hint;
    - a pipx install (executable under .../pipx/venvs/) → a `pipx inject` hint;
    - otherwise (plain venv / system python) → the generic
      `pip install 'sandesh-relay[migrate]'` hint.
    """
    exe = executable if executable is not None else sys.executable
    exe = exe or ""
    norm = exe.replace("\\", "/")
    if "/uv/tools/" in norm:
        return (
            "uv tool install --with 'sandesh-relay[migrate]' sandesh-relay"
        )
    if "/pipx/venvs/" in norm:
        return "pipx inject sandesh-relay 'sandesh-relay[migrate]'"
    return "pip install 'sandesh-relay[migrate]'"


# Tables that are not Sandesh's own: sqlite's internals and yoyo's bookkeeping
# (CR-SAN-061 §S1 — "a store's tables" exclude them).
_INTERNAL_TABLE_PREFIXES = ("sqlite_", "_yoyo", "yoyo")


def _store_tables(con):
    """The store's own (Sandesh) table names — every table except `sqlite_*`,
    `_yoyo*` and `yoyo*`. An empty set means the store is *empty*."""
    return {
        r[0]
        for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        if not r[0].startswith(_INTERNAL_TABLE_PREFIXES)
    }


def _is_recorded(con):
    """True when `_yoyo_migration` exists AND holds at least one applied row.
    A store whose yoyo tables exist but are empty is *unrecorded*."""
    row = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='_yoyo_migration'"
    ).fetchone()
    if row is None:
        return False
    return con.execute("SELECT 1 FROM _yoyo_migration LIMIT 1").fetchone() is not None


def _store_shape(con):
    """The store's shape (CR-SAN-061 §S1): its Sandesh tables and their columns
    (as `PRAGMA table_info` reads them), its virtual tables (the FTS index and its
    shadow tables included) and its indexes. Column order is not part of it."""
    shape = {}
    rows = con.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master "
        "WHERE type IN ('table', 'index') ORDER BY name"
    ).fetchall()
    for kind, name, tbl_name, sql in rows:
        if name.startswith(_INTERNAL_TABLE_PREFIXES):
            continue
        if kind == "index":
            shape[("index", name)] = tbl_name
            continue
        virtual = bool(sql) and sql.lstrip().upper().startswith("CREATE VIRTUAL")
        cols = frozenset(
            (r[1], r[2], r[3], r[4], r[5])        # name, type, notnull, default, pk
            for r in con.execute("SELECT * FROM pragma_table_info(?)", (name,)).fetchall()
        )
        shape[("table", name)] = (virtual, cols)
    return shape


_HEAD_SHAPE = None


def _schema_shape():
    """The shape `_SCHEMA` builds, read from an in-memory database (cached)."""
    global _HEAD_SHAPE
    if _HEAD_SHAPE is None:
        mem = sqlite3.connect(":memory:")
        try:
            mem.executescript(_SCHEMA)
            _HEAD_SHAPE = _store_shape(mem)
        finally:
            mem.close()
    return _HEAD_SHAPE


def _at_schema_shape(con):
    """True when the store's shape equals the one `_SCHEMA` builds (the head)."""
    return _store_shape(con) == _schema_shape()


def _chain_steps():
    """The chain in use (`migrate.migrations_dir()`), as `(id, path)` pairs of its
    forward SQL files in chain order — or None when it cannot be replayed with the
    standard library (the directory is unreadable, or holds a Python migration)."""
    from . import migrate
    directory = migrate.migrations_dir()
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return None
    if any(n.endswith(".py") and not n.startswith("_") for n in names):
        return None
    return [
        (n[: -len(".sql")], os.path.join(directory, n))
        for n in names
        if n.endswith(".sql") and not n.endswith(".rollback.sql")
    ]


def _place_store(con):
    """Place an unrecorded, non-empty store by its shape (CR-SAN-061 §S1).

    Replays the chain in use step by step on an in-memory scratch database with
    the standard library (no yoyo), reading the scratch shape after each step,
    and returns the id of the ONE step whose shape equals the store's. Returns
    None when the store is *unplaceable*: no step matches, more than one does, a
    step fails on the scratch database, or the chain cannot be replayed."""
    steps = _chain_steps()
    if not steps:
        return None
    target = _store_shape(con)
    matches = []
    scratch = sqlite3.connect(":memory:")
    try:
        for step_id, path in steps:
            try:
                with open(path, encoding="utf-8") as fh:
                    scratch.executescript(fh.read())
            except (OSError, sqlite3.Error):
                return None
            if _store_shape(scratch) == target:
                matches.append(step_id)
    finally:
        scratch.close()
    return matches[0] if len(matches) == 1 else None


def _schema_statements():
    """`_SCHEMA` split into its single statements, so creation can run them one by
    one inside one transaction (`executescript` would commit)."""
    statements, buf = [], ""
    for line in _SCHEMA.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            statements.append(buf.strip())
            buf = ""
    if buf.strip():
        raise ValueError("_SCHEMA ends with an incomplete statement")
    return statements


def _create_if_empty(con):
    """The one creation path (CR-SAN-061 §S1): build `_SCHEMA` on an *empty*
    store, atomically, and return True; return False (touching nothing) when the
    store already has Sandesh tables. The store is re-read inside an IMMEDIATE
    transaction so concurrent creators build it once, and another process never
    sees some Sandesh tables built and others not. The caller sets WAL after."""
    if _store_tables(con):
        return False
    con.execute("BEGIN IMMEDIATE")
    try:
        if _store_tables(con):
            con.rollback()
            return False
        for statement in _schema_statements():
            con.execute(statement)
        # CR-SAN-057 §S1: the store's lasting identity, written with the schema.
        con.execute("INSERT INTO store (id, store_id) VALUES (1, ?)", (str(uuid.uuid4()),))
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return True


def _open_store(path=None):
    """Open the store file (creating its directory), with Row rows and the
    CR-SAN-043 busy timeout set before any write is attempted."""
    if path is None:
        os.makedirs(root_dir(), exist_ok=True)
        path = db_path()
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")   # CR-SAN-043: block-and-retry under contention
    return con


_WAL_RETRY_BACKOFF_SECS = 0.01        # CR-SAN-061: pause between journal-mode switch attempts


def _ensure_wal(con):
    """Put the store in WAL mode, only when it is not already (CR-SAN-061 §S1).

    Switching a rollback-journal store to WAL needs an exclusive lock, and SQLite
    answers a held lock with SQLITE_BUSY at once rather than through busy_timeout.
    The switch is therefore retried, with a short back-off, within the
    BUSY_TIMEOUT_MS budget; a store another process switched meanwhile is success.
    The lock error is re-raised when the budget runs out."""
    deadline = None   # the clock is read only once a switch attempt has failed
    while True:
        mode = con.execute("PRAGMA journal_mode").fetchone()[0]
        if str(mode).lower() == "wal":
            return
        try:
            mode = con.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        except sqlite3.OperationalError as e:
            if not is_locked_error(e):
                raise
            if deadline is None:
                deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000.0
            elif time.monotonic() >= deadline:
                raise
        else:
            if str(mode).lower() == "wal":
                return
            if deadline is None:
                deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000.0
            elif time.monotonic() >= deadline:
                raise sqlite3.OperationalError(
                    f"could not switch the store to WAL mode (journal mode stays {mode!r})")
        time.sleep(_WAL_RETRY_BACKOFF_SECS)


def build_store(path=None):
    """Run the creation path on the store at `path` (default: the global DB):
    build it when empty, set WAL, close. Returns True when it built the store.
    Used by `migrate.apply()` and `sandesh init`'s no-[migrate] probe."""
    con = _open_store(path)
    try:
        created = _create_if_empty(con)
        _ensure_wal(con)
        con.commit()
    finally:
        con.close()
    return created


def _packaged_chain_in_use():
    """True when the packaged migrations are in use (`SANDESH_MIGRATIONS_DIR` unset)."""
    return not os.environ.get("SANDESH_MIGRATIONS_DIR")


def _record_created_store():
    """Record a store just created at the head: every packaged migration marked
    applied, none run — only when `[migrate]` is importable and the packaged
    chain is in use. Otherwise the new store stays unrecorded."""
    if not _packaged_chain_in_use():
        return
    try:
        import yoyo  # noqa: F401
        import jsonschema  # noqa: F401
    except ImportError:
        return
    from . import migrate
    migrate.record_created_store()


def _store_is_behind(con):
    """Cheap, stdlib-only behind-detection (no yoyo import).

    - recorded (`_yoyo_migration` holds a row): behind ⟺ some packaged migration
      id (filenames in migrate.migrations_dir()) is NOT in the applied set;
    - empty (no Sandesh tables): not behind — the creation path builds it;
    - unrecorded and non-empty: current when its shape equals `_SCHEMA`'s;
      otherwise behind. A placeable store (`_place_store`, stdlib-only) is
      behind; an unplaceable one is reported behind too, so every caller runs
      `_refuse_unplaceable_store` first (`connect()`, `sandesh init` without
      [migrate]; `apply()` refuses it with `StoreShapeUnknown` itself).
    Returns False when migrations_dir() is unreadable."""
    if not _is_recorded(con):
        if not _store_tables(con):
            return False
        return not _at_schema_shape(con)

    from . import migrate
    try:
        fnames = os.listdir(migrate.migrations_dir())
    except OSError:
        return False
    packaged = {
        f[: -len(".sql")]
        for f in fnames
        if f.endswith(".sql") and ".rollback." not in f
    }
    if not packaged:
        return False

    applied = {
        r[0]
        for r in con.execute(
            "SELECT migration_id FROM _yoyo_migration"
        ).fetchall()
    }
    return not packaged.issubset(applied)


def _refuse_unplaceable_store(con):
    """Raise `StoreShapeUnknown` (naming the store's path) when the store is
    unplaceable: unrecorded, holding Sandesh tables, not at `_SCHEMA`'s shape,
    and at no migration step's shape (`_place_store` is None). Stdlib-only, so
    it runs with or without [migrate]; it changes nothing."""
    if (not _is_recorded(con) and _store_tables(con) and not _at_schema_shape(con)
            and _place_store(con) is None):
        raise store_shape_unknown(db_path())


def connect():
    """Open (creating tables if absent) the global Sandesh DB at db_path(), WAL mode.

    Lazy auto-migrate (CR-SAN-036 §S1): after the connection is open, a single
    cheap query detects whether the store is schema-behind. If it is and the
    [migrate] extra is importable, pending migrations are auto-applied (self-heal);
    if [migrate] is absent, MigrationRequired is raised (never sys.exit — this is
    library code). The common, not-behind path adds ~one cheap query."""
    con = _open_store()
    created = _create_if_empty(con)
    _ensure_wal(con)
    con.commit()
    try:
        if created:
            _record_created_store()
        _refuse_unplaceable_store(con)
    except BaseException:
        con.close()
        raise

    if _store_is_behind(con):
        try:
            import yoyo  # noqa: F401
            import jsonschema  # noqa: F401
        except ImportError:
            con.close()
            raise MigrationRequired(
                "Sandesh store schema is behind and the [migrate] extra is not "
                "installed, so it cannot be auto-upgraded.\n"
                "          Install it with:  " + install_method_hint()
            )
        from . import migrate
        migrate.apply()

    return con


def connect_readonly():
    """Open the global DB read-only without creating, migrating or altering it;
    None when the store does not exist yet. For pure-read callers (`status`)."""
    path = db_path()
    if not os.path.exists(path):
        return None
    uri = "file:" + urllib.parse.quote(os.path.abspath(path)) + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    con.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    return con


def validate_project_id(project_id):
    """CR-SAN-045: reject a project id the address grammar cannot express.
    Raises ValueError for an empty or non-matching id — an id that fails this
    could never register a valid 'Mainline - <Project>' address (a zombie)."""
    if not project_id or not PROJECT_RE.match(project_id):
        raise ValueError(
            f"invalid project id {project_id!r} — must match [A-Za-z][A-Za-z0-9_]* "
            "(letters, digits, underscore; starts with a letter — "
            "e.g. 'ModelB' not 'Model B')")


def setup(project_id):
    """Provision a project: enroll it in the tracker (INSERT 'active' if absent;
    no-op if already active/archived; refuse a tombstoned id) and create its
    messages/ body dir. Idempotent — safe to re-run. Returns the store dir."""
    validate_project_id(project_id)               # CR-SAN-045: refuse un-addressable ids
    store = store_dir(project_id)
    con = connect()
    try:
        state = project_state(con, project_id)
        if state == "tombstoned":
            raise ValueError("project id retired (tombstoned) — choose a new id")
        if state is None:
            con.execute(
                "INSERT INTO project (project_id, state) VALUES (?, 'active')",
                (project_id,))
            con.commit()
    finally:
        con.close()
    os.makedirs(os.path.join(store, MESSAGES_DIR), exist_ok=True)
    return store


def list_projects(include_tombstoned=False):
    """Enrolled project_ids from the tracker, sorted — active+archived by default;
    tombstoned ids only with include_tombstoned=True."""
    sql = "SELECT project_id FROM project"
    if not include_tombstoned:
        sql += " WHERE state != 'tombstoned'"
    sql += " ORDER BY project_id"
    con = connect()
    try:
        return [row["project_id"] for row in con.execute(sql).fetchall()]
    finally:
        con.close()


def project_state(con, project_id):
    """The tracker state for a project — 'active' | 'archived' | 'tombstoned' —
    or None if it has never been enrolled."""
    row = con.execute(
        "SELECT state FROM project WHERE project_id=?", (project_id,)).fetchone()
    return row["state"] if row is not None else None


def _require_active_project(con, project_id):
    """Tracker-state guard (CR-SAN-023 §S3): the project must be enrolled AND
    active. Raises a distinct ValueError per state — unknown / archived /
    tombstoned — so callers surface exact, actionable errors."""
    state = project_state(con, project_id)
    if state is None:
        raise ValueError(f"unknown project '{project_id}'")
    if state == "archived":
        raise ValueError(f"project '{project_id}' is archived")
    if state == "tombstoned":
        raise ValueError(f"project '{project_id}' is tombstoned")


def require_known_project(con, project_id):
    """Enrollment guard for the read verbs (CR-SAN-054 §S5): raises ValueError
    when `project_id` was never enrolled, naming the known (active + archived)
    ids, sorted, plus a `did you mean` when exactly one matches case-insensitively.
    Archived and tombstoned projects return normally (reads keep their own rules)."""
    if project_state(con, project_id) is not None:
        return
    known = [row["project_id"] for row in con.execute(
        "SELECT project_id FROM project WHERE state != 'tombstoned' "
        "ORDER BY project_id").fetchall()]
    message = f"unknown project '{project_id}' — known projects: {', '.join(known)}"
    similar = [p for p in known if p.lower() == project_id.lower()]
    if len(similar) == 1:
        message += f" — did you mean '{similar[0]}'?"
    raise ValueError(message)


# --------------------------------------------------------------------------- #
# admin + cross-project grant (CR-SAN-023 §S2 / §S2b)

def assign_admin(con, name):
    """Assign the Sandesh admin (single row, id=1 — enforced by the schema CHECK).
    Empty table → INSERT; same name already stored → no-op; a DIFFERENT stored
    name → ValueError (never silently re-assigns). Install-time only — there is
    deliberately NO CLI/MCP surface for this (PRD O3)."""
    row = con.execute("SELECT name FROM admin WHERE id=1").fetchone()
    if row is not None:
        if row["name"] == name:
            return
        raise ValueError("admin already assigned — refusing to silently re-assign")
    con.execute("INSERT INTO admin (id, name) VALUES (1, ?)", (name,))
    con.commit()


def admin_name(con):
    """The assigned Sandesh admin name (str), or None when no admin is assigned."""
    row = con.execute("SELECT name FROM admin WHERE id=1").fetchone()
    return row["name"] if row is not None else None


def _require_admin(con, by, action="grant/revoke cross-project access"):
    """Guard for admin-only operations: `by` must equal the stored admin name."""
    stored = admin_name(con)
    if stored is None:
        raise PermissionError(
            "no admin assigned — re-run install.sh with $SANDESH_ADMIN")
    if by != stored:
        raise PermissionError(f"only the Sandesh admin may {action}")


def grant_xproj(con, project_id, by):
    """Grant cross-project sending to a project (admin-only). Idempotent: an
    already-granted project keeps its original timestamp + grantor. Requires an
    ACTIVE project (CR-SAN-024 DEC-E): archived/tombstoned are refused."""
    _require_admin(con, by)
    _require_active_project(con, project_id)
    con.execute(
        "UPDATE project SET xproj_granted_at=datetime('now'), xproj_granted_by=? "
        "WHERE project_id=? AND xproj_granted_at IS NULL",
        (by, project_id))
    con.commit()


def revoke_xproj(con, project_id, by):
    """Revoke a project's cross-project grant (admin-only, project-wide — every
    participant loses access at once). Idempotent on an ungranted project.
    Requires an ACTIVE project (CR-SAN-024 DEC-E): lifecycle transitions never
    touch the grant columns, so archived/tombstoned revokes are refused."""
    _require_admin(con, by)
    _require_active_project(con, project_id)
    con.execute(
        "UPDATE project SET xproj_granted_at=NULL, xproj_granted_by=NULL "
        "WHERE project_id=?",
        (project_id,))
    con.commit()


def xproj_granted(con, project_id):
    """True iff the project currently holds the cross-project grant."""
    row = con.execute(
        "SELECT xproj_granted_at FROM project WHERE project_id=?",
        (project_id,)).fetchone()
    return bool(row is not None and row["xproj_granted_at"] is not None)


# --------------------------------------------------------------------------- #
# address book

def validate_address(addr, project=None):
    """Enforce '<Orchestrator> - <Project>'. Returns (orchestrator, project) or raises."""
    m = ADDRESS_RE.match(addr or "")
    if not m:
        raise ValueError(
            f"bad address {addr!r}: expected '<Orchestrator> - <Project>', "
            f"e.g. 'Track 2 - Nai' or 'Mainline - Nai' "
            f"(Orchestrator = 'Mainline' or 'Track <N>')")
    if project and m.group("proj") != project:
        raise ValueError(
            f"address project {m.group('proj')!r} != project_id {project!r}")
    return m.group("orch"), m.group("proj")


def register(con, addr, kind=None, display_name=None, by=None, project=None):
    """Self-register an address. Rejects an already-active duplicate; reactivates a
    previously-unregistered one; otherwise inserts."""
    _orch, proj = validate_address(addr, project)
    _require_active_project(con, proj)       # §S3: enrolled + active before any write
    row = con.execute("SELECT active FROM address WHERE address=?", (addr,)).fetchone()
    if row is not None:
        if row["active"]:
            raise AlreadyRegistered(f"address already registered: {addr}")
        con.execute(
            "UPDATE address SET active=TRUE, kind=COALESCE(?,kind), "
            "display_name=COALESCE(?,display_name), registered_at=datetime('now'), "
            "registered_by=?, project=? WHERE address=?",
            (kind, display_name, by or addr, proj, addr))
    else:
        con.execute(
            "INSERT INTO address (address, kind, display_name, registered_by, project) "
            "VALUES (?,?,?,?,?)",
            (addr, kind, display_name, by or addr, proj))
    con.commit()


def deactivate(con, addr):
    """Soft-delete (active=FALSE). History retained; excluded from sends + all-tracks."""
    con.execute("UPDATE address SET active=FALSE WHERE address=?", (addr,))
    con.commit()


def is_active(con, addr):
    r = con.execute("SELECT active FROM address WHERE address=?", (addr,)).fetchone()
    return bool(r and r["active"])


def addressbook(con, project):
    """The project's addresses (active first), each annotated with live-notifier status."""
    rows = con.execute(
        "SELECT * FROM address WHERE project=? ORDER BY active DESC, address",
        (project,)).fetchall()
    return [{
        "address": r["address"], "kind": r["kind"],
        "active": bool(r["active"]), "registered_at": r["registered_at"],
        "listening": notifier_live(con, r["address"]) is not None,
    } for r in rows]


def message_recipients(con, ids):
    """{message_id: {"to": [addr…], "cc": [addr…]}} for the given ids.

    Each list is ordered by recipient address. Every requested id is present
    (empty lists when it has no rows); [] → {}."""
    ids = list(dict.fromkeys(ids))
    result = {i: {"to": [], "cc": []} for i in ids}
    for start in range(0, len(ids), 900):
        batch = ids[start:start + 900]
        if not batch:
            continue
        rows = con.execute(
            "SELECT message_id, recipient, role FROM message_recipient "
            f"WHERE message_id IN ({','.join('?' * len(batch))}) "
            "ORDER BY message_id, recipient", batch).fetchall()
        for r in rows:
            result[r["message_id"]][r["role"]].append(r["recipient"])
    return result


def active_addresses(con, project):
    """The project's active addresses, sorted — the `all-tracks` expansion pool."""
    return [r["address"] for r in con.execute(
        "SELECT address FROM address WHERE active=TRUE AND project=? ORDER BY address",
        (project,)).fetchall()]


def _address_project(con, addr):
    """The project an address belongs to — its address-row `project` column, falling
    back to the parsed '<Project>' part when the row is absent or unpopulated."""
    row = con.execute("SELECT project FROM address WHERE address=?", (addr,)).fetchone()
    if row is not None and row["project"]:
        return row["project"]
    _orch, proj = validate_address(addr)
    return proj


def message_body_path(con, projects_dir, message):
    path = message["body_path"]
    if path and not os.path.isabs(path):
        path = os.path.join(projects_dir, _address_project(con, message["from_addr"]), path)
    return path


def read_body(path):
    """The text (utf-8) of the body file at `path`, or `(body file missing: <path>)`
    when it does not exist. File I/O only — no DB access; never marks anything read.
    The one body-read idiom shared by `fetch()`, the CLI and the MCP server."""
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        return f"(body file missing: {path})"


def _expand_recipients(con, to_list, cc_list, sender, sender_project):
    """(recipient, role) pairs: expand `all-tracks` (within the sender's project),
    drop the sender, dedup with To winning over Cc, preserving To-then-Cc order."""
    def expand(lst):
        out = []
        for a in (lst or []):
            out.extend(active_addresses(con, sender_project) if a == BROADCAST else [a])
        return out

    tos = [a for a in expand(to_list) if a != sender]
    ccs = [a for a in expand(cc_list) if a != sender]
    role = {}
    for a in ccs:
        role.setdefault(a, "cc")
    for a in tos:
        role[a] = "to"                      # To always wins over Cc
    seen, ordered = set(), []
    for a in tos + ccs:
        if a not in seen:
            seen.add(a)
            ordered.append((a, role[a]))
    return ordered


def send(con, store, from_addr, to=None, cc=None, subject="", kind=None,
         body_text=None, in_reply_to=None, project=None, validate=True):
    """Insert a message. `subject` is mandatory; `body_text` None/'' ⇒ subject-only
    (no file). Returns the new message id."""
    if not subject:
        raise ValueError("subject is required (it is the minimal message content)")
    to, cc = (to or []), (cc or [])
    sender_proj = project
    if validate:
        _orch, sender_proj = validate_address(from_addr, project)
        _require_active_project(con, sender_proj)            # §S3 sender side
        for a in to + cc:                    # complete for ALL recipients BEFORE any insert
            if a == BROADCAST:
                continue
            if not is_active(con, a):
                raise ValueError(f"unknown or inactive recipient: {a!r}")
            rp = _address_project(con, a)
            if rp != sender_proj:                            # §S2 grant gate, then §S3
                if not xproj_granted(con, sender_proj):
                    raise ValueError(
                        f"cross-project sending not approved for project "
                        f"'{sender_proj}' — ask the Sandesh admin")
                _require_active_project(con, rp)
    recips = _expand_recipients(con, to, cc, from_addr, sender_proj)
    if not recips:
        raise ValueError("no recipients (after excluding the sender)")

    cur = con.execute(
        "INSERT INTO message (from_addr, subject, kind, in_reply_to) VALUES (?,?,?,?)",
        (from_addr, subject, kind, in_reply_to))
    mid = cur.lastrowid

    if body_text:
        msg_dir = os.path.abspath(os.path.join(store, MESSAGES_DIR))
        os.makedirs(msg_dir, exist_ok=True)
        full = os.path.join(msg_dir, f"msg-{mid}.md")          # FULL absolute body path
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(body_text)
        con.execute("UPDATE message SET body_path=? WHERE id=?", (full, mid))

    # FTS index entry (CR-SAN-027 §S2): rowid = message id; subject-only
    # messages index the subject with an empty body. Inside the same
    # transaction as the message row — committed (or rolled back) together.
    con.execute(
        "INSERT INTO message_fts (rowid, subject, body) VALUES (?,?,?)",
        (mid, subject, body_text or ""))

    con.executemany(
        "INSERT INTO message_recipient (message_id, recipient, role) VALUES (?,?,?)",
        [(mid, r, role) for r, role in recips])
    con.commit()
    # CR-SAN-057 §S3: report the committed record to its projects' boards. Imported here,
    # so sandesh_db holds no HTTP code; the reporter swallows every failure.
    from sandesh import report
    report.report_sent(con, mid, recips, _address_project)
    return mid


def reply(con, store, parent_id, from_addr, subject=None, body_text=None,
          reply_all=False, kind="reply", project=None):
    """Reply to message <parent_id>: `to` defaults to the parent's sender, subject to
    'Re: …', in_reply_to links the thread. `reply_all` cc's the parent's other
    recipients."""
    parent = con.execute("SELECT * FROM message WHERE id=?", (parent_id,)).fetchone()
    if parent is None:
        raise ValueError(f"no such message #{parent_id}")
    to = [parent["from_addr"]]
    cc = []
    if reply_all:
        cc = [r["recipient"] for r in con.execute(
            "SELECT recipient FROM message_recipient WHERE message_id=?", (parent_id,)).fetchall()
            if r["recipient"] not in (from_addr, parent["from_addr"])]
    if not subject:
        s = parent["subject"]
        subject = s if s.lower().startswith("re:") else f"Re: {s}"
    return send(con, store, from_addr, to, cc, subject, kind, body_text,
                in_reply_to=parent_id, project=project)


# --------------------------------------------------------------------------- #
# receiving

THREAD_HOLE_WARNING = "incomplete chain — message(s) removed (project tombstoned)"


def _tombstoned_projects(con):
    """The set of tombstoned project ids — the per-call read-filter set
    (CR-SAN-024 §S2 / DRIFT-3). Computed ONCE per read call; empty in the
    common no-tombstones case, which lets readers skip filtering entirely."""
    return {r["project_id"] for r in con.execute(
        "SELECT project_id FROM project WHERE state='tombstoned'")}


def _is_tombstoned_sender(con, addr, tombstoned):
    """True iff `addr`'s project is in the `tombstoned` set. Resolution via
    _address_project — the suffix fallback matters because a tombstoned
    project's address rows were purged (DRIFT-3)."""
    if not tombstoned:
        return False
    return _address_project(con, addr) in tombstoned


_TS_FULL_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
_TS_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _normalize_ts(value, end_of_day=False):
    """Normalize a since/until bound (CR-SAN-026 §S1): a full
    'YYYY-MM-DD HH:MM:SS' passes through; a date-only 'YYYY-MM-DD' stays as-is
    for a lower bound but extends to inclusive end-of-day ('… 23:59:59') when
    `end_of_day` (an until) — a lexicographic compare would otherwise exclude
    the entire named day. Anything else raises ValueError."""
    if _TS_FULL_RE.match(value):
        return value
    if _TS_DATE_RE.match(value):
        return f"{value} 23:59:59" if end_of_day else value
    raise ValueError(
        f"invalid timestamp {value!r} — expected 'YYYY-MM-DD' or "
        f"'YYYY-MM-DD HH:MM:SS'")


def inbox(con, recipient, unread_only=True, *, sender=None, sender_project=None,
          kind=None, since=None, until=None, subject_like=None):
    """The recipient's messages (to + cc), oldest first. Rows whose SENDER's
    project is tombstoned are hidden (CR-SAN-024 §S2) — filtered python-side
    against the per-call tombstoned set, BEFORE the optional filters; archived
    projects' traffic displays fully.

    Composable server-side filters (CR-SAN-026 §S1), None = no constraint:
    `sender` exact-matches from_addr; `sender_project` matches the sender's
    project (via the _address_project seam, python-side like the tombstone
    rule); `kind` exact-matches; `since`/`until` bound created_at inclusively
    (see _normalize_ts); `subject_like` is a case-insensitive literal
    substring (LIKE wildcards in the value are escaped)."""
    q = ("SELECT m.id, m.from_addr, m.subject, m.kind, m.in_reply_to, "
         "m.body_path, m.created_at, r.role, r.read_at "
         "FROM message m JOIN message_recipient r ON r.message_id = m.id "
         "WHERE r.recipient = ? ")
    params = [recipient]
    if unread_only:
        q += "AND r.read_at IS NULL "
    if sender is not None:
        q += "AND m.from_addr = ? "
        params.append(sender)
    if kind is not None:
        q += "AND m.kind = ? "
        params.append(kind)
    if since is not None:
        q += "AND m.created_at >= ? "
        params.append(_normalize_ts(since))
    if until is not None:
        q += "AND m.created_at <= ? "
        params.append(_normalize_ts(until, end_of_day=True))
    if subject_like is not None:
        q += "AND lower(m.subject) LIKE ? ESCAPE '\\' "
        literal = (subject_like.lower()
                   .replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_"))
        params.append(f"%{literal}%")
    q += "ORDER BY m.created_at, m.id"
    rows = con.execute(q, params).fetchall()
    tombstoned = _tombstoned_projects(con)
    if tombstoned:                        # hidden traffic never matches anything
        rows = [r for r in rows
                if not _is_tombstoned_sender(con, r["from_addr"], tombstoned)]
    if sender_project is not None:
        rows = [r for r in rows
                if _address_project(con, r["from_addr"]) == sender_project]
    return rows


def unread_to(con, recipient):
    """Ids of unread messages where `recipient` is a 'to' — the NOTIFY/wake filter
    (Cc is deliberately excluded: cc never wakes, it's swept up by fetch).
    Applies the §S2 tombstoned-sender filter — a watcher must not wake for
    invisible mail."""
    rows = con.execute(
        "SELECT m.id, m.from_addr "
        "FROM message m JOIN message_recipient r ON r.message_id = m.id "
        "WHERE r.recipient = ? AND r.role = 'to' AND r.read_at IS NULL ORDER BY m.id",
        (recipient,)).fetchall()
    tombstoned = _tombstoned_projects(con)
    if not tombstoned:
        return [r["id"] for r in rows]
    return [r["id"] for r in rows
            if not _is_tombstoned_sender(con, r["from_addr"], tombstoned)]


def mark_read(con, recipient, ids):
    con.executemany(
        "UPDATE message_recipient SET read_at = datetime('now') "
        "WHERE message_id = ? AND recipient = ? AND read_at IS NULL",
        [(i, recipient) for i in ids])
    con.commit()


def fetch(con, store, recipient, mark=True, *, sender=None, sender_project=None,
          kind=None, since=None, until=None, subject_like=None):
    """Consolidate this recipient's unread messages (to + cc) — bodies read from their
    FULL path, subject-only entries carry no body — and (default) mark them read.

    Rides the inbox filter params (CR-SAN-026 §S2): only the matching subset is
    rendered and (when `mark`) marked read — non-matching unread mail stays unread."""
    rows = inbox(con, recipient, unread_only=True, sender=sender,
                 sender_project=sender_project, kind=kind, since=since,
                 until=until, subject_like=subject_like)
    items = []
    projects_dir = os.path.dirname(os.path.normpath(store))
    for r in rows:
        body = None
        if r["body_path"]:
            body = read_body(message_body_path(con, projects_dir, r))   # the full path
        parent = None
        if r["in_reply_to"]:
            p = con.execute("SELECT subject FROM message WHERE id=?", (r["in_reply_to"],)).fetchone()
            parent = (r["in_reply_to"], p["subject"] if p else "?")
        items.append({
            "id": r["id"], "from": r["from_addr"], "subject": r["subject"],
            "role": r["role"], "kind": r["kind"], "created_at": r["created_at"],
            "in_reply_to": parent, "body": body,
        })
    if mark and items:
        mark_read(con, recipient, [it["id"] for it in items])
    return items


def thread(con, msg_id):
    """The reply chain from the root down to msg_id (ascending by id).

    Nodes whose SENDER's project is tombstoned are replaced by a synthetic
    warning entry `{"warning": THREAD_HOLE_WARNING}` (CR-SAN-024 §S2);
    consecutive hidden nodes collapse to ONE warning entry. A requested
    msg_id that is itself from a tombstoned project yields a chain of just
    the warning entry (non-empty — the row exists, its sender is invisible)."""
    chain, cur = [], con.execute("SELECT * FROM message WHERE id=?", (msg_id,)).fetchone()
    while cur is not None:
        chain.append(cur)
        cur = (con.execute("SELECT * FROM message WHERE id=?", (cur["in_reply_to"],)).fetchone()
               if cur["in_reply_to"] else None)
    chain.reverse()
    tombstoned = _tombstoned_projects(con)
    if not tombstoned:                    # hot path: no tombstones → raw chain
        return chain
    out = []
    for node in chain:
        if _is_tombstoned_sender(con, node["from_addr"], tombstoned):
            if not (out and isinstance(out[-1], dict) and "warning" in out[-1]):
                out.append({"warning": THREAD_HOLE_WARNING})
        else:
            out.append(node)
    return out


# --------------------------------------------------------------------------- #
# full-text search (CR-SAN-027 §S2/§S3)

def reindex(con):
    """Rebuild the whole `message_fts` index from the message rows + body files
    (CR-SAN-027 §S2). A missing/unreadable body file falls back to a
    subject-only entry (empty body). Idempotent — the index is wiped first, so
    a re-run yields the same rows. Returns the indexed count."""
    con.execute("DELETE FROM message_fts")
    projects_dir = os.path.join(root_dir(), "projects")
    rows = con.execute("SELECT id, from_addr, subject, body_path FROM message").fetchall()
    for r in rows:
        body = ""
        if r["body_path"]:
            path = message_body_path(con, projects_dir, r)
            try:
                with open(path, encoding="utf-8") as fh:
                    body = fh.read()
            except OSError:
                body = ""                     # missing/unreadable → subject-only
        con.execute(
            "INSERT INTO message_fts (rowid, subject, body) VALUES (?,?,?)",
            (r["id"], r["subject"], body))
    con.commit()
    return len(rows)


def search(con, recipient, query, *, limit=20, offset=0, sender_project=None):
    """FTS5 keyword search over the caller's OWN mail only — messages with a
    `message_recipient` row for `recipient` (to + cc, read or unread); never
    crosses inbox boundaries (CR-SAN-027 §S3). bm25-ranked, best match first;
    each hit carries the envelope fields + a `snippet()` highlight — matched
    terms wrapped in `[`…`]`, elisions rendered as `…` (the
    snippet(message_fts, -1, '[', ']', '…', 8) projection). Read-state
    is untouched.

    Lazy auto-reindex: an EMPTY index alongside a non-empty `message` table
    (pre-FTS history) triggers one `reindex` before querying — the result then
    carries `reindexed: True`; a merely sparse index never does. The
    tombstoned-sender hide and the `sender_project` filter compose python-side
    (like inbox), BEFORE pagination — `total` is the post-filter match count.
    A malformed FTS5 query raises ValueError carrying the sqlite message."""
    reindexed = False
    if (con.execute("SELECT count(*) FROM message_fts").fetchone()[0] == 0
            and con.execute("SELECT count(*) FROM message").fetchone()[0] > 0):
        reindex(con)
        reindexed = True
    q = ("SELECT m.id, m.from_addr, m.subject, m.kind, m.created_at, r.role, "
         "snippet(message_fts, -1, '[', ']', '…', 8) AS snip, "
         "bm25(message_fts) AS rank "
         "FROM message_fts "
         "JOIN message m ON m.id = message_fts.rowid "
         "JOIN message_recipient r ON r.message_id = m.id AND r.recipient = ? "
         "WHERE message_fts MATCH ? ORDER BY rank")
    try:
        rows = con.execute(q, (recipient, query)).fetchall()
    except sqlite3.OperationalError as exc:
        raise ValueError(f"invalid search query: {exc}") from exc
    tombstoned = _tombstoned_projects(con)
    if tombstoned:                        # hidden traffic never matches anything
        rows = [r for r in rows
                if not _is_tombstoned_sender(con, r["from_addr"], tombstoned)]
    if sender_project is not None:
        rows = [r for r in rows
                if _address_project(con, r["from_addr"]) == sender_project]
    total = len(rows)
    hits = [{
        "id": r["id"], "from": r["from_addr"], "subject": r["subject"],
        "kind": r["kind"], "created_at": r["created_at"], "role": r["role"],
        "snippet": r["snip"],
    } for r in rows[offset:offset + limit]]
    result = {"hits": hits, "total": total, "limit": limit, "offset": offset}
    if reindexed:
        result["reindexed"] = True
    return result


# --------------------------------------------------------------------------- #
# lock-contention resilience (CR-SAN-043)

def is_locked_error(exc):
    """True iff `exc` is a transient SQLITE_BUSY 'database is locked' error — the
    retryable contention signal, NOT a genuine OperationalError (e.g. 'no such table').
    CR-SAN-043."""
    return isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()


def _retry_locked(fn, *, attempts=LOCK_RETRY_ATTEMPTS, sleep=time.sleep):
    """Call ``fn()`` and return its value; on a transient 'database is locked' error,
    retry up to ``attempts`` total tries with jittered exponential backoff. A non-lock
    OperationalError ('no such table' …) or any non-OperationalError propagates
    immediately (no retry); the last locked error is re-raised once ``attempts`` are
    exhausted. ``sleep`` is injectable for tests. CR-SAN-043 — backstops PRAGMA
    busy_timeout for the rare lock that outlives it. The wrapped notifier writes are
    idempotent (upsert / heartbeat-stamp / delete-by-token), so retrying the whole
    execute+commit is safe."""
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            if not is_locked_error(exc) or attempt >= attempts:
                raise
            backoff = 0.05 * (2 ** (attempt - 1))            # 50ms, 100ms, 200ms, …
            sleep(backoff + random.uniform(0.0, backoff))    # full jitter


# --------------------------------------------------------------------------- #
# notifier liveness (per-session poller registry)

def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, TypeError, ValueError):
        return False
    except PermissionError:
        return True
    return True


def notifier_live(con, recipient):
    """The notifier row IF a poller is genuinely alive (fresh heartbeat + live pid),
    else None. Self-healing check that compensates for SIGKILL / crash."""
    r = con.execute("SELECT * FROM notifier WHERE recipient=?", (recipient,)).fetchone()
    if r is None:
        return None
    age = con.execute("SELECT (julianday('now') - julianday(?)) * 86400.0",
                      (r["heartbeat_at"],)).fetchone()[0]
    if age is not None and age > HEARTBEAT_STALE_SECS:
        return None
    if not _pid_alive(r["pid"]):
        return None
    return r


def notifier_acquire(con, recipient, pid, token, host):
    """(False, reason) if a notifier is already live for `recipient` (dedup);
    (True, 'acquired') after taking/refreshing the row otherwise."""
    live = notifier_live(con, recipient)
    if live is not None:
        return (False, f"another notifier already live for {recipient!r} (pid {live['pid']})")

    def _write():
        con.execute(
            "INSERT INTO notifier (recipient,pid,token,host,started_at,heartbeat_at,tombstone) "
            "VALUES (?,?,?,?,datetime('now'),datetime('now'),FALSE) "
            "ON CONFLICT(recipient) DO UPDATE SET pid=excluded.pid, token=excluded.token, "
            "host=excluded.host, started_at=datetime('now'), heartbeat_at=datetime('now'), "
            "tombstone=FALSE",
            (recipient, pid, token, host))
        con.commit()
    _retry_locked(_write)                          # CR-SAN-043: survive transient locks
    return (True, "acquired")


def notifier_heartbeat(con, recipient, token):
    def _write():
        con.execute("UPDATE notifier SET heartbeat_at=datetime('now') WHERE recipient=? AND token=?",
                    (recipient, token))
        con.commit()
    _retry_locked(_write)                          # CR-SAN-043: survive transient locks


def notifier_check(con, recipient, token):
    """Per-iteration state for the poller: 'ok' | 'tombstoned' | 'evicted'."""
    r = con.execute("SELECT token, tombstone FROM notifier WHERE recipient=?", (recipient,)).fetchone()
    if r is None or r["token"] != token:
        return "evicted"
    if r["tombstone"]:
        return "tombstoned"
    return "ok"


def notifier_release(con, recipient, token):
    """Remove my row on clean exit — only if it is still mine (never clobber a successor)."""
    def _write():
        con.execute("DELETE FROM notifier WHERE recipient=? AND token=?", (recipient, token))
        con.commit()
    _retry_locked(_write)                          # CR-SAN-043: survive transient locks


def notifier_tombstone(con, recipient):
    """Request a cooperative shutdown of `recipient`'s live notifier."""
    def _write():
        con.execute("UPDATE notifier SET tombstone=TRUE WHERE recipient=?", (recipient,))
        con.commit()
    _retry_locked(_write)                          # CR-SAN-043: survive transient locks


def notifier_reap_if_stale(con, recipient):
    """Force-remove a dead/stale notifier row (fallback when a tombstone is ignored)."""
    if notifier_live(con, recipient) is None:
        def _write():
            con.execute("DELETE FROM notifier WHERE recipient=?", (recipient,))
            con.commit()
        _retry_locked(_write)                      # CR-SAN-043: survive transient locks
        return True
    return False


def unregister_guards(con, recipient, requester, project=None):
    """The checks unregister() runs before touching anything — requester format
    (+ project match), Mainline-or-self, recipient in the requester's project.
    Raises ValueError/PermissionError; returns the requester's project."""
    orch_req, req_proj = validate_address(requester, project)
    if recipient != requester and orch_req != "Mainline":
        raise PermissionError("only Mainline may remove another participant")
    if _address_project(con, recipient) != req_proj:
        raise PermissionError(
            f"cannot unregister {recipient!r}: it is not in project {req_proj!r} "
            f"(cross-project removal is not allowed)")
    return req_proj


def unregister(con, recipient, requester, project=None, *, wait_secs=None):
    """Remove a participant. Auth: within a project, Mainline may remove anyone and
    anyone may remove self; a foreign project's address may NOT be removed.
    Live notifier → tombstone it, then wait up to `wait_secs` (default 2 poll
    intervals, CR-SAN-055 §S1) for it to go offline; still live after the wait →
    return ('tombstoned', pid), address left active. Otherwise reap stale,
    soft-delete, return ('unregistered', None)."""
    unregister_guards(con, recipient, requester, project)
    live = notifier_live(con, recipient)
    if live is not None:
        notifier_tombstone(con, recipient)
        if wait_secs is None:
            wait_secs = 2 * poll_interval()
        if _await_notifiers_offline(con, [recipient], wait_secs):
            return ("tombstoned", live["pid"])
    notifier_reap_if_stale(con, recipient)
    deactivate(con, recipient)
    return ("unregistered", None)


# project lifecycle (CR-SAN-024 §S1)

def poll_interval():
    """The watcher poll interval in seconds — $SANDESH_POLL_SECONDS, default 10
    (also the fallback for a non-numeric value), floor 3. Canonical home
    (CR-SAN-024 DRIFT-5): `notify` delegates here, and `archive()`'s bounded
    eviction wait defaults to 2 poll cycles."""
    raw = os.environ.get("SANDESH_POLL_SECONDS")
    try:
        val = int(raw) if raw else DEFAULT_POLL_SECS
    except ValueError:
        val = DEFAULT_POLL_SECS
    return max(val, POLL_FLOOR_SECS)


def _await_notifiers_offline(con, recipients, wait_secs):
    """Bounded wait (up to `wait_secs`) for each recipient's notifier to go offline
    (`notifier_live()` → None: released, stale, or pid gone). Returns the recipients
    still live when the wait ends (empty list = all offline). Shared by unregister()
    and _evict_project_notifiers() (CR-SAN-055 §S1)."""
    live = [a for a in recipients if notifier_live(con, a) is not None]
    if live:
        deadline = time.monotonic() + wait_secs
        while live and time.monotonic() < deadline:
            time.sleep(0.05)
            live = [a for a in live if notifier_live(con, a) is not None]
    return live


def _require_project_mainline(project_id, by, op="archive/unarchive"):
    """Authz guard for archive/unarchive (CR-SAN-024 §S3) and the report-board
    setting (CR-SAN-056 §S2): `by` must validate to ('Mainline', project_id) —
    format-based, honor-system (the `unregister` house pattern). Raises
    PermissionError naming the requirement and the operation `op`."""
    try:
        orch, proj = validate_address(by)
    except ValueError as exc:
        raise PermissionError(
            f"{op} of project '{project_id}' requires its own "
            f"Mainline ('Mainline - {project_id}'); got invalid address "
            f"{by!r}: {exc}") from exc
    if orch != "Mainline" or proj != project_id:
        raise PermissionError(
            f"only the project's own Mainline ('Mainline - {project_id}') may "
            f"{op} project '{project_id}'; got {by!r}")


def _evict_project_notifiers(con, project_id, *, force, wait_secs, op):
    """Cooperatively evict every live notifier of the project's addresses:
    notifier_tombstone → bounded wait of `wait_secs` (default 2 poll cycles) →
    notifier_reap_if_stale sweep. Raises RuntimeError (naming `op`) if a watcher
    stays live past the wait, unless `force`, which reaps the surviving row(s)
    anyway. Shared seam for archive() and tombstone_project()."""
    if wait_secs is None:
        wait_secs = 2 * poll_interval()
    addresses = [r["address"] for r in con.execute(
        "SELECT address FROM address WHERE project=?", (project_id,))]
    live = [a for a in addresses if notifier_live(con, a) is not None]
    for addr in live:
        notifier_tombstone(con, addr)
    _await_notifiers_offline(con, live, wait_secs)
    for addr in addresses:
        notifier_reap_if_stale(con, addr)
    still_live = [a for a in addresses if notifier_live(con, a) is not None]
    if still_live:
        if not force:
            raise RuntimeError(
                f"cannot {op} project '{project_id}': live notifier(s) for "
                f"{still_live} ignored the tombstone past the {wait_secs}s wait "
                f"— retry, or pass force=True to reap them anyway")
        for addr in still_live:
            con.execute("DELETE FROM notifier WHERE recipient=?", (addr,))
        con.commit()


def _has_any_address(con, project_id):
    """True when the project has ANY `address` row — active OR soft-deleted
    (no `active` filter; deliberately NOT `active_addresses()`, which filters
    `active=TRUE`). CR-SAN-045: a project whose only addresses were
    unregistered (soft-deleted) still HAS a reconstructable Mainline and must
    stay on the normal archive-authz path."""
    count = con.execute(
        "SELECT COUNT(*) FROM address WHERE project=?", (project_id,)
    ).fetchone()[0]
    return count > 0


def _archive_guards(con, project_id, by):
    """State + authz guards shared by archive() and archive_preview() — the
    dry-run raises exactly the same errors as the real operation."""
    state = project_state(con, project_id)
    if state is None:
        raise ValueError(f"unknown project '{project_id}'")
    if state != "active":
        raise AlreadyInState(f"project '{project_id}' is not active")
    # Escape hatch (CR-SAN-045): a zero-address project has no Mainline that
    # could ever satisfy the check; the super-admin may archive it so it can
    # enter the mandatory two-step. A grammar-valid 'Mainline - <id>' still
    # works too.
    stored_admin = admin_name(con)
    if not _has_any_address(con, project_id) and stored_admin is not None \
            and by == stored_admin:
        return
    _require_project_mainline(project_id, by)


def _unarchive_guards(con, project_id, by):
    """State + authz guards shared by unarchive() and unarchive_preview()."""
    state = project_state(con, project_id)
    if state is None:
        raise ValueError(f"unknown project '{project_id}'")
    if state != "archived":
        raise AlreadyInState(f"project '{project_id}' is not archived")
    _require_project_mainline(project_id, by)


def _tombstone_guards(con, project_id, by):
    """State + authz guards shared by tombstone_project() and
    tombstone_preview(): archived-only (the two-step), super-admin-only `by`.

    The state checks run BEFORE the super-admin authz check, so the
    unknown-project / active / already-tombstoned errors surface identically
    for admin and non-admin callers."""
    state = project_state(con, project_id)
    if state is None:
        raise ValueError(f"unknown project '{project_id}'")
    if state == "tombstoned":
        raise ValueError(f"project '{project_id}' is already tombstoned")
    if state == "active":
        raise ValueError(
            f"project '{project_id}' is active — archive it first")
    _require_admin(con, by, action="tombstone a project")


def _live_watchers(con, project_id):
    """The project's addresses whose notifier rows are genuinely live (fresh
    heartbeat + live pid) — the watchers an archive/tombstone would evict."""
    return [r["address"] for r in con.execute(
        "SELECT address FROM address WHERE project=?", (project_id,))
        if notifier_live(con, r["address"]) is not None]


def _internal_message_ids(con, project_id):
    """The internal-message id set (DRIFT-2 step 1), computed while the
    project's address rows still exist: internal = sender's project ==
    `project_id` AND no recipient row resolves to another project."""
    return [r["id"] for r in con.execute(
        "SELECT m.id FROM message m"
        "  JOIN address sa ON sa.address = m.from_addr"
        " WHERE sa.project = ?"
        "   AND NOT EXISTS ("
        "       SELECT 1 FROM message_recipient mr"
        "         JOIN address ra ON ra.address = mr.recipient"
        "        WHERE mr.message_id = m.id AND ra.project != ?)",
        (project_id, project_id))]


def archive(con, project_id, by, *, force=False, wait_secs=None):
    """Archive an active project (Mainline-only `by`): cooperatively evict every
    live notifier of its addresses (notifier_tombstone → bounded wait of
    `wait_secs`, default 2 poll cycles → notifier_reap_if_stale sweep), then set
    state='archived' + archived_at. Deletes NOTHING else. Refuses — state
    unchanged — if a watcher stays live past the wait, unless `force`, which
    reaps the surviving row(s) anyway."""
    _archive_guards(con, project_id, by)
    _evict_project_notifiers(
        con, project_id, force=force, wait_secs=wait_secs, op="archive")
    con.execute(
        "UPDATE project SET state='archived', archived_at=datetime('now') "
        "WHERE project_id=?", (project_id,))
    con.commit()


def _validate_report_board(board):
    """CR-SAN-056 §S2: `board` must be an absolute http(s) URL (scheme
    case-insensitive) with a host, optionally a port and a path — no query, no
    fragment, no user info, no whitespace or control character anywhere
    (CR-SAN-057 appends `/api/v2/messages` to it). Raises ValueError naming the
    broken requirement."""
    if board != board.strip():
        raise ValueError(
            "report board must not have leading or trailing whitespace")
    # Checked on the raw string: urlsplit silently strips tab, CR and LF.
    if any(ch.isspace() or unicodedata.category(ch) == "Cc" for ch in board):
        raise ValueError(
            "report board must not contain whitespace or control characters")
    try:
        parts = urllib.parse.urlsplit(board)
    except ValueError as exc:
        raise ValueError(f"report board is not a valid URL: {exc}") from exc
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError(
            "report board must be an absolute http or https URL "
            "(scheme case-insensitive)")
    if "@" in parts.netloc:
        raise ValueError("report board must not carry user info")
    if not parts.hostname:
        raise ValueError("report board must name a host")
    try:
        parts.port  # noqa: B018 — urlsplit validates the port lazily
    except ValueError as exc:
        raise ValueError(f"report board has an invalid port: {exc}") from exc
    if parts.query or "?" in board:
        raise ValueError("report board must not carry a query")
    if parts.fragment or "#" in board:
        raise ValueError("report board must not carry a fragment")


def set_report_board(con, project_id, by, board):
    """Store an active project's report board (CR-SAN-056 §S2; Mainline-only
    `by`). Returns 'already' when `board` equals the stored value, else stores
    it as given and returns 'set'. Every refusal leaves the setting unchanged."""
    _require_active_project(con, project_id)
    _require_project_mainline(project_id, by, op="set the report board of")
    _validate_report_board(board)
    if report_board(con, project_id) == board:
        return "already"
    con.execute("UPDATE project SET report_board=? WHERE project_id=?",
                (board, project_id))
    con.commit()
    return "set"


def clear_report_board(con, project_id, by):
    """Clear an active project's report board (CR-SAN-056 §S2; Mainline-only
    `by`). Returns 'absent' when none is stored, else clears it and returns
    'cleared'."""
    _require_active_project(con, project_id)
    _require_project_mainline(project_id, by, op="clear the report board of")
    if report_board(con, project_id) is None:
        return "absent"
    con.execute("UPDATE project SET report_board=NULL WHERE project_id=?",
                (project_id,))
    con.commit()
    return "cleared"


def report_board(con, project_id):
    """The project's stored report board, or None (CR-SAN-056 §S2) — for any
    caller, whatever the project's state. An unknown project raises
    require_known_project's ValueError."""
    require_known_project(con, project_id)
    row = con.execute("SELECT report_board FROM project WHERE project_id=?",
                      (project_id,)).fetchone()
    return row["report_board"]


def unarchive(con, project_id, by):
    """Reactivate an archived project (Mainline-only `by`): state='active',
    archived_at cleared. Grant columns are untouched (CR-SAN-024 DEC-E) — a
    grant set while active survives the archive→unarchive round-trip."""
    _unarchive_guards(con, project_id, by)
    con.execute(
        "UPDATE project SET state='active', archived_at=NULL WHERE project_id=?",
        (project_id,))
    con.commit()


def tombstone_project(con, project_id, by, *, force=False, wait_secs=None):
    """Tombstone an ARCHIVED project (super-admin-only `by` — CR-SAN-024 §S1):
    evict any live notifiers (the archive() seam, same `force` semantics), then
    purge in DRIFT-2 order within ONE transaction:
      1. compute the internal message-id set WHILE the address rows still exist
         (internal = sender's project == project_id AND no recipient resolves
         to another project),
      2. delete those messages' message_recipient rows, then the message rows
         (cross-project rows AND their recipient rows — including this
         project's recipient rows on surviving messages — SURVIVE: PRD D6),
      3. delete the project's notifier + address rows,
      4. delete the projects/<id>/ folder entirely (bodies — T1
         content-dies-with-origin),
      5. set state='tombstoned' + tombstoned_at (the permanent marker row —
         created_at and xproj_granted_* untouched).
    Refusals (state/authz) change nothing."""
    _tombstone_guards(con, project_id, by)

    _evict_project_notifiers(
        con, project_id, force=force, wait_secs=wait_secs, op="tombstone")

    # DRIFT-2 step 1: internal ids computed while address rows still exist.
    internal_ids = _internal_message_ids(con, project_id)
    # FTS text destruction (CR-SAN-027 §S2 / T1): every message SENT BY this
    # project — internal AND surviving cross-project ones — loses its index
    # text copy (the body files die with the folder; the index must not
    # retain the text). Computed by sender BEFORE the address-row purge
    # (DRIFT-2 ordering); messages the project merely RECEIVED keep their
    # index rows (the content belongs to the sender's project).
    sent_ids = [r["id"] for r in con.execute(
        "SELECT m.id FROM message m JOIN address sa ON sa.address = m.from_addr"
        " WHERE sa.project = ?", (project_id,))]
    if sent_ids:
        placeholders = ",".join("?" * len(sent_ids))
        con.execute(
            f"DELETE FROM message_fts WHERE rowid IN ({placeholders})",
            sent_ids)
    # Step 2: internal message_recipient rows, then internal message rows.
    if internal_ids:
        placeholders = ",".join("?" * len(internal_ids))
        con.execute(
            f"DELETE FROM message_recipient WHERE message_id IN ({placeholders})",
            internal_ids)
        con.execute(
            f"DELETE FROM message WHERE id IN ({placeholders})", internal_ids)
    # Step 3: notifier rows (resolved via address) THEN the address rows.
    con.execute(
        "DELETE FROM notifier WHERE recipient IN "
        "(SELECT address FROM address WHERE project=?)", (project_id,))
    con.execute("DELETE FROM address WHERE project=?", (project_id,))
    # Step 4: the whole body folder (a missing dir is fine — already gone).
    shutil.rmtree(store_dir(project_id), ignore_errors=True)
    # Step 5: the permanent marker.
    con.execute(
        "UPDATE project SET state='tombstoned', tombstoned_at=datetime('now') "
        "WHERE project_id=?", (project_id,))
    con.commit()


def archive_preview(con, project_id, by):
    """Dry-run report for archive() (CR-SAN-024 §S3): runs the SAME state +
    authz guards (errors still raise), then returns the list of live-watcher
    addresses an actual archive would evict. Writes nothing."""
    _archive_guards(con, project_id, by)
    return _live_watchers(con, project_id)


def unarchive_preview(con, project_id, by):
    """Dry-run for unarchive(): the same guards (errors still raise); a clean
    return means the project would become active. Writes nothing."""
    _unarchive_guards(con, project_id, by)


def tombstone_preview(con, project_id, by):
    """Dry-run report for tombstone_project() (CR-SAN-024 AC7): the same state
    + authz guards, then — WITHOUT writing — what an actual tombstone would
    destroy: internal message rows purged, body files deleted, and the
    cross-project messages whose bodies would be lost (their rows survive).
    Returns {'internal_messages', 'body_files', 'cross_project_messages'}."""
    _tombstone_guards(con, project_id, by)
    internal = len(_internal_message_ids(con, project_id))
    sent_total = con.execute(
        "SELECT COUNT(*) FROM message m JOIN address sa ON sa.address = m.from_addr"
        " WHERE sa.project = ?", (project_id,)).fetchone()[0]
    messages_dir = os.path.join(store_dir(project_id), "messages")
    body_files = len(os.listdir(messages_dir)) if os.path.isdir(messages_dir) else 0
    return {
        "internal_messages": internal,
        "body_files": body_files,
        "cross_project_messages": sent_total - internal,
    }


# one-time legacy-store consolidation (CR-SAN-022 §S3)

def _legacy_address_project(row, has_project_col):
    """The project for a legacy address row — its `project` column when present
    and populated, else derived from the address text exactly like the 0003
    backfill (the suffix after the FIRST ' - ')."""
    if has_project_col and row["project"]:
        return row["project"]
    addr = row["address"]
    return addr.split(" - ", 1)[1] if " - " in addr else None


def _consolidate_store(con, project_id, legacy_path):
    """Import one legacy per-project store into the global DB (one transaction),
    then rename it to `<legacy_path>.pre-global`. Returns the summary dict."""
    src = sqlite3.connect(legacy_path)
    src.row_factory = sqlite3.Row
    addresses_imported = messages_imported = 0
    try:
        addr_cols = {r["name"] for r in src.execute("PRAGMA table_info(address)")}
        has_project_col = "project" in addr_cols
        with con:                                   # one global-DB transaction per store
            # addresses — verbatim, skipping ones the global DB already has;
            # `project` populated from the column when present, else derived.
            for r in src.execute("SELECT * FROM address"):
                if con.execute("SELECT 1 FROM address WHERE address=?",
                               (r["address"],)).fetchone() is not None:
                    continue
                con.execute(
                    "INSERT INTO address (address, kind, display_name, active, "
                    "registered_at, registered_by, project) VALUES (?,?,?,?,?,?,?)",
                    (r["address"], r["kind"], r["display_name"], r["active"],
                     r["registered_at"], r["registered_by"],
                     _legacy_address_project(r, has_project_col)))
                addresses_imported += 1

            # messages — explicit columns (tolerates a legacy `status` column by
            # never selecting it); first pass inserts with in_reply_to NULL and
            # builds the old→new id map, second pass relinks via the map
            # (dangling refs stay NULL). body_path is absolute → files unmoved.
            id_map = {}
            rows = src.execute(
                "SELECT id, from_addr, subject, kind, in_reply_to, body_path, "
                "created_at FROM message ORDER BY id").fetchall()
            for r in rows:
                cur = con.execute(
                    "INSERT INTO message (from_addr, subject, kind, in_reply_to, "
                    "body_path, created_at) VALUES (?,?,?,NULL,?,?)",
                    (r["from_addr"], r["subject"], r["kind"],
                     r["body_path"], r["created_at"]))
                id_map[r["id"]] = cur.lastrowid
                messages_imported += 1
            for r in rows:
                if r["in_reply_to"] is None:
                    continue
                new_parent = id_map.get(r["in_reply_to"])
                if new_parent is not None:
                    con.execute("UPDATE message SET in_reply_to=? WHERE id=?",
                                (new_parent, id_map[r["id"]]))

            # recipients — remapped message_id; recipient/role/read_at verbatim.
            for r in src.execute(
                    "SELECT message_id, recipient, role, read_at FROM message_recipient"):
                new_mid = id_map.get(r["message_id"])
                if new_mid is None:                  # orphan row (no such message)
                    continue
                con.execute(
                    "INSERT INTO message_recipient (message_id, recipient, role, read_at) "
                    "VALUES (?,?,?,?)",
                    (new_mid, r["recipient"], r["role"], r["read_at"]))

            # notifier rows are deliberately NOT imported — watchers re-acquire.

            # enroll the project active if absent
            if project_state(con, project_id) is None:
                con.execute(
                    "INSERT INTO project (project_id, state) VALUES (?, 'active')",
                    (project_id,))
    finally:
        src.close()
    os.rename(legacy_path, legacy_path + ".pre-global")  # after the committed import
    return {"project_id": project_id,
            "messages_imported": messages_imported,
            "addresses_imported": addresses_imported}


def _probe_legacy_store(legacy_path):
    """Read-only probe of a candidate legacy store (CR-SAN-033).

    Returns None when the file is a real legacy store (its sqlite_master has
    an `address` table); otherwise a short skip reason — 'no address table'
    for a SQLite file lacking one, 'not a SQLite database' for corrupt /
    non-SQLite files. Never writes; the probe connection is closed on all
    paths."""
    try:
        src = sqlite3.connect(f"file:{legacy_path}?mode=ro", uri=True)
    except sqlite3.DatabaseError:
        return "not a SQLite database"
    try:
        row = src.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='address'"
        ).fetchone()
    except sqlite3.DatabaseError:
        return "not a SQLite database"
    finally:
        src.close()
    return None if row is not None else "no address table"


def consolidate():
    """One-time import of legacy per-project stores into the global DB.

    Scans <root_dir()>/projects/*/sandesh.db; for each legacy store: imports
    address rows (project populated), message rows with remapped ids (reply
    chains relinked, dangling in_reply_to → NULL, body_path verbatim — files
    unmoved), message_recipient rows with remapped message_id, enrolls the
    project 'active', then renames the legacy DB → sandesh.db.pre-global.
    A candidate that is not a real legacy store (no `address` table, corrupt,
    or not SQLite at all) is skipped — left untouched, no rename — and yields
    {'project_id', 'skipped': True, 'reason'} instead (CR-SAN-033); the scan
    continues. Idempotent: renamed stores are skipped on re-run; notifier rows
    are never imported. Returns a list of per-project summary dicts
    ({'project_id', 'messages_imported', 'addresses_imported'})."""
    projects_dir = os.path.join(root_dir(), "projects")
    summaries = []
    if not os.path.isdir(projects_dir):
        return summaries
    con = connect()
    try:
        for project_id in sorted(os.listdir(projects_dir)):
            legacy = os.path.join(projects_dir, project_id, DB_FILE)
            if not os.path.isfile(legacy):           # .pre-global-only dirs: no-op
                continue
            reason = _probe_legacy_store(legacy)
            if reason is not None:                   # non-store debris: skip, no rename
                summaries.append({"project_id": project_id,
                                  "skipped": True, "reason": reason})
                continue
            summaries.append(_consolidate_store(con, project_id, legacy))
    finally:
        con.close()
    return summaries
