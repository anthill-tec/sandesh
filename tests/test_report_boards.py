"""test_report_boards.py — the boards a sent message's record is posted to.

Covers (CR-SAN-057 §S3, AC4), through the in-process library ``sandesh.sandesh_db``:

* the boards concerned are the distinct ``report_board`` values of the sender's project and every
  recipient's project, de-duplicated after normalisation (trailing ``/`` dropped, scheme and host
  lower-cased); a project with no board contributes none, and with no board at all no request
  is made;
* each board gets exactly one ``POST <board>/api/v2/messages`` — never ``//api/…`` — carrying the
  same record bytes;
* the connection is direct: ``http_proxy`` / ``https_proxy`` (either case) in the environment are
  ignored.

Every test runs against its own temp store (``TempStore`` sets ``XDG_DATA_HOME``). Projects
``Alpha``, ``Beta`` and ``Gamma`` each have a Mainline and a Track; ``Alpha`` holds the admin's
cross-project grant, so its Mainline may send into the other two. Every board is a local stub
HTTP server on ``127.0.0.1`` (``tests._board_stub``) that records each request.

Tier note: these tests open loopback sockets (the stub boards), so by the fleet vocabulary they
are integration-tier; the project keeps one flat ``tests/`` directory today.
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap  # noqa: E401, E702, I001
import tests._store_guard  # noqa: F401, I001 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import json
import socket
import unittest
import urllib.request

from sandesh import sandesh_db as s  # noqa: E402
from tests._board_stub import start_board_stub  # noqa: E402
from tests._store_guard import TempStore  # noqa: E402

ALPHA, BETA, GAMMA = "Alpha", "Beta", "Gamma"
ML = {p: f"Mainline - {p}" for p in (ALPHA, BETA, GAMMA)}
T1 = {p: f"Track 1 - {p}" for p in (ALPHA, BETA, GAMMA)}
ADMIN = "ops"
PATH = "/api/v2/messages"
SETTLE_S = 0.3        # how long "no further request" is watched for after the expected ones
PROXY_VARS = ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY")
NO_PROXY_VARS = ("no_proxy", "NO_PROXY")


def _closed_port():
    """A localhost port nothing listens on (bound, read, then released)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


class _BoardsBase(TempStore, unittest.TestCase):
    """Three active projects, each with a Mainline and a Track; Alpha may send cross-project."""

    def setUp(self):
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

    def _send(self, to, cc=None, subject="S"):
        """Alpha's Mainline sends; the message is stored and its id returned."""
        mid = s.send(self.con, self.stores[ALPHA], ML[ALPHA], to=to, cc=cc,
                     subject=subject, kind="request", project=ALPHA)
        row = self.con.execute("SELECT subject FROM message WHERE id=?", (mid,)).fetchone()
        self.assertIsNotNone(row, f"message #{mid} was not stored")
        self.assertEqual(row["subject"], subject)
        return mid

    def _posts(self, stub, count):
        """Exactly ``count`` requests reach ``stub`` (none more within ``SETTLE_S``)."""
        got = stub.wait_for(count)
        self.assertEqual(len(got), count,
                         f"expected exactly {count} request(s) at {stub.url}, got {len(got)}")
        extra = stub.wait_for(count + 1, timeout=SETTLE_S)
        self.assertEqual(len(extra), count,
                         f"{stub.url} received more requests than expected: "
                         f"{[(r.method, r.path) for r in extra]}")
        return extra

    def _assert_record_post(self, request, mid):
        """``POST /api/v2/messages`` whose JSON record names message ``mid``."""
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.path, PATH)
        record = json.loads(request.body.decode("utf-8"))
        self.assertEqual(record["id"], mid)
        self.assertEqual(record["from"], {"address": ML[ALPHA], "project": ALPHA})
        return record


# --------------------------------------------------------------------------- #
# AC4 — no board, no request
# --------------------------------------------------------------------------- #

