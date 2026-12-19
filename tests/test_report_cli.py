"""test_report_cli.py — ``sandesh report`` sets, clears and reads a project's report board.

``report`` is a lifecycle verb (its ``--project`` is required on the verb, with no
``$SANDESH_PROJECT`` fallback):

  sandesh report --project P --by "Mainline - P" --board <url>   # set
  sandesh report --project P --by "Mainline - P" --off           # clear
  sandesh report --project P                                     # read back, any caller

Covers (CR-SAN-056 §S3, AC4), through real ``sandesh`` subprocesses:
  - under ``--format toon``: set, read-back, idempotent set, ``--off`` and idempotent
    ``--off`` each exit 0 with the ``verb: report`` envelope — ``project``, ``board`` (the
    URL, or ``null`` when off) and, after a write, ``result: set|already|cleared|absent``;
  - each argument combination §S3 refuses (``--board`` with ``--off``; ``--board`` or
    ``--off`` without ``--by``; ``--by`` alone; no ``--project`` even with
    ``$SANDESH_PROJECT`` set) exits 2 with an ``ok:false`` ``report`` envelope carrying
    ``error`` and ``help[]``, and leaves the stored board unchanged;
  - a refused ``by`` exits non-zero with an ``ok:false`` envelope whose ``error`` names
    ``Mainline - Demo``, and leaves the stored board unchanged;
  - human mode prints one line naming the project and its board, then that reporting is
    off once cleared.

The stored board is read back through the library (``sandesh_db.report_board``), so a
CLI that answers without writing is caught. Every CLI subprocess gets the test's temp
``XDG_DATA_HOME`` in its ``env=`` (``TempStore``); the real global store is never touched.
"""

import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# isort: off
import tests._store_guard  # noqa: E402,F401 — real-store guard (CR-SAN-049): the first non-bootstrap import
# isort: on

import subprocess  # noqa: E402
import unittest  # noqa: E402
import unittest.mock  # noqa: E402

from sandesh import _toon  # noqa: E402
from sandesh import sandesh_db as s  # noqa: E402
from tests._store_guard import TempStore  # noqa: E402

_VENV_PYTHON = os.path.join(_REPO_ROOT, ".venv", "bin", "python")
_SUBPROCESS_PYTHON = _VENV_PYTHON if os.path.exists(_VENV_PYTHON) else sys.executable

_PROJECT = "Demo"
_MAINLINE = "Mainline - Demo"
_TRACK = "Track 1 - Demo"
_BOARD = "http://localhost:3849"
_OTHER_BOARD = "https://board.example:8443/crucible"


class _ReportCliFixture(TempStore, unittest.TestCase):
    """A temp store holding one active project, ``Demo``; ``run_cli`` spawns the real CLI."""

    def setUp(self):
        env_patch = unittest.mock.patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        for var in ("SANDESH_MIGRATIONS_DIR", "SANDESH_ADMIN", "SANDESH_PROJECT",
                    "SANDESH_ADDRESS", "SANDESH_FORMAT"):
            os.environ.pop(var, None)
        super().setUp()
        s.setup(_PROJECT)

    # --- the CLI -------------------------------------------------------------

    def run_cli(self, argv, extra_env=None):
        env = dict(os.environ)
        env["XDG_DATA_HOME"] = self._tmp.name
        env["PYTHONPATH"] = _REPO_ROOT
        env.update(extra_env or {})
        return subprocess.run(
            [_SUBPROCESS_PYTHON, "-m", "sandesh.cli", *argv],
            cwd=_REPO_ROOT, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120)

    def toon(self, argv, extra_env=None):
        """Run ``sandesh --format toon <argv>``; return ``(rc, axi envelope, proc)``."""
        proc = self.run_cli(["--format", "toon", *argv], extra_env)
        self.assertNotIn("Traceback", proc.stderr,
                         f"`sandesh {' '.join(argv)}` crashed: {proc.stderr!r}")
        try:
            axi = _toon.decode(proc.stdout)["axi"]
        except Exception as exc:  # noqa: BLE001 — report the undecodable stdout itself
            self.fail(f"`sandesh --format toon {' '.join(argv)}` must print an AXI "
                      f"envelope; rc={proc.returncode}, stdout={proc.stdout!r}, "
                      f"stderr={proc.stderr!r} ({exc!r})")
        return proc.returncode, axi, proc

    def toon_ok(self, argv):
        rc, axi, proc = self.toon(argv)
        self.assertEqual(rc, 0, f"`sandesh {' '.join(argv)}` must exit 0; "
                                f"stdout={proc.stdout!r}, stderr={proc.stderr!r}")
        self.assertIs(axi["ok"], True, f"envelope={axi!r}")
        self.assertEqual(axi["verb"], "report", f"envelope={axi!r}")
        self.assertEqual(axi["project"], _PROJECT, f"envelope={axi!r}")
        return axi

    # --- the store -----------------------------------------------------------

    def stored_board(self):
        con = s.connect()
        try:
            return s.report_board(con, _PROJECT)
        finally:
            con.close()

    def store_board(self, board):
        """Fixture: put ``board`` in the store through the library (not the CLI)."""
        con = s.connect()
        try:
            self.assertEqual(s.set_report_board(con, _PROJECT, _MAINLINE, board), "set")
        finally:
            con.close()


