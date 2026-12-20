"""test_mcp_report_tool.py — the `sandesh_report` MCP tool (CR-SAN-056 §S4, AC5).

A project names the Crucible board it reports to; `sandesh_report` sets, clears
and reads that setting over MCP, calling the same library functions as the
`sandesh report` CLI verb (`set_report_board`, `clear_report_board`,
`report_board` in sandesh_db).

The tests drive the production server's tool through the in-process FastMCP
harness (`mcp_server.mcp.call_tool` / `list_tools`, as test_mcp_lifecycle_tools.py
does for `sandesh_archive`) against a temp store per test, and read side-effects
back through the library on a fresh connection.

The result is structured: `project`, `board` (the URL, or None) and, after a
write, `result` (`set` | `already` | `cleared` | `absent`) — the fields of the
CLI's `report` envelope.

  python-crucible.py test --tests tests.test_mcp_report_tool --agent <id>
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap

# isort: off
import tests._store_guard  # noqa: F401 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
# isort: on

import json
import shutil
import tempfile
import unittest
from typing import Any

from mcp.server.fastmcp.exceptions import ToolError

from sandesh import mcp_server
from sandesh import sandesh_db as sdb

PROJ = "Demo"
OTHER = "Other"
MAINLINE = "Mainline - Demo"
TRACK1 = "Track 1 - Demo"
MAINLINE_OTHER = "Mainline - Other"
BOARD = "http://localhost:3849"
BOARD2 = "https://board.example:8443/crucible"

TOOL = "sandesh_report"


def _report(result) -> Any:
    """Unwrap FastMCP.call_tool's converted return into the tool's result dict.

    FastMCP returns (content, structured). A dict-returning tool's structured
    output is either the dict itself (a `dict[str, ...]` annotation) or the dict
    wrapped as {"result": {...}} (a bare `dict` annotation). The tool's own dict
    carries a `result` key whose value is a string, so only a dict under
    `result` is taken as the wrapper. Otherwise the first TextContent's JSON."""
    if isinstance(result, tuple):
        content, structured = result
        if isinstance(structured, dict):
            inner = structured.get("result")
            if isinstance(inner, dict):
                return inner
            if "project" in structured:
                return structured
        result = content
    if isinstance(result, list) and result:
        text = getattr(result[0], "text", result[0])
        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return text
    return result


class _ReportToolBase(unittest.IsolatedAsyncioTestCase):
    """A temp store with two enrolled, active projects (Demo and Other)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sandesh-mcp-report-test-")
        self._prev_xdg = os.environ.get("XDG_DATA_HOME")
        self._prev_proj = os.environ.get("SANDESH_PROJECT")
        os.environ["XDG_DATA_HOME"] = self.tmp
        os.environ.pop("SANDESH_PROJECT", None)  # tests opt in explicitly

        sdb.setup(PROJ)
        sdb.setup(OTHER)
        con = sdb.connect()
        try:
            sdb.register(con, MAINLINE, kind="mainline", project=PROJ)
            sdb.register(con, TRACK1, kind="track", project=PROJ)
            sdb.register(con, MAINLINE_OTHER, kind="mainline", project=OTHER)
        finally:
            con.close()

    def tearDown(self):
        for k, v in (("XDG_DATA_HOME", self._prev_xdg),
                     ("SANDESH_PROJECT", self._prev_proj)):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _stored(self, project=PROJ):
        """The board the library reads back on a fresh connection."""
        con = sdb.connect()
        try:
            return sdb.report_board(con, project)
        finally:
            con.close()

    def _preset(self, board=BOARD):
        """Store a board through the library (setup for the MCP call under test)."""
        con = sdb.connect()
        try:
            self.assertEqual(sdb.set_report_board(con, PROJ, MAINLINE, board), "set")
        finally:
            con.close()

    async def _call(self, args) -> dict:
        data = _report(await mcp_server.mcp.call_tool(TOOL, args))
        self.assertIsInstance(data, dict, f"{TOOL} must return a structured dict; got {data!r}")
        return data

    def _assert_tool_refusal(self, exc):
        """A refusal raised by sandesh_report itself — not FastMCP's unknown-tool error."""
        msg = str(exc)
        self.assertNotIn(
            "Unknown tool", msg,
            f"the refusal must come from sandesh_report itself; got: {msg!r}",
        )


# ---------------------------------------------------------------------------
# Inventory: the server lists 13 tools, including sandesh_report
# ---------------------------------------------------------------------------

