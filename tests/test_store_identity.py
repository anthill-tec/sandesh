"""test_store_identity.py — a store has a lasting identity (the ``store`` table, ``store_id``).

Covers (CR-SAN-057 §S1, AC1):
  * a store recorded through ``0006`` migrates to ``0007`` through ``migrate.apply()``:
    a ``store`` table holding exactly one row whose ``store_id`` is a canonical
    lowercase version-4 UUID; ``_yoyo_log`` shows ``apply`` for ``0007``;
  * the table is declared exactly
    ``CREATE TABLE store (id INTEGER PRIMARY KEY CHECK (id = 1), store_id TEXT NOT NULL)``
    on a migrated store and a fresh one alike, and a second row is refused;
  * a fresh store (``connect()``, ``build_store()``) has its one row at creation; the id
    is the same across two connections and across a separate process;
  * two processes creating the same fresh store at once leave exactly one row;
  * an unrecorded store at ``0006``'s shape is placed at ``0006`` and ``0007`` runs on
    it; an unrecorded store at the head shape is placed at the head and keeps its id;
  * rolling back ``0007`` removes the table and keeps every other row; applying it
    again writes a new id;
  * ``dump_schema()`` on a fully migrated store equals the committed
    ``current-schema.json``, which records ``store``.

A store "recorded through 0006" is built with the standard library from the packaged
migration SQL up to ``0006``, then recorded by ``migrate.apply()`` run against a
migrations directory holding only ``0001``–``0006`` (placement marks them, runs none);
the packaged chain is then put back in use. Every test runs against its own temp store
(``TempStore`` sets ``XDG_DATA_HOME``); child processes get the same temp
``XDG_DATA_HOME`` in their environment.
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap  # noqa: E401, E702, I001
import tests._store_guard  # noqa: F401, I001 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
import uuid

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from sandesh import migrate  # noqa: E402
from sandesh import sandesh_db as s  # noqa: E402
from tests._migrate_helpers import rollback_until  # noqa: E402
from tests._store_guard import TempStore, temp_root  # noqa: E402

_VENV_PYTHON = os.path.join(_REPO_ROOT, ".venv", "bin", "python")
_PYTHON = _VENV_PYTHON if os.path.exists(_VENV_PYTHON) else sys.executable
_PACKAGED_MIGRATIONS_DIR = os.path.join(_REPO_ROOT, "sandesh", "migrations")
_SNAPSHOT_PATH = os.path.join(_REPO_ROOT, "sandesh", "schema", "current-schema.json")

_M0006 = "0006-project-report-board"
_M0007 = "0007-store-identity"

# The declared shape §S1 fixes —
#   CREATE TABLE store (id INTEGER PRIMARY KEY CHECK (id = 1), store_id TEXT NOT NULL)
# — as ``PRAGMA table_info`` reads it: (cid, name, type, notnull, dflt_value, pk).
_STORE_TABLE_INFO = [
    (0, "id", "INTEGER", 0, None, 1),
    (1, "store_id", "TEXT", 1, None, 0),
]
# The same table in the §S3 snapshot structure ``dump_schema()`` writes.
_STORE_SNAPSHOT = {"columns": {
    "id": {"type": "INTEGER", "notnull": 0, "pk": 1, "default": None},
    "store_id": {"type": "TEXT", "notnull": 1, "pk": 0, "default": None},
}}

_SUBPROCESS_TIMEOUT_S = 90
_ROUNDS = 5                # fresh store per round; makes an interleaving likely
_READY_TIMEOUT_S = 60      # children importing sandesh + yoyo
_RUN_TIMEOUT_S = 90        # one racing call (yoyo's lock polls every 0.5 s)

# Fixed data written into the store at 0006's shape, so every value compares.
_T = "2026-01-01 09:00:00"
_BOARD = "http://localhost:3849"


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


def _table_names(db):
    raw = sqlite3.connect(db)
    try:
        return {r[0] for r in raw.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    finally:
        raw.close()


def _store_rows(db):
    """The ``store`` table's rows as ``(id, store_id)`` tuples, ordered by id."""
    raw = sqlite3.connect(db)
    try:
        return [tuple(r) for r in raw.execute(
            "SELECT id, store_id FROM store ORDER BY id").fetchall()]
    finally:
        raw.close()