# ---------------------------------------------------------------------------
# AC4 — machine mode: the writes, the read-back and their envelopes
# ---------------------------------------------------------------------------

class ReportCliMachineModeTest(_ReportCliFixture):
    """``--format toon`` set / read-back / idempotent set / ``--off`` / idempotent ``--off``."""

    def test_set_stores_board_and_returns_result_set_with_the_url(self):
        axi = self.toon_ok(["report", "--project", _PROJECT, "--by", _MAINLINE,
                            "--board", _BOARD])
        self.assertEqual(axi["board"], _BOARD)
        self.assertEqual(axi["result"], "set")
        self.assertEqual(self.stored_board(), _BOARD,
                         "the set must be written to the project row")

    def test_read_back_without_by_returns_the_stored_board_and_no_result(self):
        self.store_board(_BOARD)
        axi = self.toon_ok(["report", "--project", _PROJECT])
        self.assertEqual(axi["board"], _BOARD)
        self.assertNotIn("result", axi, "a read is not a write: no `result` field")
        self.assertEqual(self.stored_board(), _BOARD, "a read must not change the board")

    def test_read_back_when_never_set_returns_board_null(self):
        axi = self.toon_ok(["report", "--project", _PROJECT])
        self.assertIn("board", axi, "reporting off is `board: null`, not a missing field")
        self.assertIsNone(axi["board"])
        self.assertNotIn("result", axi)

    def test_set_then_read_back_then_idempotent_set_returns_already(self):
        set_axi = self.toon_ok(["report", "--project", _PROJECT, "--by", _MAINLINE,
                                "--board", _BOARD])
        self.assertEqual(set_axi["result"], "set")
        read_axi = self.toon_ok(["report", "--project", _PROJECT])
        self.assertEqual(read_axi["board"], _BOARD)
        again = self.toon_ok(["report", "--project", _PROJECT, "--by", _MAINLINE,
                              "--board", _BOARD])
        self.assertEqual(again["result"], "already", "the same board again is a no-op")
        self.assertEqual(again["board"], _BOARD)
        self.assertEqual(self.stored_board(), _BOARD)

    def test_set_a_different_board_replaces_the_stored_one(self):
        self.store_board(_BOARD)
        axi = self.toon_ok(["report", "--project", _PROJECT, "--by", _MAINLINE,
                            "--board", _OTHER_BOARD])
        self.assertEqual(axi["result"], "set")
        self.assertEqual(axi["board"], _OTHER_BOARD)
        self.assertEqual(self.stored_board(), _OTHER_BOARD,
                         "the URL is stored as given")

    def test_off_clears_the_board_then_idempotent_off_returns_absent(self):
        self.store_board(_BOARD)
        off = self.toon_ok(["report", "--project", _PROJECT, "--by", _MAINLINE, "--off"])
        self.assertEqual(off["result"], "cleared")
        self.assertIn("board", off)
        self.assertIsNone(off["board"], "after --off the board is null")
        self.assertIsNone(self.stored_board(), "--off must clear the project row")

        read_axi = self.toon_ok(["report", "--project", _PROJECT])
        self.assertIsNone(read_axi["board"])

        again = self.toon_ok(["report", "--project", _PROJECT, "--by", _MAINLINE, "--off"])
        self.assertEqual(again["result"], "absent", "--off with nothing stored is a no-op")
        self.assertIsNone(again["board"])
        self.assertIsNone(self.stored_board())


