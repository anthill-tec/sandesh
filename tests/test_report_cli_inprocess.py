"""test_report_cli_inprocess.py — ``sandesh report`` driven in process through ``cli.main``.

``tests/test_report_cli.py`` proves ``report`` through real ``sandesh`` subprocesses, which
coverage does not measure. This module drives the same verb in process (CR-SAN-056 §S3,
AC4), so the ``report`` handlers in ``sandesh/cli.py`` — ``cmd_report``, ``axi_report``,
``_report_usage``, ``_report_write`` and ``_print_report`` — run under measurement:

  - human mode: set prints ``reports to <url>``, a read prints the board, ``--off`` (and
    ``--off`` again) prints ``reporting is off``; a refused ``--by`` and a bad URL exit 1
    with a ``[sandesh]`` line on stderr; ``--board`` without ``--by`` and ``--by`` alone
    exit 2 with the subparser's ``usage:`` line;
  - machine mode (``--format toon``): the same two usage errors exit 2 with an ``ok:false``
    ``report`` envelope; set answers ``result: set``, ``--off`` ``result: cleared``, and a
    read carries no ``result``.

The stored board is read back through ``sandesh_db.report_board``. Each test runs against
its own temp ``XDG_DATA_HOME`` (``TempStore``); the real global store is never touched.
"""

import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# isort: off
import tests._store_guard  # noqa: E402,F401 — real-store guard (CR-SAN-049): the first non-bootstrap import
# isort: on

import io  # noqa: E402
import unittest  # noqa: E402
import unittest.mock  # noqa: E402
from contextlib import redirect_stderr, redirect_stdout  # noqa: E402

from sandesh import _toon, cli  # noqa: E402
from sandesh import sandesh_db as s  # noqa: E402
from tests._store_guard import TempStore  # noqa: E402

_PROJECT = "Demo"
_MAINLINE = "Mainline - Demo"
_TRACK = "Track 1 - Demo"
_BOARD = "http://localhost:3849"


class _ReportInProcessFixture(TempStore, unittest.TestCase):
    """A temp store holding one active project, ``Demo``; ``run_cli`` calls ``cli.main``."""

    def setUp(self):
        env_patch = unittest.mock.patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        for var in ("SANDESH_MIGRATIONS_DIR", "SANDESH_ADMIN", "SANDESH_PROJECT",
                    "SANDESH_ADDRESS", "SANDESH_FORMAT"):
            os.environ.pop(var, None)
        super().setUp()
        s.setup(_PROJECT)

    def run_cli(self, argv):
        """Run ``cli.main(argv)`` in process; return ``(exit code, stdout, stderr)``."""
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
        if rc is None:
            rc = 0
        self.assertIsInstance(rc, int, f"`sandesh {' '.join(argv)}` exit code {rc!r}")
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def toon(self, argv):
        """Run ``sandesh --format toon <argv>``; return ``(rc, axi envelope, stderr)``."""
        rc, out, err = self.run_cli(["--format", "toon", *argv])
        try:
            axi = _toon.decode(out)["axi"]
        except Exception as exc:  # noqa: BLE001 — report the undecodable stdout itself
            self.fail(f"`sandesh --format toon {' '.join(argv)}` must print an AXI envelope; "
                      f"rc={rc}, stdout={out!r}, stderr={err!r} ({exc!r})")
        return rc, axi, err

    def stored_board(self):
        con = self.connect()
        return s.report_board(con, _PROJECT)

    def store_board(self, board):
        """Fixture: put ``board`` in the store through the library (not the CLI)."""
        con = self.connect()
        self.assertEqual(s.set_report_board(con, _PROJECT, _MAINLINE, board), "set")


