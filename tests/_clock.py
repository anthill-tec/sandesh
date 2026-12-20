"""_clock.py — a virtual clock for the store's bounded waits.

``virtual_clock()`` swaps the ``time`` that ``sandesh.sandesh_db`` sees for a stand-in:
``monotonic()`` reads a virtual clock, and ``sleep(secs)`` moves that clock forward by
``secs`` at once. Every other ``time`` attribute is the real one, and no other module is
touched. A bounded wait (``_await_notifiers_offline``) then runs its full length — the
same deadline, the same polls — without spending the real seconds.

The context manager yields the clock; ``clock.elapsed`` is the virtual time slept.
"""

import contextlib
import time
from unittest import mock

from sandesh import sandesh_db


class VirtualClock:
    """``time`` for ``sandesh_db``: a virtual ``monotonic``/``sleep``, the rest real."""

    def __init__(self):
        self._start = time.monotonic()
        self._now = self._start

    def monotonic(self):
        return self._now

    def sleep(self, secs):
        self._now += max(secs, 0)

    @property
    def elapsed(self):
        return self._now - self._start

    def __getattr__(self, name):
        return getattr(time, name)


@contextlib.contextmanager
def virtual_clock():
    """Run the block with ``sandesh_db`` on a ``VirtualClock``; yields the clock."""
    clock = VirtualClock()
    with mock.patch.object(sandesh_db, "time", clock):
        yield clock
