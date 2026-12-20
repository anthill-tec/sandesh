"""test_report_sending_docs.py — the guides describe the record each send reports to a board.

Every sent message's record (never its body) is posted to the Crucible boards of the projects
it touches, after the send commits, best effort within one second. The docs an operator and a
developer read must say so:

- ``docs/USER_GUIDE.md``'s reporting section (a ``##``/``###`` heading naming it) says what each
  report carries (the message id, the sender, the recipients, the subject, the kind), that the
  report is best effort within one second, and that a message sent while its board is down never
  reaches the board's timeline; it no longer says the sending arrives in a later release;
- ``AGENTS.md`` lists the migrations through ``0007-store-identity``, names the ``store`` table in
  its tables list, and says the send path reports the record (``report.py``) after the commit;
- ``README.md`` no longer says the sending arrives in a later release.

That the body is never reported is pinned by ``tests/test_report_docs.py``. Each pin looks inside
the section the text belongs to and matches the meaning, not exact prose (markdown marks
removed, whitespace collapsed, lower-cased).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap

# isort: off
import tests._store_guard  # noqa: F401 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
# isort: on

import re
import unittest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_USER_GUIDE = os.path.join(_REPO_ROOT, "docs", "USER_GUIDE.md")
_AGENTS_MD = os.path.join(_REPO_ROOT, "AGENTS.md")
_README = os.path.join(_REPO_ROOT, "README.md")

_LATER_RELEASE = r"later release"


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


def _assert_no_match(test, pattern, text, why):
    """Fail with the matching excerpt (not the whole document) when ``pattern`` is present."""
    m = re.search(pattern, text)
    if m is not None:
        excerpt = text[max(0, m.start() - 80):m.end() + 40]
        test.fail(f"{why}: found /{pattern}/ in …{excerpt}…")


# ---------------------------------------------------------------------------
# docs/USER_GUIDE.md — the reporting section
# ---------------------------------------------------------------------------

class UserGuideDescribesReportSendingTest(unittest.TestCase):
    """§S4: the user guide's reporting section says what each report carries, that it is
    best effort within one second, and that a message sent while its board is down never
    reaches the timeline; the interim "later release" wording is gone."""

    @classmethod
    def setUpClass(cls):
        raw = _heading_section(_read(_USER_GUIDE), "report")
        cls.section = None if raw is None else _normalized(raw)

    def _section(self):
        if self.section is None:
            self.fail("docs/USER_GUIDE.md has no '##'/'###' section whose heading names "
                      "reporting (a heading containing 'report')")
        return self.section

    def test_reporting_section_names_what_each_report_carries(self):
        section = self._section()
        fields = {
            "the message id": r"\bid\b|\bidentifier\b",
            "the sender": r"\bsender\b",
            "the recipients": r"\brecipients?\b|\baddressees?\b",
            "the subject": r"\bsubject\b",
            "the kind": r"\bkind\b",
        }
        for field, pattern in fields.items():
            with self.subTest(field=field):
                _assert_matches(self, pattern, section,
                                f"the reporting section must say each report carries {field}")

    def test_reporting_section_says_the_report_is_best_effort_within_one_second(self):
        section = self._section()
        _assert_matches(self, r"\bbest[- ]effort\b", section,
                        "the reporting section must say the report is best effort")
        _assert_matches(self, r"\b(1|one)[- ]?(s|sec|secs|seconds?)\b", section,
                        "the reporting section must say the report waits at most one second")

    def test_reporting_section_says_a_message_sent_while_its_board_is_down_never_reaches_the_timeline(self):
        section = self._section()
        _assert_matches(
            self,
            r"\bboards?\b.{0,40}?\b(is|are|was|were)\s+(down|unreachable|offline|unavailable"
            r"|not reachable|not running|not up)\b"
            r"|\b(down|unreachable|offline|unavailable)\b.{0,20}?\bboards?\b",
            section,
            "the reporting section must speak of a board that is down")
        _assert_matches(
            self,
            r"\b(never|not|no)\b.{0,80}?\btimeline\b"
            r"|\btimeline\b.{0,80}?\b(never|not|missing|lost|absent)\b",
            section,
            "the reporting section must say such a message never reaches the board's timeline")

    def test_reporting_section_no_longer_says_sending_arrives_in_a_later_release(self):
        _assert_no_match(self, _LATER_RELEASE, self._section(),
                         "the reporting section must describe the sending, not defer it")


# ---------------------------------------------------------------------------
# AGENTS.md — the migrations line, the store table, the send path
# ---------------------------------------------------------------------------

class AgentsMdDescribesReportSendingTest(unittest.TestCase):
    """§S4: AGENTS.md lists the migrations through 0007, names the ``store`` table and says
    the send path reports the record after the commit."""

    @classmethod
    def setUpClass(cls):
        cls.text = _read(_AGENTS_MD)

    def test_file_layout_migrations_line_lists_through_0007(self):
        lines = [ln for ln in self.text.splitlines() if re.search(r"\bmigrations/\s", ln)]
        self.assertEqual(len(lines), 1,
                         f"AGENTS.md's file layout must have exactly one `migrations/` line; "
                         f"found {len(lines)}")
        line = lines[0]
        self.assertIn("0001-baseline", line,
                      "the migrations line must still start the list at 0001-baseline")
        self.assertIn("0007-store-identity", line,
                      f"the migrations line must list through 0007-store-identity; "
                      f"it reads {line.strip()!r}")

    def test_tables_list_names_the_store_table(self):
        rows = [ln for ln in self.text.splitlines() if re.match(r"^\| `store` \|", ln)]
        self.assertEqual(len(rows), 1,
                         f"AGENTS.md's tables list must have exactly one `store` row; "
                         f"found {len(rows)}")
        self.assertIn("store_id", rows[0],
                      "the `store` table row must name its `store_id` column")

    def test_names_the_report_module(self):
        _assert_matches(self, r"\breport\.py\b", self.text,
                        "AGENTS.md must name the report.py module")

    def test_send_path_reports_the_record_after_the_commit(self):
        _assert_matches(
            self,
            r"\breport(s|ed|ing)?\b.{0,120}?\bafter\b.{0,40}?\bcommit"
            r"|\bafter\b.{0,40}?\bcommit.{0,120}?\breport(s|ed|ing)?\b",
            _normalized(self.text),
            "AGENTS.md must say send() reports the record after the commit")


# ---------------------------------------------------------------------------
# README.md — the interim wording is gone
# ---------------------------------------------------------------------------

class ReadmeDescribesReportSendingTest(unittest.TestCase):
    """§S4: the README no longer defers the sending to a later release."""

    def test_readme_no_longer_says_sending_arrives_in_a_later_release(self):
        _assert_no_match(self, _LATER_RELEASE, _normalized(_read(_README)),
                         "README.md must describe the sending, not defer it")


if __name__ == "__main__":
    unittest.main()
