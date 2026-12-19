"""test_report_docs.py — the guides describe reporting a project to a Crucible board.

A project's Mainline can name the Crucible board the project reports to (``sandesh report``,
the MCP tool ``sandesh_report``). The docs an operator and an agent read must say so:

- ``docs/USER_GUIDE.md`` has a section on reporting (a ``##``/``###`` heading naming it) that
  shows ``sandesh report``, says reporting is off by default, shows the project's Mainline turning
  it on (``--board``) and off (``--off``), and says a message's body is never reported;
- ``CLAUDE.md`` lists the migrations through ``0006-project-report-board`` in its file layout,
  and its tables list names the ``project`` table's new ``report_board`` column;
- the MCP server's ``instructions`` and its ``sandesh://usage`` resource name ``sandesh_report``.

Covers CR-SAN-056 §S5 and AC6. Each pin looks inside the section the text belongs to, and
matches the meaning, not exact prose (markdown marks removed, whitespace collapsed, lower-cased).
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap
import tests._store_guard  # noqa: F401 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import os
import re
import sys
import unittest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from sandesh import mcp_server  # noqa: E402

_USER_GUIDE = os.path.join(_REPO_ROOT, "docs", "USER_GUIDE.md")
_CLAUDE_MD = os.path.join(_REPO_ROOT, "CLAUDE.md")
_README = os.path.join(_REPO_ROOT, "README.md")


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _normalized(text):
    """Markdown emphasis and code marks removed, whitespace collapsed, lower-cased —
    so a pin survives line wrapping and formatting."""
    text = text.replace("`", "").replace("*", "")
    return re.sub(r"\s+", " ", text).strip().lower()


def _heading_section(markdown, word):
    """The first ``##`` or ``###`` section whose heading contains ``word`` (any case),
    with its subsections, up to the next heading of the same or a higher level.
    ``None`` when no such heading exists."""
    lines = markdown.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"^(#{2,3}) (.*)$", line)
        if m and word in m.group(2).lower():
            level = len(m.group(1))
            out = [line]
            for nxt in lines[i + 1:]:
                h = re.match(r"^(#{1,6}) ", nxt)
                if h and len(h.group(1)) <= level:
                    break
                out.append(nxt)
            return "\n".join(out)
    return None


def _assert_matches(test, pattern, text, why):
    """Fail with a short message (not the whole document) when ``pattern`` is absent."""
    if re.search(pattern, text) is None:
        test.fail(f"{why}: no match for /{pattern}/")


# ---------------------------------------------------------------------------
# docs/USER_GUIDE.md — the reporting section
# ---------------------------------------------------------------------------

class UserGuideDescribesReportingTest(unittest.TestCase):
    """§S5: the user guide's reporting section says what ``sandesh report`` does, that
    reporting is off by default, how the Mainline turns it on and off, and that a
    message's body is never reported."""

    @classmethod
    def setUpClass(cls):
        raw = _heading_section(_read(_USER_GUIDE), "report")
        cls.section = None if raw is None else _normalized(raw)

    def _section(self):
        if self.section is None:
            self.fail("docs/USER_GUIDE.md has no '##'/'###' section whose heading names "
                      "reporting (a heading containing 'report')")
        return self.section

    def test_reporting_section_shows_the_sandesh_report_command(self):
        _assert_matches(self, r"\bsandesh report\b", self._section(),
                        "the reporting section must show the `sandesh report` command")

    def test_reporting_section_says_reporting_is_off_by_default(self):
        _assert_matches(
            self,
            r"(off|disabled|not on) by default"
            r"|by default.{0,60}?(off|disabled|nothing is reported|no board|does not report|is not reported)"
            r"|defaults? to off",
            self._section(),
            "the reporting section must say reporting is off by default")

    def test_reporting_section_shows_the_mainline_turning_reporting_on_and_off(self):
        section = self._section()
        _assert_matches(self, r"--board\b", section,
                        "the reporting section must show turning reporting on with --board")
        _assert_matches(self, r"--off\b", section,
                        "the reporting section must show turning reporting off with --off")
        _assert_matches(self, r"--by mainline - |\bmainline\b", section,
                        "the reporting section must say the project's Mainline turns it on and off")

    def test_reporting_section_says_a_message_body_is_never_reported(self):
        _assert_matches(
            self,
            r"\bbod(y|ies)\b.{0,80}?\b(never|not)\b.{0,40}?\b(reported|sent|included|leaves?)\b"
            r"|\bnever\b.{0,60}?\b(reports?|sends?|includes?|reported|sent|included)\b.{0,60}?\bbod(y|ies)\b",
            self._section(),
            "the reporting section must say a message's body is never reported")


# ---------------------------------------------------------------------------
# CLAUDE.md — the migration list and the project table's column
# ---------------------------------------------------------------------------

class ClaudeMdDescribesReportBoardSchemaTest(unittest.TestCase):
    """§S5: CLAUDE.md lists the migrations through 0006, and its ``project`` table row
    names the new ``report_board`` column."""

    @classmethod
    def setUpClass(cls):
        cls.text = _read(_CLAUDE_MD)

    def test_file_layout_migrations_line_lists_through_0006(self):
        lines = [ln for ln in self.text.splitlines() if re.search(r"\bmigrations/\s", ln)]
        self.assertEqual(len(lines), 1,
                         f"CLAUDE.md's file layout must have exactly one `migrations/` line; "
                         f"found {len(lines)}")
        line = lines[0]
        self.assertIn("0001-baseline", line,
                      "the migrations line must still start the list at 0001-baseline")
        self.assertIn("0006-project-report-board", line,
                      f"the migrations line must list through 0006-project-report-board; "
                      f"it reads {line.strip()!r}")

    def test_project_table_row_names_the_report_board_column(self):
        rows = [ln for ln in self.text.splitlines() if re.match(r"^\| `project` \|", ln)]
        self.assertEqual(len(rows), 1,
                         f"CLAUDE.md's tables list must have exactly one `project` row; "
                         f"found {len(rows)}")
        self.assertIn("report_board", rows[0],
                      "the `project` table row must name the new `report_board` column")


