"""test_migration_0006.py — migration 0006 adds the project's report board (``project.report_board``).

Covers (CR-SAN-056 §S1, AC1):
  * a store at ``0005`` (recorded through ``0005``) holding an active project, an
    archived project and a cross-project grant migrates to ``0006`` through
    ``migrate.apply()``: every project row reads ``report_board IS NULL``; state,
    timestamps and grant columns are unchanged; ``_yoyo_log`` shows ``apply`` for
    ``0006``;
  * a first-use store (created by ``connect()``, recorded at creation by CR-SAN-061)
    with a board and a cross-project grant written into it keeps both through
    ``migrate.apply()`` — nothing is replayed;
  * rolling back ``0006`` removes the column and keeps every row and every other
    column (the grant columns and state included);
  * an unrecorded store at ``0005``'s shape (0.4.3's ``_SCHEMA``) is placed at
    ``0005`` and ``0006`` runs on it (``mark`` for ``0001``–``0005``, ``apply`` for
    ``0006``), every earlier column value kept;
  * a fresh store's ``project`` columns equal a migrated store's, and
    ``dump_schema()`` on a fully migrated store equals the committed
    ``sandesh/schema/current-schema.json``.

A store "recorded through 0005" is built with the standard library from the
packaged migration SQL up to ``0005``, then recorded by ``migrate.apply()`` run
against a migrations directory holding only ``0001``–``0005`` (placement marks
them, runs none); the packaged chain is then put back in use. Every test runs
against its own temp store (``TempStore`` sets ``XDG_DATA_HOME``).
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap  # noqa: E401, E702, I001
import tests._store_guard  # noqa: F401, I001 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import unittest.mock

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from sandesh import migrate  # noqa: E402
from sandesh import sandesh_db as s  # noqa: E402
from tests._migrate_helpers import rollback_until  # noqa: E402
from tests._store_guard import TempStore  # noqa: E402

_PACKAGED_MIGRATIONS_DIR = os.path.join(_REPO_ROOT, "sandesh", "migrations")
_SNAPSHOT_PATH = os.path.join(_REPO_ROOT, "sandesh", "schema", "current-schema.json")

_M0005 = "0005-message-fts"
_M0006 = "0006-project-report-board"

# The column 0006 adds, as ``PRAGMA table_info`` reads it: (name, type, notnull, dflt, pk).
_REPORT_BOARD_COLUMN = ("report_board", "TEXT", 0, None, 0)
_REPORT_BOARD_SNAPSHOT = {"type": "TEXT", "notnull": 0, "pk": 0, "default": None}

# 0.4.3's `_SCHEMA`, verbatim (`git show v0.4.3:sandesh/sandesh_db.py`) — a fixture,
# so this test keeps the released shape (0005's) when the current `_SCHEMA` moves on.
_SCHEMA_0_4_3 = """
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
    xproj_granted_by TEXT                               -- admin identity that granted it
);
CREATE TABLE IF NOT EXISTS admin (
    id          INTEGER PRIMARY KEY CHECK (id = 1),     -- single row, enforced
    name        TEXT NOT NULL,
    assigned_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE VIRTUAL TABLE IF NOT EXISTS message_fts USING fts5(subject, body);
"""

# The fixture data's fixed values (fixed timestamps, so every column value compares).
_ADMIN = "ops"
_BOARD = "http://localhost:3849"
_T_CREATED = "2026-01-01 09:00:00"
_T_GRANTED = "2026-01-02 10:00:00"
_T_ARCHIVED = "2026-01-03 11:00:00"

# (project_id, state, created_at, archived_at, tombstoned_at, xproj_granted_at, xproj_granted_by)
_PROJECT_ROWS = (
    ("Alpha", "active", _T_CREATED, None, None, _T_GRANTED, _ADMIN),
    ("Beta", "active", _T_CREATED, None, None, None, None),
    ("Gamma", "archived", _T_CREATED, _T_ARCHIVED, None, None, None),
)
_PROJECT_COLS = ("project_id", "state", "created_at", "archived_at", "tombstoned_at",
                 "xproj_granted_at", "xproj_granted_by")
_ADDRESSES = (
    ("Mainline - Alpha", "mainline", "Alpha"),
    ("Track 1 - Alpha", "track", "Alpha"),
    ("Mainline - Beta", "mainline", "Beta"),
    ("Mainline - Gamma", "mainline", "Gamma"),
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _packaged_ids():
    """The packaged migration ids, in chain order (forward files only)."""
    return sorted(
        f[: -len(".sql")]
        for f in os.listdir(_PACKAGED_MIGRATIONS_DIR)
        if f.endswith(".sql") and ".rollback." not in f
    )


def _ids_through(step_id):
    """The packaged ids up to and including ``step_id`` (by chain order)."""
    return [m for m in _packaged_ids() if m <= step_id]


def _is_internal(name):
    return name.startswith(("sqlite_", "_yoyo", "yoyo", "message_fts"))


def _table_names(db):
    raw = sqlite3.connect(db)
    try:
        return {r[0] for r in raw.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    finally:
        raw.close()


def _project_columns(db):
    """The ``project`` table's columns as a set of ``(name, type, notnull, dflt, pk)``."""
    raw = sqlite3.connect(db)
    try:
        return {tuple(r[1:6]) for r in raw.execute(
            "SELECT * FROM pragma_table_info('project')").fetchall()}
    finally:
        raw.close()


def _project_column_names(db):
    return {c[0] for c in _project_columns(db)}


# The Sandesh tables a store at 0005 or 0006 holds (the FTS index aside), each with
# a static read: no SQL is built from a name.
_TABLE_READS = {
    "address": "SELECT * FROM address",
    "admin": "SELECT * FROM admin",
    "message": "SELECT * FROM message",
    "message_recipient": "SELECT * FROM message_recipient",
    "notifier": "SELECT * FROM notifier",
    "project": "SELECT * FROM project",
}


def _data(db, drop=(), only=None):
    """Every row and column value of the store's Sandesh tables (FTS excluded),
    as ``{table: (sorted columns, sorted rows)}``; ``drop`` names
    ``(table, column)`` pairs left out of the read. ``only`` (the tables a
    previous ``_data`` returned) restricts the read to those tables, so a store a
    later migration widened is compared on the tables it held before. A table
    outside ``_TABLE_READS`` is reported by name, so an unexpected table still
    compares."""
    raw = sqlite3.connect(db)
    raw.row_factory = sqlite3.Row
    try:
        snap = {}
        for name in sorted(n for n in _table_names(db) if not _is_internal(n)):
            if only is not None and name not in only:
                continue
            if name not in _TABLE_READS:
                snap[name] = "<unexpected table>"
                continue
            cols = sorted(r[1] for r in raw.execute(
                "SELECT * FROM pragma_table_info(?)", (name,)).fetchall()
                if (name, r[1]) not in drop)
            rows = [tuple(row[c] for c in cols)
                    for row in raw.execute(_TABLE_READS[name]).fetchall()]
            snap[name] = (cols, sorted(rows, key=repr))
        return snap
    finally:
        raw.close()


def _record(db):
    """``(recorded ids, log entries)``: the sorted ``_yoyo_migration`` ids and the
    sorted ``(migration_id, operation)`` pairs of ``_yoyo_log``."""
    names = _table_names(db)
    raw = sqlite3.connect(db)
    try:
        recorded = sorted(
            r[0] for r in raw.execute("SELECT migration_id FROM _yoyo_migration")
        ) if "_yoyo_migration" in names else []
        log = sorted(
            (r[0], r[1]) for r in raw.execute(
                "SELECT migration_id, operation FROM _yoyo_log")
        ) if "_yoyo_log" in names else []
    finally:
        raw.close()
    return recorded, log


def _build_from_sql(db, script):
    """Run ``script`` on the store file at ``db`` with the standard library."""
    os.makedirs(os.path.dirname(db), exist_ok=True)
    raw = sqlite3.connect(db)
    try:
        raw.executescript(script)
        raw.commit()
    finally:
        raw.close()


def _build_at_step(db, step_id):
    """Build the store at ``step_id``'s shape from the packaged migration SQL, unrecorded."""
    for mid in _ids_through(step_id):
        with open(os.path.join(_PACKAGED_MIGRATIONS_DIR, mid + ".sql"), encoding="utf-8") as fh:
            _build_from_sql(db, fh.read())


def _write_fixture_data(db):
    """Write the AC1 data with raw sqlite into a store at 0005's shape: addresses,
    an active project with a cross-project grant, an active project without one,
    an archived project, and a registered admin."""
    raw = sqlite3.connect(db)
    try:
        for address, kind, project in _ADDRESSES:
            raw.execute(
                "INSERT INTO address (address, kind, display_name, active, registered_at, "
                "registered_by, project) VALUES (?, ?, NULL, 1, ?, ?, ?)",
                (address, kind, _T_CREATED, _ADMIN, project))
        for pid, state, created, archived, tombstoned, granted_at, granted_by in _PROJECT_ROWS:
            raw.execute(
                "INSERT INTO project (project_id, state, created_at, archived_at, "
                "tombstoned_at, xproj_granted_at, xproj_granted_by) VALUES (?,?,?,?,?,?,?)",
                (pid, state, created, archived, tombstoned, granted_at, granted_by))
        raw.execute("INSERT INTO admin (id, name, assigned_at) VALUES (1, ?, ?)",
                    (_ADMIN, _T_CREATED))
        raw.commit()
    finally:
        raw.close()


def _project_rows(db, cols=_PROJECT_COLS):
    """The ``project`` rows (ordered by id) as tuples of ``cols``. A column the table
    lacks fails loudly (``IndexError: No item with that key``), never reads as a value."""
    raw = sqlite3.connect(db)
    raw.row_factory = sqlite3.Row
    try:
        return [tuple(row[c] for c in cols) for row in raw.execute(
            "SELECT * FROM project ORDER BY project_id").fetchall()]
    finally:
        raw.close()


class _Migration0006Base(TempStore, unittest.TestCase):
    """A temp store per test, the packaged migration chain in use."""

    def setUp(self):
        env_patch = unittest.mock.patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("SANDESH_MIGRATIONS_DIR", None)  # the packaged chain
        super().setUp()
        self.db = s.db_path()
        self.assertTrue(self.db.startswith(self._tmp.name + os.sep),
                        "the store must live in this test's temp data home")

    def _record_through(self, step_id):
        """Record the (unrecorded) store as applied through ``step_id``, running
        nothing: ``migrate.apply()`` against a migrations directory holding only
        the packaged steps up to ``step_id`` places it there (``mark``)."""
        chain = tempfile.mkdtemp(prefix="chain-", dir=self._tmp.name)
        for mid in _ids_through(step_id):
            for suffix in (".sql", ".rollback.sql"):
                src = os.path.join(_PACKAGED_MIGRATIONS_DIR, mid + suffix)
                if os.path.exists(src):
                    shutil.copy(src, chain)
        with unittest.mock.patch.dict(os.environ, {"SANDESH_MIGRATIONS_DIR": chain}):
            migrate.apply()
        recorded, log = _record(self.db)
        self.assertEqual(recorded, _ids_through(step_id),
                         f"fixture must be recorded through {step_id}")
        self.assertEqual(log, sorted((m, "mark") for m in _ids_through(step_id)),
                         f"fixture must be marked through {step_id}, nothing run")

    def _build_recorded_0005_store(self):
        """A store at 0005: built at 0005's shape, holding the AC1 data, recorded
        through 0005."""
        _build_at_step(self.db, _M0005)
        _write_fixture_data(self.db)
        self._record_through(_M0005)
        self.assertNotIn("report_board", _project_column_names(self.db),
                         "a store at 0005 must have no report_board column")

    def assert_log_through_0005_then_applied(self, log, first_op, what):
        """``first_op`` for every step up to 0005, ``apply`` for every later step,
        ``0006`` among the applied ones."""
        ids = _packaged_ids()
        self.assertIn((_M0006, "apply"), log,
                      f"{what}: 0006 must run on the store (an 'apply' log entry); "
                      f"got {log!r}")
        self.assertNotIn((_M0006, "mark"), log,
                         f"{what}: 0006 must run, not be marked")
        expected = sorted([(m, first_op) for m in ids if m <= _M0005]
                          + [(m, "apply") for m in ids if m > _M0005])
        self.assertEqual(log, expected, f"{what}: unexpected migration log")


# ---------------------------------------------------------------------------
# AC1 — a store at 0005 migrates to 0006
# ---------------------------------------------------------------------------

class Migration0006RecordedStoreAt0005Test(_Migration0006Base):
    """AC1: a store recorded through 0005, holding an active project, an archived
    project and a cross-project grant, migrates to 0006 through ``migrate.apply()``."""

    def setUp(self):
        super().setUp()
        self._build_recorded_0005_store()

    def test_apply_adds_nullable_text_report_board_column_to_project(self):
        migrate.apply()

        self.assertIn(_REPORT_BOARD_COLUMN, _project_columns(self.db),
                      "0006 must add project.report_board as a nullable TEXT column "
                      "with no default")

    def test_apply_leaves_every_project_row_with_report_board_null(self):
        migrate.apply()

        self.assertIn("report_board", _project_column_names(self.db),
                      "0006 must have run (project.report_board present)")
        rows = _project_rows(self.db, ("project_id", "report_board"))
        self.assertEqual(rows, [("Alpha", None), ("Beta", None), ("Gamma", None)],
                         "every existing project must migrate to report_board NULL "
                         "(reporting off)")

    def test_apply_keeps_state_timestamps_and_grant_columns_of_every_project(self):
        migrate.apply()

        self.assertIn("report_board", _project_column_names(self.db),
                      "0006 must have run (project.report_board present)")
        self.assertEqual(_project_rows(self.db), list(_PROJECT_ROWS),
                         "state, timestamps and grant columns must be unchanged")

    def test_apply_keeps_every_other_table_and_value(self):
        before = _data(self.db)

        migrate.apply()

        self.assertIn("report_board", _project_column_names(self.db),
                      "0006 must have run (project.report_board present)")
        self.assertEqual(_data(self.db, drop={("project", "report_board")}, only=before),
                         before,
                         "0006 must keep every row and every earlier column value")

    def test_apply_logs_0006_as_applied_and_leaves_none_pending(self):
        migrate.apply()

        recorded, log = _record(self.db)
        self.assert_log_through_0005_then_applied(log, "mark", "a store recorded through 0005")
        self.assertEqual(recorded, _packaged_ids())
        applied, pending = migrate.status()
        self.assertIn(_M0006, applied)
        self.assertEqual(pending, [], "no migration may stay pending")


# ---------------------------------------------------------------------------
# AC1 — a first-use store keeps its board and grant through apply()
# ---------------------------------------------------------------------------

class Migration0006FirstUseStoreTest(_Migration0006Base):
    """AC1: a store created by ``connect()`` (recorded at creation, CR-SAN-061), with a
    board and a cross-project grant written into it, keeps both through
    ``migrate.apply()``; nothing is replayed."""

    def setUp(self):
        super().setUp()
        con = s.connect()
        try:
            cols = {r[1] for r in con.execute(
                "SELECT * FROM pragma_table_info('project')").fetchall()}
            self.assertIn("report_board", cols,
                          "a store created by connect() must have project.report_board")
            con.execute(
                "INSERT INTO project (project_id, state, created_at, xproj_granted_at, "
                "xproj_granted_by, report_board) VALUES ('Demo', 'active', ?, ?, ?, ?)",
                (_T_CREATED, _T_GRANTED, _ADMIN, _BOARD))
            con.commit()
        finally:
            con.close()

    def test_apply_keeps_board_and_grant_on_first_use_store(self):
        migrate.apply()

        self.assertEqual(
            _project_rows(self.db, ("project_id", "report_board", "xproj_granted_at",
                                    "xproj_granted_by")),
            [("Demo", _BOARD, _T_GRANTED, _ADMIN)],
            "apply() on a first-use store must keep its board and its grant")

    def test_apply_on_first_use_store_replays_no_migration(self):
        migrate.apply()

        recorded, log = _record(self.db)
        ids = _packaged_ids()
        self.assertIn(_M0006, ids, "0006 must be a packaged migration")
        self.assertEqual(recorded, ids)
        self.assertEqual(log, sorted((m, "mark") for m in ids),
                         "a store recorded at creation must have every migration "
                         "marked and none run")
        self.assertEqual(migrate.status()[1], [], "no migration may stay pending")


# ---------------------------------------------------------------------------
# AC1 — rolling back 0006
# ---------------------------------------------------------------------------

class Migration0006RollbackTest(_Migration0006Base):
    """AC1: rolling back 0006 removes ``project.report_board`` and keeps every row and
    every other column (the grant columns and state included)."""

    def setUp(self):
        super().setUp()
        self._build_recorded_0005_store()
        self.before = _data(self.db)
        migrate.apply()

    def _rollback_0006(self):
        applied, _pending = migrate.status()
        self.assertIn(_M0006, applied, "0006 must be applied before it is rolled back")
        raw = sqlite3.connect(self.db)
        try:
            raw.execute("UPDATE project SET report_board=? WHERE project_id='Alpha'",
                        (_BOARD,))
            raw.commit()
        finally:
            raw.close()
        rollback_until(_M0006, rollback_fn=migrate.rollback, status_fn=migrate.status)

    def test_rollback_removes_report_board_column(self):
        self._rollback_0006()

        self.assertNotIn("report_board", _project_column_names(self.db),
                         "rolling back 0006 must remove project.report_board")

    def test_rollback_keeps_every_row_and_every_other_column(self):
        self._rollback_0006()

        self.assertEqual(_project_rows(self.db), list(_PROJECT_ROWS),
                         "every project row, its state, timestamps and grant columns "
                         "must survive the rollback")
        self.assertEqual(_data(self.db), self.before,
                         "the rollback must restore 0005's tables, rows and values exactly")

    def test_rollback_restores_0005_project_columns_exactly(self):
        mem_db = os.path.join(self._tmp.name, "scratch-0005", "s.db")
        _build_at_step(mem_db, _M0005)

        self._rollback_0006()

        self.assertEqual(_project_columns(self.db), _project_columns(mem_db),
                         "after the rollback, project's columns (type, notnull, default, "
                         "pk) must equal 0005's")

    def test_rollback_keeps_state_check_constraint(self):
        self._rollback_0006()

        raw = sqlite3.connect(self.db)
        try:
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                raw.execute("INSERT INTO project (project_id, state) VALUES ('Bad', 'bogus')")
        finally:
            raw.close()
        self.assertIn("CHECK constraint failed", str(ctx.exception))

    def test_rollback_leaves_0006_pending_and_0005_applied(self):
        self._rollback_0006()

        applied, pending = migrate.status()
        self.assertIn(_M0006, pending)
        self.assertNotIn(_M0006, applied)
        self.assertEqual(applied, _ids_through(_M0005),
                         "rolling back 0006 must keep 0001–0005 applied")


# ---------------------------------------------------------------------------
# AC1 — an unrecorded store at 0005's shape (0.4.3's `_SCHEMA`)
# ---------------------------------------------------------------------------

class Migration0006UnrecordedReleasedStoreTest(_Migration0006Base):
    """AC1: an unrecorded store built from 0.4.3's ``_SCHEMA`` (0005's shape) is placed
    at 0005 and 0006 runs on it, every earlier column value kept."""

    def setUp(self):
        super().setUp()
        _build_from_sql(self.db, _SCHEMA_0_4_3)
        _write_fixture_data(self.db)
        self.assertEqual(_record(self.db), ([], []), "fixture must be unrecorded")

    def test_apply_marks_0001_to_0005_and_applies_0006(self):
        migrate.apply()

        recorded, log = _record(self.db)
        self.assert_log_through_0005_then_applied(log, "mark", "a store at 0.4.3's _SCHEMA")
        self.assertEqual(recorded, _packaged_ids())
        self.assertEqual(migrate.status()[1], [], "no migration may stay pending")

    def test_apply_on_released_store_adds_null_board_and_keeps_every_value(self):
        before = _data(self.db)

        migrate.apply()

        self.assertIn("report_board", _project_column_names(self.db),
                      "0006 must have run on the released store (project.report_board "
                      "present)")
        self.assertEqual(
            _project_rows(self.db, ("project_id", "report_board")),
            [("Alpha", None), ("Beta", None), ("Gamma", None)],
            "every project of the released store must read report_board NULL")
        self.assertEqual(_data(self.db, drop={("project", "report_board")}, only=before),
                         before,
                         "every earlier row and column value must be kept")


# ---------------------------------------------------------------------------
# AC1 — fresh/migrated parity and the committed snapshot
# ---------------------------------------------------------------------------

class Migration0006SchemaParityTest(_Migration0006Base):
    """AC1: a fresh store's ``project`` table and a migrated store's have the same
    columns, and ``dump_schema()`` on a fully migrated store equals the committed
    ``current-schema.json``."""

    def _migrated_store(self):
        """The store at 0005, migrated through 0006 by ``migrate.apply()``."""
        self._build_recorded_0005_store()
        migrate.apply()
        _recorded, log = _record(self.db)
        self.assertIn((_M0006, "apply"), log, "0006 must have run on the migrated store")

    def test_fresh_store_project_columns_equal_migrated_store_columns(self):
        self._migrated_store()
        migrated = _project_columns(self.db)

        fresh_home = tempfile.mkdtemp(prefix="fresh-", dir=self._tmp.name)
        os.environ["XDG_DATA_HOME"] = fresh_home
        fresh_db = s.db_path()
        self.assertTrue(fresh_db.startswith(fresh_home + os.sep))
        s.connect().close()
        fresh = _project_columns(fresh_db)

        self.assertIn(_REPORT_BOARD_COLUMN, fresh,
                      "a fresh store's project table must have report_board")
        self.assertEqual(fresh, migrated,
                         "a fresh store and a migrated store must have the same "
                         "project columns")

    def test_dump_schema_on_fully_migrated_store_equals_committed_snapshot(self):
        self._migrated_store()

        dumped = migrate.dump_schema()
        with open(_SNAPSHOT_PATH, encoding="utf-8") as fh:
            committed = json.load(fh)

        self.assertEqual(
            committed["tables"]["project"]["columns"].get("report_board"),
            _REPORT_BOARD_SNAPSHOT,
            "the committed snapshot must record project.report_board")
        self.assertEqual(dumped, committed,
                         "dump_schema() on a fully migrated store must equal the "
                         "committed current-schema.json")


if __name__ == "__main__":
    unittest.main()