class ReportInProcessHumanModeTest(_ReportInProcessFixture):
    """Human mode: set, read, ``--off`` twice, the refusals and the usage errors."""

    def test_set_read_off_and_off_again(self):
        rc, out, err = self.run_cli(["report", "--project", _PROJECT, "--by", _MAINLINE,
                                     "--board", _BOARD])
        self.assertEqual(rc, 0, f"stderr={err!r}")
        self.assertEqual(out, f"project {_PROJECT!r} reports to {_BOARD}\n")
        self.assertEqual(self.stored_board(), _BOARD)

        rc, out, err = self.run_cli(["report", "--project", _PROJECT])
        self.assertEqual(rc, 0, f"stderr={err!r}")
        self.assertEqual(out, f"project {_PROJECT!r} reports to {_BOARD}\n")

        rc, out, err = self.run_cli(["report", "--project", _PROJECT, "--by", _MAINLINE,
                                     "--off"])
        self.assertEqual(rc, 0, f"stderr={err!r}")
        self.assertEqual(out, f"project {_PROJECT!r}: reporting is off\n")
        self.assertIsNone(self.stored_board())

        rc, out, err = self.run_cli(["report", "--project", _PROJECT, "--by", _MAINLINE,
                                     "--off"])
        self.assertEqual(rc, 0, f"stderr={err!r}")
        self.assertEqual(out, f"project {_PROJECT!r}: reporting is off\n")
        self.assertIsNone(self.stored_board())

    def test_refused_by_exits_1_naming_the_mainline_and_leaves_the_board(self):
        self.store_board(_BOARD)
        rc, out, err = self.run_cli(["report", "--project", _PROJECT, "--by", _TRACK,
                                     "--board", "https://other.example"])
        self.assertEqual(rc, 1, f"stdout={out!r}, stderr={err!r}")
        self.assertTrue(err.startswith("[sandesh] "), f"stderr={err!r}")
        self.assertIn(_MAINLINE, err)
        self.assertEqual(out, "")
        self.assertEqual(self.stored_board(), _BOARD)

    def test_bad_url_exits_1_and_stores_nothing(self):
        rc, out, err = self.run_cli(["report", "--project", _PROJECT, "--by", _MAINLINE,
                                     "--board", "ftp://localhost:3849"])
        self.assertEqual(rc, 1, f"stdout={out!r}, stderr={err!r}")
        self.assertIn("[sandesh] report board must be an absolute http or https URL", err)
        self.assertEqual(out, "")
        self.assertIsNone(self.stored_board())

    def test_board_without_by_is_a_usage_error(self):
        self.store_board(_BOARD)
        rc, out, err = self.run_cli(["report", "--project", _PROJECT,
                                     "--board", "https://other.example"])
        self.assertEqual(rc, 2, f"stdout={out!r}, stderr={err!r}")
        self.assertTrue(err.startswith("usage: "), f"stderr={err!r}")
        self.assertIn("--board/--off needs --by", err)
        self.assertEqual(out, "")
        self.assertEqual(self.stored_board(), _BOARD)

    def test_by_alone_is_a_usage_error(self):
        self.store_board(_BOARD)
        rc, out, err = self.run_cli(["report", "--project", _PROJECT, "--by", _MAINLINE])
        self.assertEqual(rc, 2, f"stdout={out!r}, stderr={err!r}")
        self.assertTrue(err.startswith("usage: "), f"stderr={err!r}")
        self.assertIn("--by needs --board <url> or --off", err)
        self.assertEqual(out, "")
        self.assertEqual(self.stored_board(), _BOARD)


class ReportInProcessMachineModeTest(_ReportInProcessFixture):
    """``--format toon``: the usage errors, set, ``--off`` and a read."""

    def assert_usage_envelope(self, argv, needle):
        rc, axi, err = self.toon(argv)
        self.assertEqual(rc, 2, f"envelope={axi!r}, stderr={err!r}")
        self.assertIs(axi["ok"], False, f"envelope={axi!r}")
        self.assertEqual(axi["verb"], "report", f"envelope={axi!r}")
        self.assertIn(needle, axi["error"], f"envelope={axi!r}")

    def test_board_without_by_is_a_usage_envelope(self):
        self.store_board(_BOARD)
        self.assert_usage_envelope(["report", "--project", _PROJECT,
                                    "--board", "https://other.example"],
                                   "--board/--off needs --by")
        self.assertEqual(self.stored_board(), _BOARD)

    def test_by_alone_is_a_usage_envelope(self):
        self.store_board(_BOARD)
        self.assert_usage_envelope(["report", "--project", _PROJECT, "--by", _MAINLINE],
                                   "--by needs --board <url> or --off")
        self.assertEqual(self.stored_board(), _BOARD)

    def test_set_off_and_read_envelopes(self):
        rc, axi, err = self.toon(["report", "--project", _PROJECT, "--by", _MAINLINE,
                                  "--board", _BOARD])
        self.assertEqual(rc, 0, f"stderr={err!r}")
        self.assertIs(axi["ok"], True, f"envelope={axi!r}")
        self.assertEqual(axi["verb"], "report")
        self.assertEqual(axi["project"], _PROJECT)
        self.assertEqual(axi["board"], _BOARD)
        self.assertEqual(axi["result"], "set")
        self.assertEqual(self.stored_board(), _BOARD)

        rc, axi, err = self.toon(["report", "--project", _PROJECT, "--by", _MAINLINE, "--off"])
        self.assertEqual(rc, 0, f"stderr={err!r}")
        self.assertIs(axi["ok"], True, f"envelope={axi!r}")
        self.assertIsNone(axi["board"], f"envelope={axi!r}")
        self.assertEqual(axi["result"], "cleared")
        self.assertIsNone(self.stored_board())

        rc, axi, err = self.toon(["report", "--project", _PROJECT])
        self.assertEqual(rc, 0, f"stderr={err!r}")
        self.assertIs(axi["ok"], True, f"envelope={axi!r}")
        self.assertEqual(axi["verb"], "report")
        self.assertEqual(axi["project"], _PROJECT)
        self.assertIsNone(axi["board"], f"envelope={axi!r}")
        self.assertNotIn("result", axi, f"a read carries no result; envelope={axi!r}")


if __name__ == "__main__":
    unittest.main()