class NoBoardNoRequestTest(_BoardsBase):

    def test_a_cross_project_send_with_every_board_cleared_makes_no_request(self):
        stub = start_board_stub(self)
        self._set_board(ALPHA, stub.url)
        self._set_board(BETA, stub.url)
        self.assertEqual(s.clear_report_board(self.con, ALPHA, ML[ALPHA]), "cleared")
        self.assertEqual(s.clear_report_board(self.con, BETA, ML[BETA]), "cleared")

        mid = self._send(to=[T1[ALPHA], ML[BETA]])

        self.assertIsInstance(mid, int)
        self.assertEqual(stub.wait_for(1, timeout=SETTLE_S + 0.5), [],
                         "reporting is off for every party — no request may be made")

    def test_a_project_without_a_board_contributes_none_but_the_others_still_post(self):
        stub_b = start_board_stub(self)
        self._set_board(BETA, stub_b.url)       # Alpha (the sender) and Gamma have no board

        mid = self._send(to=[ML[BETA], ML[GAMMA]])

        (got,) = self._posts(stub_b, 1)
        record = self._assert_record_post(got, mid)
        self.assertEqual([r["project"] for r in record["recipients"]], [BETA, GAMMA])


# --------------------------------------------------------------------------- #
# AC4 — one POST per distinct board
# --------------------------------------------------------------------------- #

class OnePostPerBoardTest(_BoardsBase):

    def test_sender_and_recipient_projects_on_two_boards_each_get_the_same_record(self):
        stub_a, stub_b = start_board_stub(self), start_board_stub(self)
        self._set_board(ALPHA, stub_a.url)
        self._set_board(BETA, stub_b.url)

        mid = self._send(to=[ML[BETA]])

        (got_a,) = self._posts(stub_a, 1)
        (got_b,) = self._posts(stub_b, 1)
        record = self._assert_record_post(got_a, mid)
        self._assert_record_post(got_b, mid)
        self.assertEqual(got_a.body, got_b.body, "both boards must receive the same record")
        self.assertEqual(record["recipients"],
                         [{"address": ML[BETA], "project": BETA, "role": "to"}])

    def test_sender_and_recipient_projects_on_the_same_board_post_once(self):
        stub_a = start_board_stub(self)
        self._set_board(ALPHA, stub_a.url)
        self._set_board(BETA, stub_a.url)

        mid = self._send(to=[ML[BETA]], cc=[T1[ALPHA]])

        (got,) = self._posts(stub_a, 1)
        self._assert_record_post(got, mid)

    def test_recipients_in_three_projects_on_two_boards_post_once_to_each(self):
        stub_a, stub_b = start_board_stub(self), start_board_stub(self)
        self._set_board(ALPHA, stub_a.url)
        self._set_board(BETA, stub_b.url)
        self._set_board(GAMMA, stub_a.url)

        mid = self._send(to=[T1[ALPHA], ML[BETA]], cc=[ML[GAMMA]])

        (got_a,) = self._posts(stub_a, 1)
        (got_b,) = self._posts(stub_b, 1)
        record = self._assert_record_post(got_a, mid)
        self._assert_record_post(got_b, mid)
        self.assertEqual(got_a.body, got_b.body)
        self.assertEqual(record["recipients"], [
            {"address": T1[ALPHA], "project": ALPHA, "role": "to"},
            {"address": ML[BETA], "project": BETA, "role": "to"},
            {"address": ML[GAMMA], "project": GAMMA, "role": "cc"},
        ])

    def test_each_send_posts_its_own_record_once_per_board(self):
        stub_a, stub_b = start_board_stub(self), start_board_stub(self)
        self._set_board(ALPHA, stub_a.url)
        self._set_board(BETA, stub_b.url)

        first = self._send(to=[ML[BETA]], subject="first")
        second = self._send(to=[ML[BETA]], subject="second")

        for stub in (stub_a, stub_b):
            got = self._posts(stub, 2)
            records = sorted((json.loads(r.body.decode("utf-8")) for r in got),
                             key=lambda rec: rec["id"])
            self.assertEqual([(r["id"], r["subject"]) for r in records],
                             [(first, "first"), (second, "second")])