class ReportToolInventoryTest(_ReportToolBase):
    """§S4 / AC5: the server lists 13 tools, sandesh_report among them, with the
    §S4 parameters — project_id required; by, board and off optional."""

    async def test_list_tools_returns_exactly_thirteen_tools_including_sandesh_report(self):
        tools = await mcp_server.mcp.list_tools()
        names = sorted(t.name for t in tools)
        self.assertIn(TOOL, names, f"{TOOL} missing from list_tools(): {names}")
        self.assertEqual(len(tools), 13, f"Expected exactly 13 tools, got {len(tools)}: {names}")
        self.assertEqual(names.count(TOOL), 1, f"{TOOL} must be listed exactly once: {names}")

    async def test_sandesh_report_schema_requires_only_project_id(self):
        tools = await mcp_server.mcp.list_tools()
        tool = next((t for t in tools if t.name == TOOL), None)
        if tool is None:
            self.fail(f"{TOOL} missing from list_tools(): {sorted(t.name for t in tools)}")
        schema = tool.inputSchema
        props = schema.get("properties", {})
        for param in ("project_id", "by", "board", "off"):
            self.assertIn(param, props, f"{TOOL} must declare '{param}'; got {sorted(props)}")
        self.assertEqual(
            sorted(schema.get("required", [])), ["project_id"],
            f"only project_id is required (by/board/off optional); "
            f"got required={schema.get('required')!r}",
        )


# ---------------------------------------------------------------------------
# Read: board is the URL, then None once cleared
# ---------------------------------------------------------------------------

class ReportToolReadTest(_ReportToolBase):
    """AC5: a read returns `board` as the URL, then null/None once cleared; a read
    takes no `by` and carries no `result`."""

    async def test_read_returns_none_board_when_reporting_is_off(self):
        data = await self._call({"project_id": PROJ})
        self.assertEqual(data, {"project": PROJ, "board": None})

    async def test_read_returns_stored_board_url(self):
        self._preset(BOARD)
        data = await self._call({"project_id": PROJ})
        self.assertEqual(data, {"project": PROJ, "board": BOARD})

    async def test_read_returns_none_after_the_board_is_cleared(self):
        self._preset(BOARD)
        self.assertEqual((await self._call({"project_id": PROJ}))["board"], BOARD)
        await self._call({"project_id": PROJ, "by": MAINLINE, "off": True})
        data = await self._call({"project_id": PROJ})
        self.assertEqual(data, {"project": PROJ, "board": None})

    async def test_read_reads_only_the_named_project(self):
        self._preset(BOARD)
        data = await self._call({"project_id": OTHER})
        self.assertEqual(data, {"project": OTHER, "board": None})

    async def test_read_of_an_archived_project_returns_its_stored_board(self):
        self._preset(BOARD)
        con = sdb.connect()
        try:
            sdb.archive(con, PROJ, MAINLINE)
        finally:
            con.close()
        data = await self._call({"project_id": PROJ})
        self.assertEqual(data, {"project": PROJ, "board": BOARD})

    async def test_read_of_an_unknown_project_raises_toolerror_naming_known_projects(self):
        with self.assertRaises(ToolError) as ctx:
            await self._call({"project_id": "Nope"})
        msg = str(ctx.exception)
        self._assert_tool_refusal(ctx.exception)
        self.assertIn("unknown project 'Nope'", msg)
        self.assertIn("Demo", msg)
        self.assertIn("Other", msg)


# ---------------------------------------------------------------------------
# Writes: result set / already / cleared / absent
# ---------------------------------------------------------------------------

class ReportToolWriteTest(_ReportToolBase):
    """AC5: each write returns `result` (set, already, cleared, absent) with the
    board as it stands after the write, and the library reads the same back."""

    async def test_set_returns_result_set_and_stores_the_board(self):
        data = await self._call({"project_id": PROJ, "by": MAINLINE, "board": BOARD})
        self.assertEqual(data, {"project": PROJ, "board": BOARD, "result": "set"})
        self.assertEqual(self._stored(), BOARD)
        self.assertIsNone(self._stored(OTHER), "setting Demo's board must not touch Other's")

    async def test_set_same_board_again_returns_already(self):
        self._preset(BOARD)
        data = await self._call({"project_id": PROJ, "by": MAINLINE, "board": BOARD})
        self.assertEqual(data, {"project": PROJ, "board": BOARD, "result": "already"})
        self.assertEqual(self._stored(), BOARD)

    async def test_set_a_different_board_returns_set_and_replaces_it(self):
        self._preset(BOARD)
        data = await self._call({"project_id": PROJ, "by": MAINLINE, "board": BOARD2})
        self.assertEqual(data, {"project": PROJ, "board": BOARD2, "result": "set"})
        self.assertEqual(self._stored(), BOARD2)

    async def test_off_returns_result_cleared_and_clears_the_board(self):
        self._preset(BOARD)
        data = await self._call({"project_id": PROJ, "by": MAINLINE, "off": True})
        self.assertEqual(data, {"project": PROJ, "board": None, "result": "cleared"})
        self.assertIsNone(self._stored())

    async def test_off_when_nothing_is_stored_returns_absent(self):
        data = await self._call({"project_id": PROJ, "by": MAINLINE, "off": True})
        self.assertEqual(data, {"project": PROJ, "board": None, "result": "absent"})
        self.assertIsNone(self._stored())

    async def test_full_round_trip_set_already_cleared_absent(self):
        args_set = {"project_id": PROJ, "by": MAINLINE, "board": BOARD}
        args_off = {"project_id": PROJ, "by": MAINLINE, "off": True}
        results = [
            (await self._call(args_set))["result"],
            (await self._call(args_set))["result"],
            (await self._call(args_off))["result"],
            (await self._call(args_off))["result"],
        ]
        self.assertEqual(results, ["set", "already", "cleared", "absent"])
        self.assertIsNone(self._stored())