def _store_table_info(db):
    raw = sqlite3.connect(db)
    try:
        return [tuple(r) for r in raw.execute("PRAGMA table_info('store')").fetchall()]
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
    """Write fixed rows with raw sqlite into a store at 0006's shape: two addresses,
    a project with a board and a grant, an admin, and a message with a recipient."""
    raw = sqlite3.connect(db)
    try:
        for address, kind in (("Mainline - Alpha", "mainline"), ("Track 1 - Alpha", "track")):
            raw.execute(
                "INSERT INTO address (address, kind, display_name, active, registered_at, "
                "registered_by, project) VALUES (?, ?, NULL, 1, ?, 'ops', 'Alpha')",
                (address, kind, _T))
        raw.execute(
            "INSERT INTO project (project_id, state, created_at, xproj_granted_at, "
            "xproj_granted_by, report_board) VALUES ('Alpha', 'active', ?, ?, 'ops', ?)",
            (_T, _T, _BOARD))
        raw.execute("INSERT INTO admin (id, name, assigned_at) VALUES (1, 'ops', ?)", (_T,))
        raw.execute(
            "INSERT INTO message (id, from_addr, subject, kind, created_at) "
            "VALUES (1, 'Mainline - Alpha', 'S', 'request', ?)", (_T,))
        raw.execute(
            "INSERT INTO message_recipient (message_id, recipient, role) "
            "VALUES (1, 'Track 1 - Alpha', 'to')")
        raw.commit()
    finally:
        raw.close()


# The Sandesh tables a store at 0006 holds (the FTS index aside), each with a static
# read: no SQL is built from a name.
_TABLE_READS = {
    "address": "SELECT * FROM address",
    "admin": "SELECT * FROM admin",
    "message": "SELECT * FROM message",
    "message_recipient": "SELECT * FROM message_recipient",
    "notifier": "SELECT * FROM notifier",
    "project": "SELECT * FROM project",
}


def _data(db, skip=()):
    """Every row and column value of the store's Sandesh tables (FTS, yoyo and the
    tables in ``skip`` excluded), as ``{table: (columns, sorted rows)}``. A table
    outside ``_TABLE_READS`` is reported by name, so an unexpected table still
    compares."""
    raw = sqlite3.connect(db)
    raw.row_factory = sqlite3.Row
    try:
        snap = {}
        for name in sorted(_table_names(db)):
            if name.startswith(("sqlite_", "_yoyo", "yoyo", "message_fts")) or name in skip:
                continue
            if name not in _TABLE_READS:
                snap[name] = "<unexpected table>"
                continue
            cols = [r[1] for r in raw.execute(
                "SELECT * FROM pragma_table_info(?)", (name,)).fetchall()]
            rows = [tuple(row[c] for c in cols)
                    for row in raw.execute(_TABLE_READS[name]).fetchall()]
            snap[name] = (cols, sorted(rows, key=repr))
        return snap
    finally:
        raw.close()


def _child_env(xdg):
    """The environment of a child process on the store under ``xdg``."""
    env = dict(os.environ)
    env["XDG_DATA_HOME"] = xdg
    env.pop("SANDESH_MIGRATIONS_DIR", None)     # the packaged chain is in use
    env["PYTHONPATH"] = _REPO_ROOT
    return env


# A separate process opening the store with ``connect()`` and printing its store rows
# as one ``RESULT {json}`` line.
_READER = r'''
import json
from sandesh import sandesh_db
con = sandesh_db.connect()
try:
    rows = [list(r) for r in con.execute("SELECT id, store_id FROM store ORDER BY id")]
finally:
    con.close()
print("RESULT " + json.dumps(rows), flush=True)
'''