# --------------------------------------------------------------------------- #
# AC4 — the board URL is normalised
# --------------------------------------------------------------------------- #

class BoardNormalisationTest(_BoardsBase):

    def test_a_board_url_with_a_trailing_slash_posts_to_api_v2_messages_not_double_slash(self):
        stub = start_board_stub(self)
        self._set_board(ALPHA, stub.url + "/")

        mid = self._send(to=[T1[ALPHA]])

        (got,) = self._posts(stub, 1)
        self.assertEqual(got.path, PATH)
        self.assertNotEqual(got.path, "/" + PATH)
        self._assert_record_post(got, mid)

    def test_one_board_named_with_and_without_a_trailing_slash_posts_once(self):
        stub = start_board_stub(self)
        self._set_board(ALPHA, f"http://127.0.0.1:{stub.port}")
        self._set_board(BETA, f"http://127.0.0.1:{stub.port}/")

        mid = self._send(to=[ML[BETA]])

        (got,) = self._posts(stub, 1)
        self._assert_record_post(got, mid)

    def test_one_board_named_with_an_upper_case_scheme_posts_once(self):
        stub = start_board_stub(self)
        self._set_board(ALPHA, f"http://127.0.0.1:{stub.port}")
        self._set_board(BETA, f"HTTP://127.0.0.1:{stub.port}/")

        mid = self._send(to=[ML[BETA]])

        (got,) = self._posts(stub, 1)
        self._assert_record_post(got, mid)

    def test_one_board_named_with_an_upper_case_host_posts_once(self):
        stub = start_board_stub(self)
        self._set_board(ALPHA, f"http://localhost:{stub.port}")
        self._set_board(BETA, f"HTTP://LOCALHOST:{stub.port}")

        mid = self._send(to=[ML[BETA]])

        (got,) = self._posts(stub, 1)
        self._assert_record_post(got, mid)


# --------------------------------------------------------------------------- #
# AC4 — the connection is direct: environment proxies are ignored
# --------------------------------------------------------------------------- #

class EnvironmentProxyIgnoredTest(_BoardsBase):

    def setUp(self):
        super().setUp()
        saved = {name: os.environ.get(name) for name in PROXY_VARS + NO_PROXY_VARS}

        def restore():
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
            urllib.request.install_opener(None)    # the next urlopen re-reads the env

        self.addCleanup(restore)
        proxy = f"http://127.0.0.1:{_closed_port()}"   # nothing listens: a proxied post fails
        for name in PROXY_VARS:
            os.environ[name] = proxy
        for name in NO_PROXY_VARS:                     # nothing may exempt 127.0.0.1
            os.environ.pop(name, None)
        # A module-level urlopen opener built earlier in this process froze the env of its
        # time; drop it so an implementation that honours env proxies really meets this one.
        urllib.request.install_opener(None)

    def test_the_board_receives_the_post_with_an_unreachable_proxy_in_the_environment(self):
        stub = start_board_stub(self)
        self._set_board(ALPHA, stub.url)

        mid = self._send(to=[T1[ALPHA]])

        (got,) = self._posts(stub, 1)
        self._assert_record_post(got, mid)

    def test_every_board_receives_the_post_with_an_unreachable_proxy_in_the_environment(self):
        stub_a, stub_b = start_board_stub(self), start_board_stub(self)
        self._set_board(ALPHA, stub_a.url)
        self._set_board(BETA, stub_b.url + "/")

        mid = self._send(to=[ML[BETA]])

        (got_a,) = self._posts(stub_a, 1)
        (got_b,) = self._posts(stub_b, 1)
        self._assert_record_post(got_a, mid)
        self._assert_record_post(got_b, mid)


if __name__ == "__main__":
    unittest.main()
