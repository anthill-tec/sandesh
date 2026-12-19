"""test_report_board.py — a project's Mainline sets, clears and reads its report board.

Covers (CR-SAN-056 §S2, AC2 + AC3), against the library in ``sandesh.sandesh_db``:

  * ``set_report_board(con, project_id, by, board)`` → ``"set"`` | ``"already"``;
  * ``clear_report_board(con, project_id, by)`` → ``"cleared"`` | ``"absent"``;
  * ``report_board(con, project_id)`` → the stored URL or ``None``, whatever the
    project's state, for any caller;
  * the refusals: a ``by`` that is not the project's own Mainline (``PermissionError``,
    as for ``archive``, naming ``Mainline - <project>``); an archived or tombstoned
    project; an unknown project (``_require_active_project``'s error for set and
    clear, ``require_known_project``'s for the read); a board that is not an absolute
    http(s) URL with a host, or carries a query, a fragment, user info or surrounding
    whitespace (``ValueError`` naming the requirement). Each refusal leaves the
    stored value unchanged.

The stored value is read back through the ``project.report_board`` column (added by
migration 0006) wherever a test proves a refusal changed nothing, so that proof does
not lean on the read function under test. Every test runs against its own temp store
(``TempStore`` sets ``XDG_DATA_HOME``).
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap  # noqa: E401, E702, I001
import tests._store_guard  # noqa: F401, I001 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import unittest

from sandesh import sandesh_db as s  # noqa: E402
from tests._store_guard import TempStore  # noqa: E402

PROJECT = "Demo"
OTHER = "Other"
MAINLINE = "Mainline - Demo"
TRACK = "Track 1 - Demo"
OTHER_MAINLINE = "Mainline - Other"
ADMIN = "ops"
BOARD = "http://localhost:3849"
SEEDED = "http://seeded.example:3849/crucible"


class _ReportBoardBase(TempStore, unittest.TestCase):
    """Two active projects, Demo and Other, each with its Mainline (Demo also a
    Track), and a super-admin, in a fresh temp store."""

    def setUp(self):
        super().setUp()
        s.setup(PROJECT)
        s.setup(OTHER)
        self.con = self.connect()
        s.register(self.con, MAINLINE, kind="mainline", project=PROJECT)
        s.register(self.con, TRACK, kind="track", project=PROJECT)
        s.register(self.con, OTHER_MAINLINE, kind="mainline", project=OTHER)
        s.assign_admin(self.con, ADMIN)

    # -- helpers ---------------------------------------------------------- #

    def _stored(self, project_id=PROJECT):
        """The raw ``project.report_board`` column for ``project_id``."""
        row = self.con.execute(
            "SELECT report_board FROM project WHERE project_id=?",
            (project_id,)).fetchone()
        self.assertIsNotNone(row, f"no project row for {project_id!r}")
        return row["report_board"]

    def _seed(self, board, project_id=PROJECT):
        """Store ``board`` directly in the column (not through the SUT)."""
        self.con.execute(
            "UPDATE project SET report_board=? WHERE project_id=?",
            (board, project_id))
        self.con.commit()

    def _archive(self):
        s.archive(self.con, PROJECT, MAINLINE, wait_secs=0)
        self.assertEqual(s.project_state(self.con, PROJECT), "archived")

    def _tombstone(self):
        self._archive()
        s.tombstone_project(self.con, PROJECT, ADMIN, wait_secs=0)
        self.assertEqual(s.project_state(self.con, PROJECT), "tombstoned")


# --------------------------------------------------------------------------- #
# AC2 — set, read, clear
# --------------------------------------------------------------------------- #

class ReportBoardSetClearReadTest(_ReportBoardBase):
    """AC2: the set → already → cleared → absent lifecycle, and the read-back."""

    def test_set_returns_set_and_read_returns_the_url(self):
        self.assertIsNone(self._stored())
        self.assertEqual(
            s.set_report_board(self.con, PROJECT, MAINLINE, BOARD), "set")
        self.assertEqual(s.report_board(self.con, PROJECT), BOARD)
        self.assertEqual(self._stored(), BOARD)
        # The other project is untouched.
        self.assertIsNone(self._stored(OTHER))
        self.assertIsNone(s.report_board(self.con, OTHER))

    def test_setting_the_same_board_again_returns_already(self):
        s.set_report_board(self.con, PROJECT, MAINLINE, BOARD)
        self.assertEqual(
            s.set_report_board(self.con, PROJECT, MAINLINE, BOARD), "already")
        self.assertEqual(s.report_board(self.con, PROJECT), BOARD)

    def test_setting_a_different_board_replaces_it_and_returns_set(self):
        s.set_report_board(self.con, PROJECT, MAINLINE, BOARD)
        other = "https://board.example/crucible"
        self.assertEqual(
            s.set_report_board(self.con, PROJECT, MAINLINE, other), "set")
        self.assertEqual(s.report_board(self.con, PROJECT), other)

    def test_clear_returns_cleared_then_absent_and_read_returns_none(self):
        s.set_report_board(self.con, PROJECT, MAINLINE, BOARD)
        self.assertEqual(
            s.clear_report_board(self.con, PROJECT, MAINLINE), "cleared")
        self.assertIsNone(s.report_board(self.con, PROJECT))
        self.assertIsNone(self._stored())
        self.assertEqual(
            s.clear_report_board(self.con, PROJECT, MAINLINE), "absent")
        self.assertIsNone(s.report_board(self.con, PROJECT))

    def test_clear_with_nothing_stored_returns_absent(self):
        self.assertEqual(
            s.clear_report_board(self.con, PROJECT, MAINLINE), "absent")
        self.assertIsNone(self._stored())

    def test_read_with_nothing_stored_returns_none(self):
        self.assertIsNone(s.report_board(self.con, PROJECT))

    def test_the_whole_cycle_persists_across_connections(self):
        s.set_report_board(self.con, PROJECT, MAINLINE, BOARD)
        fresh = self.connect()
        self.assertEqual(s.report_board(fresh, PROJECT), BOARD)
        s.clear_report_board(self.con, PROJECT, MAINLINE)
        self.assertIsNone(s.report_board(self.connect(), PROJECT))


class ReportBoardAcceptedUrlTest(_ReportBoardBase):
    """AC2: an upper-case scheme, a port, a path and a trailing slash are accepted
    and stored exactly as given."""

    def _assert_stored_as_given(self, board):
        self.assertEqual(
            s.set_report_board(self.con, PROJECT, MAINLINE, board), "set")
        self.assertEqual(s.report_board(self.con, PROJECT), board)
        self.assertEqual(self._stored(), board)

    def test_upper_case_https_scheme_with_port_and_path_is_stored_as_given(self):
        self._assert_stored_as_given("HTTPS://board.example:8443/crucible")

    def test_trailing_slash_is_stored_as_given(self):
        self._assert_stored_as_given("http://localhost:3849/")

    def test_https_with_a_trailing_slash_on_a_path_is_stored_as_given(self):
        self._assert_stored_as_given("https://board.example/crucible/")

    def test_a_trailing_slash_board_differs_from_the_bare_board(self):
        s.set_report_board(self.con, PROJECT, MAINLINE, BOARD)
        self.assertEqual(
            s.set_report_board(self.con, PROJECT, MAINLINE, BOARD + "/"), "set")
        self.assertEqual(s.report_board(self.con, PROJECT), BOARD + "/")


class ReportBoardReadAfterLifecycleTest(_ReportBoardBase):
    """AC2 / §S2: the read returns the stored board whatever the project's state."""

    def test_archived_project_still_reads_its_board(self):
        s.set_report_board(self.con, PROJECT, MAINLINE, BOARD)
        self._archive()
        self.assertEqual(s.report_board(self.con, PROJECT), BOARD)

    def test_tombstoned_project_still_reads_its_board(self):
        s.set_report_board(self.con, PROJECT, MAINLINE, BOARD)
        self._tombstone()
        self.assertEqual(s.report_board(self.con, PROJECT), BOARD)

    def test_archived_project_with_no_board_reads_none(self):
        self._archive()
        self.assertIsNone(s.report_board(self.con, PROJECT))


