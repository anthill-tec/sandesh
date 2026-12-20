"""test_notify_closes.py — the notify watcher releases its row and closes its connection on every return.

``notify.run()``'s ``watch()`` opens one ``sandesh_db.connect()`` connection. When it
returns — on the wake, timeout, dedup and not-registered paths, and when a signal
handler's ``sys.exit`` unwinds it — the connection is closed, and on the paths that
acquired the notifier row the row is released first (token-guarded), so the address
reads not listening as soon as ``run()`` returns, without waiting for ``atexit``.
The ``atexit`` hook stays as a safety net that never touches a closed connection and
never clobbers a successor's row. Return codes and envelopes are unchanged.

How:
- In process, ``notify.sdb.connect`` is wrapped by a spy that records every connection it
  returns; ``atexit.register`` and ``signal.signal`` are captured, never installed. After
  ``run()`` returns, each recorded connection must refuse ``SELECT 1`` with
  ``sqlite3.ProgrammingError`` ("closed database"), and ``addressbook`` is read on a fresh
  connection.
- A real ``python -m sandesh.cli --format toon --project P notify --to A`` process, run with
  ``PYTHONWARNINGS=default`` and a temp ``XDG_DATA_HOME``, wakes or is sent ``SIGTERM``; it
  prints one envelope, leaves the address not listening and writes no ``ResourceWarning``.
- A scoped proxy for the suite-wide criterion: ``tests.test_migrate`` and
  ``tests.test_axi_notify`` run in a ``python -m unittest`` subprocess with
  ``PYTHONWARNINGS=default`` and print no ``ResourceWarning: unclosed database``.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap

# isort: off
import tests._store_guard  # noqa: F401 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
# isort: on

import contextlib
import io
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from sandesh import _toon, notify
from sandesh import sandesh_db as sdb
from tests._store_guard import TempStore

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_VENV_PYTHON = os.path.join(_REPO_ROOT, ".venv", "bin", "python")
_SUBPROCESS_PYTHON = _VENV_PYTHON if os.path.exists(_VENV_PYTHON) else sys.executable

_UNCLOSED_DB = "ResourceWarning: unclosed database"


def _subprocess_env(tmp_xdg, extra=None):
    """The env for a spawned process: a temp store, the repo importable, warnings on."""
    env = {**os.environ}
    env["XDG_DATA_HOME"] = tmp_xdg
    env["PYTHONPATH"] = _REPO_ROOT
    env["PYTHONWARNINGS"] = "default"
    if extra:
        env.update(extra)
    return env


def _warning_lines(text, needle="ResourceWarning"):
    """Each line naming ``needle`` (unittest's progress dots stripped), with the indented
    lines after it (the source line), for a failure message."""
    lines = text.splitlines()
    found = []
    for i, line in enumerate(lines):
        if needle not in line:
            continue
        block = [line.lstrip(".")]
        for follow in lines[i + 1:i + 16]:
            if not follow.startswith((" ", "Object allocated at")):
                break
            block.append(follow)
        found.append("\n".join(block))
    return found


class _ConnectSpy:
    """Wraps ``sandesh_db.connect``: calls the real one and records each connection it returns."""

    def __init__(self, real_connect):
        self._real = real_connect
        self.connections = []

    def __call__(self, *args, **kwargs):
        con = self._real(*args, **kwargs)
        self.connections.append(con)
        return con


class NotifyReleasesAndClosesInProcessTest(TempStore, unittest.TestCase):
    """In process, every return of ``notify.run()`` leaves its connection closed and its row released."""

    PROJ = "Demo"
    ADDR = "Track 1 - Demo"
    SENDER = "Mainline - Demo"
    UNREGISTERED = "Track 2 - Demo"

    def setUp(self):
        super().setUp()
        self._prev_poll = os.environ.pop("SANDESH_POLL_SECONDS", None)
        self.addCleanup(self._restore_poll)
        sdb.setup(self.PROJ)
        con = self.connect()
        sdb.register(con, self.ADDR, kind="track", project=self.PROJ)
        sdb.register(con, self.SENDER, kind="mainline", project=self.PROJ)
        self.atexit_hooks = []
        self.signal_handlers = {}

    def _restore_poll(self):
        if self._prev_poll is not None:
            os.environ["SANDESH_POLL_SECONDS"] = self._prev_poll

    # -- helpers -----------------------------------------------------------

    def _run(self, address, timeout, sdb_overrides=None):
        """``notify.run(PROJ, address, timeout, fmt="toon")`` with ``sdb.connect`` spied and
        ``atexit.register`` / ``signal.signal`` captured. Returns (rc, stdout, stderr, spy);
        ``rc`` is the ``SystemExit`` code when the run unwinds by ``sys.exit``."""
        spy = _ConnectSpy(sdb.connect)

        def _close_recorded():
            for con in spy.connections:
                with contextlib.suppress(Exception):  # already closed — nothing to do
                    con.close()

        self.addCleanup(_close_recorded)
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                notify.atexit, "register", lambda fn, *a, **k: self.atexit_hooks.append((fn, a, k))))
            stack.enter_context(mock.patch.object(
                notify.atexit, "unregister", self._atexit_unregister))
            stack.enter_context(mock.patch.object(
                notify.signal, "signal", lambda signum, handler: self.signal_handlers.__setitem__(signum, handler)))
            stack.enter_context(mock.patch.object(notify.sdb, "connect", spy))
            for name, value in (sdb_overrides or {}).items():
                stack.enter_context(mock.patch.object(notify.sdb, name, value))
            stack.enter_context(redirect_stdout(out_buf))
            stack.enter_context(redirect_stderr(err_buf))
            try:
                rc = notify.run(self.PROJ, address, timeout, fmt="toon")
            except SystemExit as exc:
                rc = exc.code
        return rc, out_buf.getvalue(), err_buf.getvalue(), spy

    def _decode_one_envelope(self, out):
        self.assertEqual(out.count("axi:"), 1, f"exactly one envelope; got out={out!r}")
        return _toon.decode(out)["axi"]

    def _atexit_unregister(self, fn):
        """Mirror ``atexit.unregister``: drop every captured registration of ``fn``."""
        self.atexit_hooks[:] = [h for h in self.atexit_hooks if h[0] != fn]

    def _assert_one_connection_closed(self, spy, path):
        self.assertEqual(
            len(spy.connections), 1,
            f"notify.run() ({path}) must open exactly one connection through sdb.connect(); "
            f"the spy recorded {len(spy.connections)}")
        con = spy.connections[0]
        self.assertIsInstance(con, sqlite3.Connection)
        with self.assertRaises(
                sqlite3.ProgrammingError,
                msg=f"notify.run() ({path}) returned with its watcher connection still open") as ctx:
            con.execute("SELECT 1")
        self.assertIn("closed database", str(ctx.exception))

    def _listening(self, address):
        rows = [r for r in sdb.addressbook(self.connect(), self.PROJ) if r["address"] == address]
        self.assertEqual(len(rows), 1, f"addressbook must list {address!r} once; got {rows!r}")
        return rows[0]["listening"]

    def _notifier_rows(self, address):
        return [tuple(r) for r in self.connect().execute(
            "SELECT recipient, token FROM notifier WHERE recipient=?", (address,)).fetchall()]

    def _assert_released(self, address, path):
        self.assertIs(
            self._listening(address), False,
            f"after notify.run() returns ({path}) the address must read not listening — "
            f"released by watch(), not by atexit (atexit is captured, never run here)")
        self.assertEqual(self._notifier_rows(address), [],
                         f"the watcher's notifier row must be gone after {path}")

    # -- wake --------------------------------------------------------------

    def test_wake_path_returns_0_releases_row_and_closes_connection(self):
        mid = sdb.send(self.connect(), sdb.store_dir(self.PROJ), self.SENDER,
                       to=[self.ADDR], subject="ping", project=self.PROJ)

        rc, out, _err, spy = self._run(self.ADDR, timeout=60)

        self.assertEqual(rc, 0)
        axi = self._decode_one_envelope(out)
        self.assertEqual(axi["exit"], 0)
        self.assertIs(axi["ok"], True)
        self.assertEqual(axi["unread"], [mid])
        self._assert_released(self.ADDR, "wake")
        self._assert_one_connection_closed(spy, "wake")

    def test_wake_path_atexit_safety_net_is_inert_after_return_and_spares_a_successor(self):
        sdb.send(self.connect(), sdb.store_dir(self.PROJ), self.SENDER,
                 to=[self.ADDR], subject="ping", project=self.PROJ)

        rc, _out, _err, _spy = self._run(self.ADDR, timeout=60)
        self.assertEqual(rc, 0)
        self._assert_released(self.ADDR, "wake")

        # A successor watcher takes the address before the process exits.
        ok, _reason = sdb.notifier_acquire(self.connect(), self.ADDR, os.getpid(), "successor-token", "host")
        self.assertTrue(ok)

        # The process exits: every hook run() left registered runs; none may touch a closed
        # connection (it would raise ProgrammingError) or release the successor's row.
        for fn, args, kwargs in self.atexit_hooks:
            fn(*args, **kwargs)

        self.assertEqual(self._notifier_rows(self.ADDR), [(self.ADDR, "successor-token")])
        self.assertIs(self._listening(self.ADDR), True)

    # -- timeout -----------------------------------------------------------

    def test_timeout_path_returns_2_releases_row_and_closes_connection(self):
        # timeout=0: the first poll finds no mail and the deadline has passed — no sleep.
        rc, out, _err, spy = self._run(self.ADDR, timeout=0)

        self.assertEqual(rc, 2)
        axi = self._decode_one_envelope(out)
        self.assertEqual(axi["exit"], 2)
        self.assertIs(axi["ok"], True)
        self.assertEqual(axi["unread"], [])
        self._assert_released(self.ADDR, "timeout")
        self._assert_one_connection_closed(spy, "timeout")

    # -- dedup -------------------------------------------------------------

    def test_dedup_path_returns_5_closes_connection_and_leaves_the_live_notifier_row(self):
        # Another live notifier (this live pid, fresh heartbeat, its own token) holds the row.
        ok, _reason = sdb.notifier_acquire(self.connect(), self.ADDR, os.getpid(), "other-token", "host")
        self.assertTrue(ok)

        rc, out, _err, spy = self._run(self.ADDR, timeout=60)

        self.assertEqual(rc, 5)
        axi = self._decode_one_envelope(out)
        self.assertEqual(axi["exit"], 5)
        self.assertIs(axi["ok"], True)
        self.assertEqual(len(axi["warnings"]), 1)
        self.assertIn("another notifier already live", axi["warnings"][0])
        # It acquired nothing, so it released nothing: the other notifier still owns the row.
        self.assertEqual(self._notifier_rows(self.ADDR), [(self.ADDR, "other-token")])
        self.assertIs(self._listening(self.ADDR), True)
        self._assert_one_connection_closed(spy, "dedup")

    # -- not registered ----------------------------------------------------

    def test_not_registered_path_returns_1_and_closes_connection(self):
        rc, out, err, spy = self._run(self.UNREGISTERED, timeout=60)

        self.assertEqual(rc, 1)
        axi = self._decode_one_envelope(out)
        self.assertEqual(axi["exit"], 1)
        self.assertIs(axi["ok"], False)
        self.assertIn("is not registered", axi["error"])
        self.assertIn("is not registered", err)
        self.assertEqual(self._notifier_rows(self.UNREGISTERED), [])
        self._assert_one_connection_closed(spy, "not registered")

    # -- a signal's sys.exit ----------------------------------------------

    def test_sigterm_during_watch_exits_143_releases_row_and_closes_connection(self):
        def unread_to_then_sigterm(_con, _address):
            # The SIGTERM arrives mid-poll: the handler run() installed emits and sys.exit()s.
            self.signal_handlers[signal.SIGTERM](signal.SIGTERM, None)
            raise AssertionError("the SIGTERM handler must not return")

        rc, out, _err, spy = self._run(self.ADDR, timeout=60,
                                       sdb_overrides={"unread_to": unread_to_then_sigterm})

        self.assertEqual(rc, 143)
        axi = self._decode_one_envelope(out)
        self.assertEqual(axi["exit"], 143)
        self.assertIs(axi["ok"], False)
        self.assertIn("SIGTERM", axi["error"])
        self._assert_released(self.ADDR, "SIGTERM")
        self._assert_one_connection_closed(spy, "SIGTERM")

    # -- sdb.connect raising: nothing to close ------------------------------

    def test_connect_failure_still_returns_1_with_the_connect_error_not_a_close_error(self):
        boom = sqlite3.OperationalError("unable to open database file")

        rc, out, _err, _spy = self._run(self.ADDR, timeout=60,
                                        sdb_overrides={"connect": mock.Mock(side_effect=boom)})

        self.assertEqual(rc, 1)
        axi = self._decode_one_envelope(out)
        self.assertEqual(axi["exit"], 1)
        self.assertIs(axi["ok"], False)
        # The connect error itself — never an UnboundLocalError/AttributeError from a close of nothing.
        self.assertEqual(axi["error"], "unable to open database file")

    def test_connect_failure_in_human_mode_propagates_the_connect_error_itself(self):
        boom = sqlite3.OperationalError("unable to open database file")
        with mock.patch.object(notify.atexit, "register", lambda *a, **k: None), \
                mock.patch.object(notify.signal, "signal", lambda *a, **k: None), \
                mock.patch.object(notify.sdb, "connect", mock.Mock(side_effect=boom)), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                self.assertRaises(sqlite3.OperationalError) as ctx:
            notify.run(self.PROJ, self.ADDR, 60)
        self.assertIs(ctx.exception, boom)


class NotifySubprocessReleasesAndClosesTest(unittest.TestCase):
    """A real ``sandesh notify --format toon`` process leaves no listening row and no ResourceWarning."""

    PROJ = "Demo"
    TO = "Mainline - Demo"
    FROM = "Track 1 - Demo"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sandesh-notify-closes-sub-")
        self._prev_xdg = os.environ.get("XDG_DATA_HOME")
        os.environ["XDG_DATA_HOME"] = self.tmp
        sdb.setup(self.PROJ)
        con = sdb.connect()
        try:
            sdb.register(con, self.TO, kind="mainline", project=self.PROJ)
            sdb.register(con, self.FROM, kind="track", project=self.PROJ)
        finally:
            con.close()
        self.env = _subprocess_env(self.tmp, {"SANDESH_POLL_SECONDS": "3"})
        self._procs = []

    def tearDown(self):
        for p in self._procs:
            if p.poll() is None:
                p.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    p.wait(timeout=5)
        if self._prev_xdg is None:
            os.environ.pop("XDG_DATA_HOME", None)
        else:
            os.environ["XDG_DATA_HOME"] = self._prev_xdg
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _argv(self, timeout):
        return [_SUBPROCESS_PYTHON, "-m", "sandesh.cli", "--format", "toon", "--project", self.PROJ,
                "notify", "--to", self.TO, "--timeout", str(timeout)]

    def _listening(self):
        con = sdb.connect()
        try:
            rows = [r for r in sdb.addressbook(con, self.PROJ) if r["address"] == self.TO]
            live = sdb.notifier_live(con, self.TO)
        finally:
            con.close()
        self.assertEqual(len(rows), 1)
        return rows[0]["listening"], live

    def _poll_acquired(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            listening, _live = self._listening()
            if listening:
                return
            if time.monotonic() >= deadline:
                raise AssertionError(f"the watcher for {self.TO!r} never started listening")
            time.sleep(0.2)

    def _assert_clean_exit(self, rc, out, err, expected_exit):
        self.assertEqual(rc, expected_exit, f"out={out!r} err={err!r}")
        self.assertEqual(out.count("axi:"), 1, f"exactly one envelope; out={out!r}")
        axi = _toon.decode(out)["axi"]
        self.assertEqual(axi["exit"], expected_exit)
        listening, live = self._listening()
        self.assertIs(listening, False, "the address must read not listening once the watcher exits")
        self.assertIsNone(live)
        self.assertNotIn(
            "ResourceWarning", err,
            "the watcher process must close its connection; stderr carries:\n"
            + "\n".join(_warning_lines(err)))
        return axi

    def test_wake_process_exits_0_one_envelope_not_listening_and_no_resource_warning(self):
        con = sdb.connect()
        try:
            mid = sdb.send(con, sdb.store_dir(self.PROJ), self.FROM, to=[self.TO],
                           subject="ping", project=self.PROJ)
        finally:
            con.close()

        proc = subprocess.run(self._argv(30), env=self.env, capture_output=True, text=True, timeout=30)

        axi = self._assert_clean_exit(proc.returncode, proc.stdout, proc.stderr, 0)
        self.assertIs(axi["ok"], True)
        self.assertEqual(axi["unread"], [mid])

    def test_sigterm_process_exits_143_one_envelope_not_listening_and_no_resource_warning(self):
        proc = subprocess.Popen(self._argv(600), env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self._procs.append(proc)
        self._poll_acquired(timeout=15)

        proc.send_signal(signal.SIGTERM)
        try:
            out, err = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate(timeout=5)
            self.fail(f"watcher did not exit after SIGTERM; stderr={err!r}")

        axi = self._assert_clean_exit(proc.returncode, out, err, 143)
        self.assertIs(axi["ok"], False)
        self.assertIn("SIGTERM", axi["error"])
        self.assertEqual(axi["unread"], [])


class NotifySuitesPrintNoUnclosedDatabaseTest(unittest.TestCase):
    """Scoped proxy for the suite-wide criterion: the migrate and notify suites, run with
    ``PYTHONWARNINGS=default``, pass and print no ``ResourceWarning: unclosed database``.

    This is the per-run proxy for AC4: the gate does not run with ``PYTHONWARNINGS=default``."""

    SUITES = ["tests.test_migrate", "tests.test_axi_notify"]

    def test_migrate_and_notify_suites_print_no_unclosed_database_warning(self):
        tmp = tempfile.mkdtemp(prefix="sandesh-notify-closes-suite-")
        self.addCleanup(shutil.rmtree, tmp, True)
        env = _subprocess_env(tmp)
        env.pop("SANDESH_PROJECT", None)

        proc = subprocess.run(
            [_SUBPROCESS_PYTHON, "-m", "unittest", *self.SUITES],
            cwd=_REPO_ROOT, env=env, capture_output=True, text=True, timeout=600)
        output = proc.stdout + proc.stderr

        self.assertEqual(proc.returncode, 0, f"the suites must pass; tail:\n{output[-3000:]}")
        self.assertRegex(proc.stderr, r"\nOK")
        leaks = _warning_lines(output, _UNCLOSED_DB)
        self.maxDiff = None
        self.assertEqual(
            leaks, [],
            f"{len(leaks)} unclosed-database warning(s) from {self.SUITES}:\n" + "\n".join(leaks))


if __name__ == "__main__":
    unittest.main()
