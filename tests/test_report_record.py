"""test_report_record.py — a sent message's record is reported to its project's board.

Covers (CR-SAN-057 §S2, AC2 + AC3), through the in-process library ``sandesh.sandesh_db``:
``send()`` (and ``reply()``, which sends) posts the committed message's record, once, as
``POST <board>/api/v2/messages`` with a JSON body in exactly the §S2 shape:

  ``version`` 1, ``store`` (the store's ``store_id``), ``id``, ``inReplyTo`` (omitted when the
  message replies to nothing), ``sentAt`` (``created_at`` with the space → ``T`` and ``Z``
  appended), ``kind`` (omitted when the message has none), ``subject``, ``from``
  ``{address, project}`` and ``recipients`` ``[{address, project, role}]`` in To-then-Cc order,
  after the ``all-tracks`` expansion. The body, its path and anything derived from it never
  appear in the request.

Every test runs against its own temp store (``TempStore`` sets ``XDG_DATA_HOME``), where project
``Demo`` (``Mainline - Demo``, ``Track 1 - Demo``, ``Track 2 - Demo``) reports to a local stub
board on ``127.0.0.1`` (``tests._board_stub``) that records each request.

Tier note: these tests open a loopback socket (the stub board), so by the fleet vocabulary they
are integration-tier; the project keeps one flat ``tests/`` directory today.
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap  # noqa: E401, E702, I001
import tests._store_guard  # noqa: F401, I001 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import http.client
import json
import re
import sqlite3
import threading
import unittest

from sandesh import sandesh_db as s  # noqa: E402
from tests._board_stub import start_board_stub  # noqa: E402
from tests._store_guard import TempStore  # noqa: E402

PROJECT = "Demo"
MAINLINE = "Mainline - Demo"
TRACK1 = "Track 1 - Demo"
TRACK2 = "Track 2 - Demo"
BODY_MARKER = "SECRET-BODY"     # the AC's body text; never in a report
PATH = "/api/v2/messages"
SENT_AT_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
SETTLE_S = 0.3        # how long "no further request" is watched for after the expected ones


class _ReportRecordBase(TempStore, unittest.TestCase):
    """Project Demo with its Mainline and two Tracks, reporting to a stub board."""

    def setUp(self):
        super().setUp()
        self.store = s.setup(PROJECT)
        self.con = self.connect()
        s.register(self.con, MAINLINE, kind="mainline", project=PROJECT)
        s.register(self.con, TRACK1, kind="track", project=PROJECT)
        s.register(self.con, TRACK2, kind="track", project=PROJECT)
        self.board = start_board_stub(self)
        self.assertEqual(
            s.set_report_board(self.con, PROJECT, MAINLINE, self.board.url), "set")
        self.assertEqual(self.board.requests, [], "setting the board must post nothing")

    # -- helpers ---------------------------------------------------------- #

    def _store_id(self):
        return self.con.execute("SELECT store_id FROM store WHERE id = 1").fetchone()["store_id"]

    def _message(self, mid):
        row = self.con.execute("SELECT * FROM message WHERE id=?", (mid,)).fetchone()
        self.assertIsNotNone(row, f"message #{mid} was not stored")
        return row

    def _stored_recipients(self, mid):
        """The stored recipients in insertion order (``rowid``), as §S2 records them."""
        return [{"address": r["recipient"], "project": PROJECT, "role": r["role"]}
                for r in self.con.execute(
                    "SELECT recipient, role FROM message_recipient "
                    "WHERE message_id=? ORDER BY rowid", (mid,)).fetchall()]

    def _sent_at(self, mid):
        created_at = self._message(mid)["created_at"]
        return created_at.replace(" ", "T") + "Z"

    def _posts(self, count):
        """Exactly ``count`` requests reach the board (none more within ``SETTLE_S``)."""
        got = self.board.wait_for(count)
        self.assertEqual(
            len(got), count,
            f"expected exactly {count} request(s) at the board, got {len(got)}")
        extra = self.board.wait_for(count + 1, timeout=SETTLE_S)
        self.assertEqual(len(extra), count, "the board received more requests than expected")
        return extra

    def _assert_post(self, request):
        """The request is ``POST /api/v2/messages`` with a JSON content type."""
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.path, PATH)
        content_type = request.header("Content-Type")
        self.assertIsNotNone(content_type, "no Content-Type header")
        media, _, params = content_type.partition(";")
        self.assertEqual(media.strip().lower(), "application/json")
        if params.strip():
            self.assertEqual(params.strip().lower().replace(" ", ""), "charset=utf-8")

    def _record(self, request):
        """The request's body decoded as UTF-8 JSON."""
        return json.loads(request.body.decode("utf-8"))


