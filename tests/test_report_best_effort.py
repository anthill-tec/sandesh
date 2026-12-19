"""test_report_best_effort.py — a failed report never fails a send.

Covers (CR-SAN-057 §S3, AC5): reporting a sent message's record to its projects' Crucible
boards is best effort. Whatever the board does — answers 404 (a pre-1.1.0 board), 400 or 500,
is not listening at all, or holds the request far past the deadline — and even when the store
has lost its ``store`` row, the message is stored and ``send()`` returns its id:

* in process, through ``sandesh.sandesh_db.send()``: each failure leaves the message stored and
  the id returned, and no ``sandesh-report`` thread lets an exception reach
  ``threading.excepthook``; a failure while starting a post (``Thread.start`` raising) still
  leaves the send intact; three boards that each hold their request for 3 s cost the caller under 2 s
  in total (one shared 1 s deadline, not one per board, and the posts run concurrently); a store
  without its ``store`` row makes no request at all; a board answering 500 leaves no
  ``ResourceWarning`` behind once the post's thread has finished and the garbage is collected;
* through the real CLI (``python -m sandesh.cli --format toon send …`` in a subprocess with
  ``PYTHONWARNINGS=default``): for a 404, a 500, a closed port, a 3 s hold and a store without
  its ``store`` row, the CLI exits 0, stdout is exactly one ``ok: true`` ``send`` envelope naming
  the stored id, and stderr holds nothing beyond the machine-mode human line ``send`` always
  writes there (CR-SAN-047 §S3) — no warning, traceback or report noise.

Every test runs against its own temp store (``TempStore`` sets ``XDG_DATA_HOME``; each CLI
subprocess gets it in its ``env=``, with every ``SANDESH_*`` and proxy variable removed). Every
board is a local stub HTTP server on ``127.0.0.1`` (``tests._board_stub``) that records each
request.

Tier note: these tests open loopback sockets and spawn the CLI, so by the fleet vocabulary they
are integration-tier; the project keeps one flat ``tests/`` directory today.
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap  # noqa: E401, E702, I001
import tests._store_guard  # noqa: F401, I001 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import gc
import socket
import subprocess
import threading
import time
import unittest
import unittest.mock
import warnings

from sandesh import _toon  # noqa: E402
from sandesh import sandesh_db as s  # noqa: E402
from tests._board_stub import start_board_stub  # noqa: E402
from tests._store_guard import TempStore  # noqa: E402

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_VENV_PYTHON = os.path.join(_REPO_ROOT, ".venv", "bin", "python")
_SUBPROCESS_PYTHON = _VENV_PYTHON if os.path.exists(_VENV_PYTHON) else sys.executable

ALPHA, BETA, GAMMA = "Alpha", "Beta", "Gamma"
ML = {p: f"Mainline - {p}" for p in (ALPHA, BETA, GAMMA)}
T1 = {p: f"Track 1 - {p}" for p in (ALPHA, BETA, GAMMA)}
ADMIN = "ops"
PATH = "/api/v2/messages"
HOLD_S = 3.0          # a board that holds each request this long (far past the 1 s deadline)
NO_REQUEST_WAIT_S = 1.5   # how long "no request at all" is watched for
PROXY_VARS = ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
              "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY")


def _closed_port():
    """A localhost port nothing listens on (bound, read, then released)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


