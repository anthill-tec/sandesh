"""test_migrate_closes.py — the migrate engine closes every yoyo connection it opens.

Every engine call that opens a yoyo backend (``migrate._backend()``) closes the
backend's SQLite connection before it returns, on every path: ``status()``,
``rollback()`` (with a migration to roll back and with none applied),
``check()`` (which calls ``status()``), and when a yoyo call inside ``status()``
raises — the error still propagates. ``apply()`` and ``record_created_store()``
already close theirs; they are pinned here so they keep doing so.

How: ``migrate._backend`` is wrapped by a spy that records every backend it
returns; after the call under test, each recorded backend's ``connection`` must
refuse a ``SELECT 1`` with ``sqlite3.ProgrammingError`` ("closed database").
Each test runs against its own temp store (``TempStore``).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap

# isort: off
import tests._store_guard  # noqa: F401 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
# isort: on

import contextlib
import io
import sqlite3
import unittest
from unittest import mock

from tests._store_guard import TempStore


class _BackendSpy:
    """Wraps ``migrate._backend``: calls the real one and records each backend it
    returns. ``on_open`` (optional) may alter a backend before the caller sees it."""

    def __init__(self, real_backend, on_open=None):
        self._real = real_backend
        self._on_open = on_open
        self.backends = []

    def __call__(self):
        backend = self._real()
        self.backends.append(backend)
        if self._on_open is not None:
            self._on_open(backend)
        return backend


class MigrateClosesConnectionsTest(TempStore, unittest.TestCase):
    """Every migrate engine call closes the yoyo backend connection it opened."""

    def setUp(self):
        super().setUp()
        # The packaged chain is the one under test; a stray override must not leak in.
        self._prev_migrations_dir = os.environ.pop("SANDESH_MIGRATIONS_DIR", None)
        self.addCleanup(self._restore_migrations_dir)
        from sandesh import migrate
        self.migrate = migrate

    def _restore_migrations_dir(self):
        if self._prev_migrations_dir is not None:
            os.environ["SANDESH_MIGRATIONS_DIR"] = self._prev_migrations_dir

    # -- helpers -----------------------------------------------------------

    def _spy(self, on_open=None):
        """Patch ``migrate._backend`` with a recording spy for the ``with`` body.
        Every recorded connection is closed at cleanup, so a RED failure leaks nothing."""
        spy = _BackendSpy(self.migrate._backend, on_open)

        def _close_recorded():
            for backend in spy.backends:
                with contextlib.suppress(Exception):  # already closed — nothing to do
                    backend.connection.close()

        self.addCleanup(_close_recorded)
        return spy, mock.patch.object(self.migrate, "_backend", new=spy)

    def _packaged_ids(self):
        """The packaged migration ids, in chain order (read without opening a backend)."""
        return [m.id for m in self.migrate._read_migrations()]

    def _status_unspied(self):
        """``status()`` outside any spy, its own backend closed here whatever it does."""
        spy, patch = self._spy()
        with patch:
            return self.migrate.status()

    def _assert_one_backend_closed(self, spy, call_name):
        self.assertEqual(
            len(spy.backends), 1,
            f"{call_name} must open exactly one yoyo backend through _backend(); "
            f"the spy recorded {len(spy.backends)}")
        con = spy.backends[0].connection
        self.assertIsInstance(con, sqlite3.Connection)
        with self.assertRaises(
                sqlite3.ProgrammingError,
                msg=f"{call_name} left its yoyo backend connection open") as ctx:
            con.execute("SELECT 1")
        self.assertIn("closed database", str(ctx.exception))

    # -- status() ----------------------------------------------------------

    def test_status_closes_backend_connection_after_reporting_fully_migrated_store(self):
        self.migrate.apply()
        ids = self._packaged_ids()
        self.assertGreaterEqual(len(ids), 2)

        spy, patch = self._spy()
        with patch:
            applied, pending = self.migrate.status()

        self.assertEqual(applied, ids)
        self.assertEqual(pending, [])
        self._assert_one_backend_closed(spy, "status()")

    def test_status_closes_backend_connection_when_yoyo_call_raises_and_error_propagates(self):
        from yoyo.exceptions import LockTimeout
        self.migrate.apply()
        injected = LockTimeout("injected: to_apply failed")

        def _make_to_apply_raise(backend):
            backend.to_apply = mock.Mock(side_effect=injected)

        spy, patch = self._spy(on_open=_make_to_apply_raise)
        with patch, self.assertRaises(LockTimeout) as ctx:
            self.migrate.status()

        self.assertIs(ctx.exception, injected)
        backend = spy.backends[0]
        self.assertEqual(backend.to_apply.call_count, 1,
                         "status() must reach the yoyo call that raises")
        self._assert_one_backend_closed(spy, "status() (yoyo error)")

    # -- rollback() --------------------------------------------------------

    def test_rollback_closes_backend_connection_after_rolling_back_one_migration(self):
        self.migrate.apply()
        ids = self._packaged_ids()

        spy, patch = self._spy()
        with patch:
            result = self.migrate.rollback()

        self.assertIsNone(result)
        # the rollback really happened: exactly the most recent step is pending again
        applied, pending = self._status_unspied()
        self.assertEqual(pending, [ids[-1]])
        self.assertEqual(applied, ids[:-1])
        self._assert_one_backend_closed(spy, "rollback() (one migration rolled back)")

    def test_rollback_closes_backend_connection_when_nothing_is_applied(self):
        # A fresh temp store: no migration recorded, so rollback() has nothing to undo.
        ids = self._packaged_ids()
        applied, pending = self._status_unspied()
        self.assertEqual(applied, [])
        self.assertEqual(pending, ids)

        spy, patch = self._spy()
        with patch:
            result = self.migrate.rollback()

        self.assertIsNone(result)
        applied, pending = self._status_unspied()
        self.assertEqual(applied, [])
        self.assertEqual(pending, ids)
        self._assert_one_backend_closed(spy, "rollback() (nothing applied)")

    # -- check() -----------------------------------------------------------

    def test_check_closes_backend_connection_on_fully_migrated_store(self):
        self.migrate.apply()

        spy, patch = self._spy()
        out, err = io.StringIO(), io.StringIO()
        with patch, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.migrate.check()

        self.assertEqual(code, 0)
        self.assertIn("OK: fully migrated", out.getvalue())
        self.assertNotIn("migrations pending", err.getvalue())
        self._assert_one_backend_closed(spy, "check() (fully migrated)")

    def test_check_closes_backend_connection_when_migrations_are_pending(self):
        self.migrate.apply()
        ids = self._packaged_ids()
        _rollback_spy, rollback_patch = self._spy()
        with rollback_patch:
            self.migrate.rollback()  # the most recent step is pending again

        spy, patch = self._spy()
        out, err = io.StringIO(), io.StringIO()
        with patch, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.migrate.check()

        self.assertEqual(code, 1)
        self.assertIn(f"migrations pending (run `sandesh migrate`): {ids[-1]}", err.getvalue())
        self._assert_one_backend_closed(spy, "check() (pending)")

    # -- apply() / record_created_store(): already close theirs ------------

    def test_apply_closes_backend_connection(self):
        ids = self._packaged_ids()

        spy, patch = self._spy()
        with patch:
            self.migrate.apply()

        self._assert_one_backend_closed(spy, "apply()")
        applied, pending = self._status_unspied()
        self.assertEqual(applied, ids)
        self.assertEqual(pending, [])

    def test_record_created_store_closes_backend_connection(self):
        from sandesh import sandesh_db
        ids = self._packaged_ids()
        db_path = sandesh_db.db_path()
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.assertTrue(sandesh_db.build_store(db_path))  # a freshly created, unrecorded store

        spy, patch = self._spy()
        with patch:
            self.migrate.record_created_store()

        self._assert_one_backend_closed(spy, "record_created_store()")
        applied, pending = self._status_unspied()
        self.assertEqual(applied, ids)
        self.assertEqual(pending, [])


if __name__ == "__main__":
    unittest.main()
