"""test_store_shape_unknown.py — a store no migration step matches stops with StoreShapeUnknown.

An unrecorded, non-empty store is *unplaceable* when no step of the chain in use has
its shape, or a step fails on the in-memory scratch database the chain is replayed
on. Such a store makes ``connect()`` and ``migrate.apply()`` raise
``StoreShapeUnknown`` — with and without the ``[migrate]`` extra — and changes
nothing. The message names the store's path, says its shape matches no migration
step, points to ``sandesh migrate --check``, and never tells the user to install
``[migrate]``. The CLI prints it as one ``[sandesh]`` line and exits non-zero, with
no traceback.

Covers (CR-SAN-061 §S1 — "Placement", "An unplaceable store"):
  AC6 — two unplaceable stores, each unrecorded and holding data:
        * the head shape (the current ``_SCHEMA``) plus a ``project`` column no
          migration adds;
        * a store at ``0001``'s shape, with ``SANDESH_MIGRATIONS_DIR`` naming a custom
          chain (``0001-baseline.sql`` plus a step whose SQL fails on the scratch
          database). The store is not at the head shape, so it is placed (a store at
          ``_SCHEMA``'s shape is current and never placed).
        For each, with and without ``[migrate]``: ``connect()`` and ``apply()`` raise
        ``StoreShapeUnknown`` with the message above, and the store's shape, every
        row and its migration record are unchanged. A CLI subprocess (``sandesh
        --project Demo inbox --to "Mainline - Demo"``) on the first store exits
        non-zero with one ``[sandesh]`` line and no traceback.

Every fixture store is built with raw sqlite, so no Sandesh code touches it before the
call under test. Every test runs against its own temp store (``TempStore`` sets
``XDG_DATA_HOME`` in ``os.environ``; the CLI subprocess gets it in its ``env=``).
``[migrate]`` is made unimportable in-process by ``None`` entries in ``sys.modules``,
and in a CLI subprocess by shadow ``yoyo`` / ``jsonschema`` packages, first on
``PYTHONPATH``, that raise ImportError (as ``tests/test_first_use_store.py`` does).
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap
import tests._store_guard  # noqa: F401 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import contextlib
import io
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

# A second step for the custom chain: valid SQL that fails when run, since the
# table it alters exists at no step.
_FAILING_STEP_SQL = "ALTER TABLE no_such_table ADD COLUMN never TEXT;\n"

# Install advice the message must never carry (install_method_hint()'s forms).
_INSTALL_ADVICE = ("pip install", "pipx inject", "uv tool install", "install it with")


@contextlib.contextmanager
def _without_migrate():
    """Make the [migrate] extra (yoyo + jsonschema) unimportable in this process:
    every loaded ``yoyo*`` / ``jsonschema*`` module, and the two top-level names,
    is replaced by a ``None`` entry in ``sys.modules``; restored on exit."""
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


def _is_internal(name):
    return name.startswith(("sqlite_", "_yoyo", "yoyo"))


def _table_names(db):
    raw = sqlite3.connect(db)
    try:
        return {r[0] for r in raw.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    finally:
        raw.close()


def _record(db):
    """``(recorded ids, log entries)``: the sorted ``_yoyo_migration`` ids and the
    sorted ``(migration_id, operation)`` pairs of ``_yoyo_log`` — both empty when
    yoyo's tables do not exist."""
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


def _shape_and_rows(db):
    """The store's Sandesh schema objects (``sqlite_master`` rows: type, name,
    table, SQL) and every row of its Sandesh tables (sqlite's own ``iterdump`` of
    them, so every column value is compared). yoyo's and sqlite's own tables are
    excluded."""
    raw = sqlite3.connect(db)
    try:
        objects = sorted(
            tuple(r) for r in raw.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master").fetchall()
            if not _is_internal(r[1])
        )
        rows = sorted(
            line for line in raw.iterdump()
            if line.startswith('INSERT INTO "')
            and not _is_internal(line[len('INSERT INTO "'):].split('"', 1)[0])
        )
    finally:
        raw.close()
    return objects, rows


