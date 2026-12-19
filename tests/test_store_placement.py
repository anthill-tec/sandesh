"""test_store_placement.py — an unrecorded store is placed by its shape and migrated from there.

A store with Sandesh tables but no migration record (no ``_yoyo_migration`` row) is
placed at the one migration step whose shape it has: the chain up to that step is
recorded as applied without running (``mark``), and only the later steps run
(``apply``). No migration ever runs on a store that already has its result.

Covers (CR-SAN-061 §S1 — "The shape", "Placement", "Behind-detection", "Adoption"):
  AC4  — placement fixtures, each unrecorded and holding the AC1 data:
         * built from 0.4.3's ``_SCHEMA`` (``0005``'s shape): ``apply()`` places it at
           ``0005`` and applies every later step (``0006`` on, CR-SAN-056); every row
           and column value it held is kept;
         * built at ``0004``'s shape, with no FTS index: ``apply()`` places it at
           ``0004`` and applies ``0005``; the index exists and a search finds the
           message; the grant is kept;
         * built at ``0003``'s shape (no ``admin`` table, no grant columns): the
           current ``connect()`` finds it behind and auto-migrates it to the head;
           ``admin`` and the grant columns come from ``0004``; the data is kept.
  AC5  — a genuine pre-yoyo store (the four baseline tables at ``0001``'s shape)
         migrates to the head: ``0001`` marked, ``0002``…head applied, data kept.
  AC10 — the chain is placeable: for each packaged migration ``k``, a store built by
         applying ``0001``…``k`` to an empty database, unrecorded, is placed at
         exactly ``k``.

Every fixture store is built with the standard library (the migrations are plain
SQL) and written with raw sqlite, so no Sandesh code touches it before the call
under test. Every test runs against its own temp store (``TempStore`` sets
``XDG_DATA_HOME`` in ``os.environ``), with the packaged migration chain in use.
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap
import tests._store_guard  # noqa: F401 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import os
import sqlite3
import sys
import tempfile
import unittest
import unittest.mock

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from sandesh import migrate  # noqa: E402
from sandesh import sandesh_db as s  # noqa: E402
from tests._store_guard import TempStore  # noqa: E402

_PACKAGED_MIGRATIONS_DIR = os.path.join(_REPO_ROOT, "sandesh", "migrations")

# 0.4.3's `_SCHEMA`, verbatim (`git show v0.4.3:sandesh/sandesh_db.py`) — a fixture,
# so this test keeps the released shape even when the current `_SCHEMA` moves on.
_SCHEMA_0_4_3 = """
CREATE TABLE IF NOT EXISTS address (
    address       TEXT PRIMARY KEY,                 -- '<Orchestrator> - <Project>'  (unique → rejects dupes)
    kind          TEXT,                             -- 'mainline' | 'track'
    display_name  TEXT,
    active        BOOLEAN NOT NULL DEFAULT TRUE,    -- soft-delete (history-safe)
    registered_at TEXT NOT NULL DEFAULT (datetime('now')),
    registered_by TEXT,
    project       TEXT                              -- the address's <Project> part (exact-match scoping key)
);
CREATE TABLE IF NOT EXISTS message (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    from_addr   TEXT NOT NULL,
    subject     TEXT NOT NULL,                      -- always present (the minimal content)
    kind        TEXT,                               -- request | directive | fyi | reply
    in_reply_to INTEGER REFERENCES message(id),     -- thread link (NULL = top-level)
    body_path   TEXT,                               -- NULL = subject-only; else FULL path to messages/msg-<id>.md
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS message_recipient (
    message_id INTEGER NOT NULL REFERENCES message(id),
    recipient  TEXT NOT NULL,
    role       TEXT NOT NULL DEFAULT 'to',          -- 'to' (wakes) | 'cc' (silent)
    read_at    TEXT,                                -- NULL = unread (per recipient!)
    PRIMARY KEY (message_id, recipient)
);
CREATE TABLE IF NOT EXISTS notifier (
    recipient    TEXT PRIMARY KEY,                  -- one live poller per address (dedup key)
    pid          INTEGER,
    token        TEXT,                              -- uuid per launch (guards PID reuse)
    host         TEXT,
    started_at   TEXT NOT NULL DEFAULT (datetime('now')),
    heartbeat_at TEXT NOT NULL DEFAULT (datetime('now')),
    tombstone    BOOLEAN NOT NULL DEFAULT FALSE     -- 1 = shutdown requested (cooperative eviction)
);
CREATE TABLE IF NOT EXISTS project (
    project_id    TEXT PRIMARY KEY,
    state         TEXT NOT NULL DEFAULT 'active'
                  CHECK (state IN ('active','archived','tombstoned')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    archived_at   TEXT,
    tombstoned_at TEXT,
    xproj_granted_at TEXT,                              -- NULL = cross-project not granted
    xproj_granted_by TEXT                               -- admin identity that granted it
);
CREATE TABLE IF NOT EXISTS admin (
    id          INTEGER PRIMARY KEY CHECK (id = 1),     -- single row, enforced
    name        TEXT NOT NULL,
    assigned_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE VIRTUAL TABLE IF NOT EXISTS message_fts USING fts5(subject, body);
"""

# The AC1 data's fixed values (fixed timestamps, so every column value compares).
_ADMIN = "ops"
_SUBJECT = "placement hello"
_BODY = "the AC1 body: kept through placement"
_SEARCH_TERM = "placement"
_MID = 1
_SENDER = "Mainline - Alpha"
_RECIPIENT = "Mainline - Beta"
_ADDRESSES = (
    ("Mainline - Alpha", "mainline"),
    ("Track 1 - Alpha", "track"),
    ("Mainline - Beta", "mainline"),
    ("Mainline - Gamma", "mainline"),
)
_T_CREATED = "2026-01-01 09:00:00"
_T_GRANTED = "2026-01-02 10:00:00"
_T_ARCHIVED = "2026-01-03 11:00:00"
_T_READ = "2026-01-04 12:00:00"


def _packaged_ids():
    """The packaged migration ids, in chain order (forward files only), read from
    ``migrate.migrations_dir()`` so every test grows with the chain."""
    return sorted(
        f[: -len(".sql")]
        for f in os.listdir(migrate.migrations_dir())
        if f.endswith(".sql") and ".rollback." not in f
    )


def _expected_log(placed_at):
    """The ``_yoyo_log`` of a store placed at ``placed_at``: ``mark`` for every
    migration up to it, ``apply`` for every later one (sorted pairs)."""
    ids = _packaged_ids()
    k = ids.index(placed_at)
    return sorted([(m, "mark") for m in ids[: k + 1]]
                  + [(m, "apply") for m in ids[k + 1:]])


def _is_internal(name):
    return name.startswith(("sqlite_", "_yoyo", "yoyo"))


def _table_names(db):
    raw = sqlite3.connect(db)
    try:
        return {r[0] for r in raw.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    finally:
        raw.close()


def _record(db):
    """``(recorded ids, log entries)`` of a store: the sorted ``_yoyo_migration``
    ids and the sorted ``(migration_id, operation)`` pairs of ``_yoyo_log``."""
    names = _table_names(db)
    raw = sqlite3.connect(db)
    try:
        recorded = sorted(
            r[0] for r in raw.execute("SELECT migration_id FROM _yoyo_migration")
        ) if "_yoyo_migration" in names else []
        log = sorted(
            (r[0], r[1]) for r in raw.execute(
                "SELECT migration_id, operation FROM _yoyo_log")
        ) if "_yoyo_log" in names else []
    finally:
        raw.close()
    return recorded, log


_FIXTURE_TABLES = frozenset(
    {"address", "project", "admin", "message", "message_recipient"})


def _ident(name):
    """``name`` quoted as an SQL identifier (names here come from the fixture's own
    ``sqlite_master``)."""
    return '"' + name.replace('"', '""') + '"'


def _columns(con, table):
    return [r[1] for r in con.execute("SELECT * FROM pragma_table_info(?)", (table,))]


def _data(db, only=None):
    """Every row and column value of the store's Sandesh tables, plus the body files.

    Maps each table to ``(its sorted column names, its sorted rows)``. ``only``
    (``{table: columns}``, as a previous ``_data`` returned) restricts the read to
    those tables and columns, so a store a migration widened is compared on the
    data it held before. The FTS index is covered through its shadow tables."""
    raw = sqlite3.connect(db)
    try:
        snap = {}
        names = sorted(n for n in _table_names(db) if not _is_internal(n))
        if only is not None:
            names = [n for n in names if n in only]
        for name in names:
            cols = sorted(_columns(raw, name))
            if only is not None:
                cols = [c for c in cols if c in only[name][0]]
            col_sql = ", ".join(_ident(c) for c in cols)
            # Identifiers cannot be bound; they come from the fixture's sqlite_master.
            rows = raw.execute(f"SELECT {col_sql} FROM {_ident(name)}").fetchall()  # noqa: S608
            snap[name] = (cols, sorted(rows, key=repr))
        bodies = {}
        if "message" in names:
            for (path,) in raw.execute(
                    "SELECT body_path FROM message WHERE body_path IS NOT NULL"):
                with open(path, encoding="utf-8") as fh:
                    bodies[path] = fh.read()
        snap["<body files>"] = bodies
        return snap
    finally:
        raw.close()


def _shape(con):
    """A store's shape, read with the standard library: its Sandesh tables (virtual
    ones included) with their columns as ``PRAGMA table_info`` reads them, and its
    indexes."""
    shape = {}
    for kind, name, tbl_name in con.execute(
            "SELECT type, name, tbl_name FROM sqlite_master "
            "WHERE type IN ('table', 'index')").fetchall():
        if _is_internal(name):
            continue
        if kind == "index":
            shape[("index", name)] = tbl_name
            continue
        shape[("table", name)] = frozenset(
            tuple(r[1:6]) for r in con.execute(
                "SELECT * FROM pragma_table_info(?)", (name,)).fetchall())
    return shape


def _head_shape():
    """The shape the current ``_SCHEMA`` builds (the head), from an in-memory database."""
    mem = sqlite3.connect(":memory:")
    try:
        mem.executescript(s._SCHEMA)
        return _shape(mem)
    finally:
        mem.close()


def _build_from_sql(db, script):
    """Run ``script`` on the store file at ``db`` with the standard library,
    leaving it unrecorded (no yoyo table)."""
    os.makedirs(os.path.dirname(db), exist_ok=True)
    raw = sqlite3.connect(db)
    try:
        raw.executescript(script)
        raw.commit()
    finally:
        raw.close()


def _build_at_step(db, step_id):
    """Build the store at ``step_id``'s shape: apply the packaged migration SQL
    from the first step up to and including ``step_id``, unrecorded."""
    ids = _packaged_ids()
    for mid in ids[: ids.index(step_id) + 1]:
        path = os.path.join(_PACKAGED_MIGRATIONS_DIR, mid + ".sql")
        with open(path, encoding="utf-8") as fh:
            _build_from_sql(db, fh.read())


def _insert(con, table, values):
    """Insert ``values`` into ``table``, keeping only the columns the shape has."""
    present = set(_columns(con, table))
    row = {k: v for k, v in values.items() if k in present}
    cols = ", ".join(_ident(c) for c in row)
    marks = ", ".join("?" for _ in row)
    # Identifiers cannot be bound; the table is allowlisted, the columns are the
    # fixture's own (read from its schema above).
    if table not in _FIXTURE_TABLES:
        raise ValueError(f"not a fixture table: {table!r}")
    sql = f"INSERT INTO {_ident(table)} ({cols}) VALUES ({marks})"  # noqa: S608
    con.execute(sql, tuple(row.values()))  # noqa: S608


def _write_ac1_data_raw(db):
    """Write the AC1 data with raw sqlite, in whatever shape the store has: addresses,
    an active project with a cross-project grant (where the shape has grant
    columns), an archived project (where it has ``project``), a message with a body
    file, a read receipt, a registered admin (where it has ``admin``) and the
    message's FTS entry (where it has the index)."""
    body_dir = os.path.join(s.root_dir(), "projects", "Alpha", "messages")
    os.makedirs(body_dir, exist_ok=True)
    body_path = os.path.join(body_dir, f"msg-{_MID}.md")
    with open(body_path, "w", encoding="utf-8") as fh:
        fh.write(_BODY)

    raw = sqlite3.connect(db)
    try:
        tables = {n for n in _table_names(db) if not _is_internal(n)}
        for address, kind in _ADDRESSES:
            _insert(raw, "address", {
                "address": address, "kind": kind, "display_name": None,
                "active": 1, "registered_at": _T_CREATED, "registered_by": _ADMIN,
                "project": address.split(" - ", 1)[1],
            })
        if "project" in tables:
            _insert(raw, "project", {
                "project_id": "Alpha", "state": "active", "created_at": _T_CREATED,
                "xproj_granted_at": _T_GRANTED, "xproj_granted_by": _ADMIN,
            })
            _insert(raw, "project", {
                "project_id": "Beta", "state": "active", "created_at": _T_CREATED,
            })
            _insert(raw, "project", {
                "project_id": "Gamma", "state": "archived", "created_at": _T_CREATED,
                "archived_at": _T_ARCHIVED,
            })
        if "admin" in tables:
            _insert(raw, "admin", {"id": 1, "name": _ADMIN, "assigned_at": _T_CREATED})
        _insert(raw, "message", {
            "id": _MID, "from_addr": _SENDER, "subject": _SUBJECT, "kind": "fyi",
            "status": "open", "in_reply_to": None, "body_path": body_path,
            "created_at": _T_CREATED,
        })
        _insert(raw, "message_recipient", {
            "message_id": _MID, "recipient": _RECIPIENT, "role": "to",
            "read_at": _T_READ,
        })
        if "message_fts" in tables:
            raw.execute("INSERT INTO message_fts (rowid, subject, body) VALUES (?,?,?)",
                        (_MID, _SUBJECT, _BODY))
        raw.commit()
    finally:
        raw.close()


class _PlacementBase(TempStore, unittest.TestCase):
    """A temp store per test, the packaged migration chain in use."""

    def setUp(self):
        env_patch = unittest.mock.patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("SANDESH_MIGRATIONS_DIR", None)  # the packaged chain
        super().setUp()
        self.db = s.db_path()

    def assert_placed_at(self, step_id, what):
        recorded, log = _record(self.db)
        self.assertEqual(
            log, _expected_log(step_id),
            f"{what}: the store must be placed at {step_id} — 'mark' for every "
            f"migration up to it, 'apply' for every later one; got {log!r}")
        self.assertEqual(recorded, _packaged_ids(),
                         f"{what}: every packaged migration must end recorded")

    def assert_at_head_shape(self, what):
        raw = sqlite3.connect(self.db)
        try:
            shape = _shape(raw)
        finally:
            raw.close()
        self.assertEqual(shape, _head_shape(),
                         f"{what}: the store must end at the head shape")

    def assert_grant(self, expected):
        raw = sqlite3.connect(self.db)
        try:
            row = raw.execute(
                "SELECT xproj_granted_at, xproj_granted_by FROM project "
                "WHERE project_id='Alpha'").fetchone()
        finally:
            raw.close()
        self.assertEqual(row, expected)


# ---------------------------------------------------------------------------
# AC4 — a store at 0.4.3's `_SCHEMA` shape
# ---------------------------------------------------------------------------

class UnrecordedStoreAtReleasedSchemaPlacementTest(_PlacementBase):
    """AC4: an unrecorded store built from 0.4.3's ``_SCHEMA`` (``0005``'s shape) is
    placed at ``0005-message-fts`` by ``apply()``; ``0001``–``0005`` are marked, every
    later step (``0006`` on) runs, and every value the store held is kept."""

    def setUp(self):
        super().setUp()
        _build_from_sql(self.db, _SCHEMA_0_4_3)
        _write_ac1_data_raw(self.db)
        self.assertEqual(_record(self.db), ([], []), "fixture must be unrecorded")

    def test_apply_places_released_schema_store_at_0005_and_applies_later_steps(self):
        migrate.apply()

        self.assert_placed_at("0005-message-fts", "a store at 0.4.3's _SCHEMA")
        self.assertEqual(migrate.status()[1], [], "no migration may stay pending")

    def test_apply_on_released_schema_store_keeps_every_row_and_column_value(self):
        before = _data(self.db)
        only = {t: v for t, v in before.items() if t != "<body files>"}

        migrate.apply()

        self.assert_grant((_T_GRANTED, _ADMIN))
        self.assertEqual(_data(self.db, only=only), before,
                         "apply() on an unrecorded store at 0.4.3's _SCHEMA must "
                         "keep every row and column value it held")


# ---------------------------------------------------------------------------
# AC4 — a store at 0004's shape, with no FTS index
# ---------------------------------------------------------------------------

class UnrecordedStoreAtStep0004PlacementTest(_PlacementBase):
    """AC4: an unrecorded store at ``0004``'s shape (no FTS index) is placed at
    ``0004`` by ``apply()``, and only ``0005`` runs."""

    def setUp(self):
        super().setUp()
        _build_at_step(self.db, "0004-xproj-grant")
        self.assertNotIn("message_fts", _table_names(self.db),
                         "fixture must have no FTS index")
        _write_ac1_data_raw(self.db)
        self.assertEqual(_record(self.db), ([], []), "fixture must be unrecorded")

    def test_apply_places_0004_shape_store_at_0004_and_applies_only_0005(self):
        migrate.apply()

        self.assert_placed_at("0004-xproj-grant", "a store at 0004's shape")
        self.assertEqual(migrate.status()[1], [], "no migration may stay pending")

    def test_apply_on_0004_shape_store_keeps_grant_and_every_value(self):
        before = _data(self.db)
        only = {t: v for t, v in before.items() if t != "<body files>"}

        migrate.apply()

        self.assert_grant((_T_GRANTED, _ADMIN))
        self.assertEqual(_data(self.db, only=only), before,
                         "apply() on a store at 0004's shape must keep every row "
                         "and column value it held")
        self.assert_at_head_shape("a store at 0004's shape after apply()")

    def test_apply_on_0004_shape_store_builds_index_that_finds_message(self):
        migrate.apply()

        self.assertIn("message_fts", _table_names(self.db),
                      "0005 must create the FTS index")
        con = s.connect()
        try:
            result = s.search(con, _RECIPIENT, _SEARCH_TERM)
        finally:
            con.close()
        self.assertEqual(result["total"], 1)
        self.assertEqual([h["id"] for h in result["hits"]], [_MID])
        self.assertEqual(result["hits"][0]["subject"], _SUBJECT)


# ---------------------------------------------------------------------------
# AC4 — a store at 0003's shape, auto-migrated by connect()
# ---------------------------------------------------------------------------

class UnrecordedStoreAtStep0003AutoMigrateTest(_PlacementBase):
    """AC4: an unrecorded store at ``0003``'s shape (no ``admin`` table, no grant
    columns) is found behind by the current ``connect()`` and auto-migrated to the
    head; ``admin`` and the grant columns come from ``0004``."""

    def setUp(self):
        super().setUp()
        _build_at_step(self.db, "0003-project-tracker")
        names = _table_names(self.db)
        self.assertNotIn("admin", names, "fixture must have no admin table")
        self.assertIn("project", names)
        _write_ac1_data_raw(self.db)
        self.assertEqual(_record(self.db), ([], []), "fixture must be unrecorded")

    def _connect_and_close(self):
        con = s.connect()
        con.close()

    def test_connect_places_0003_shape_store_at_0003_and_applies_0004_onward(self):
        self._connect_and_close()

        self.assert_placed_at("0003-project-tracker",
                              "a store at 0003's shape, auto-migrated by connect()")
        self.assert_at_head_shape("a store at 0003's shape after connect()")
        self.assertEqual(migrate.status()[1], [], "no migration may stay pending")

    def test_connect_on_0003_shape_store_gets_admin_and_grant_columns_from_0004(self):
        self._connect_and_close()

        _recorded, log = _record(self.db)
        self.assertIn(("0004-xproj-grant", "apply"), log,
                      "admin and the grant columns must be created by 0004 running")
        self.assertNotIn(("0004-xproj-grant", "mark"), log)
        raw = sqlite3.connect(self.db)
        try:
            admins = raw.execute("SELECT count(*) FROM admin").fetchone()[0]
            grants = raw.execute(
                "SELECT project_id, xproj_granted_at, xproj_granted_by FROM project "
                "ORDER BY project_id").fetchall()
        finally:
            raw.close()
        self.assertEqual(admins, 0)
        self.assertEqual(grants, [("Alpha", None, None), ("Beta", None, None),
                                  ("Gamma", None, None)])

    def test_connect_on_0003_shape_store_keeps_every_value(self):
        before = _data(self.db)
        only = {t: v for t, v in before.items() if t != "<body files>"}

        self._connect_and_close()

        self.assertEqual(_data(self.db, only=only), before,
                         "the auto-migration of a store at 0003's shape must keep "
                         "every row and column value it held")


# ---------------------------------------------------------------------------
# AC5 — a genuine pre-yoyo store
# ---------------------------------------------------------------------------

class PreYoyoStorePlacementTest(_PlacementBase):
    """AC5: a genuine pre-yoyo store (the four baseline tables at ``0001``'s shape)
    is placed at ``0001`` and migrated to the head, its data kept."""

    def setUp(self):
        super().setUp()
        _build_at_step(self.db, "0001-baseline")
        self.assertEqual(
            {n for n in _table_names(self.db) if not _is_internal(n)},
            {"address", "message", "message_recipient", "notifier"},
            "fixture must hold exactly the four baseline tables")
        _write_ac1_data_raw(self.db)
        self.assertEqual(_record(self.db), ([], []), "fixture must be unrecorded")

    def test_apply_marks_baseline_and_applies_every_later_step(self):
        migrate.apply()

        self.assert_placed_at("0001-baseline", "a pre-yoyo store")
        self.assert_at_head_shape("a pre-yoyo store after apply()")
        self.assertEqual(migrate.status()[1], [], "no migration may stay pending")

    def test_apply_on_pre_yoyo_store_keeps_every_value_but_the_dropped_status(self):
        before = _data(self.db)
        cols, rows = before["message"]
        kept_cols = [c for c in cols if c != "status"]
        only = {t: v for t, v in before.items() if t != "<body files>"}
        only["message"] = (kept_cols, None)

        migrate.apply()

        raw = sqlite3.connect(self.db)
        try:
            got_cols = _columns(raw, "message")
        finally:
            raw.close()
        self.assertNotIn("status", got_cols, "0002 must drop message.status")
        expected = dict(before)
        expected["message"] = (
            kept_cols,
            sorted([tuple(v for c, v in zip(cols, row, strict=True) if c != "status")
                    for row in rows], key=repr))
        self.assertEqual(_data(self.db, only=only), expected,
                         "the migration of a pre-yoyo store must keep every row and "
                         "column value it held (message.status aside)")


# ---------------------------------------------------------------------------
# AC10 — the whole chain is placeable
# ---------------------------------------------------------------------------

class MigrationChainPlaceableTest(_PlacementBase):
    """AC10: for each packaged migration ``k``, a store built by applying ``0001``…
    ``k`` to an empty database, unrecorded, is placed by ``apply()`` at exactly
    ``k``. (A future step the shape cannot see makes this fail.)"""

    def test_apply_places_store_built_to_each_step_at_exactly_that_step(self):
        ids = _packaged_ids()
        self.assertGreaterEqual(len(ids), 5, "the packaged chain must be read")
        for step_id in ids:
            with self.subTest(step=step_id):
                home = tempfile.mkdtemp(prefix=f"step-{step_id}-", dir=self._tmp.name)
                os.environ["XDG_DATA_HOME"] = home
                db = s.db_path()
                self.assertTrue(db.startswith(home + os.sep))
                _build_at_step(db, step_id)
                self.assertEqual(_record(db), ([], []), "fixture must be unrecorded")

                migrate.apply()

                recorded, log = _record(db)
                self.assertEqual(
                    log, _expected_log(step_id),
                    f"a store built to {step_id} must be placed at exactly it: "
                    f"'mark' up to it, 'apply' after; got {log!r}")
                self.assertEqual(recorded, ids)
                self.assertEqual(migrate.status()[1], [],
                                 "no migration may stay pending")


if __name__ == "__main__":
    unittest.main()
