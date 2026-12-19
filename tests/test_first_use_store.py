"""test_first_use_store.py — a new store is built once and recorded when it is created.

A store created on its first use (``connect()``, ``sandesh init``, ``sandesh migrate``)
must keep its data through its first migration: with the ``[migrate]`` extra installed
it is recorded at creation (every packaged migration marked applied, none run), and
without it the store stays unrecorded and is never replayed on later.

Covers (CR-SAN-061 §S1):
  AC1  — creation with [migrate]: connect() records every packaged migration with
         ``mark`` entries only; none pending; apply() then changes no row or column.
  AC2  — creation without [migrate]: no record; a second connect() works; ``sandesh
         init`` exits 0; with [migrate] back, apply() records the chain with ``mark``
         only and the data written before is unchanged.
  AC3  — an unrecorded first-use store with data, then migrate.status(), then
         connect(): every row and column value unchanged, no migration run.
  AC11 — every empty starting state (missing store, zero-byte file, a store holding
         only yoyo's tables), with and without [migrate], ends as a working store
         that takes the AC1 data; with [migrate] every migration is recorded
         (``mark`` only) and none is pending.

Every test runs against its own temp store (``TempStore`` sets ``XDG_DATA_HOME`` in
``os.environ``; every CLI subprocess gets it in its ``env=``). ``[migrate]`` is made
unimportable in-process by ``None`` entries in ``sys.modules`` (as
``tests/test_provision_automigrate.py`` does), and in a CLI subprocess by shadow
``yoyo`` / ``jsonschema`` packages, first on ``PYTHONPATH``, that raise ImportError.
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap
import tests._store_guard  # noqa: F401 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import contextlib
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from sandesh import migrate  # noqa: E402
from sandesh import sandesh_db as s  # noqa: E402
from tests._store_guard import TempStore, temp_root  # noqa: E402

_VENV_PYTHON = os.path.join(_REPO_ROOT, ".venv", "bin", "python")
_SUBPROCESS_PYTHON = _VENV_PYTHON if os.path.exists(_VENV_PYTHON) else sys.executable

_PACKAGED_MIGRATIONS_DIR = os.path.join(_REPO_ROOT, "sandesh", "migrations")

# The AC1 data's fixed values.
_ADMIN = "ops"
_BODY = "the AC1 body: kept through the first migration"
_SUBJECT = "first-use hello"
_ADDRESSES = ("Mainline - Alpha", "Track 1 - Alpha", "Mainline - Beta", "Mainline - Gamma")


def _packaged_ids():
    """The packaged migration ids, in chain order (forward files only)."""
    return sorted(
        f[: -len(".sql")]
        for f in os.listdir(_PACKAGED_MIGRATIONS_DIR)
        if f.endswith(".sql") and ".rollback." not in f
    )


def _mark_only_log():
    """The ``_yoyo_log`` of a store recorded without running anything: one ``mark``
    entry per packaged migration."""
    return sorted((mid, "mark") for mid in _packaged_ids())


@contextlib.contextmanager
def _without_migrate():
    """Make the [migrate] extra (yoyo + jsonschema) unimportable in this process.

    Every loaded ``yoyo*`` / ``jsonschema*`` module, and the two top-level names,
    is replaced by a ``None`` entry in ``sys.modules`` (an import of it raises
    ImportError); the real modules are restored on exit.
    """
    blocked_roots = ("yoyo", "jsonschema")
    saved = {
        name: mod for name, mod in sys.modules.items()
        if name.split(".")[0] in blocked_roots
    }
    names = set(saved) | set(blocked_roots)
    for name in names:
        sys.modules[name] = None  # type: ignore[assignment]
    try:
        yield
    finally:
        for name in names:
            if name in saved:
                sys.modules[name] = saved[name]
            else:
                sys.modules.pop(name, None)


def _table_names(db):
    raw = sqlite3.connect(db)
    try:
        return {r[0] for r in raw.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    finally:
        raw.close()


def _record(db):
    """``(recorded ids, log entries)`` of a store: the sorted ``_yoyo_migration``
    ids and the sorted ``(migration_id, operation)`` pairs of ``_yoyo_log`` — both
    empty when yoyo's tables do not exist."""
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


def _is_yoyo_or_sqlite(name):
    return name.startswith(("sqlite_", "_yoyo", "yoyo"))