# ---------------------------------------------------------------------------
# AC4 — the §S3 argument combinations: usage errors, exit 2
# ---------------------------------------------------------------------------

class ReportCliUsageErrorTest(_ReportCliFixture):
    """Each argument combination §S3 refuses exits 2 with an ``ok:false`` ``report``
    envelope carrying ``error`` and ``help[]``, and writes nothing."""

    def assert_usage_error(self, argv, extra_env=None):
        rc, axi, proc = self.toon(argv, extra_env)
        self.assertEqual(rc, 2, f"`sandesh {' '.join(argv)}` must be a usage error "
                                f"(exit 2); stdout={proc.stdout!r}, stderr={proc.stderr!r}")
        self.assertIs(axi["ok"], False, f"envelope={axi!r}")
        self.assertEqual(axi["verb"], "report",
                         f"the usage error belongs to the `report` verb; envelope={axi!r}")
        self.assertIsInstance(axi.get("error"), str, f"envelope={axi!r}")
        self.assertTrue(axi["error"].strip(), "the error must say what is wrong")
        self.assertIsInstance(axi.get("help"), list, f"envelope={axi!r}")
        self.assertGreaterEqual(len(axi["help"]), 1, "help[] must name a next step")
        return axi

    def test_board_with_off_is_a_usage_error_and_keeps_the_stored_board(self):
        self.store_board(_BOARD)
        self.assert_usage_error(["report", "--project", _PROJECT, "--by", _MAINLINE,
                                 "--board", _OTHER_BOARD, "--off"])
        self.assertEqual(self.stored_board(), _BOARD)

    def test_board_without_by_is_a_usage_error_and_stores_nothing(self):
        self.assert_usage_error(["report", "--project", _PROJECT, "--board", _BOARD])
        self.assertIsNone(self.stored_board())

    def test_off_without_by_is_a_usage_error_and_keeps_the_stored_board(self):
        self.store_board(_BOARD)
        self.assert_usage_error(["report", "--project", _PROJECT, "--off"])
        self.assertEqual(self.stored_board(), _BOARD)

    def test_by_without_board_or_off_is_a_usage_error(self):
        self.store_board(_BOARD)
        self.assert_usage_error(["report", "--project", _PROJECT, "--by", _MAINLINE])
        self.assertEqual(self.stored_board(), _BOARD)

    def test_read_without_project_is_a_usage_error_even_with_sandesh_project_set(self):
        self.assert_usage_error(["report"], extra_env={"SANDESH_PROJECT": _PROJECT})

    def test_set_without_project_is_a_usage_error_even_with_sandesh_project_set(self):
        self.assert_usage_error(["report", "--by", _MAINLINE, "--board", _BOARD],
                                extra_env={"SANDESH_PROJECT": _PROJECT})
        self.assertIsNone(self.stored_board(),
                          "$SANDESH_PROJECT must not stand in for --project on a write")

    def test_off_without_project_is_a_usage_error_even_with_sandesh_project_set(self):
        self.store_board(_BOARD)
        self.assert_usage_error(["report", "--by", _MAINLINE, "--off"],
                                extra_env={"SANDESH_PROJECT": _PROJECT})
        self.assertEqual(self.stored_board(), _BOARD)


# ---------------------------------------------------------------------------
# AC4 — a library refusal: a `by` that is not the project's Mainline
# ---------------------------------------------------------------------------