class _BestEffortBase(TempStore, unittest.TestCase):
    """Three active projects, each with a Mainline and a Track; Alpha may send cross-project.

    The process env is cleaned of every ``SANDESH_*`` and proxy variable for the test."""

    maxDiff = None        # a stray stderr line is shown whole

    def setUp(self):
        env_patch = unittest.mock.patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        for var in [v for v in os.environ if v.startswith("SANDESH_")] + list(PROXY_VARS):
            os.environ.pop(var, None)
        super().setUp()
        self.stores = {p: s.setup(p) for p in (ALPHA, BETA, GAMMA)}
        self.con = self.connect()
        for p in (ALPHA, BETA, GAMMA):
            s.register(self.con, ML[p], kind="mainline", project=p)
            s.register(self.con, T1[p], kind="track", project=p)
        s.assign_admin(self.con, ADMIN)
        s.grant_xproj(self.con, ALPHA, ADMIN)

    # -- helpers ---------------------------------------------------------- #

    def _set_board(self, project, board):
        self.assertEqual(s.set_report_board(self.con, project, ML[project], board), "set")

    def _delete_store_row(self):
        self.con.execute("DELETE FROM store")
        self.con.commit()
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM store").fetchone()[0], 0)

    def _message_ids(self):
        return [r["id"] for r in self.con.execute("SELECT id FROM message ORDER BY id")]

    def _assert_stored(self, mid, subject):
        """Message ``mid`` is stored with ``subject``, and it is the only message in the store."""
        self.assertIsInstance(mid, int)
        row = self.con.execute("SELECT subject, from_addr FROM message WHERE id=?",
                               (mid,)).fetchone()
        self.assertIsNotNone(row, f"message #{mid} was not stored")
        self.assertEqual(row["subject"], subject)
        self.assertEqual(row["from_addr"], ML[ALPHA])
        self.assertEqual(self._message_ids(), [mid])

    def _assert_one_post(self, stub):
        """Exactly one ``POST /api/v2/messages`` reached ``stub`` — the failure was exercised."""
        got = stub.wait_for(1)
        self.assertEqual([(r.method, r.path) for r in got], [("POST", PATH)],
                         f"the board at {stub.url} must receive the report it then fails")


# --------------------------------------------------------------------------- #
# AC5 — in process: every board failure leaves the send intact
# --------------------------------------------------------------------------- #

class FailedBoardStillSendsTest(_BestEffortBase):
    """Each failure leaves the send intact, and the posting thread swallows it: a thread's
    exception never reaches ``send()``, so ``threading.excepthook`` is spied on and every
    ``sandesh-report`` thread is joined (bounded) before the hook is asserted silent."""

    def setUp(self):
        super().setUp()
        self._thread_exceptions = []
        hook = unittest.mock.patch.object(
            threading, "excepthook",
            lambda args: self._thread_exceptions.append(
                (getattr(args.thread, "name", None), repr(args.exc_value))))
        hook.start()
        self.addCleanup(hook.stop)

    def _assert_report_threads_swallowed_everything(self, timeout=5.0):
        """Join every ``sandesh-report`` thread (bounded); no thread exception was raised."""
        deadline = time.monotonic() + timeout
        for t in [t for t in threading.enumerate() if t.name == "sandesh-report"]:
            t.join(max(0.0, deadline - time.monotonic()))
            self.assertFalse(t.is_alive(), "a report thread never finished")
        self.assertEqual(self._thread_exceptions, [],
                         "a report thread let its exception escape to threading.excepthook")

    def _send_to_failing_board(self, status):
        stub = start_board_stub(self, status=status)
        self._set_board(ALPHA, stub.url)
        subject = f"board answers {status}"

        mid = s.send(self.con, self.stores[ALPHA], ML[ALPHA], to=[T1[ALPHA]],
                     subject=subject, kind="request", project=ALPHA)

        self._assert_stored(mid, subject)
        self._assert_one_post(stub)
        self._assert_report_threads_swallowed_everything()

    def test_a_board_answering_404_still_stores_the_message_and_returns_its_id(self):
        self._send_to_failing_board(404)

    def test_a_board_answering_400_still_stores_the_message_and_returns_its_id(self):
        self._send_to_failing_board(400)

    def test_a_board_answering_500_still_stores_the_message_and_returns_its_id(self):
        self._send_to_failing_board(500)

    def test_a_board_on_a_closed_localhost_port_still_stores_the_message_and_returns_its_id(self):
        self._set_board(ALPHA, f"http://127.0.0.1:{_closed_port()}")

        mid = s.send(self.con, self.stores[ALPHA], ML[ALPHA], to=[T1[ALPHA]],
                     subject="board refuses", kind="request", project=ALPHA)

        self._assert_stored(mid, "board refuses")
        self._assert_report_threads_swallowed_everything()

    def test_a_second_send_after_a_failed_report_gets_the_next_id(self):
        stub = start_board_stub(self, status=500)
        self._set_board(ALPHA, stub.url)

        first = s.send(self.con, self.stores[ALPHA], ML[ALPHA], to=[T1[ALPHA]],
                       subject="one", project=ALPHA)
        second = s.send(self.con, self.stores[ALPHA], ML[ALPHA], to=[T1[ALPHA]],
                        subject="two", project=ALPHA)

        self.assertEqual(second, first + 1)
        self.assertEqual(self._message_ids(), [first, second])
        self.assertEqual(len(stub.wait_for(2)), 2)
        self._assert_report_threads_swallowed_everything()