# A racer. argv: go-file, ready-file. Imports first (so import time does not skew the
# start), reports ready, spins on the go file, then creates the store through
# ``connect()`` and prints the store rows its connection reads as one ``RESULT`` line.
_RACER = r'''
import json, os, sys, time, traceback
go, ready = sys.argv[1:3]
def report(result):
    print("RESULT " + json.dumps(result), flush=True)
try:
    from sandesh import sandesh_db, migrate
    import yoyo, jsonschema  # [migrate] present: creation records
except BaseException:
    report({"ok": False, "error": "import: " + traceback.format_exc()})
    sys.exit(0)
open(ready, "w").close()
deadline = time.monotonic() + 60
while not os.path.exists(go):
    if time.monotonic() > deadline:
        report({"ok": False, "error": "never started: no go file"})
        sys.exit(0)
try:
    con = sandesh_db.connect()
    try:
        rows = [list(r) for r in con.execute("SELECT id, store_id FROM store ORDER BY id")]
    finally:
        con.close()
    report({"ok": True, "rows": rows})
except BaseException:
    report({"ok": False, "error": traceback.format_exc()})
'''


class _StoreIdentityBase(TempStore, unittest.TestCase):
    """A temp store per test, the packaged migration chain in use."""

    maxDiff = None

    def setUp(self):
        env_patch = unittest.mock.patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("SANDESH_MIGRATIONS_DIR", None)  # the packaged chain
        super().setUp()
        self.db = s.db_path()
        self.assertTrue(self.db.startswith(self._tmp.name + os.sep),
                        "the store must live in this test's temp data home")

    # ---- fixtures --------------------------------------------------------- #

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

    def _build_recorded_0006_store(self):
        """A store at 0006: built at 0006's shape, holding fixed data, recorded
        through 0006, with no ``store`` table."""
        _build_at_step(self.db, _M0006)
        _write_fixture_data(self.db)
        self._record_through(_M0006)
        self.assertNotIn("store", _table_names(self.db),
                         "a store at 0006 must have no store table")

    # ---- assertions ------------------------------------------------------- #

    def assert_valid_store_id(self, store_id, what):
        """``store_id`` is a canonical lowercase 36-character version-4 UUID with the
        RFC 4122 variant (§S1)."""
        self.assertIsInstance(store_id, str, f"{what}: store_id must be TEXT")
        self.assertEqual(len(store_id), 36, f"{what}: store_id {store_id!r} must be "
                         "the 36-character canonical form")
        parsed = uuid.UUID(store_id)
        self.assertEqual(str(parsed), store_id,
                         f"{what}: store_id {store_id!r} must be the canonical "
                         "lowercase form (str(uuid.UUID(s)) == s)")
        self.assertEqual(parsed.version, 4, f"{what}: store_id {store_id!r} must be a "
                         "version-4 UUID")
        self.assertEqual(parsed.variant, uuid.RFC_4122,
                         f"{what}: store_id {store_id!r} must carry the RFC 4122 "
                         "variant (variant character in 89ab)")

    def one_store_id(self, db, what):
        """The store's one ``store`` row's id, after checking it is the only row and
        has ``id`` 1 and a valid ``store_id``."""
        self.assertIn("store", _table_names(db), f"{what}: the store must have a "
                      "store table")
        rows = _store_rows(db)
        self.assertEqual(len(rows), 1, f"{what}: the store table must hold exactly one "
                         f"row; got {rows!r}")
        self.assertEqual(rows[0][0], 1, f"{what}: the store row's id must be 1")
        self.assert_valid_store_id(rows[0][1], what)
        return rows[0][1]

    def read_in_subprocess(self):
        """Open the store with ``connect()`` in a separate process on this test's
        ``XDG_DATA_HOME`` and return the store rows it reads."""
        proc = subprocess.run(
            [_PYTHON, "-c", _READER], cwd=_REPO_ROOT, env=_child_env(self._tmp.name),
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=_SUBPROCESS_TIMEOUT_S)
        lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")]
        self.assertEqual(len(lines), 1,
                         f"the reader process printed no single RESULT line "
                         f"(exit {proc.returncode});\nstdout:\n{proc.stdout}\n"
                         f"stderr:\n{proc.stderr}")
        return [tuple(r) for r in json.loads(lines[0][len("RESULT "):])]


# ---------------------------------------------------------------------------
# AC1 — a store recorded through 0006 migrates to 0007
# ---------------------------------------------------------------------------