# --------------------------------------------------------------------------- #
# the stub itself — proves the fixture records a POST (a failure below is the SUT's)
# --------------------------------------------------------------------------- #

class BoardStubSanityTest(_ReportRecordBase):

    def test_the_stub_records_a_json_post_made_to_it_directly(self):
        payload = json.dumps({"probe": "Ünïcode — ✓"}).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", self.board.port, timeout=2)
        try:
            conn.request("POST", PATH, body=payload,
                         headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 201)
        finally:
            conn.close()
        (got,) = self._posts(1)
        self._assert_post(got)
        self.assertEqual(got.body, payload)
        self.assertEqual(self._record(got), {"probe": "Ünïcode — ✓"})


# --------------------------------------------------------------------------- #
# AC2 — the record
# --------------------------------------------------------------------------- #

class ReportedRecordShapeTest(_ReportRecordBase):
    """AC2: one POST per send, carrying exactly the §S2 record and nothing of the body."""

    def _send_request(self):
        return s.send(self.con, self.store, MAINLINE, to=[TRACK1], cc=[TRACK2],
                      subject="S", kind="request", body_text=BODY_MARKER, project=PROJECT)

    def test_a_send_posts_exactly_the_s2_record_once(self):
        mid = self._send_request()
        self.assertEqual(self._message(mid)["subject"], "S")
        (got,) = self._posts(1)
        self._assert_post(got)
        record = self._record(got)
        self.assertEqual(record, {
            "version": 1,
            "store": self._store_id(),
            "id": mid,
            "sentAt": self._sent_at(mid),
            "kind": "request",
            "subject": "S",
            "from": {"address": MAINLINE, "project": PROJECT},
            "recipients": [
                {"address": TRACK1, "project": PROJECT, "role": "to"},
                {"address": TRACK2, "project": PROJECT, "role": "cc"},
            ],
        })
        self.assertNotIn("inReplyTo", record)

    def test_sent_at_is_the_stored_created_at_in_utc_iso_form(self):
        mid = self._send_request()
        (got,) = self._posts(1)
        sent_at = self._record(got)["sentAt"]
        self.assertRegex(sent_at, SENT_AT_RE)
        created_at = self._message(mid)["created_at"]
        self.assertEqual(sent_at, created_at.replace(" ", "T") + "Z")

    def test_the_store_is_the_stores_lasting_id_and_the_id_is_the_returned_id(self):
        mid = self._send_request()
        (got,) = self._posts(1)
        record = self._record(got)
        self.assertEqual(record["store"], self._store_id())
        self.assertEqual(record["id"], mid)
        self.assertIsInstance(record["id"], int)
        self.assertIsInstance(record["version"], int)

    def test_the_request_carries_neither_the_body_nor_its_path(self):
        mid = self._send_request()
        body_path = self._message(mid)["body_path"]
        self.assertTrue(body_path, "the fixture must store a body file")
        (got,) = self._posts(1)
        raw = got.body
        self.assertNotIn(BODY_MARKER.encode("utf-8"), raw)
        self.assertNotIn(body_path.encode("utf-8"), raw)
        self.assertNotIn(os.path.basename(body_path).encode("utf-8"), raw)
        self.assertNotIn(json.dumps(body_path)[1:-1].encode("utf-8"), raw)

    def test_recipients_are_in_to_then_cc_order_not_alphabetical(self):
        mid = s.send(self.con, self.store, MAINLINE, to=[TRACK2], cc=[TRACK1],
                     subject="S", kind="request", body_text=BODY_MARKER, project=PROJECT)
        self._message(mid)
        (got,) = self._posts(1)
        self.assertEqual(self._record(got)["recipients"], [
            {"address": TRACK2, "project": PROJECT, "role": "to"},
            {"address": TRACK1, "project": PROJECT, "role": "cc"},
        ])

    def test_a_unicode_subject_round_trips_through_the_utf8_json(self):
        subject = "Ünïcode — ✓"
        mid = s.send(self.con, self.store, MAINLINE, to=[TRACK1], subject=subject,
                     project=PROJECT)
        self.assertEqual(self._message(mid)["subject"], subject)
        (got,) = self._posts(1)
        self._assert_post(got)
        record = self._record(got)
        self.assertEqual(record["subject"], subject)
        self.assertEqual(record["id"], mid)


# --------------------------------------------------------------------------- #
# AC3 — replies, kind-less sends, all-tracks
# --------------------------------------------------------------------------- #

