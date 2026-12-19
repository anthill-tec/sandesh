"""test_store_concurrency.py — concurrent first use and migration record each step once.

CR-SAN-061 §S1 ("Creation", "Recorded at creation", "Concurrency"), AC7. Each scenario
races two real OS processes on ONE throwaway store and ends with every packaged
migration recorded exactly once and no error in either process:

  - two ``connect()`` calls on the same missing store: built once, both connections work;
  - two ``migrate.apply()`` calls on an unrecorded store (built by hand at ``0003``'s
    shape): placed and applied once, data kept;
  - one ``connect()`` and one ``apply()`` on the same missing store: built once.

Why real processes: the guarantee is about SQLite's file locks and yoyo's lock table
across processes, which no in-process fake can stand in for. Each child gets the
round's temp ``XDG_DATA_HOME`` in its environment before it imports ``sandesh``; the
children import everything, report ready, then spin on a shared "go" file so both
start the racing call at the same moment. Every scenario runs several rounds, each on
a fresh store, to make an interleaving likely. A hung child is killed and fails the
test; it never hangs the suite.
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap  # noqa: E401, E702, I001
import tests._store_guard  # noqa: F401, I001 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import json
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest

from sandesh import sandesh_db as s  # noqa: E402
from tests._store_guard import temp_root  # noqa: E402

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_VENV_PYTHON = os.path.join(_REPO_ROOT, ".venv", "bin", "python")
_PYTHON = _VENV_PYTHON if os.path.exists(_VENV_PYTHON) else sys.executable
_PACKAGED_MIGRATIONS_DIR = os.path.join(_REPO_ROOT, "sandesh", "migrations")

_ROUNDS = 5                # fresh store per round; makes an interleaving likely
_READY_TIMEOUT_S = 60      # children importing sandesh + yoyo
_RUN_TIMEOUT_S = 90        # one racing call (yoyo's lock polls every 0.5 s)
_INTERNAL_PREFIXES = ("sqlite_", "_yoyo", "yoyo")

# The racer. argv: role, go-file, ready-file, project id. Imports first (so import
# time does not skew the start), reports ready, spins on the go file, then makes
# its one racing call and prints one ``RESULT {json}`` line.
_CHILD = r'''
import json, os, sys, time, traceback
role, go, ready, project = sys.argv[1:5]
def report(result):
    print("RESULT " + json.dumps(result), flush=True)
try:
    from sandesh import sandesh_db, migrate
    import yoyo, jsonschema  # [migrate] present: creation records, apply() runs
except BaseException:
    report({"ok": False, "error": "import: " + traceback.format_exc()})
    sys.exit(0)
open(ready, "w").close()
deadline = time.monotonic() + 60
while not os.path.exists(go):
    if time.monotonic() > deadline:
        report({"ok": False, "error": "never started: no go file"})
        sys.exit(0)
try:
    if role == "connect":
        con = sandesh_db.connect()
        try:
            con.execute("INSERT INTO project (project_id, state) VALUES (?, 'active')",
                        (project,))
            con.commit()
            row = con.execute("SELECT state FROM project WHERE project_id=?",
                              (project,)).fetchone()
        finally:
            con.close()
        report({"ok": True, "state": row[0] if row else None})
    elif role == "apply":
        migrate.apply()
        report({"ok": True})
    else:
        report({"ok": False, "error": "unknown role " + role})
except BaseException:
    report({"ok": False, "error": traceback.format_exc()})
'''


def _packaged_ids():
    """The packaged migration ids, in chain order (forward files only)."""
    return sorted(
        f[: -len(".sql")]
        for f in os.listdir(_PACKAGED_MIGRATIONS_DIR)
        if f.endswith(".sql") and ".rollback." not in f
    )


def _store_path(xdg):
    return os.path.join(xdg, "sandesh", "sandesh.db")


def _shape(con):
    """The store's shape: each Sandesh table / virtual table / index by name, with
    its columns as ``PRAGMA table_info`` reads them (internal tables excluded)."""
    shape = {}
    for kind, name in con.execute(
            "SELECT type, name FROM sqlite_master WHERE type IN ('table','index') "
            "ORDER BY name").fetchall():
        if name.startswith(_INTERNAL_PREFIXES):
            continue
        cols = tuple(tuple(r) for r in con.execute(f'PRAGMA table_info("{name}")').fetchall()) \
            if kind == "table" else ()
        shape[name] = (kind, cols)
    return shape


def _head_shape():
    """The shape `_SCHEMA` builds on an empty in-memory database (the head)."""
    mem = sqlite3.connect(":memory:")
    try:
        mem.executescript(s._SCHEMA)
        return _shape(mem)
    finally:
        mem.close()


def _build_at_step(db, step_id):
    """Build the store at ``step_id``'s shape by running the packaged migration SQL
    up to and including it with the standard library — unrecorded (no yoyo table)."""
    os.makedirs(os.path.dirname(db), exist_ok=True)
    ids = _packaged_ids()
    raw = sqlite3.connect(db)
    try:
        for mid in ids[: ids.index(step_id) + 1]:
            with open(os.path.join(_PACKAGED_MIGRATIONS_DIR, mid + ".sql"),
                      encoding="utf-8") as fh:
                raw.executescript(fh.read())
        raw.commit()
    finally:
        raw.close()


class _RaceBase(unittest.TestCase):
    """Runs two racers on one fresh temp store per round and reads the outcome."""

    maxDiff = None

    def new_store_home(self):
        xdg = tempfile.mkdtemp(prefix="sandesh-race-", dir=temp_root())
        self.addCleanup(shutil.rmtree, xdg, ignore_errors=True)
        return xdg

    def race(self, xdg, racers):
        """Start ``racers`` (a list of ``(role, project)``) as real processes on the
        store under ``xdg``, release them together, and return each one's result
        dict. A child that hangs is killed and fails the test."""
        env = dict(os.environ)
        env["XDG_DATA_HOME"] = xdg
        env.pop("SANDESH_MIGRATIONS_DIR", None)     # the packaged chain is in use
        env["PYTHONPATH"] = _REPO_ROOT
        sync = tempfile.mkdtemp(prefix="sandesh-race-sync-", dir=temp_root())
        self.addCleanup(shutil.rmtree, sync, ignore_errors=True)
        go = os.path.join(sync, "go")
        procs, readies = [], []
        for i, (role, project) in enumerate(racers):
            ready = os.path.join(sync, f"ready-{i}")
            readies.append(ready)
            procs.append(subprocess.Popen(
                [_PYTHON, "-c", _CHILD, role, go, ready, project],
                cwd=_REPO_ROOT, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        try:
            deadline = time.monotonic() + _READY_TIMEOUT_S
            while not all(os.path.exists(r) for r in readies):
                if any(p.poll() is not None for p in procs) or time.monotonic() > deadline:
                    break
                time.sleep(0.005)
            open(go, "w").close()
            results = []
            for (role, _project), p in zip(racers, procs, strict=True):
                try:
                    out, err = p.communicate(timeout=_RUN_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    p.kill()
                    out, err = p.communicate()
                    self.fail(f"{role} racer hung past {_RUN_TIMEOUT_S}s; stderr:\n{err}")
                lines = [ln for ln in out.splitlines() if ln.startswith("RESULT ")]
                self.assertEqual(
                    len(lines), 1,
                    f"{role} racer printed no single RESULT line (exit {p.returncode});"
                    f"\nstdout:\n{out}\nstderr:\n{err}")
                results.append(json.loads(lines[0][len("RESULT "):]))
            return results
        finally:
            for p in procs:
                if p.poll() is None:
                    p.kill()
                    p.communicate()

    # ---- outcome readers -------------------------------------------------- #

    def read_outcome(self, xdg):
        """Read the store after the race: record rows per id, log rows per
        (id, operation), lock rows, shape, projects."""
        con = sqlite3.connect(_store_path(xdg))
        try:
            record = dict(con.execute(
                "SELECT migration_id, COUNT(*) FROM _yoyo_migration "
                "GROUP BY migration_id").fetchall())
            log = {(mid, op): n for mid, op, n in con.execute(
                "SELECT migration_id, operation, COUNT(*) FROM _yoyo_log "
                "GROUP BY migration_id, operation").fetchall()}
            locks = con.execute("SELECT COUNT(*) FROM yoyo_lock").fetchone()[0]
            shape = _shape(con)
            projects = dict(con.execute(
                "SELECT project_id, state FROM project").fetchall())
        finally:
            con.close()
        return {"record": record, "log": log, "locks": locks, "shape": shape,
                "projects": projects}

    def assert_no_error(self, results, round_no):
        for i, r in enumerate(results):
            self.assertTrue(r.get("ok") is True,
                            f"round {round_no}: racer {i} raised:\n{r.get('error')}")

    def assert_each_recorded_once(self, outcome, round_no):
        self.assertEqual(outcome["record"], dict.fromkeys(_packaged_ids(), 1),
                         f"round {round_no}: every packaged migration recorded exactly once")

    def assert_log(self, outcome, expected, round_no):
        self.assertEqual(outcome["log"], expected,
                         f"round {round_no}: each step marked or applied once, never both")

    def assert_head_and_unlocked(self, outcome, round_no):
        self.assertEqual(outcome["shape"], _head_shape(),
                         f"round {round_no}: the store ends at the head shape")
        self.assertEqual(outcome["locks"], 0,
                         f"round {round_no}: yoyo's lock is released")


def _mark_only_log():
    """A store built at creation: every packaged id marked once, none applied."""
    return {(mid, "mark"): 1 for mid in _packaged_ids()}


class ConcurrentConnectOnMissingStoreTest(_RaceBase):
    """AC7 — two processes call ``connect()`` on the same missing store at once."""

    def test_two_connects_on_missing_store_record_each_migration_once(self):
        for round_no in range(_ROUNDS):
            with self.subTest(round=round_no):
                xdg = self.new_store_home()
                results = self.race(xdg, [("connect", "Alpha"), ("connect", "Beta")])
                self.assert_no_error(results, round_no)
                outcome = self.read_outcome(xdg)
                self.assert_each_recorded_once(outcome, round_no)
                self.assert_log(outcome, _mark_only_log(), round_no)
                self.assert_head_and_unlocked(outcome, round_no)

    def test_two_connects_on_missing_store_both_connections_write_and_keep(self):
        for round_no in range(_ROUNDS):
            with self.subTest(round=round_no):
                xdg = self.new_store_home()
                results = self.race(xdg, [("connect", "Alpha"), ("connect", "Beta")])
                self.assert_no_error(results, round_no)
                self.assertEqual([r["state"] for r in results], ["active", "active"],
                                 f"round {round_no}: each connection reads its own write")
                outcome = self.read_outcome(xdg)
                self.assertEqual(outcome["projects"], {"Alpha": "active", "Beta": "active"},
                                 f"round {round_no}: both writes kept, nothing rebuilt over them")


class ConcurrentApplyOnUnrecordedStoreTest(_RaceBase):
    """AC7 — two concurrent ``migrate.apply()`` calls on an unrecorded store at
    ``0003``'s shape: placed at ``0003`` once, the later steps applied once.

    The store is in WAL mode, as every released Sandesh store is (``connect()`` has
    set ``journal_mode=WAL`` since the global store): the watchers-after-an-upgrade
    case. ``ConcurrentApplyOnUnrecordedRollbackJournalStoreTest`` runs the same
    scenario on a store still in SQLite's default rollback-journal mode."""

    _STEP = "0003-project-tracker"
    _WAL = True

    def _build_unrecorded_0003_store(self, xdg):
        db = _store_path(xdg)
        _build_at_step(db, self._STEP)
        raw = sqlite3.connect(db)
        try:
            if self._WAL:
                raw.execute("PRAGMA journal_mode=WAL")
            raw.execute("INSERT INTO project (project_id, state, created_at) "
                        "VALUES ('Alpha', 'active', '2026-01-02 03:04:05')")
            raw.execute("INSERT INTO address (address, kind, project, registered_at) "
                        "VALUES ('Mainline - Alpha', 'mainline', 'Alpha', "
                        "'2026-01-02 03:04:05')")
            raw.execute("INSERT INTO message (id, from_addr, subject, kind, created_at) "
                        "VALUES (1, 'Mainline - Alpha', 'race hello', 'fyi', "
                        "'2026-01-02 03:04:06')")
            raw.execute("INSERT INTO message_recipient (message_id, recipient, role) "
                        "VALUES (1, 'Mainline - Alpha', 'to')")
            raw.commit()
        finally:
            raw.close()

    def _expected_log(self):
        ids = _packaged_ids()
        k = ids.index(self._STEP)
        log = {(mid, "mark"): 1 for mid in ids[: k + 1]}
        log.update({(mid, "apply"): 1 for mid in ids[k + 1:]})
        return log

    def test_two_applies_on_unrecorded_store_record_and_apply_each_step_once(self):
        for round_no in range(_ROUNDS):
            with self.subTest(round=round_no):
                xdg = self.new_store_home()
                self._build_unrecorded_0003_store(xdg)
                results = self.race(xdg, [("apply", "-"), ("apply", "-")])
                self.assert_no_error(results, round_no)
                outcome = self.read_outcome(xdg)
                self.assert_each_recorded_once(outcome, round_no)
                self.assert_log(outcome, self._expected_log(), round_no)
                self.assert_head_and_unlocked(outcome, round_no)

    def test_two_applies_on_unrecorded_store_keep_every_row(self):
        for round_no in range(_ROUNDS):
            with self.subTest(round=round_no):
                xdg = self.new_store_home()
                self._build_unrecorded_0003_store(xdg)
                results = self.race(xdg, [("apply", "-"), ("apply", "-")])
                self.assert_no_error(results, round_no)
                con = sqlite3.connect(_store_path(xdg))
                try:
                    rows = {
                        "project": con.execute(
                            "SELECT project_id, state, created_at, xproj_granted_at "
                            "FROM project").fetchall(),
                        "address": con.execute(
                            "SELECT address, kind, project, registered_at "
                            "FROM address").fetchall(),
                        "message": con.execute(
                            "SELECT id, from_addr, subject, kind, created_at "
                            "FROM message").fetchall(),
                        "recipient": con.execute(
                            "SELECT message_id, recipient, role, read_at "
                            "FROM message_recipient").fetchall(),
                    }
                finally:
                    con.close()
                self.assertEqual(rows, {
                    "project": [("Alpha", "active", "2026-01-02 03:04:05", None)],
                    "address": [("Mainline - Alpha", "mainline", "Alpha",
                                 "2026-01-02 03:04:05")],
                    "message": [(1, "Mainline - Alpha", "race hello", "fyi",
                                 "2026-01-02 03:04:06")],
                    "recipient": [(1, "Mainline - Alpha", "to", None)],
                }, f"round {round_no}: every row kept through the concurrent migration")