class StoreIdentityMigratedStoreTest(_StoreIdentityBase):
    """AC1: a store recorded through 0006 gains its one ``store`` row through
    ``migrate.apply()``, and keeps it."""

    def setUp(self):
        super().setUp()
        self._build_recorded_0006_store()

    def test_apply_adds_store_table_with_one_valid_v4_store_id(self):
        migrate.apply()

        self.one_store_id(self.db, "a store migrated from 0006")

    def test_apply_logs_0007_as_applied_and_leaves_none_pending(self):
        migrate.apply()

        recorded, log = _record(self.db)
        self.assertIn((_M0007, "apply"), log,
                      f"0007 must run on the store (an 'apply' log entry); got {log!r}")
        self.assertNotIn((_M0007, "mark"), log, "0007 must run, not be marked")
        self.assertEqual(recorded, _packaged_ids())
        applied, pending = migrate.status()
        self.assertIn(_M0007, applied)
        self.assertEqual(pending, [], "no migration may stay pending")

    def test_apply_keeps_every_other_table_and_value(self):
        before = _data(self.db)

        migrate.apply()

        self.assertIn("store", _table_names(self.db), "0007 must have run (store present)")
        self.assertEqual(_data(self.db, skip={"store"}), before,
                         "0007 must keep every other table, row and value")

    def test_migrated_store_id_is_the_same_across_connections_and_processes(self):
        migrate.apply()
        first = self.one_store_id(self.db, "a store migrated from 0006")

        for n in (1, 2):
            con = s.connect()
            try:
                rows = [tuple(r) for r in con.execute(
                    "SELECT id, store_id FROM store ORDER BY id").fetchall()]
            finally:
                con.close()
            self.assertEqual(rows, [(1, first)],
                             f"connection {n} must read the same one store row")
        self.assertEqual(self.read_in_subprocess(), [(1, first)],
                         "a separate process must read the same one store row")
        migrate.apply()
        self.assertEqual(_store_rows(self.db), [(1, first)],
                         "a second apply() must keep the store id unchanged")


# ---------------------------------------------------------------------------
# AC1 — the declared shape of the store table
# ---------------------------------------------------------------------------

class StoreIdentityTableShapeTest(_StoreIdentityBase):
    """§S1: ``0007`` and ``_SCHEMA`` declare exactly
    ``CREATE TABLE store (id INTEGER PRIMARY KEY CHECK (id = 1), store_id TEXT NOT NULL)``,
    so a migrated store and a fresh store hold the same single-row table."""

    def _migrated_db(self):
        self._build_recorded_0006_store()
        migrate.apply()
        return self.db

    def _fresh_db(self):
        s.connect().close()
        return self.db

    def assert_single_row_enforced(self, db, what):
        self.assertIn("store", _table_names(db), f"{what}: the store must have a "
                      "store table")
        raw = sqlite3.connect(db)
        try:
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                raw.execute("INSERT INTO store (id, store_id) VALUES (2, ?)",
                            (str(uuid.uuid4()),))
        finally:
            raw.close()
        self.assertIn("CHECK constraint failed", str(ctx.exception),
                      f"{what}: a second store row must be refused by the CHECK")
        self.assertEqual(len(_store_rows(db)), 1, f"{what}: the store table must still "
                         "hold exactly one row")

    def assert_store_id_not_null(self, db, what):
        self.assertIn("store", _table_names(db), f"{what}: the store must have a "
                      "store table")
        raw = sqlite3.connect(db)
        try:
            raw.execute("DELETE FROM store")
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                raw.execute("INSERT INTO store (id, store_id) VALUES (1, NULL)")
            raw.rollback()
        finally:
            raw.close()
        self.assertIn("NOT NULL constraint failed", str(ctx.exception),
                      f"{what}: a NULL store_id must be refused")

    def test_migrated_store_table_columns_are_exactly_id_and_store_id(self):
        db = self._migrated_db()

        self.assertEqual(_store_table_info(db), _STORE_TABLE_INFO,
                         "0007's store table must be (id INTEGER PRIMARY KEY, "
                         "store_id TEXT NOT NULL), nothing else")

    def test_fresh_store_table_columns_are_exactly_id_and_store_id(self):
        db = self._fresh_db()

        self.assertEqual(_store_table_info(db), _STORE_TABLE_INFO,
                         "_SCHEMA's store table must be (id INTEGER PRIMARY KEY, "
                         "store_id TEXT NOT NULL), nothing else")

    def test_migrated_store_refuses_a_second_row(self):
        db = self._migrated_db()

        self.assert_single_row_enforced(db, "a migrated store")

    def test_fresh_store_refuses_a_second_row(self):
        db = self._fresh_db()

        self.assert_single_row_enforced(db, "a fresh store")

    def test_migrated_store_refuses_a_null_store_id(self):
        db = self._migrated_db()

        self.assert_store_id_not_null(db, "a migrated store")

    def test_fresh_store_refuses_a_null_store_id(self):
        db = self._fresh_db()

        self.assert_store_id_not_null(db, "a fresh store")