def _snapshot(db):
    """Every row and column value of the store's Sandesh tables, plus the body files.

    Each table maps to ``(its column names, its rows)``: the rows are sqlite's own
    dump of them (``iterdump``), so every column value is compared. The FTS index
    is covered through its shadow tables. yoyo's and sqlite's own tables are not
    Sandesh data."""
    raw = sqlite3.connect(db)
    try:
        snap = {}
        for line in raw.iterdump():
            if not line.startswith('INSERT INTO "'):
                continue
            name = line[len('INSERT INTO "'):].split('"', 1)[0]
            if _is_yoyo_or_sqlite(name):
                continue
            snap.setdefault(name, []).append(line)
        for name in _table_names(db):
            if _is_yoyo_or_sqlite(name):
                continue
            cols = sorted(r[0] for r in raw.execute(
                "SELECT name FROM pragma_table_info(?)", (name,)))
            snap[name] = (cols, sorted(snap.get(name, [])))
        bodies = {}
        if "message" in snap:
            for (path,) in raw.execute(
                    "SELECT body_path FROM message WHERE body_path IS NOT NULL"):
                with open(path, encoding="utf-8") as fh:
                    bodies[path] = fh.read()
        snap["<body files>"] = bodies
        return snap
    finally:
        raw.close()


def _write_ac1_data():
    """Write the AC1 data: an active project with a cross-project grant, an
    archived project, addresses, a message with a body file, a read receipt and a
    registered admin. Returns the message id."""
    for project in ("Alpha", "Beta", "Gamma"):
        s.setup(project)
    con = s.connect()
    try:
        s.assign_admin(con, _ADMIN)
        s.register(con, "Mainline - Alpha", kind="mainline")
        s.register(con, "Track 1 - Alpha", kind="track")
        s.register(con, "Mainline - Beta", kind="mainline")
        s.register(con, "Mainline - Gamma", kind="mainline")
        s.grant_xproj(con, "Alpha", _ADMIN)
        mid = s.send(con, s.store_dir("Alpha"), "Mainline - Alpha",
                     to=["Mainline - Beta"], subject=_SUBJECT, body_text=_BODY)
        s.mark_read(con, "Mainline - Beta", [mid])
        s.archive(con, "Gamma", "Mainline - Gamma", wait_secs=0)
    finally:
        con.close()
    return mid