# --------------------------------------------------------------------------- #
# AC3 — refusals, each leaving the stored value unchanged
# --------------------------------------------------------------------------- #

class ReportBoardRefusedCallerTest(_ReportBoardBase):
    """AC3: only the project's own Mainline sets or clears its board."""

    def setUp(self):
        super().setUp()
        self._seed(SEEDED)

    def _assert_refused(self, call):
        self.assertEqual(self._stored(), SEEDED)
        with self.assertRaises(PermissionError) as ctx:
            call()
        self.assertIn(MAINLINE, str(ctx.exception))
        self.assertEqual(self._stored(), SEEDED)

    def test_set_by_a_track_is_refused_naming_the_mainline(self):
        self._assert_refused(
            lambda: s.set_report_board(self.con, PROJECT, TRACK, BOARD))

    def test_set_by_another_projects_mainline_is_refused_naming_the_mainline(self):
        self._assert_refused(
            lambda: s.set_report_board(self.con, PROJECT, OTHER_MAINLINE, BOARD))

    def test_clear_by_a_track_is_refused_naming_the_mainline(self):
        self._assert_refused(
            lambda: s.clear_report_board(self.con, PROJECT, TRACK))

    def test_clear_by_another_projects_mainline_is_refused_naming_the_mainline(self):
        self._assert_refused(
            lambda: s.clear_report_board(self.con, PROJECT, OTHER_MAINLINE))

    def test_set_by_the_admin_is_refused_naming_the_mainline(self):
        self._assert_refused(
            lambda: s.set_report_board(self.con, PROJECT, ADMIN, BOARD))

    def test_refused_caller_cannot_set_a_board_on_an_unset_project(self):
        self._seed(None)
        with self.assertRaises(PermissionError) as ctx:
            s.set_report_board(self.con, PROJECT, TRACK, BOARD)
        self.assertIn(MAINLINE, str(ctx.exception))
        self.assertIsNone(self._stored())