def _build_extra_column_store(db):
    """The head shape (the current ``_SCHEMA``) plus a ``project`` column no
    migration adds, unrecorded, holding a project, an address, a message, its
    recipient row and its FTS entry."""
    os.makedirs(os.path.dirname(db), exist_ok=True)
    raw = sqlite3.connect(db)
    try:
        raw.executescript(s._SCHEMA)
        raw.execute("ALTER TABLE project ADD COLUMN colour TEXT")
        raw.execute(
            "INSERT INTO project (project_id, state, created_at, colour) "
            "VALUES ('Demo', 'active', '2026-01-02 03:04:05', 'teal')")
        raw.execute(
            "INSERT INTO address (address, kind, active, registered_at, project) "
            "VALUES ('Mainline - Demo', 'mainline', 1, '2026-01-02 03:04:05', 'Demo')")
        raw.execute(
            "INSERT INTO message (id, from_addr, subject, kind, created_at) "
            "VALUES (7, 'Mainline - Demo', 'kept as it was', 'fyi', '2026-01-02 03:04:06')")
        raw.execute(
            "INSERT INTO message_recipient (message_id, recipient, role) "
            "VALUES (7, 'Mainline - Demo', 'to')")
        raw.execute("INSERT INTO message_fts (rowid, subject, body) "
                    "VALUES (7, 'kept as it was', '')")
        raw.commit()
    finally:
        raw.close()


def _build_baseline_store(db):
    """A store at ``0001``'s shape (``0001-baseline.sql`` run with raw sqlite),
    unrecorded, holding an address, a message and its recipient row."""
    os.makedirs(os.path.dirname(db), exist_ok=True)
    with open(os.path.join(_PACKAGED_MIGRATIONS_DIR, "0001-baseline.sql"),
              encoding="utf-8") as fh:
        baseline = fh.read()
    raw = sqlite3.connect(db)
    try:
        raw.executescript(baseline)
        raw.execute(
            "INSERT INTO address (address, kind, active, registered_at) "
            "VALUES ('Mainline - Demo', 'mainline', 1, '2026-01-02 03:04:05')")
        raw.execute(
            "INSERT INTO message (id, from_addr, subject, kind, status, created_at) "
            "VALUES (7, 'Mainline - Demo', 'kept as it was', 'fyi', 'open', "
            "'2026-01-02 03:04:06')")
        raw.execute(
            "INSERT INTO message_recipient (message_id, recipient, role) "
            "VALUES (7, 'Mainline - Demo', 'to')")
        raw.commit()
    finally:
        raw.close()


def _store_shape_unknown():
    """``sandesh_db.StoreShapeUnknown``, or None while it does not exist."""
    return getattr(s, "StoreShapeUnknown", None)


