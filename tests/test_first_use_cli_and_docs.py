"""test_first_use_cli_and_docs.py — a first-use store keeps its data through the CLI, and the docs say why.

A store created by ``sandesh --project Demo setup`` must keep a cross-project grant and a
sent message through ``sandesh migrate --status``, ``sandesh migrate`` and ``sandesh init``
— the round trip that, before the store was recorded at creation, replayed ``0004-xproj-grant``
and wiped every grant. And the agent-facing docs describe the rule: ``_SCHEMA`` builds new
stores only, a new store is recorded at creation, an unrecorded store is placed by its
shape, and every migration changes the compared shape.

Covers (CR-SAN-061 §S1 end to end, §S2):
  AC8 — CLI integration, real ``sandesh`` subprocesses against a temp store: setup, an
        admin, a cross-project grant and a sent message with a body; then each of
        ``migrate --status``, ``migrate`` and ``init`` (and all three in turn) leaves the
        grant, the message (subject, body file, recipient) and every other Sandesh row
        unchanged; ``migrate --status`` reports every packaged migration applied and
        none pending; the grant still lets the project send across projects.
  AC9 — doc pins: ``CLAUDE.md`` states the creation rule and the standing rule for
        migrations; ``docs/research/PRD-db-migration.md`` §7 and the baseline-adoption
        line describe placement by shape; D4 still names yoyo's applied list as the only
        version tracker.

Every CLI subprocess gets the test's temp ``XDG_DATA_HOME`` in its ``env=``
(``TempStore``); the real global store is never touched.
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap
import tests._store_guard  # noqa: F401 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import json
import os
import re
import sqlite3
import subprocess
import sys
import unittest
import unittest.mock

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from sandesh import sandesh_db as s  # noqa: E402
from tests._store_guard import TempStore  # noqa: E402

_VENV_PYTHON = os.path.join(_REPO_ROOT, ".venv", "bin", "python")
_SUBPROCESS_PYTHON = _VENV_PYTHON if os.path.exists(_VENV_PYTHON) else sys.executable

_PACKAGED_MIGRATIONS_DIR = os.path.join(_REPO_ROOT, "sandesh", "migrations")
_CLAUDE_MD = os.path.join(_REPO_ROOT, "CLAUDE.md")
_PRD = os.path.join(_REPO_ROOT, "docs", "research", "PRD-db-migration.md")

_ADMIN = "ops"
_SENDER = "Mainline - Demo"
_RECIPIENT = "Mainline - Other"
_SUBJECT = "first-use round trip"
_BODY = "the body kept through migrate --status, migrate and init"

# The Sandesh tables whose every row must survive the round trip (the FTS index is
# rebuilt by `init`'s reindex, so it is not compared row for row).
_DATA_TABLES = ("project", "address", "admin", "message", "message_recipient")


def _packaged_ids():
    """The packaged migration ids, in chain order (forward files only)."""
    return sorted(
        f[: -len(".sql")]
        for f in os.listdir(_PACKAGED_MIGRATIONS_DIR)
        if f.endswith(".sql") and ".rollback." not in f
    )


# ---------------------------------------------------------------------------
# AC8 — the CLI round trip
# ---------------------------------------------------------------------------

class FirstUseStoreCliRoundTripTest(TempStore, unittest.TestCase):
    """AC8: a store set up through the CLI keeps its grant and its message through
    ``migrate --status``, ``migrate`` and ``init``."""

    def setUp(self):
        env_patch = unittest.mock.patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        for var in ("SANDESH_MIGRATIONS_DIR", "SANDESH_ADMIN", "SANDESH_PROJECT",
                    "SANDESH_ADDRESS", "SANDESH_FORMAT"):
            os.environ.pop(var, None)
        super().setUp()
        self.db = s.db_path()

    # --- the CLI -------------------------------------------------------------

    def run_cli(self, argv):
        env = dict(os.environ)
        env["XDG_DATA_HOME"] = self._tmp.name
        env["PYTHONPATH"] = _REPO_ROOT
        return subprocess.run(
            [_SUBPROCESS_PYTHON, "-m", "sandesh.cli", *argv],
            cwd=_REPO_ROOT, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120)

    def cli_ok(self, argv):
        proc = self.run_cli(argv)
        self.assertEqual(
            proc.returncode, 0,
            f"`sandesh {' '.join(argv)}` must exit 0; rc={proc.returncode}, "
            f"stdout={proc.stdout!r}, stderr={proc.stderr!r}")
        self.assertNotIn("Traceback", proc.stderr)
        return proc

    # --- the data ------------------------------------------------------------

    def set_up_store_with_grant_and_message(self):
        """``sandesh --project Demo setup`` (the store's first use), a second project,
        an admin, the cross-project grant and one sent message with a body."""
        self.assertFalse(os.path.exists(self.db), "fixture: the store must not exist yet")
        self.cli_ok(["--project", "Demo", "setup"])
        self.cli_ok(["--project", "Other", "setup"])
        self.cli_ok(["--project", "Demo", "register", "--address", _SENDER])
        self.cli_ok(["--project", "Other", "register", "--address", _RECIPIENT])
        con = s.connect()
        try:
            s.assign_admin(con, _ADMIN)
        finally:
            con.close()
        self.cli_ok(["grant", "--cross-project", "--project", "Demo", "--by", _ADMIN])
        self.cli_ok(["--project", "Demo", "send", "--from", _SENDER, "--to", _RECIPIENT,
                     "--subject", _SUBJECT, "--body", _BODY])
        self.assert_grant_and_message_intact()
        return self.data_rows()

    def data_rows(self):
        """Every row and column value of the Sandesh data tables, sqlite's own dump."""
        raw = sqlite3.connect(self.db)
        try:
            rows = {t: [] for t in _DATA_TABLES}
            for line in raw.iterdump():
                for t in _DATA_TABLES:
                    if line.startswith(f'INSERT INTO "{t}" '):
                        rows[t].append(line)
            return {t: sorted(v) for t, v in rows.items()}
        finally:
            raw.close()

    def assert_grant_and_message_intact(self):
        raw = sqlite3.connect(self.db)
        raw.row_factory = sqlite3.Row
        try:
            demo = raw.execute(
                "SELECT state, xproj_granted_at, xproj_granted_by FROM project "
                "WHERE project_id='Demo'").fetchone()
            self.assertEqual(
                (demo["state"], demo["xproj_granted_by"]), ("active", _ADMIN),
                "Demo's cross-project grant must survive as (active, 'ops'); a replayed "
                "0004-xproj-grant resets it to NULL")
            self.assertIsNotNone(demo["xproj_granted_at"],
                                 "Demo's grant time must survive (not NULL)")
            msgs = raw.execute(
                "SELECT id, from_addr, subject, body_path FROM message").fetchall()
            self.assertEqual(len(msgs), 1, f"exactly one message; got {len(msgs)}")
            msg = msgs[0]
            self.assertEqual((msg["from_addr"], msg["subject"]), (_SENDER, _SUBJECT))
            self.assertIsNotNone(msg["body_path"], "the message must keep its body file")
            with open(msg["body_path"], encoding="utf-8") as fh:
                self.assertEqual(fh.read().strip(), _BODY)
            recipients = [
                (r["recipient"], r["role"]) for r in raw.execute(
                    "SELECT recipient, role FROM message_recipient WHERE message_id=?",
                    (msg["id"],))
            ]
            self.assertEqual(recipients, [(_RECIPIENT, "to")])
        finally:
            raw.close()

    def assert_round_trip_kept(self, before, after_what):
        self.assert_grant_and_message_intact()
        after = self.data_rows()
        for table in _DATA_TABLES:
            self.assertEqual(
                after[table], before[table],
                f"`{after_what}` must change no row of {table!r}")

    # --- the tests -----------------------------------------------------------

    def test_migrate_status_reports_every_migration_applied_and_none_pending(self):
        self.set_up_store_with_grant_and_message()
        proc = self.cli_ok(["--format", "json", "migrate", "--status"])
        axi = json.loads(proc.stdout)["axi"]
        self.assertIs(axi["ok"], True)
        self.assertEqual(
            axi["steps"],
            [{"step": "applied", "result": ", ".join(_packaged_ids())},
             {"step": "migrate", "result": "0 pending"}],
            "a store created by `setup` is recorded at creation: every packaged "
            "migration applied, none pending")

    def test_migrate_status_keeps_the_grant_and_the_message(self):
        before = self.set_up_store_with_grant_and_message()
        self.cli_ok(["migrate", "--status"])
        self.assert_round_trip_kept(before, "sandesh migrate --status")

    def test_migrate_keeps_the_grant_and_the_message(self):
        before = self.set_up_store_with_grant_and_message()
        self.cli_ok(["migrate"])
        self.assert_round_trip_kept(before, "sandesh migrate")

    def test_init_keeps_the_grant_and_the_message(self):
        before = self.set_up_store_with_grant_and_message()
        self.cli_ok(["init"])
        self.assert_round_trip_kept(before, "sandesh init")

    def test_status_then_migrate_then_init_keep_the_grant_and_the_message(self):
        before = self.set_up_store_with_grant_and_message()
        for argv in (["migrate", "--status"], ["migrate"], ["init"]):
            self.cli_ok(argv)
            self.assert_round_trip_kept(before, "sandesh " + " ".join(argv))
        proc = self.cli_ok(["--format", "json", "migrate", "--status"])
        steps = json.loads(proc.stdout)["axi"]["steps"]
        self.assertEqual(steps[-1], {"step": "migrate", "result": "0 pending"})

    def test_grant_still_lets_the_project_send_across_projects_after_the_round_trip(self):
        self.set_up_store_with_grant_and_message()
        for argv in (["migrate", "--status"], ["migrate"], ["init"]):
            self.cli_ok(argv)
        proc = self.run_cli(["--project", "Demo", "send", "--from", _SENDER,
                             "--to", _RECIPIENT, "--subject", "after the round trip"])
        self.assertEqual(
            proc.returncode, 0,
            "Demo's grant must still let it send to another project; "
            f"rc={proc.returncode}, stderr={proc.stderr!r}")
        self.assertNotIn("cross-project sending not approved", proc.stderr + proc.stdout)
        raw = sqlite3.connect(self.db)
        try:
            subjects = [r[0] for r in raw.execute("SELECT subject FROM message ORDER BY id")]
        finally:
            raw.close()
        self.assertEqual(subjects, [_SUBJECT, "after the round trip"])


# ---------------------------------------------------------------------------
# AC9 — the docs
# ---------------------------------------------------------------------------

def _normalized(text):
    """Markdown emphasis and code marks removed, whitespace collapsed, lower-cased —
    so a pin survives line wrapping and formatting."""
    text = text.replace("`", "").replace("*", "")
    return re.sub(r"\s+", " ", text).strip().lower()


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _assert_mentions(test, phrase, text, where):
    """Fail with a short message (not the whole document) when ``phrase`` is absent."""
    if phrase not in text:
        test.fail(f"{where} must contain {phrase!r}; it does not")


def _assert_matches(test, pattern, text, why):
    """Fail with a short message (not the whole document) when ``pattern`` is absent."""
    if re.search(pattern, text) is None:
        test.fail(f"{why}: no match for /{pattern}/")


def _section(markdown, heading_prefix):
    """The body of the ``## `` section whose heading starts with ``heading_prefix``,
    up to the next ``## `` heading."""
    lines = markdown.splitlines()
    out, inside = [], False
    for line in lines:
        if line.startswith("## "):
            if inside:
                break
            inside = line[3:].startswith(heading_prefix)
            continue
        if inside:
            out.append(line)
    if not inside and not out:
        raise AssertionError(f"no '## {heading_prefix}' section found")
    return "\n".join(out)


def _decision(markdown, label):
    """The paragraph of the ``**<label> — …**`` decision, up to the next blank line."""
    m = re.search(r"\*\*" + re.escape(label) + r" —.*?(?=\n\s*\n|\Z)", markdown, re.S)
    if m is None:
        raise AssertionError(f"decision {label} not found")
    return m.group(0)


class ClaudeMdDescribesStoreCreationAndMigrationRuleTest(unittest.TestCase):
    """AC9: CLAUDE.md states that ``_SCHEMA`` builds new stores only, that a new store
    is recorded at creation and placed by its shape when unrecorded, and the standing
    rule for migrations."""

    @classmethod
    def setUpClass(cls):
        cls.text = _normalized(_read(_CLAUDE_MD))

    def test_states_that_schema_builds_new_stores_only(self):
        _assert_matches(
            self, r"_schema.{0,80}?(new stores only|only new stores|only when a store is created)",
            self.text, "CLAUDE.md must state that _SCHEMA builds new stores only")

    def test_states_that_a_new_store_is_recorded_at_creation(self):
        _assert_mentions(self, "recorded at creation", self.text, "CLAUDE.md")

    def test_states_that_an_unrecorded_store_is_placed_by_its_shape(self):
        _assert_mentions(self, "placed by its shape", self.text, "CLAUDE.md")

    def test_states_the_rule_that_every_migration_changes_the_compared_shape(self):
        _assert_mentions(self, "changes the compared shape", self.text, "CLAUDE.md")

    def test_states_the_rule_that_the_creation_path_writes_the_rows_a_migration_seeds(self):
        _assert_matches(
            self, r"creation path.{0,80}?seed", self.text,
            "CLAUDE.md must state that the creation path writes any rows a migration seeds")


class PrdDescribesPlacementByShapeTest(unittest.TestCase):
    """AC9: PRD-db-migration.md §7 and the baseline-adoption line describe placement by
    shape; D4 is unchanged — yoyo's applied list stays the only version tracker."""

    @classmethod
    def setUpClass(cls):
        cls.raw = _read(_PRD)

    def test_section_7_states_that_an_unrecorded_store_is_placed_by_its_shape(self):
        _assert_mentions(self, "placed by its shape",
                         _normalized(_section(self.raw, "7.")), "PRD §7")

    def test_section_7_states_that_a_new_store_is_recorded_at_creation(self):
        _assert_mentions(self, "recorded at creation",
                         _normalized(_section(self.raw, "7.")), "PRD §7")

    def test_baseline_adoption_line_describes_placement_by_shape(self):
        layout = _normalized(_section(self.raw, "4."))
        adoption = layout[layout.index("adopted"):] if "adopted" in layout else layout
        _assert_matches(
            self, r"placed by (its )?shape", adoption,
            "the §4 baseline-adoption line must say an unrecorded store is placed by its shape")

    def test_d4_keeps_yoyos_applied_list_as_the_only_version_tracker(self):
        d4 = _normalized(_decision(self.raw, "D4"))
        for phrase in ("versioning = yoyo's applied-migration list (no second tracker)",
                       "_yoyo_migration table is the version state",
                       "no separate _schema_meta/pragma user_version table"):
            _assert_mentions(self, phrase, d4, "PRD D4")

    def test_user_version_is_never_introduced_as_a_tracker(self):
        text = _normalized(self.raw)
        sentences = [x for x in re.split(r"(?<=[.!?])\s+", text) if "user_version" in x]
        self.assertTrue(sentences, "the PRD must still reject PRAGMA user_version (D1/D4)")
        for sentence in sentences:
            self.assertRegex(
                sentence, r"\b(no|not|never|nothing|over|without)\b",
                f"every mention of user_version must reject it as a tracker: {sentence!r}")


if __name__ == "__main__":
    unittest.main()