class ReportBoardRefusedProjectStateTest(_ReportBoardBase):
    """AC3: an archived or tombstoned project's board is neither set nor cleared."""

    def _assert_refused(self, call):
        before = self._stored()
        with self.assertRaises(ValueError) as ctx:
            call()
        self.assertIn(f"'{PROJECT}'", str(ctx.exception))
        self.assertEqual(self._stored(), before)

    def test_set_on_an_archived_project_is_refused(self):
        self._seed(SEEDED)
        self._archive()
        self._assert_refused(
            lambda: s.set_report_board(self.con, PROJECT, MAINLINE, BOARD))
        self.assertEqual(self._stored(), SEEDED)

    def test_clear_on_an_archived_project_is_refused(self):
        self._seed(SEEDED)
        self._archive()
        self._assert_refused(
            lambda: s.clear_report_board(self.con, PROJECT, MAINLINE))
        self.assertEqual(self._stored(), SEEDED)

    def test_set_on_a_tombstoned_project_is_refused(self):
        self._seed(SEEDED)
        self._tombstone()
        self._assert_refused(
            lambda: s.set_report_board(self.con, PROJECT, MAINLINE, BOARD))
        self.assertEqual(self._stored(), SEEDED)

    def test_clear_on_a_tombstoned_project_is_refused(self):
        self._seed(SEEDED)
        self._tombstone()
        self._assert_refused(
            lambda: s.clear_report_board(self.con, PROJECT, MAINLINE))
        self.assertEqual(self._stored(), SEEDED)

    def test_set_on_an_archived_project_with_no_board_stores_nothing(self):
        self._archive()
        self._assert_refused(
            lambda: s.set_report_board(self.con, PROJECT, MAINLINE, BOARD))
        self.assertIsNone(self._stored())


class ReportBoardUnknownProjectTest(_ReportBoardBase):
    """AC3: an unknown project is refused — set and clear with
    ``_require_active_project``'s error, the read with ``require_known_project``'s."""

    UNKNOWN = "Nope"

    def _project_rows(self):
        return [r["project_id"] for r in self.con.execute(
            "SELECT project_id FROM project ORDER BY project_id")]

    def test_set_on_an_unknown_project_is_refused_with_the_active_project_error(self):
        before = self._project_rows()
        with self.assertRaises(ValueError) as ctx:
            s.set_report_board(
                self.con, self.UNKNOWN, f"Mainline - {self.UNKNOWN}", BOARD)
        self.assertEqual(str(ctx.exception), f"unknown project '{self.UNKNOWN}'")
        self.assertEqual(self._project_rows(), before)
        self.assertIsNone(s.project_state(self.con, self.UNKNOWN))

    def test_clear_on_an_unknown_project_is_refused_with_the_active_project_error(self):
        before = self._project_rows()
        with self.assertRaises(ValueError) as ctx:
            s.clear_report_board(
                self.con, self.UNKNOWN, f"Mainline - {self.UNKNOWN}")
        self.assertEqual(str(ctx.exception), f"unknown project '{self.UNKNOWN}'")
        self.assertEqual(self._project_rows(), before)

    def _known_project_error(self, project_id):
        with self.assertRaises(ValueError) as ctx:
            s.require_known_project(self.con, project_id)
        return str(ctx.exception)

    def test_read_of_an_unknown_project_names_the_known_projects(self):
        self._seed(SEEDED)
        expected = self._known_project_error(self.UNKNOWN)
        with self.assertRaises(ValueError) as ctx:
            s.report_board(self.con, self.UNKNOWN)
        self.assertEqual(str(ctx.exception), expected)
        self.assertIn(f"known projects: {PROJECT}, {OTHER}", str(ctx.exception))
        self.assertEqual(self._stored(), SEEDED)

    def test_read_of_a_miscased_project_suggests_the_known_one(self):
        expected = self._known_project_error("demo")
        with self.assertRaises(ValueError) as ctx:
            s.report_board(self.con, "demo")
        self.assertEqual(str(ctx.exception), expected)
        self.assertIn(f"did you mean '{PROJECT}'?", str(ctx.exception))