# ---------------------------------------------------------------------------
# AC1 — a fresh store has its identity at creation
# ---------------------------------------------------------------------------

class StoreIdentityFreshStoreTest(_StoreIdentityBase):
    """AC1: a store built by the creation path (``connect()`` or ``build_store()``)
    has its one ``store`` row at creation, and the id lasts."""

    def test_connect_creates_store_with_one_valid_v4_store_id(self):
        s.connect().close()

        self.one_store_id(self.db, "a store created by connect()")

    def test_build_store_creates_store_with_one_valid_v4_store_id(self):
        self.assertTrue(s.build_store(), "fixture: build_store() must build the store")

        self.one_store_id(self.db, "a store created by build_store()")

    def test_store_id_is_the_same_across_two_connections(self):
        ids = []
        for _ in range(2):
            con = s.connect()
            self.assertIn("store", _table_names(self.db),
                          "a store created by connect() must have a store table")
            try:
                ids.append([tuple(r) for r in con.execute(
                    "SELECT id, store_id FROM store ORDER BY id").fetchall()])
            finally:
                con.close()

        self.assertEqual(len(ids[0]), 1, f"the first connection must read one store "
                         f"row; got {ids[0]!r}")
        self.assert_valid_store_id(ids[0][0][1], "a store created by connect()")
        self.assertEqual(ids[1], ids[0],
                         "a second connection must read the same store row")

    def test_store_id_is_the_same_across_a_process_restart(self):
        s.connect().close()
        first = self.one_store_id(self.db, "a store created by connect()")

        self.assertEqual(self.read_in_subprocess(), [(1, first)],
                         "a separate process must read the same one store row")
        self.assertEqual(self.read_in_subprocess(), [(1, first)],
                         "a second separate process must read the same one store row")

    def test_two_fresh_stores_get_different_ids(self):
        s.connect().close()
        first = self.one_store_id(self.db, "the first fresh store")

        other_home = tempfile.mkdtemp(prefix="other-", dir=self._tmp.name)
        os.environ["XDG_DATA_HOME"] = other_home
        other_db = s.db_path()
        self.assertTrue(other_db.startswith(other_home + os.sep))
        s.connect().close()
        second = self.one_store_id(other_db, "the second fresh store")

        self.assertNotEqual(second, first,
                            "each store must get its own generated id")


# ---------------------------------------------------------------------------
# AC1 — two processes creating a fresh store at once
# ---------------------------------------------------------------------------