# --------------------------------------------------------------------------- #
# §S3 — in process: a failure while starting the posts never fails the send
# --------------------------------------------------------------------------- #

class PostingFailureStillSendsTest(_BestEffortBase):

    def test_a_failure_while_starting_a_post_still_stores_the_message_and_returns_its_id(self):
        stub = start_board_stub(self)
        self._set_board(ALPHA, stub.url)

        with unittest.mock.patch.object(threading.Thread, "start",
                                        side_effect=ValueError("cannot start")) as start:
            mid = s.send(self.con, self.stores[ALPHA], ML[ALPHA], to=[T1[ALPHA]],
                         subject="posting fails", kind="request", project=ALPHA)

        self.assertTrue(start.called, "the report must have tried to start its post")
        self._assert_stored(mid, "posting fails")


# --------------------------------------------------------------------------- #
# AC5 — in process: hung boards cost the caller one shared 1 s deadline
# --------------------------------------------------------------------------- #

class HungBoardsDeadlineTest(_BestEffortBase):

    def test_three_boards_each_holding_3s_cost_send_under_2s_in_total(self):
        stubs = {p: start_board_stub(self, hold=HOLD_S) for p in (ALPHA, BETA, GAMMA)}
        for p, stub in stubs.items():
            self._set_board(p, stub.url)

        started = time.monotonic()
        mid = s.send(self.con, self.stores[ALPHA], ML[ALPHA], to=[ML[BETA], ML[GAMMA]],
                     subject="three hung boards", kind="fyi", project=ALPHA)
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 2.0,
                        f"send() took {elapsed:.2f}s with three boards holding {HOLD_S}s each — "
                        "the posts must run concurrently under one shared 1 s deadline")
        self._assert_stored(mid, "three hung boards")
        for p, stub in stubs.items():   # every board was really posted to (and then abandoned)
            got = stub.wait_for(1)
            self.assertEqual([(r.method, r.path) for r in got], [("POST", PATH)],
                             f"{p}'s board must have received its report")


# --------------------------------------------------------------------------- #
# AC5 — in process: a store without its `store` row reports nothing
# --------------------------------------------------------------------------- #

class MissingStoreRowTest(_BestEffortBase):

    def test_a_store_without_its_store_row_sends_and_makes_no_request(self):
        stub = start_board_stub(self)
        self._set_board(ALPHA, stub.url)
        self._delete_store_row()

        mid = s.send(self.con, self.stores[ALPHA], ML[ALPHA], to=[T1[ALPHA]],
                     subject="no store row", kind="request", project=ALPHA)

        self._assert_stored(mid, "no store row")
        self.assertEqual(stub.wait_for(1, timeout=NO_REQUEST_WAIT_S), [],
                         "a store without its `store` row has no id to report — no request")


# --------------------------------------------------------------------------- #
# AC5 / §S3 — in process: a failed post leaves no ResourceWarning behind
# --------------------------------------------------------------------------- #

class NoResourceWarningTest(_BestEffortBase):

    def _wait_for_threads_to_end(self, before, timeout=5.0):
        """Poll until every thread started since ``before`` has finished (bounded)."""
        deadline = time.monotonic() + timeout
        while True:
            alive = [t for t in threading.enumerate() if t not in before and t.is_alive()]
            if not alive or time.monotonic() >= deadline:
                return alive
            time.sleep(0.02)

    def test_a_board_answering_500_leaves_no_resource_warning(self):
        stub = start_board_stub(self, status=500)
        self._set_board(ALPHA, stub.url)
        before = set(threading.enumerate())

        # Drain garbage left by earlier tests (e.g. their unclosed SQLite
        # connections) outside the trap, so only this report's leaks are counted.
        gc.collect()
        gc.collect()

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            mid = s.send(self.con, self.stores[ALPHA], ML[ALPHA], to=[T1[ALPHA]],
                         subject="board answers 500", project=ALPHA)
            self._assert_one_post(stub)
            alive = self._wait_for_threads_to_end(before)
            self.assertEqual(alive, [], f"the report's threads never finished: {alive}")
            gc.collect()          # an abandoned socket warns when it is collected

        self._assert_stored(mid, "board answers 500")
        leaks = [str(w.message) for w in caught if issubclass(w.category, ResourceWarning)]
        self.assertEqual(leaks, [], "a failed post must close its response and connection")


