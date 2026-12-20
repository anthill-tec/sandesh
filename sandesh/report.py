"""report.py — report a sent message's record to its projects' Crucible boards (CR-SAN-057).

Standard library only. `sandesh_db.send()` calls `report_sent()` right after its commit:

  - the boards concerned are the distinct `report_board` values of the sender's project and
    every recipient's project, normalised (trailing `/` dropped, scheme and host lower-cased);
  - with none, nothing else is read and no request is made;
  - otherwise the §S2 record is built in the calling thread from `con` and posted, as
    `POST <board>/api/v2/messages`, in one daemon thread per board; the caller waits for
    them at most `TOTAL_WAIT_S` in total (one deadline shared by every join), and a post
    still running then is abandoned.

Every failure is swallowed and nothing is printed: the report never changes what `send()`
returns or what the CLI prints. The record never carries the body, nor its path.
"""

import contextlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

TOTAL_WAIT_S = 1.0          # the caller waits at most this long for every post together
REQUEST_TIMEOUT_S = 1.0     # each request's socket timeout
PATH = "/api/v2/messages"

# A direct connection: an empty ProxyHandler ignores http_proxy / https_proxy.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def report_sent(con, message_id, recipients, project_of):
    """Post message `message_id`'s record to every board its projects report to.

    `recipients` is the `(address, role)` list `send()` inserted, in order; `project_of`
    is `sandesh_db._address_project` (passed in, so this module never imports
    `sandesh_db`). Swallows every failure; returns nothing.
    """
    try:
        boards, record = _prepare(con, message_id, recipients, project_of)
    except Exception:                       # noqa: BLE001 — §S3: sqlite3.Error and all else
        return
    if not boards:
        return
    try:
        _post_all(boards, record)
    except Exception:                       # noqa: BLE001 — §S3: starting/joining a post
        # A failure here comes after send()'s commit and must not reach it. Only Exception is
        # caught: a KeyboardInterrupt/SystemExit still interrupts (the message is committed).
        return


def _prepare(con, message_id, recipients, project_of):
    """(boards, record bytes) — boards read first; the record is built only when some exist."""
    msg = con.execute(
        "SELECT from_addr, subject, kind, in_reply_to, created_at FROM message WHERE id=?",
        (message_id,)).fetchone()
    if msg is None:
        return [], None
    from_addr = msg["from_addr"]
    from_project = project_of(con, from_addr)
    recips = [(addr, project_of(con, addr), role) for addr, role in recipients]

    boards = _boards(con, [from_project] + [p for _a, p, _r in recips])
    if not boards:
        return [], None

    store_id = con.execute("SELECT store_id FROM store WHERE id = 1").fetchone()["store_id"]
    record = {"version": 1, "store": store_id, "id": message_id}
    if msg["in_reply_to"] is not None:
        record["inReplyTo"] = msg["in_reply_to"]
    record["sentAt"] = msg["created_at"].replace(" ", "T") + "Z"
    if msg["kind"] is not None:
        record["kind"] = msg["kind"]
    record["subject"] = msg["subject"]
    record["from"] = {"address": from_addr, "project": from_project}
    record["recipients"] = [{"address": a, "project": p, "role": r} for a, p, r in recips]
    return boards, json.dumps(record, ensure_ascii=False).encode("utf-8")


def _boards(con, projects):
    """The distinct normalised report boards of `projects`, in first-seen order."""
    seen, out = set(), []
    for project in dict.fromkeys(projects):
        row = con.execute("SELECT report_board FROM project WHERE project_id=?",
                          (project,)).fetchone()
        if row is None or not row["report_board"]:
            continue
        board = _normalise(row["report_board"])
        if board not in seen:
            seen.add(board)
            out.append(board)
    return out


def _normalise(board):
    """`board` with its trailing `/` dropped and its scheme and host lower-cased."""
    parts = urllib.parse.urlsplit(board.strip())
    userinfo, at, hostport = parts.netloc.rpartition("@")
    netloc = f"{userinfo}{at}{hostport.lower()}"
    return urllib.parse.urlunsplit(
        (parts.scheme.lower(), netloc, parts.path, parts.query, parts.fragment)).rstrip("/")


def _post_all(boards, body):
    """One daemon thread per board; wait for all of them until a single shared deadline."""
    deadline = time.monotonic() + TOTAL_WAIT_S
    threads = []
    for board in boards:
        t = threading.Thread(target=_post, args=(board + PATH, body),
                             name="sandesh-report", daemon=True)
        try:
            t.start()
        except RuntimeError:                # cannot start a thread: give up on this board
            continue
        threads.append(t)
    for t in threads:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        t.join(remaining)


def _post(url, body):
    """POST `body` to `url`; the answer is not read beyond its arrival. Never raises."""
    try:
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            return                          # only a web board is ever posted to
        req = urllib.request.Request(  # noqa: S310 — scheme checked to http/https above
            url, data=body, method="POST",
            headers={"Content-Type": "application/json"})
        with _OPENER.open(req, timeout=REQUEST_TIMEOUT_S):  # noqa: S310 — http/https only
            pass
    except urllib.error.HTTPError as e:     # a board's error answer: close its response
        with contextlib.suppress(BaseException):  # §S3: closing never raises out
            e.close()
        return
    except BaseException:                   # noqa: BLE001 — §S3: every failure is swallowed
        # Covers URLError, timeouts and a malformed URL (an HTTPError's response is
        # closed above); catching BaseException keeps threading.excepthook silent.
        return