# ---------------------------------------------------------------------------
# MCP — the server's instructions and the sandesh://usage resource
# ---------------------------------------------------------------------------

class McpDocsNameSandeshReportTest(unittest.IsolatedAsyncioTestCase):
    """§S5: what the production MCP server advertises — its ``instructions`` and its
    ``sandesh://usage`` resource — names the ``sandesh_report`` tool."""

    def test_server_instructions_name_sandesh_report(self):
        instructions = mcp_server.mcp.instructions or ""
        if "sandesh_report" not in instructions:
            self.fail("the MCP server's instructions must name the sandesh_report tool; "
                      "they do not")

    async def test_usage_resource_names_sandesh_report(self):
        contents = list(await mcp_server.mcp.read_resource("sandesh://usage"))
        self.assertEqual(len(contents), 1, "sandesh://usage must return one content block")
        text = contents[0].content
        if not isinstance(text, str):
            self.fail(f"sandesh://usage must serve text, got {type(text).__name__}")
        if not text.startswith("# Sandesh — Usage & Communication Scenarios"):
            self.fail("sandesh://usage must serve the bundled usage document, not the fallback")
        if "sandesh_report" not in text:
            self.fail("the sandesh://usage resource must name the sandesh_report tool; "
                      "it does not")


def _assert_says_the_record_is_sent_best_effort_never_the_body(test, text, where):
    """CR-SAN-057 §S4: ``text`` no longer defers the sending to a later release, and says
    the record (never the body) is sent to the board, best effort."""
    m = re.search(r"later release", text)
    if m is not None:
        excerpt = text[max(0, m.start() - 80):m.end() + 20]
        test.fail(f"{where} still says the sending arrives in a later release: …{excerpt}…")
    _assert_matches(
        test,
        r"\brecords?\b[^.]{0,80}?\b(sent|posted|delivered)\b[^.]{0,60}?\bboards?\b"
        r"|\b(sends?|posts?)\b[^.]{0,60}?\brecords?\b[^.]{0,60}?\bboards?\b",
        text,
        f"{where} must say the record is sent to the board")
    _assert_matches(test, r"\bbest[- ]effort\b", text,
                    f"{where} must say the report is best effort")
    _assert_matches(test, r"\b(never|not|no)\b[^.]{0,40}?\bbod(y|ies)\b", text,
                    f"{where} must say the body is never sent")


class McpDocsSayReportsAreSentTest(unittest.IsolatedAsyncioTestCase):
    """§S1 (CR-SAN-056) and CR-SAN-057 §S4: the MCP server's ``instructions`` and the
    ``sandesh_report`` row of ``sandesh://usage`` say the tool stores the setting, and no longer
    defer the sending to a later release: the record (never the body) is sent to the board,
    best effort."""

    def test_server_instructions_say_the_record_is_sent_best_effort_never_the_body(self):
        text = _normalized(mcp_server.mcp.instructions or "")
        _assert_matches(self, r"sandesh_report[^.]*\bstores?\b", text,
                        "the instructions must say sandesh_report stores the setting")
        _assert_says_the_record_is_sent_best_effort_never_the_body(
            self, text, "the MCP server's instructions")

    async def test_usage_resource_report_row_says_the_record_is_sent_best_effort_never_the_body(self):
        contents = list(await mcp_server.mcp.read_resource("sandesh://usage"))
        text = contents[0].content
        if not isinstance(text, str):
            self.fail(f"sandesh://usage must serve text, got {type(text).__name__}")
        rows = [ln for ln in text.splitlines()
                if ln.startswith("| **`sandesh_report`**")]
        self.assertEqual(len(rows), 1, "sandesh://usage has one sandesh_report tool row")
        _assert_says_the_record_is_sent_best_effort_never_the_body(
            self, _normalized(rows[0]), "the sandesh_report usage row")


# ---------------------------------------------------------------------------
# README.md — the MCP tool list
# ---------------------------------------------------------------------------

class ReadmeListsSandeshReportTest(unittest.TestCase):
    """§S5: the README's MCP tool count and list include ``sandesh_report``."""

    def setUp(self):
        self.readme = _normalized(_read(_README))

    def test_readme_names_sandesh_report(self):
        if "sandesh_report" not in self.readme:
            self.fail("README.md must list the sandesh_report MCP tool; it does not")

    def test_readme_no_longer_counts_twelve_mcp_tools(self):
        for stale in ("12 mcp tools", "twelve tools"):
            with self.subTest(stale=stale):
                if stale in self.readme:
                    self.fail(f"README.md still says {stale!r}; it must count the MCP "
                              "tools with sandesh_report")

    def test_readme_counts_thirteen_mcp_tools(self):
        _assert_matches(self, r"\b(13|thirteen) (mcp )?tools\b", self.readme,
                        "README.md must count 13 MCP tools")


if __name__ == "__main__":
    unittest.main()