class ReportedRecordVariantsTest(_ReportRecordBase):
    """AC3: a reply's link and kind; no kind key without a kind; expanded recipients."""

    def test_a_reply_reports_in_reply_to_the_parent_and_kind_reply(self):
        parent = s.send(self.con, self.store, MAINLINE, to=[TRACK1], cc=[TRACK2],
                        subject="S", kind="request", body_text=BODY_MARKER, project=PROJECT)
        self._posts(1)
        child = s.reply(self.con, self.store, parent, TRACK1, body_text="ack",
                        project=PROJECT)
        self.assertEqual(self._message(child)["in_reply_to"], parent)
        posts = self._posts(2)
        parent_record, child_record = (self._record(p) for p in posts)
        self.assertEqual(parent_record["id"], parent)
        self.assertNotIn("inReplyTo", parent_record)
        self._assert_post(posts[1])
        self.assertEqual(child_record, {
            "version": 1,
            "store": self._store_id(),
            "id": child,
            "inReplyTo": parent,
            "sentAt": self._sent_at(child),
            "kind": "reply",
            "subject": "Re: S",
            "from": {"address": TRACK1, "project": PROJECT},
            "recipients": [{"address": MAINLINE, "project": PROJECT, "role": "to"}],
        })

    def test_a_send_with_no_kind_reports_no_kind_key(self):
        mid = s.send(self.con, self.store, MAINLINE, to=[TRACK1], subject="S",
                     project=PROJECT)
        self.assertIsNone(self._message(mid)["kind"])
        (got,) = self._posts(1)
        record = self._record(got)
        self.assertNotIn("kind", record)
        self.assertEqual(record, {
            "version": 1,
            "store": self._store_id(),
            "id": mid,
            "sentAt": self._sent_at(mid),
            "subject": "S",
            "from": {"address": MAINLINE, "project": PROJECT},
            "recipients": [{"address": TRACK1, "project": PROJECT, "role": "to"}],
        })

    def test_an_all_tracks_send_reports_the_expanded_recipients_as_stored(self):
        mid = s.send(self.con, self.store, MAINLINE, to=[s.BROADCAST], subject="S",
                     kind="notice", project=PROJECT)
        expected = [
            {"address": TRACK1, "project": PROJECT, "role": "to"},
            {"address": TRACK2, "project": PROJECT, "role": "to"},
        ]
        self.assertEqual(self._stored_recipients(mid), expected)
        (got,) = self._posts(1)
        record = self._record(got)
        self.assertEqual(record["recipients"], expected)
        self.assertNotIn(s.BROADCAST.encode("utf-8"), got.body)
        self.assertEqual(record["id"], mid)
        self.assertEqual(record["kind"], "notice")


# --------------------------------------------------------------------------- #
# §S3 — the record is reported only after send()'s commit
# --------------------------------------------------------------------------- #

class ReportedAfterCommitTest(_ReportRecordBase):
    """§S3: the report follows the commit — when the board receives the record, a second
    connection to the store already sees the message row it names.

    The check runs in the stub's handler thread, before the stub answers (so while ``send()``
    still waits on its post). A reporter run before ``con.commit()`` would leave the row
    uncommitted, and a WAL reader on another connection would not see it."""

    def setUp(self):
        super().setUp()
        self._db_uri = "file:" + os.path.abspath(s.db_path()) + "?mode=ro"
        self._seen = []          # (record id, the row a second connection read, or an error)
        self._checked = threading.Event()
        self.board.on_request = self._read_the_row_from_a_second_connection

    def _read_the_row_from_a_second_connection(self, request):
        try:
            mid = json.loads(request.body.decode("utf-8"))["id"]
            other = sqlite3.connect(self._db_uri, uri=True, timeout=2)
            try:
                row = other.execute("SELECT id, subject FROM message WHERE id=?",
                                    (mid,)).fetchone()
            finally:
                other.close()
            self._seen.append((mid, None if row is None else tuple(row)))
        except Exception as e:  # noqa: BLE001 — recorded and asserted in the test thread
            self._seen.append((None, repr(e)))
        finally:
            self._checked.set()

    def test_the_posted_message_is_already_committed_when_the_board_receives_it(self):
        mid = s.send(self.con, self.store, MAINLINE, to=[TRACK1], subject="committed?",
                     kind="request", project=PROJECT)
        (got,) = self._posts(1)
        self.assertEqual(self._record(got)["id"], mid)
        self.assertTrue(self._checked.wait(5), "the stub never ran its check")
        self.assertEqual(self._seen, [(mid, (mid, "committed?"))],
                         "the board received the record before its message was committed")


if __name__ == "__main__":
    unittest.main()