class _FirstUseStoreBase(TempStore, unittest.TestCase):
    """A temp store per test, the packaged migration chain in use."""

    def setUp(self):
        env_patch = unittest.mock.patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("SANDESH_MIGRATIONS_DIR", None)  # the packaged chain
        super().setUp()
        self.db = s.db_path()

    # --- the record ----------------------------------------------------------

    def assert_recorded_at_head_with_mark_only(self):
        """Every packaged migration recorded once, by ``mark`` only (none run),
        and ``migrate.status()`` shows none pending."""
        recorded, log = _record(self.db)
        self.assertEqual(
            recorded, _packaged_ids(),
            "every packaged migration must be recorded as applied in "
            f"_yoyo_migration, each once; got {recorded!r}")
        self.assertEqual(
            log, _mark_only_log(),
            "_yoyo_log must show one 'mark' entry per packaged migration and no "
            f"'apply' entry (no migration may run on a new store); got {log!r}")
        applied_ids, pending_ids = migrate.status()
        self.assertEqual(pending_ids, [], "no migration may be pending")
        self.assertEqual(applied_ids, _packaged_ids())

    # --- the AC1 data --------------------------------------------------------

    def assert_ac1_data_present(self, mid):
        """The AC1 data reads back with its exact values."""
        raw = sqlite3.connect(self.db)
        raw.row_factory = sqlite3.Row
        try:
            alpha = raw.execute(
                "SELECT state, xproj_granted_at, xproj_granted_by FROM project "
                "WHERE project_id='Alpha'").fetchone()
            self.assertEqual((alpha["state"], alpha["xproj_granted_by"]),
                             ("active", _ADMIN))
            self.assertIsNotNone(alpha["xproj_granted_at"])
            gamma = raw.execute(
                "SELECT state, archived_at FROM project WHERE project_id='Gamma'"
            ).fetchone()
            self.assertEqual(gamma["state"], "archived")
            self.assertIsNotNone(gamma["archived_at"])
            self.assertEqual(
                raw.execute("SELECT name FROM admin").fetchall()[0]["name"], _ADMIN)
            self.assertEqual(
                sorted(r["address"] for r in raw.execute("SELECT address FROM address")),
                sorted(_ADDRESSES))
            msg = raw.execute(
                "SELECT subject, body_path FROM message WHERE id=?", (mid,)).fetchone()
            self.assertEqual(msg["subject"], _SUBJECT)
            with open(msg["body_path"], encoding="utf-8") as fh:
                self.assertEqual(fh.read(), _BODY)
            receipts = raw.execute(
                "SELECT recipient, read_at FROM message_recipient WHERE message_id=?",
                (mid,)).fetchall()
            self.assertEqual([r["recipient"] for r in receipts], ["Mainline - Beta"])
            self.assertIsNotNone(receipts[0]["read_at"])
        finally:
            raw.close()

    def assert_grant_kept(self):
        """The cross-project grant survives: (granted, 'ops'), never (NULL, NULL)."""
        raw = sqlite3.connect(self.db)
        try:
            row = raw.execute(
                "SELECT xproj_granted_at IS NOT NULL, xproj_granted_by FROM project "
                "WHERE project_id='Alpha'").fetchone()
        finally:
            raw.close()
        self.assertEqual(
            row, (1, _ADMIN),
            "the cross-project grant must survive (granted, 'ops'); a replayed "
            f"0004-xproj-grant resets it to (NULL, NULL); got {row!r}")

    # --- starting states -----------------------------------------------------

    def make_zero_byte_store(self):
        os.makedirs(s.root_dir(), exist_ok=True)
        with open(self.db, "wb"):
            pass
        self.assertEqual(os.path.getsize(self.db), 0)

    def make_yoyo_only_store(self):
        """A store holding only yoyo's bookkeeping tables, built by yoyo itself
        (its lock table at backend open, the rest at its internal-schema upgrade)."""
        import yoyo
        os.makedirs(s.root_dir(), exist_ok=True)
        backend = yoyo.get_backend("sqlite:///" + self.db)
        try:
            backend.ensure_internal_schema_updated()
        finally:
            backend.connection.close()
        names = _table_names(self.db)
        self.assertIn("_yoyo_migration", names)
        self.assertEqual({n for n in names if not _is_yoyo_or_sqlite(n)}, set(),
                         "fixture: the store must hold only yoyo's tables")

    def connect_and_close(self):
        try:
            con = s.connect()
        except s.MigrationRequired as exc:
            self.fail(f"connect() on an empty store must build it, not raise "
                      f"MigrationRequired: {exc}")
        con.close()

    # --- CLI -----------------------------------------------------------------

    def _shadow_dir(self):
        """A dir whose ``yoyo`` and ``jsonschema`` packages raise ImportError."""
        shadow = tempfile.mkdtemp(prefix="sandesh-no-migrate-", dir=temp_root())
        self.addCleanup(shutil.rmtree, shadow, True)
        for pkg in ("yoyo", "jsonschema"):
            os.makedirs(os.path.join(shadow, pkg))
            with open(os.path.join(shadow, pkg, "__init__.py"), "w", encoding="utf-8") as fh:
                fh.write(f"raise ImportError('simulated: {pkg} ([migrate]) is not installed')\n")
        return shadow

    def run_cli(self, argv, *, without_migrate=False):
        env = dict(os.environ)
        env["XDG_DATA_HOME"] = self._tmp.name
        for var in ("SANDESH_MIGRATIONS_DIR", "SANDESH_ADMIN", "SANDESH_PROJECT"):
            env.pop(var, None)
        path = [_REPO_ROOT]
        if without_migrate:
            path.insert(0, self._shadow_dir())
        env["PYTHONPATH"] = os.pathsep.join(path)
        return subprocess.run(
            [_SUBPROCESS_PYTHON, "-m", "sandesh.cli", *argv],
            cwd=_REPO_ROOT, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120)

    def assert_cli_ok(self, proc, what):
        self.assertEqual(
            proc.returncode, 0,
            f"{what} must exit 0; rc={proc.returncode}, stdout={proc.stdout!r}, "
            f"stderr={proc.stderr!r}")
        self.assertNotIn("Traceback", proc.stderr)


# ---------------------------------------------------------------------------
# AC1 — creation with [migrate]
# ---------------------------------------------------------------------------