class ReportCliRefusedByTest(_ReportCliFixture):
    """A write by anyone but ``Mainline - Demo`` exits non-zero with an ``ok:false``
    envelope whose ``error`` names ``Mainline - Demo``; the board is unchanged."""

    def assert_refused(self, argv):
        rc, axi, proc = self.toon(argv)
        self.assertNotEqual(rc, 0, f"a refused `by` must exit non-zero; "
                                   f"stdout={proc.stdout!r}, stderr={proc.stderr!r}")
        self.assertIs(axi["ok"], False, f"envelope={axi!r}")
        self.assertEqual(axi["verb"], "report", f"envelope={axi!r}")
        self.assertIn(_MAINLINE, axi.get("error", ""),
                      f"the refusal must name the project's Mainline; envelope={axi!r}")
        self.assertIsInstance(axi.get("help"), list, f"envelope={axi!r}")
        self.assertGreaterEqual(len(axi["help"]), 1, f"envelope={axi!r}")
        return axi

    def test_set_by_a_track_is_refused_naming_the_mainline(self):
        self.assert_refused(["report", "--project", _PROJECT, "--by", _TRACK,
                             "--board", _BOARD])
        self.assertIsNone(self.stored_board(), "a refused set must store nothing")

    def test_set_by_another_projects_mainline_is_refused_naming_the_mainline(self):
        self.store_board(_BOARD)
        self.assert_refused(["report", "--project", _PROJECT, "--by", "Mainline - Other",
                             "--board", _OTHER_BOARD])
        self.assertEqual(self.stored_board(), _BOARD)

    def test_off_by_a_track_is_refused_and_keeps_the_board(self):
        self.store_board(_BOARD)
        self.assert_refused(["report", "--project", _PROJECT, "--by", _TRACK, "--off"])
        self.assertEqual(self.stored_board(), _BOARD, "a refused --off must clear nothing")


# ---------------------------------------------------------------------------
# AC4 — human mode prints the board, then "off"
# ---------------------------------------------------------------------------

class ReportCliHumanModeTest(_ReportCliFixture):
    """Human mode: one line naming the project and its board, or that reporting is off."""

    def human(self, argv):
        proc = self.run_cli(argv)
        self.assertEqual(proc.returncode, 0,
                         f"`sandesh {' '.join(argv)}` must exit 0; stdout={proc.stdout!r}, "
                         f"stderr={proc.stderr!r}")
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotIn("axi:", proc.stdout, "human mode prints no AXI envelope")
        return proc

    def read_line(self):
        out = self.human(["report", "--project", _PROJECT]).stdout
        lines = [ln for ln in out.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1, f"the read-back is one line; stdout={out!r}")
        return lines[0]

    def test_human_read_prints_the_board_then_off_once_cleared(self):
        self.human(["report", "--project", _PROJECT, "--by", _MAINLINE, "--board", _BOARD])
        self.assertEqual(self.stored_board(), _BOARD)

        line = self.read_line()
        self.assertIn(_PROJECT, line, "the line names the project")
        self.assertIn(_BOARD, line, "the line names the board")

        self.human(["report", "--project", _PROJECT, "--by", _MAINLINE, "--off"])
        self.assertIsNone(self.stored_board())

        line = self.read_line()
        self.assertIn(_PROJECT, line, "the line names the project")
        self.assertIn("off", line, "the line says reporting is off")
        self.assertNotIn(_BOARD, line, "a cleared board is not printed")


class ReportCliHumanUsageErrorTest(_ReportCliFixture):
    """Human mode: the combinations argparse cannot express (a write without ``--by``,
    ``--by`` alone) fail like argparse's own usage errors — exit 2, the ``report``
    usage line, then ``sandesh report: error: …`` on stderr — and write nothing."""

    def assert_human_usage_error(self, argv, needle):
        proc = self.run_cli(argv)
        self.assertEqual(proc.returncode, 2, f"stdout={proc.stdout!r}, stderr={proc.stderr!r}")
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.stdout, "", "a human usage error prints nothing on stdout")
        lines = proc.stderr.splitlines()
        self.assertTrue(lines and lines[0].startswith("usage: ") and " report " in lines[0],
                        f"stderr must open with the report usage line; stderr={proc.stderr!r}")
        self.assertTrue(lines[-1].startswith("sandesh report: error: "),
                        f"stderr must end with the error line; stderr={proc.stderr!r}")
        self.assertIn(needle, lines[-1])

    def test_board_without_by_prints_the_usage_line(self):
        self.assert_human_usage_error(["report", "--project", _PROJECT, "--board", _BOARD],
                                      "--by")
        self.assertIsNone(self.stored_board())

    def test_off_without_by_prints_the_usage_line(self):
        self.store_board(_BOARD)
        self.assert_human_usage_error(["report", "--project", _PROJECT, "--off"], "--by")
        self.assertEqual(self.stored_board(), _BOARD)

    def test_by_alone_prints_the_usage_line(self):
        self.store_board(_BOARD)
        self.assert_human_usage_error(
            ["report", "--project", _PROJECT, "--by", _MAINLINE], "--board")
        self.assertEqual(self.stored_board(), _BOARD)


if __name__ == "__main__":
    unittest.main()
