"""test_report_wiring.py — every real send surface reports its message to the board.

Covers (CR-SAN-057 §S3, AC6): the report is made by ``sandesh_db.send()`` after the commit, so
every surface that sends reaches the board without wiring of its own. Proven through real
processes, each against a project ``Demo`` reporting to a local stub board:

* ``sandesh --format toon send …`` (``python -m sandesh.cli`` in a subprocess) → the stub
  receives exactly one ``POST /api/v2/messages`` whose JSON is the §S2 record, with ``id`` the
  envelope's id and ``store`` the store's ``store_id``;
* ``sandesh --format toon reply …`` in a subprocess → the reply's record, ``inReplyTo`` the
  parent and ``kind`` ``reply``;
* the production MCP server (``python -m sandesh.mcp_server`` over a real stdio session, as
  ``tests/test_mcp_e2e.py`` drives it): its ``sandesh_send`` and ``sandesh_reply`` tools reach
  the stub with their records.

In every case the message is stored and the surface's own output is unchanged: the CLI prints
exactly one ``ok: true`` envelope on stdout and only its human line on stderr; the MCP tool
returns the new id with no error.

The wrong wirings these catch: a report the CLI process never makes because it exits before
its post leaves (the posts are daemon threads, so ``send()`` must wait for them); a report
built before the commit (no id, or another message's); a reporter wired into one surface
(the CLI) instead of ``send()`` (the MCP server then never reports); a ``reply`` path that
bypasses ``send()`` or drops ``in_reply_to``; a report that writes to stdout (it would corrupt
the CLI envelope and the MCP stdio protocol).

Every test runs against its own temp store (``TempStore`` sets ``XDG_DATA_HOME``); every
subprocess gets that same ``XDG_DATA_HOME`` in its ``env=``, with every ``SANDESH_*`` and proxy
variable removed, so nothing ever touches ``~/.local/share/sandesh``. Every board is a local
stub HTTP server on ``127.0.0.1`` (``tests._board_stub``) that records each request.

Tier note: these tests open loopback sockets and spawn the CLI and the MCP server, so by the
fleet vocabulary they are integration-tier; the project keeps one flat ``tests/`` directory.
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap  # noqa: E401, E702, I001
import tests._store_guard  # noqa: F401, I001 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import json
import subprocess
import unittest
import unittest.mock

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

from sandesh import _toon  # noqa: E402
from sandesh import sandesh_db as s  # noqa: E402
from tests._board_stub import start_board_stub  # noqa: E402
from tests._store_guard import TempStore  # noqa: E402

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_VENV_PYTHON = os.path.join(_REPO_ROOT, ".venv", "bin", "python")
_SUBPROCESS_PYTHON = _VENV_PYTHON if os.path.exists(_VENV_PYTHON) else sys.executable

PROJECT = "Demo"
MAINLINE = f"Mainline - {PROJECT}"
TRACK1 = f"Track 1 - {PROJECT}"
TRACK2 = f"Track 2 - {PROJECT}"
BODY_MARKER = "SECRET-BODY"
PATH = "/api/v2/messages"
SETTLE_S = 0.3        # how long "no further request" is watched for after the expected one
PROXY_VARS = ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
              "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY")


class _ReportWiringBase(TempStore, unittest.TestCase):
    """Project Demo with its Mainline and two Tracks, in a temp store; the process env is
    cleaned of every ``SANDESH_*`` and proxy variable. The board is set per test, so a parent
    message sent in process before it is set posts nothing."""

    maxDiff = None

    def setUp(self):
        env_patch = unittest.mock.patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        for var in [v for v in os.environ if v.startswith("SANDESH_")] + list(PROXY_VARS):
            os.environ.pop(var, None)
        super().setUp()       # TempStore: XDG_DATA_HOME → this test's temp dir
        self.store = s.setup(PROJECT)
        self.con = self.connect()
        s.register(self.con, MAINLINE, kind="mainline", project=PROJECT)
        s.register(self.con, TRACK1, kind="track", project=PROJECT)
        s.register(self.con, TRACK2, kind="track", project=PROJECT)

    # -- fixtures --------------------------------------------------------- #

    def _start_board(self):
        board = start_board_stub(self)
        self.assertEqual(s.set_report_board(self.con, PROJECT, MAINLINE, board.url), "set")
        self.assertEqual(board.requests, [], "setting the board must post nothing")
        return board

    def _child_env(self):
        """The subprocess env: this test's temp store, no ``SANDESH_*``, no proxy."""
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("SANDESH_") and k not in PROXY_VARS}
        env["XDG_DATA_HOME"] = self._tmp.name
        env["PYTHONPATH"] = _REPO_ROOT
        return env

    def _send_parent_in_process(self):
        """A parent message from Mainline to Track 1, sent before any board is set."""
        return s.send(self.con, self.store, MAINLINE, to=[TRACK1], subject="parent",
                      kind="directive", project=PROJECT)

    # -- the store -------------------------------------------------------- #

    def _store_id(self):
        return self.con.execute("SELECT store_id FROM store WHERE id = 1").fetchone()["store_id"]

    def _message(self, mid):
        row = self.con.execute("SELECT * FROM message WHERE id=?", (mid,)).fetchone()
        self.assertIsNotNone(row, f"message #{mid} was not stored")
        return row

    def _message_ids(self):
        return [r["id"] for r in self.con.execute("SELECT id FROM message ORDER BY id")]

    def _sent_at(self, mid):
        return self._message(mid)["created_at"].replace(" ", "T") + "Z"

    # -- the board -------------------------------------------------------- #

    def _one_record(self, board):
        """Exactly one ``POST /api/v2/messages`` with a JSON content type reached ``board``
        (none more within ``SETTLE_S``); its body decoded as UTF-8 JSON."""
        got = board.wait_for(1)
        self.assertEqual([(r.method, r.path) for r in got], [("POST", PATH)],
                         "the surface's send must reach the board with exactly one report")
        got = board.wait_for(2, timeout=SETTLE_S)
        self.assertEqual(len(got), 1, f"the board received more than one request: {got}")
        (request,) = got
        media = (request.header("Content-Type") or "").partition(";")[0].strip().lower()
        self.assertEqual(media, "application/json")
        self.assertNotIn(BODY_MARKER.encode("utf-8"), request.body,
                         "the report must never carry the body")
        return json.loads(request.body.decode("utf-8"))

    def _send_record(self, mid, subject):
        """The §S2 record of a Mainline → Track 1 (To) + Track 2 (Cc) ``request``."""
        return {
            "version": 1,
            "store": self._store_id(),
            "id": mid,
            "sentAt": self._sent_at(mid),
            "kind": "request",
            "subject": subject,
            "from": {"address": MAINLINE, "project": PROJECT},
            "recipients": [
                {"address": TRACK1, "project": PROJECT, "role": "to"},
                {"address": TRACK2, "project": PROJECT, "role": "cc"},
            ],
        }

    def _reply_record(self, mid, parent, subject):
        """The §S2 record of Track 1's reply to Mainline's ``parent``."""
        return {
            "version": 1,
            "store": self._store_id(),
            "id": mid,
            "inReplyTo": parent,
            "sentAt": self._sent_at(mid),
            "kind": "reply",
            "subject": subject,
            "from": {"address": TRACK1, "project": PROJECT},
            "recipients": [
                {"address": MAINLINE, "project": PROJECT, "role": "to"},
            ],
        }