class StoreIdentityConcurrentCreationTest(unittest.TestCase):
    """AC1: two real processes that create the same missing store through ``connect()``
    at the same moment leave exactly one ``store`` row, and both read that row.

    Why real processes: the guarantee is that ``_create_if_empty`` writes the row in
    the transaction that builds the schema, under SQLite's file locks across
    processes, which no in-process fake can stand in for. Each child gets the round's
    temp ``XDG_DATA_HOME`` in its environment; a hung child is killed and fails the
    test."""

    maxDiff = None

    def new_store_home(self):
        xdg = tempfile.mkdtemp(prefix="sandesh-identity-race-", dir=temp_root())
        self.addCleanup(shutil.rmtree, xdg, ignore_errors=True)
        return xdg

    def race(self, xdg, count=2):
        """Start ``count`` racers on the store under ``xdg``, release them together,
        and return each one's result dict."""
        env = _child_env(xdg)
        sync = tempfile.mkdtemp(prefix="sandesh-identity-sync-", dir=temp_root())
        self.addCleanup(shutil.rmtree, sync, ignore_errors=True)
        go = os.path.join(sync, "go")
        procs, readies = [], []
        for i in range(count):
            ready = os.path.join(sync, f"ready-{i}")
            readies.append(ready)
            procs.append(subprocess.Popen(
                [_PYTHON, "-c", _RACER, go, ready],
                cwd=_REPO_ROOT, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        try:
            deadline = time.monotonic() + _READY_TIMEOUT_S
            while not all(os.path.exists(r) for r in readies):
                if any(p.poll() is not None for p in procs) or time.monotonic() > deadline:
                    break
                time.sleep(0.005)
            open(go, "w").close()
            results = []
            for i, p in enumerate(procs):
                try:
                    out, err = p.communicate(timeout=_RUN_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    p.kill()
                    out, err = p.communicate()
                    self.fail(f"racer {i} hung past {_RUN_TIMEOUT_S}s; stderr:\n{err}")
                lines = [ln for ln in out.splitlines() if ln.startswith("RESULT ")]
                self.assertEqual(
                    len(lines), 1,
                    f"racer {i} printed no single RESULT line (exit {p.returncode});"
                    f"\nstdout:\n{out}\nstderr:\n{err}")
                results.append(json.loads(lines[0][len("RESULT "):]))
            return results
        finally:
            for p in procs:
                if p.poll() is None:
                    p.kill()
                    p.communicate()

    def test_two_concurrent_creators_leave_exactly_one_store_row(self):
        for round_no in range(_ROUNDS):
            with self.subTest(round=round_no):
                xdg = self.new_store_home()
                results = self.race(xdg)
                db = os.path.join(xdg, "sandesh", "sandesh.db")
                self.assertIn("store", _table_names(db),
                              f"round {round_no}: the store must have a store table")
                for i, result in enumerate(results):
                    self.assertTrue(result.get("ok"),
                                    f"round {round_no}: racer {i} failed:\n"
                                    f"{result.get('error')}")
                rows = _store_rows(db)
                self.assertEqual(len(rows), 1,
                                 f"round {round_no}: exactly one store row; got {rows!r}")
                store_id = rows[0][1]
                parsed = uuid.UUID(store_id)
                self.assertEqual(str(parsed), store_id)
                self.assertEqual(parsed.version, 4)
                for i, result in enumerate(results):
                    self.assertEqual(result["rows"], [[1, store_id]],
                                     f"round {round_no}: racer {i} must read the one "
                                     "store row")


# ---------------------------------------------------------------------------
# AC1 — unrecorded stores are placed and get (or keep) their id
# ---------------------------------------------------------------------------

class StoreIdentityUnrecordedStoreTest(_StoreIdentityBase):
    """§S1, CR-SAN-061's standing rule: an unrecorded store at 0006's shape is placed
    at 0006 and 0007 runs on it; an unrecorded store at the head shape is placed at
    the head (0007 marked, not run) and keeps the id written at its creation."""

    def test_unrecorded_0006_store_marks_0001_to_0006_and_applies_0007(self):
        _build_at_step(self.db, _M0006)
        _write_fixture_data(self.db)
        self.assertEqual(_record(self.db), ([], []), "fixture must be unrecorded")

        migrate.apply()

        recorded, log = _record(self.db)
        ids = _packaged_ids()
        self.assertIn(_M0007, ids, "0007 must be a packaged migration")
        expected = sorted([(m, "mark") for m in ids if m <= _M0006]
                          + [(m, "apply") for m in ids if m > _M0006])
        self.assertEqual(log, expected,
                         "an unrecorded store at 0006's shape must be marked through "
                         "0006 and have 0007 applied")
        self.assertEqual(recorded, ids)
        self.assertEqual(migrate.status()[1], [], "no migration may stay pending")

    def test_unrecorded_0006_store_gets_one_valid_v4_store_id(self):
        _build_at_step(self.db, _M0006)
        _write_fixture_data(self.db)
        before = _data(self.db)

        migrate.apply()

        self.one_store_id(self.db, "an unrecorded store at 0006's shape, migrated")
        self.assertEqual(_data(self.db, skip={"store"}), before,
                         "0007 must keep every other table, row and value")

    def test_unrecorded_head_store_is_current_and_keeps_its_id(self):
        self.assertTrue(s.build_store(), "fixture: build_store() must build the store")
        self.assertEqual(_record(self.db), ([], []),
                         "fixture: a store built by build_store() is unrecorded")
        created = self.one_store_id(self.db, "a store created by build_store()")

        migrate.apply()

        recorded, log = _record(self.db)
        ids = _packaged_ids()
        self.assertIn(_M0007, ids, "0007 must be a packaged migration")
        self.assertEqual(log, sorted((m, "mark") for m in ids),
                         "an unrecorded store at the head shape must be placed at the "
                         "head: every step marked, none run")
        self.assertEqual(recorded, ids)
        self.assertEqual(migrate.status()[1], [], "no migration may stay pending")
        self.assertEqual(_store_rows(self.db), [(1, created)],
                         "placement must keep the id written at creation")


# ---------------------------------------------------------------------------
# AC1 — rolling back 0007
# ---------------------------------------------------------------------------

class StoreIdentityRollbackTest(_StoreIdentityBase):
    """AC1, §S1: rolling back 0007 drops the ``store`` table and keeps every other
    table's rows; applying 0007 again writes a new id."""

    def setUp(self):
        super().setUp()
        self._build_recorded_0006_store()
        self.before = _data(self.db)
        migrate.apply()

    def _rollback_0007(self):
        applied, _pending = migrate.status()
        self.assertIn(_M0007, applied, "0007 must be applied before it is rolled back")
        rollback_until(_M0007, rollback_fn=migrate.rollback, status_fn=migrate.status)

    def test_rollback_removes_store_table(self):
        self._rollback_0007()

        self.assertNotIn("store", _table_names(self.db),
                         "rolling back 0007 must drop the store table")

    def test_rollback_keeps_every_other_table_and_row(self):
        self._rollback_0007()

        self.assertEqual(_data(self.db), self.before,
                         "the rollback must keep every other table, row and value")

    def test_rollback_leaves_0007_pending_and_0006_applied(self):
        self._rollback_0007()

        applied, pending = migrate.status()
        self.assertIn(_M0007, pending, "0007 must be pending after its rollback")
        self.assertNotIn(_M0007, applied, "0007 must not stay applied after its rollback")
        self.assertEqual(applied, _ids_through(_M0006),
                         "rolling back 0007 must keep 0001–0006 applied")

    def test_reapplying_0007_writes_a_new_valid_store_id(self):
        old = self.one_store_id(self.db, "the store before the rollback")
        self._rollback_0007()

        migrate.apply()

        new = self.one_store_id(self.db, "the store after 0007 is applied again")
        self.assertNotEqual(new, old, "applying 0007 again must write a new store id")


# ---------------------------------------------------------------------------
# AC1 — the committed schema snapshot
# ---------------------------------------------------------------------------

class StoreIdentitySchemaSnapshotTest(_StoreIdentityBase):
    """§S1: ``dump_schema()`` on a fully migrated store equals the committed
    ``current-schema.json``, regenerated so it records ``store``."""

    def test_dump_schema_on_fully_migrated_store_equals_committed_snapshot(self):
        self._build_recorded_0006_store()
        migrate.apply()
        self.assertIn((_M0007, "apply"), _record(self.db)[1],
                      "0007 must have run on the migrated store")

        dumped = migrate.dump_schema()
        with open(_SNAPSHOT_PATH, encoding="utf-8") as fh:
            committed = json.load(fh)

        self.assertEqual(dumped["tables"].get("store"), _STORE_SNAPSHOT,
                         "dump_schema() must report the store table")
        self.assertEqual(committed["tables"].get("store"), _STORE_SNAPSHOT,
                         "the committed snapshot must record the store table")
        self.assertEqual(dumped, committed,
                         "dump_schema() on a fully migrated store must equal the "
                         "committed current-schema.json")


if __name__ == "__main__":
    unittest.main()