# ---------------------------------------------------------------------------
# Argument combinations: each refused with a ToolError, nothing changed
# ---------------------------------------------------------------------------

class ReportToolArgumentCombinationTest(_ReportToolBase):
    """§S4 / AC5: `board` with `off`, a write without `by`, and `by` with neither
    `board` nor `off` each raise a ToolError and leave the setting unchanged."""

    async def test_board_with_off_raises_toolerror_and_changes_nothing(self):
        self._preset(BOARD)
        with self.assertRaises(ToolError) as ctx:
            await self._call({"project_id": PROJ, "by": MAINLINE,
                              "board": BOARD2, "off": True})
        self._assert_tool_refusal(ctx.exception)
        self.assertEqual(self._stored(), BOARD)

    async def test_set_without_by_raises_toolerror_and_stores_nothing(self):
        with self.assertRaises(ToolError) as ctx:
            await self._call({"project_id": PROJ, "board": BOARD})
        self._assert_tool_refusal(ctx.exception)
        self.assertIsNone(self._stored())

    async def test_off_without_by_raises_toolerror_and_keeps_the_board(self):
        self._preset(BOARD)
        with self.assertRaises(ToolError) as ctx:
            await self._call({"project_id": PROJ, "off": True})
        self._assert_tool_refusal(ctx.exception)
        self.assertEqual(self._stored(), BOARD)

    async def test_by_alone_raises_toolerror_rather_than_reading(self):
        self._preset(BOARD)
        with self.assertRaises(ToolError) as ctx:
            await self._call({"project_id": PROJ, "by": MAINLINE})
        self._assert_tool_refusal(ctx.exception)
        self.assertEqual(self._stored(), BOARD)


# ---------------------------------------------------------------------------
# Library refusals map to a ToolError
# ---------------------------------------------------------------------------

class ReportToolRefusalMappingTest(_ReportToolBase):
    """§S4 / AC5: a library refusal maps to a ToolError carrying the library's
    message (as sandesh_archive maps a PermissionError), and changes nothing."""

    async def test_track_by_is_refused_naming_the_projects_mainline(self):
        with self.assertRaises(ToolError) as ctx:
            await self._call({"project_id": PROJ, "by": TRACK1, "board": BOARD})
        self._assert_tool_refusal(ctx.exception)
        self.assertIn("Mainline - Demo", str(ctx.exception))
        self.assertIsNone(self._stored())

    async def test_other_projects_mainline_is_refused_on_off(self):
        self._preset(BOARD)
        with self.assertRaises(ToolError) as ctx:
            await self._call({"project_id": PROJ, "by": MAINLINE_OTHER, "off": True})
        self._assert_tool_refusal(ctx.exception)
        self.assertIn("Mainline - Demo", str(ctx.exception))
        self.assertEqual(self._stored(), BOARD)

    async def test_non_http_board_is_refused_naming_the_requirement(self):
        with self.assertRaises(ToolError) as ctx:
            await self._call({"project_id": PROJ, "by": MAINLINE, "board": "ftp://host/x"})
        self._assert_tool_refusal(ctx.exception)
        self.assertIn("http or https", str(ctx.exception))
        self.assertIsNone(self._stored())

    async def test_set_on_an_archived_project_is_refused(self):
        con = sdb.connect()
        try:
            sdb.archive(con, PROJ, MAINLINE)
        finally:
            con.close()
        with self.assertRaises(ToolError) as ctx:
            await self._call({"project_id": PROJ, "by": MAINLINE, "board": BOARD})
        self._assert_tool_refusal(ctx.exception)
        self.assertIn("is archived", str(ctx.exception))
        self.assertIsNone(self._stored())


# ---------------------------------------------------------------------------
# project_id is required: no $SANDESH_PROJECT fallback
# ---------------------------------------------------------------------------

class ReportToolRequiresProjectIdTest(_ReportToolBase):
    """§S4 / AC5: project_id is required — a call without it is refused even when
    $SANDESH_PROJECT names a valid project; nothing is read or written."""

    async def test_read_without_project_id_is_refused_even_with_env_set(self):
        os.environ["SANDESH_PROJECT"] = PROJ
        with self.assertRaises(ToolError) as ctx:
            await self._call({})
        msg = str(ctx.exception)
        self._assert_tool_refusal(ctx.exception)
        self.assertIn("project_id", msg)
        self.assertIn("Field required", msg)

    async def test_set_without_project_id_is_refused_and_stores_nothing(self):
        os.environ["SANDESH_PROJECT"] = PROJ
        with self.assertRaises(ToolError) as ctx:
            await self._call({"by": MAINLINE, "board": BOARD})
        msg = str(ctx.exception)
        self._assert_tool_refusal(ctx.exception)
        self.assertIn("project_id", msg)
        self.assertIn("Field required", msg)
        self.assertIsNone(self._stored())


if __name__ == "__main__":
    unittest.main(verbosity=2)