class StoreRecordedAtCreationWithMigrateTest(_FirstUseStoreBase):
    """AC1: connect() creates a missing store and records every packaged migration
    as applied, running none."""

    def test_connect_on_missing_store_records_every_packaged_migration_with_mark_only(self):
        self.assertFalse(os.path.exists(self.db))
        con = s.connect()
        con.close()

        recorded, log = _record(self.db)
        self.assertEqual(
            recorded, _packaged_ids(),
            "connect() on a missing store must record every packaged migration "
            f"as applied; got {recorded!r}")
        self.assertEqual(
            log, _mark_only_log(),
            f"_yoyo_log must show 'mark' entries only, one per migration; got {log!r}")

    def test_connect_on_missing_store_leaves_no_migration_pending(self):
        con = s.connect()
        con.close()

        applied_ids, pending_ids = migrate.status()
        self.assertEqual(pending_ids, [],
                         "a store created by connect() must show no pending migration")
        self.assertEqual(applied_ids, _packaged_ids())

    def test_apply_after_ac1_data_changes_no_row_or_column_value(self):
        con = s.connect()
        con.close()
        mid = _write_ac1_data()
        self.assert_ac1_data_present(mid)
        before = _snapshot(self.db)

        migrate.apply()

        self.assert_grant_kept()
        self.assertEqual(_snapshot(self.db), before,
                         "apply() on a store recorded at creation must change no "
                         "row and no column value")
        self.assert_recorded_at_head_with_mark_only()


# ---------------------------------------------------------------------------
# AC2 — creation without [migrate]
# ---------------------------------------------------------------------------

class StoreCreatedWithoutMigrateTest(_FirstUseStoreBase):
    """AC2: without [migrate] the new store has no record and works; with
    [migrate] back, apply() records the chain without running it."""

    def test_connect_without_migrate_leaves_new_store_unrecorded(self):
        with _without_migrate():
            con = s.connect()
            con.close()

        recorded, log = _record(self.db)
        self.assertEqual(recorded, [],
                         "a store created without [migrate] must have no record")
        self.assertEqual(log, [])
        self.assertIn("project", _table_names(self.db),
                      "connect() must still build the store's tables")

    def test_second_connect_without_migrate_raises_nothing_and_works(self):
        with _without_migrate():
            con = s.connect()
            con.close()
            try:
                con2 = s.connect()
            except s.MigrationRequired as exc:
                self.fail(f"a second connect() on a new unrecorded store must "
                          f"find it current: {exc}")
            try:
                s.setup("Alpha")
                row = con2.execute(
                    "SELECT state FROM project WHERE project_id='Alpha'").fetchone()
            finally:
                con2.close()
        self.assertEqual(row[0], "active")

    def test_init_without_migrate_on_new_store_exits_zero(self):
        with _without_migrate():
            con = s.connect()
            con.close()

        proc = self.run_cli(["init", "--yes"], without_migrate=True)

        self.assert_cli_ok(proc, "`sandesh init` without [migrate] on a new store")

    def test_apply_with_migrate_back_records_chain_with_mark_only_and_keeps_ac1_data(self):
        with _without_migrate():
            con = s.connect()
            con.close()
            mid = _write_ac1_data()
        self.assert_ac1_data_present(mid)
        before = _snapshot(self.db)

        migrate.apply()

        self.assert_grant_kept()
        self.assertEqual(_snapshot(self.db), before,
                         "apply() must place the unrecorded store at the head and "
                         "change no row or column value")
        self.assert_recorded_at_head_with_mark_only()


class FailedCreationRecordClosesConnectionTest(_FirstUseStoreBase):
    """connect() on a missing store: when recording the new store fails (a yoyo
    lock timeout, say), the error propagates and the store connection connect()
    opened is closed, not leaked."""

    def test_connect_reraises_a_failed_record_and_closes_its_connection(self):
        opened = []
        real_open = s._open_store

        def spy_open(*args, **kwargs):
            con = real_open(*args, **kwargs)
            opened.append(con)
            return con

        failure = RuntimeError("simulated: the yoyo lock timed out")
        with (unittest.mock.patch.object(s, "_open_store", side_effect=spy_open),
              unittest.mock.patch.object(s, "_record_created_store", side_effect=failure),
              self.assertRaises(RuntimeError) as caught):
            s.connect()

        self.assertIs(caught.exception, failure,
                      "connect() must re-raise the record's own error")
        self.assertEqual(len(opened), 1, "connect() opens the store once")
        with self.assertRaises(sqlite3.ProgrammingError,
                               msg="connect() must close its connection when the "
                                   "record fails"):
            opened[0].execute("SELECT 1")