class _Cases:
    """Holds the abstract AC6 case class, so the loader does not run it on its own."""

    class UnplaceableStore(TempStore, unittest.TestCase):
        """The AC6 cases, run against the store ``build_store()`` makes. Each test
        gets its own temp store; ``SANDESH_MIGRATIONS_DIR`` is set by ``chain_dir()``
        (None: the packaged chain)."""

        def chain_dir(self) -> "str | None":
            return None

        def build_store(self, db):
            raise NotImplementedError

        def setUp(self):
            env_patch = unittest.mock.patch.dict(os.environ)
            env_patch.start()
            self.addCleanup(env_patch.stop)
            os.environ.pop("SANDESH_MIGRATIONS_DIR", None)
            super().setUp()
            chain = self.chain_dir()
            if chain is not None:
                os.environ["SANDESH_MIGRATIONS_DIR"] = chain
            self.db = s.db_path()
            self.build_store(self.db)
            self.assertEqual(_record(self.db), ([], []), "fixture: the store must be unrecorded")
            self.before = _shape_and_rows(self.db)
            self.assertTrue(self.before[1], "fixture: the store must hold rows")

        # --- helpers -------------------------------------------------------------

        def _call(self, fn, *, without_migrate):
            """Run ``fn`` (optionally with [migrate] unimportable); return
            ``(the exception it raised or None, what it wrote to stderr)``."""
            err = io.StringIO()
            raised = None
            ctx = _without_migrate() if without_migrate else contextlib.nullcontext()
            with ctx, contextlib.redirect_stderr(err):
                try:
                    result = fn()
                except KeyboardInterrupt:
                    raise
                except BaseException as exc:  # noqa: BLE001 — SystemExit included: the defect today
                    raised = exc
                else:
                    if isinstance(result, sqlite3.Connection):
                        result.close()
            return raised, err.getvalue()

        def assert_refused_with_store_shape_unknown(self, fn, what, *, without_migrate):
            raised, stderr = self._call(fn, without_migrate=without_migrate)
            shape_unknown = _store_shape_unknown()
            if shape_unknown is None:
                self.fail(f"{what}: sandesh.sandesh_db must define StoreShapeUnknown; "
                          f"today it raises {raised!r}")
            self.assertIsInstance(
                raised, shape_unknown,
                f"{what} on an unplaceable store must raise StoreShapeUnknown; "
                f"got {raised!r}")
            msg = str(raised)
            low = msg.lower()
            self.assertIn(self.db, msg, f"{what}: the message must name the store's path")
            self.assertIn("shape", low, f"{what}: the message must speak of the store's shape")
            self.assertIn("matches no", low,
                          f"{what}: the message must say the shape matches no step: {msg!r}")
            self.assertIn("migration step", low,
                          f"{what}: the message must say no migration step matches: {msg!r}")
            self.assertIn("sandesh migrate --check", msg,
                          f"{what}: the message must point to `sandesh migrate --check`")
            for text in (low, stderr.lower()):
                for advice in _INSTALL_ADVICE:
                    self.assertNotIn(advice, text,
                                     f"{what} must never tell the user to install [migrate]")
                self.assertFalse("[migrate]" in text and "install" in text,
                                 f"{what} must never tell the user to install [migrate]: "
                                 f"{text!r}")

        def assert_store_unchanged(self, fn, what, *, without_migrate):
            self._call(fn, without_migrate=without_migrate)
            objects, rows = _shape_and_rows(self.db)
            self.assertEqual(objects, self.before[0], f"{what}: the store's shape must not change")
            self.assertEqual(rows, self.before[1], f"{what}: no row may change")
            self.assertEqual(_record(self.db), ([], []),
                             f"{what}: nothing may be recorded or logged")

        # --- connect() -----------------------------------------------------------

        def test_connect_with_migrate_raises_store_shape_unknown_naming_path_and_migrate_check(self):
            self.assert_refused_with_store_shape_unknown(
                s.connect, "connect() with [migrate]", without_migrate=False)

        def test_connect_without_migrate_raises_store_shape_unknown_without_install_advice(self):
            self.assert_refused_with_store_shape_unknown(
                s.connect, "connect() without [migrate]", without_migrate=True)

        def test_connect_with_migrate_leaves_shape_rows_and_record_unchanged(self):
            self.assert_store_unchanged(s.connect, "connect() with [migrate]",
                                        without_migrate=False)

        def test_connect_without_migrate_leaves_shape_rows_and_record_unchanged(self):
            self.assert_store_unchanged(s.connect, "connect() without [migrate]",
                                        without_migrate=True)

        # --- migrate.apply() -----------------------------------------------------

        def test_apply_with_migrate_raises_store_shape_unknown_naming_path_and_migrate_check(self):
            self.assert_refused_with_store_shape_unknown(
                migrate.apply, "apply() with [migrate]", without_migrate=False)

        def test_apply_without_migrate_raises_store_shape_unknown_without_install_advice(self):
            self.assert_refused_with_store_shape_unknown(
                migrate.apply, "apply() without [migrate]", without_migrate=True)

        def test_apply_with_migrate_leaves_shape_rows_and_record_unchanged(self):
            self.assert_store_unchanged(migrate.apply, "apply() with [migrate]",
                                        without_migrate=False)

        def test_apply_without_migrate_leaves_shape_rows_and_record_unchanged(self):
            self.assert_store_unchanged(migrate.apply, "apply() without [migrate]",
                                        without_migrate=True)


class StoreWithExtraProjectColumnShapeUnknownTest(_Cases.UnplaceableStore):
    """The head shape plus a ``project`` column no migration adds: no step matches."""

    def build_store(self, db):
        _build_extra_column_store(db)


class StoreWithFailingCustomChainShapeUnknownTest(_Cases.UnplaceableStore):
    """A store at ``0001``'s shape, the chain in use a custom one whose second step
    fails on the scratch database."""

    def chain_dir(self) -> "str | None":
        chain = tempfile.mkdtemp(prefix="sandesh-failing-chain-", dir=temp_root())
        self.addCleanup(shutil.rmtree, chain, True)
        shutil.copy(os.path.join(_PACKAGED_MIGRATIONS_DIR, "0001-baseline.sql"), chain)
        with open(os.path.join(chain, "0002-alter-missing-table.sql"), "w",
                  encoding="utf-8") as fh:
            fh.write(_FAILING_STEP_SQL)
        return chain

    def build_store(self, db):
        _build_baseline_store(db)


class StoreShapeUnknownImportTest(unittest.TestCase):

    def test_store_shape_unknown_is_an_exception_importable_from_sandesh_db(self):
        from sandesh.sandesh_db import (  # noqa: PLC0415
            StoreShapeUnknown,  # pyright: ignore[reportAttributeAccessIssue]
        )
        self.assertTrue(issubclass(StoreShapeUnknown, Exception))