# --------------------------------------------------------------------------- #
# AC6 — the CLI, as a real subprocess
# --------------------------------------------------------------------------- #

class CliReportWiringTest(_ReportWiringBase):

    def _run_cli(self, *argv):
        return subprocess.run(
            [_SUBPROCESS_PYTHON, "-m", "sandesh.cli", "--format", "toon", "--project", PROJECT,
             *argv],
            cwd=_REPO_ROOT, env=self._child_env(), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120)

    def _envelope(self, proc, verb):
        """Exit 0; stdout is exactly one ``ok: true`` ``verb`` envelope; return its fields."""
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout!r}, stderr={proc.stderr!r}")
        top_level = [line for line in proc.stdout.splitlines() if line and not line[0].isspace()]
        self.assertEqual(top_level, ["axi:"],
                         f"stdout must be exactly one envelope: {proc.stdout!r}")
        decoded = _toon.decode(proc.stdout)
        self.assertEqual(list(decoded), ["axi"], f"stdout={proc.stdout!r}")
        axi = decoded["axi"]
        self.assertEqual(axi["verb"], verb, f"envelope={axi!r}")
        self.assertIs(axi["ok"], True, f"envelope={axi!r}")
        self.assertEqual(axi["warnings"], [], f"envelope={axi!r}")
        return axi

    def test_cli_send_subprocess_posts_the_s2_record_with_the_envelope_id(self):
        board = self._start_board()
        proc = self._run_cli("send", "--from", MAINLINE, "--to", TRACK1, "--cc", TRACK2,
                             "--kind", "request", "--subject", "cli wiring",
                             "--body", BODY_MARKER)
        axi = self._envelope(proc, "send")
        mid = axi["id"]
        self.assertEqual(self._message_ids(), [mid], "the CLI must store exactly its message")
        self.assertEqual(self._message(mid)["subject"], "cli wiring")
        self.assertEqual(
            proc.stderr,
            f"sent #{mid} (with body) from {MAINLINE} → to:[{TRACK1}] cc:[{TRACK2}]\n",
            "the report must add nothing to stderr")

        self.assertEqual(self._one_record(board), self._send_record(mid, "cli wiring"))

    def test_cli_reply_subprocess_posts_the_reply_record_with_in_reply_to(self):
        parent = self._send_parent_in_process()
        board = self._start_board()
        proc = self._run_cli("reply", "--to-msg", str(parent), "--from", TRACK1,
                             "--subject", "cli reply wiring", "--body", BODY_MARKER)
        axi = self._envelope(proc, "reply")
        mid = axi["id"]
        self.assertEqual(axi["re"], parent, f"envelope={axi!r}")
        self.assertEqual(self._message_ids(), [parent, mid],
                         "the CLI must store exactly its reply")
        self.assertEqual(self._message(mid)["in_reply_to"], parent)
        self.assertEqual(proc.stderr, f"replied #{mid} to #{parent}\n",
                         "the report must add nothing to stderr")

        self.assertEqual(self._one_record(board),
                         self._reply_record(mid, parent, "cli reply wiring"))


