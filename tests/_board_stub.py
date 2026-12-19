"""_board_stub.py — a local stub Crucible board that records every request it receives.

A threaded HTTP server on ``127.0.0.1`` at an ephemeral port. Each request is recorded
(method, path, headers, raw body bytes) the moment it arrives, before the stub answers.
The answer's status is configurable (default 201 for a POST, 200 otherwise), and the stub
can hold each request for a while before answering (a slow or hung board). An optional
``on_request`` callback is run with each recorded request in the server's handler thread,
after it is recorded and before the stub answers (it may be set on the stub after start).

Use ``start_board_stub(self, ...)`` from a ``unittest.TestCase``: it starts the stub and
registers its shutdown with ``addCleanup``, so the server and its thread are stopped and
joined even when the test fails. ``stub.url`` is the board URL (no trailing ``/``) and
``stub.wait_for(n)`` polls, for at most a bounded time, until ``n`` requests arrived.
"""

import http.server
import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class RecordedRequest:
    """One request as the stub received it."""

    method: str
    path: str
    headers: dict          # header name → value, as sent (names in the sender's case)
    body: bytes            # the raw request body

    def header(self, name):
        """The value of header ``name`` (case-insensitive), or ``None``."""
        wanted = name.lower()
        for key, value in self.headers.items():
            if key.lower() == wanted:
                return value
        return None


class _StubServer(http.server.ThreadingHTTPServer):
    """The threaded server, carrying the ``BoardStub`` its handlers record into."""

    daemon_threads = True

    def __init__(self, stub):
        self.stub = stub
        super().__init__(("127.0.0.1", 0), _Handler)


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _handle(self):
        server = self.server
        assert isinstance(server, _StubServer)
        stub = server.stub
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        request = RecordedRequest(
            method=self.command, path=self.path,
            headers=dict(self.headers.items()), body=body)
        stub._record(request)
        if stub.on_request is not None:
            stub.on_request(request)             # before the answer; the caller records outcomes
        if stub.hold:
            stub._release.wait(stub.hold)       # released early when the stub stops
        status = stub.status if stub.status is not None else (
            201 if self.command == "POST" else 200)
        payload = b"{}"
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)
        except OSError:                          # the client gave up (timeout) — nothing to answer
            pass
        self.close_connection = True

    do_POST = do_GET = do_PUT = do_DELETE = do_PATCH = _handle

    def log_message(self, format, *args):        # noqa: A002 — keep test output clean
        pass


class BoardStub:
    """A recording stub board. ``status``: the answer's status (None → 201/200);
    ``hold``: seconds each request is held before the answer (0 → none);
    ``on_request``: called with each ``RecordedRequest`` before the answer (None → none)."""

    def __init__(self, status=None, hold=0.0, on_request=None):
        self.status = status
        self.hold = hold
        self.on_request = on_request
        self._lock = threading.Lock()
        self._requests = []
        self._release = threading.Event()
        self._server = _StubServer(self)
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05},
            name=f"board-stub-{self.port}", daemon=True)
        self._stopped = False

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        """Release any held request, shut the server down and join its thread. Idempotent."""
        if self._stopped:
            return
        self._stopped = True
        self._release.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def _record(self, request):
        with self._lock:
            self._requests.append(request)

    @property
    def requests(self):
        """A snapshot of every request received so far, in arrival order."""
        with self._lock:
            return list(self._requests)

    def wait_for(self, count, timeout=2.0):
        """Poll until at least ``count`` requests arrived or ``timeout`` seconds passed;
        return the snapshot either way (the caller asserts on it)."""
        deadline = time.monotonic() + timeout
        while True:
            snapshot = self.requests
            if len(snapshot) >= count or time.monotonic() >= deadline:
                return snapshot
            time.sleep(0.02)


def start_board_stub(testcase, status=None, hold=0.0, on_request=None):
    """Start a ``BoardStub`` for ``testcase`` and register its shutdown via ``addCleanup``."""
    stub = BoardStub(status=status, hold=hold, on_request=on_request).start()
    testcase.addCleanup(stub.stop)
    return stub