class UnplaceableStoreCliTest(TempStore, unittest.TestCase):
    """``sandesh --project Demo inbox --to "Mainline - Demo"`` on the extra-column
    store, in a subprocess."""

    def setUp(self):
        super().setUp()
        self.db = s.db_path()
        _build_extra_column_store(self.db)

    def _shadow_dir(self):
        """A dir whose ``yoyo`` and ``jsonschema`` packages raise ImportError."""
        shadow = tempfile.mkdtemp(prefix="sandesh-no-migrate-", dir=temp_root())
        self.addCleanup(shutil.rmtree, shadow, True)
        for pkg in ("yoyo", "jsonschema"):
            os.makedirs(os.path.join(shadow, pkg))
            with open(os.path.join(shadow, pkg, "__init__.py"), "w", encoding="utf-8") as fh:
                fh.write(f"raise ImportError('simulated: {pkg} ([migrate]) is not installed')\n")
        return shadow

    def run_inbox(self, *, without_migrate):
        env = dict(os.environ)
        env["XDG_DATA_HOME"] = self._tmp.name
        for var in ("SANDESH_MIGRATIONS_DIR", "SANDESH_ADMIN", "SANDESH_PROJECT",
                    "SANDESH_ADDRESS", "SANDESH_FORMAT"):
            env.pop(var, None)
        path = [_REPO_ROOT]
        if without_migrate:
            path.insert(0, self._shadow_dir())
        env["PYTHONPATH"] = os.pathsep.join(path)
        return subprocess.run(
            [_SUBPROCESS_PYTHON, "-m", "sandesh.cli",
             "--project", "Demo", "inbox", "--to", "Mainline - Demo"],
            cwd=_REPO_ROOT, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120)

    def assert_one_sandesh_line(self, proc, what):
        detail = f"rc={proc.returncode}, stdout={proc.stdout!r}, stderr={proc.stderr!r}"
        self.assertNotEqual(proc.returncode, 0, f"{what} must exit non-zero; {detail}")
        self.assertNotIn("Traceback", proc.stderr, f"{what}: no traceback; {detail}")
        lines = [ln for ln in proc.stderr.splitlines() if ln.startswith("[sandesh]")]
        self.assertEqual(len(lines), 1,
                         f"{what} must print exactly one [sandesh] line; {detail}")
        self.assertIn(self.db, proc.stderr,
                      f"{what}: the error must name the store's path; {detail}")
        self.assertIn("sandesh migrate --check", proc.stderr,
                      f"{what}: the error must point to `sandesh migrate --check`; {detail}")
        low = proc.stderr.lower()
        for advice in _INSTALL_ADVICE:
            self.assertNotIn(advice, low,
                             f"{what} must never tell the user to install [migrate]")

    def test_inbox_with_migrate_exits_non_zero_with_one_sandesh_line_no_traceback(self):
        self.assert_one_sandesh_line(self.run_inbox(without_migrate=False),
                                     "inbox with [migrate]")

    def test_inbox_without_migrate_exits_non_zero_with_one_sandesh_line_no_traceback(self):
        self.assert_one_sandesh_line(self.run_inbox(without_migrate=True),
                                     "inbox without [migrate]")


class UnplaceableStoreInitWithoutMigrateTest(TempStore, unittest.TestCase):
    """AC6: ``sandesh init`` without [migrate], in a subprocess, on the
    extra-column store refuses it as unplaceable — never as a behind store that
    installing [migrate] would heal — and leaves the store unchanged."""

    _shadow_dir = UnplaceableStoreCliTest._shadow_dir
    assert_one_sandesh_line = UnplaceableStoreCliTest.assert_one_sandesh_line

    def setUp(self):
        super().setUp()
        self.db = s.db_path()
        _build_extra_column_store(self.db)

    def run_init(self):
        env = dict(os.environ)
        env["XDG_DATA_HOME"] = self._tmp.name
        for var in ("SANDESH_MIGRATIONS_DIR", "SANDESH_ADMIN", "SANDESH_PROJECT",
                    "SANDESH_ADDRESS", "SANDESH_FORMAT"):
            env.pop(var, None)
        env["PYTHONPATH"] = os.pathsep.join([self._shadow_dir(), _REPO_ROOT])
        return subprocess.run(
            [_SUBPROCESS_PYTHON, "-m", "sandesh.cli", "init"],
            cwd=_REPO_ROOT, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120)

    def test_init_without_migrate_exits_non_zero_with_one_sandesh_line_no_install_advice(self):
        self.assert_one_sandesh_line(self.run_init(), "init without [migrate]")

    def test_init_without_migrate_leaves_shape_rows_and_record_unchanged(self):
        before = (_shape_and_rows(self.db), _record(self.db))
        self.run_init()
        self.assertEqual((_shape_and_rows(self.db), _record(self.db)), before,
                         "init without [migrate] must leave the unplaceable store unchanged")


if __name__ == "__main__":
    unittest.main()