class ReportBoardRefusedUrlTest(_ReportBoardBase):
    """AC3: a board that breaks §S2's URL requirement is refused with a
    ``ValueError`` naming the requirement it breaks, and the stored value (a board
    already set, or none) is unchanged."""

    # board → a word the refusal must contain (case-insensitive), naming the
    # requirement: an absolute http(s) URL, with a host, without a query, a
    # fragment, user info or leading/trailing whitespace. None of the inputs
    # contains its own word, so echoing the input does not satisfy the pin.
    REFUSED = [
        ("localhost:3849", "http"),
        ("ftp://host/x", "http"),
        ("http://", "host"),
        ("", "http"),
        ("http://h/?x=1", "query"),
        ("http://h/#f", "fragment"),
        ("http://u@h/", "user"),
        (" http://h", "whitespace"),
        ("http://h ", "whitespace"),
    ]

    def _assert_all_refused(self, expected_stored):
        for board, requirement in self.REFUSED:
            with self.subTest(board=board):
                with self.assertRaises(ValueError) as ctx:
                    s.set_report_board(self.con, PROJECT, MAINLINE, board)
                self.assertIn(requirement, str(ctx.exception).lower())
                self.assertEqual(self._stored(), expected_stored)

    def test_bad_boards_are_refused_leaving_a_stored_board_unchanged(self):
        self._seed(SEEDED)
        self._assert_all_refused(SEEDED)

    def test_bad_boards_are_refused_leaving_no_board_stored(self):
        self._assert_all_refused(None)

    def test_a_refused_board_does_not_block_a_later_valid_set(self):
        with self.assertRaises(ValueError):
            s.set_report_board(self.con, PROJECT, MAINLINE, "ftp://host/x")
        self.assertEqual(
            s.set_report_board(self.con, PROJECT, MAINLINE, BOARD), "set")
        self.assertEqual(self._stored(), BOARD)


class ReportBoardRefusedWhitespaceAndMalformedUrlTest(_ReportBoardBase):
    """AC2: a board with whitespace or a control character anywhere in it (which
    ``urlsplit`` would silently strip) and a board ``urlsplit`` cannot parse are
    refused with a ``ValueError`` naming the requirement, and the stored value
    (a board, or none) is unchanged."""

    WHITESPACE = [
        "http://h/a\nb",
        "http://h/\tx",
        "http://h/a b",
        "http://h/a\rb",
        "http://h\x00/a",
        "http://h/a\x7fb",
        "http://h:38\t49/",
    ]

    def _assert_refused(self, board, *needles):
        with self.assertRaises(ValueError) as ctx:
            s.set_report_board(self.con, PROJECT, MAINLINE, board)
        message = str(ctx.exception).lower()
        for needle in needles:
            self.assertIn(needle, message)
        return message

    def test_inner_whitespace_or_control_characters_are_refused_leaving_a_stored_board(self):
        self._seed(SEEDED)
        for board in self.WHITESPACE:
            with self.subTest(board=board):
                self._assert_refused(board, "whitespace", "control")
                self.assertEqual(self._stored(), SEEDED)

    def test_inner_whitespace_or_control_characters_are_refused_leaving_no_board(self):
        for board in self.WHITESPACE:
            with self.subTest(board=board):
                self._assert_refused(board, "whitespace", "control")
                self.assertIsNone(self._stored())

    def test_an_unparsable_ipv6_host_is_refused_as_not_a_valid_url(self):
        self._seed(SEEDED)
        message = self._assert_refused("http://[::1", "report board is not a valid url")
        self.assertIn("ipv6", message, "the refusal keeps urlsplit's reason")
        self.assertEqual(self._stored(), SEEDED)


if __name__ == "__main__":
    unittest.main()