# --------------------------------------------------------------------------- #
# AC6 — the production MCP server, over a real stdio session
# --------------------------------------------------------------------------- #

class McpReportWiringTest(_ReportWiringBase, unittest.IsolatedAsyncioTestCase):

    def _server_params(self):
        return StdioServerParameters(
            command=_SUBPROCESS_PYTHON, args=["-m", "sandesh.mcp_server"],
            env=self._child_env(), cwd=_REPO_ROOT)

    async def _call(self, tool, arguments):
        """Call ``tool`` on a fresh production server process; return its result value."""
        async with (stdio_client(self._server_params()) as (read, write),
                    ClientSession(read, write) as session):
            await session.initialize()
            result = await session.call_tool(tool, arguments)
        self.assertFalse(result.isError,
                         f"{tool} failed: {[getattr(c, 'text', c) for c in result.content]}")
        structured = result.structuredContent
        self.assertIsNotNone(structured, f"{tool} returned no structured content")
        assert structured is not None     # narrows the type for the checker
        return structured["result"]

    async def test_mcp_sandesh_send_posts_the_s2_record_with_the_returned_id(self):
        board = self._start_board()
        mid = await self._call("sandesh_send", {
            "project_id": PROJECT, "from_addr": MAINLINE, "to": [TRACK1], "cc": [TRACK2],
            "kind": "request", "subject": "mcp wiring", "body": BODY_MARKER})
        self.assertIsInstance(mid, int)
        self.assertEqual(self._message_ids(), [mid], "the tool must store exactly its message")
        self.assertEqual(self._message(mid)["subject"], "mcp wiring")

        self.assertEqual(self._one_record(board), self._send_record(mid, "mcp wiring"))

    async def test_mcp_sandesh_reply_posts_the_reply_record_with_in_reply_to(self):
        parent = self._send_parent_in_process()
        board = self._start_board()
        mid = await self._call("sandesh_reply", {
            "project_id": PROJECT, "parent_id": parent, "from_addr": TRACK1,
            "subject": "mcp reply wiring", "body": BODY_MARKER})
        self.assertIsInstance(mid, int)
        self.assertEqual(self._message_ids(), [parent, mid],
                         "the tool must store exactly its reply")
        self.assertEqual(self._message(mid)["in_reply_to"], parent)

        self.assertEqual(self._one_record(board),
                         self._reply_record(mid, parent, "mcp reply wiring"))


if __name__ == "__main__":
    unittest.main()