# ---------------------------------------------------------------------------
# AC3 — the reported replay: status() leaves yoyo's tables empty, then connect()
# ---------------------------------------------------------------------------

class UnrecordedStoreAfterStatusTest(_FirstUseStoreBase):
    """AC3: an unrecorded first-use store with the AC1 data, then migrate.status(),
    then connect(): nothing is replayed."""

    def test_connect_after_status_on_unrecorded_store_keeps_every_row_and_runs_no_migration(self):
        with _without_migrate():
            con = s.connect()
            con.close()
            mid = _write_ac1_data()
        self.assert_ac1_data_present(mid)
        before = _snapshot(self.db)

        migrate.status()
        con = s.connect()
        con.close()

        self.assert_grant_kept()
        self.assertEqual(_snapshot(self.db), before,
                         "connect() after status() must change no row and no column "
                         "value of an unrecorded first-use store")
        _recorded, log = _record(self.db)
        self.assertEqual(
            {op for _mid, op in log} - {"mark"}, set(),
            f"_yoyo_log must show 'mark' entries only (no migration run); got {log!r}")


# ---------------------------------------------------------------------------
# AC11 — empty starting states, with and without [migrate]
# ---------------------------------------------------------------------------

class EmptyStartingStatesTest(_FirstUseStoreBase):
    """AC11: each empty starting state ends as a working store that takes the AC1
    data; with [migrate], every migration is recorded (mark only), none pending."""

    # missing store, then `sandesh init`

    def test_missing_store_then_init_with_migrate_records_chain_and_takes_ac1_data(self):
        proc = self.run_cli(["init", "--yes"])
        self.assert_cli_ok(proc, "`sandesh init` on a missing store")

        self.assert_recorded_at_head_with_mark_only()
        self.assert_ac1_data_present(_write_ac1_data())

    def test_missing_store_then_init_without_migrate_takes_ac1_data(self):
        proc = self.run_cli(["init", "--yes"], without_migrate=True)
        self.assert_cli_ok(proc, "`sandesh init` without [migrate] on a missing store")

        with _without_migrate():
            mid = _write_ac1_data()
        self.assert_ac1_data_present(mid)

    # missing store, then `sandesh migrate`

    def test_missing_store_then_migrate_command_records_chain_and_takes_ac1_data(self):
        proc = self.run_cli(["migrate"])
        self.assert_cli_ok(proc, "`sandesh migrate` on a missing store")

        self.assert_recorded_at_head_with_mark_only()
        self.assert_ac1_data_present(_write_ac1_data())

    # missing store, then migrate.status(), then connect()

    def test_missing_store_then_status_then_connect_with_migrate_records_chain_and_takes_ac1_data(self):
        migrate.status()
        self.connect_and_close()

        self.assert_recorded_at_head_with_mark_only()
        self.assert_ac1_data_present(_write_ac1_data())

    def test_missing_store_then_status_then_connect_without_migrate_takes_ac1_data(self):
        migrate.status()  # needs [migrate]: it is what leaves yoyo's empty tables
        with _without_migrate():
            self.connect_and_close()
            mid = _write_ac1_data()
        self.assert_ac1_data_present(mid)

    # a zero-byte sandesh.db, then connect()

    def test_zero_byte_store_then_connect_with_migrate_records_chain_and_takes_ac1_data(self):
        self.make_zero_byte_store()
        self.connect_and_close()

        self.assert_recorded_at_head_with_mark_only()
        self.assert_ac1_data_present(_write_ac1_data())

    def test_zero_byte_store_then_connect_without_migrate_takes_ac1_data(self):
        self.make_zero_byte_store()
        with _without_migrate():
            self.connect_and_close()
            mid = _write_ac1_data()
        self.assert_ac1_data_present(mid)

    # a store holding only yoyo's tables, then connect()

    def test_yoyo_only_store_then_connect_with_migrate_records_chain_and_takes_ac1_data(self):
        self.make_yoyo_only_store()
        self.connect_and_close()

        self.assert_recorded_at_head_with_mark_only()
        self.assert_ac1_data_present(_write_ac1_data())

    def test_yoyo_only_store_then_connect_without_migrate_takes_ac1_data(self):
        self.make_yoyo_only_store()
        with _without_migrate():
            self.connect_and_close()
            mid = _write_ac1_data()
        self.assert_ac1_data_present(mid)


if __name__ == "__main__":
    unittest.main(verbosity=2)