class ConcurrentApplyOnUnrecordedRollbackJournalStoreTest(ConcurrentApplyOnUnrecordedStoreTest):
    """AC7 — the same two concurrent ``apply()`` calls, on an unrecorded ``0003``
    store left in SQLite's default rollback-journal mode (built with the standard
    library and never opened by ``connect()``): still each step recorded and
    applied once, no error."""

    _WAL = False


class ConcurrentConnectAndApplyOnMissingStoreTest(_RaceBase):
    """AC7 — one ``connect()`` and one ``apply()`` on the same missing store at once."""

    def test_connect_and_apply_on_missing_store_record_each_migration_once(self):
        for round_no in range(_ROUNDS):
            with self.subTest(round=round_no):
                xdg = self.new_store_home()
                results = self.race(xdg, [("connect", "Alpha"), ("apply", "-")])
                self.assert_no_error(results, round_no)
                self.assertEqual(results[0]["state"], "active",
                                 f"round {round_no}: the connection works")
                outcome = self.read_outcome(xdg)
                self.assert_each_recorded_once(outcome, round_no)
                self.assert_log(outcome, _mark_only_log(), round_no)
                self.assert_head_and_unlocked(outcome, round_no)
                self.assertEqual(outcome["projects"], {"Alpha": "active"},
                                 f"round {round_no}: the connection's write is kept")


if __name__ == "__main__":
    unittest.main()