# --------------------------------------------------------------------------- #
# AC5 — the real CLI: one envelope on stdout, nothing extra on stderr
# --------------------------------------------------------------------------- #

class CliBestEffortTest(_BestEffortBase):

    def _run_send(self, subject):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("SANDESH_") and k not in PROXY_VARS}
        env["XDG_DATA_HOME"] = self._tmp.name
        env["PYTHONPATH"] = _REPO_ROOT
        env["PYTHONWARNINGS"] = "default"
        return subprocess.run(
            [_SUBPROCESS_PYTHON, "-m", "sandesh.cli", "--format", "toon", "--project", ALPHA,
             "send", "--from", ML[ALPHA], "--to", T1[ALPHA], "--subject", subject],
            cwd=_REPO_ROOT, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120)

    def _assert_clean_send(self, proc, subject):
        """Exit 0; stdout is one ``ok: true`` send envelope naming the stored id; stderr holds
        only the human line machine-mode ``send`` always writes there."""
        self.assertEqual(proc.returncode, 0,
                         f"stdout={proc.stdout!r}, stderr={proc.stderr!r}")
        ids = self._message_ids()
        self.assertEqual(len(ids), 1, f"exactly one message must be stored, got {ids}")
        (mid,) = ids
        self.assertEqual(
            self.con.execute("SELECT subject FROM message WHERE id=?", (mid,)).fetchone()[0],
            subject)

        top_level = [line for line in proc.stdout.splitlines() if line and not line[0].isspace()]
        self.assertEqual(top_level, ["axi:"],
                         f"stdout must be exactly one envelope: {proc.stdout!r}")
        decoded = _toon.decode(proc.stdout)
        self.assertEqual(list(decoded), ["axi"], f"stdout={proc.stdout!r}")
        axi = decoded["axi"]
        self.assertEqual(axi["verb"], "send", f"envelope={axi!r}")
        self.assertIs(axi["ok"], True, f"envelope={axi!r}")
        self.assertEqual(axi["id"], mid, f"envelope={axi!r}")
        self.assertEqual(axi["warnings"], [], f"envelope={axi!r}")

        self.assertEqual(
            proc.stderr,
            f"sent #{mid} (subject-only) from {ML[ALPHA]} → to:[{T1[ALPHA]}] cc:[]\n",
            "the report must print nothing — no warning, traceback or report noise on stderr")

    def test_cli_send_to_a_board_answering_404_prints_one_clean_envelope(self):
        stub = start_board_stub(self, status=404)
        self._set_board(ALPHA, stub.url)
        proc = self._run_send("cli 404")
        self._assert_clean_send(proc, "cli 404")
        self._assert_one_post(stub)

    def test_cli_send_to_a_board_answering_500_prints_one_clean_envelope(self):
        stub = start_board_stub(self, status=500)
        self._set_board(ALPHA, stub.url)
        proc = self._run_send("cli 500")
        self._assert_clean_send(proc, "cli 500")
        self._assert_one_post(stub)

    def test_cli_send_to_a_board_on_a_closed_port_prints_one_clean_envelope(self):
        self._set_board(ALPHA, f"http://127.0.0.1:{_closed_port()}")
        proc = self._run_send("cli closed port")
        self._assert_clean_send(proc, "cli closed port")

    def test_cli_send_to_a_board_holding_3s_prints_one_clean_envelope(self):
        stub = start_board_stub(self, hold=HOLD_S)
        self._set_board(ALPHA, stub.url)
        proc = self._run_send("cli hung board")
        self._assert_clean_send(proc, "cli hung board")
        self._assert_one_post(stub)

    def test_cli_send_from_a_store_without_its_store_row_prints_one_clean_envelope(self):
        stub = start_board_stub(self)
        self._set_board(ALPHA, stub.url)
        self._delete_store_row()
        proc = self._run_send("cli no store row")
        self._assert_clean_send(proc, "cli no store row")
        self.assertEqual(stub.wait_for(1, timeout=NO_REQUEST_WAIT_S), [],
                         "a store without its `store` row has no id to report — no request")


if __name__ == "__main__":
    unittest.main()
