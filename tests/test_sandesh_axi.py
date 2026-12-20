"""test_sandesh_axi.py — the `sandesh-axi` command: the AXI entry point, TOON by default.

Each test runs the `sandesh-axi` and `sandesh` console scripts installed beside
`sys.executable` (the project venv's `bin/`) as real subprocesses, against a
fresh temp store (`XDG_DATA_HOME` in the subprocess env). Every `SANDESH_*`
variable of the parent environment is stripped; a test sets only the ones it
is about.

The `sandesh-axi` script comes from `[project.scripts]` in an editable
install: when it is missing beside `sys.executable` the test FAILS (never
skips), telling the developer to re-install the dev venv.

  python-crucible.py test --tests tests.test_sandesh_axi --agent <agentId>
"""

import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)  # repo root — CR-SAN-049 guard bootstrap

import tests._store_guard  # noqa: E402,F401,I001 — real-store guard (CR-SAN-049): first non-bootstrap import

import contextlib  # noqa: E402
import importlib.metadata  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

from sandesh import _toon  # noqa: E402
from sandesh import cli  # noqa: E402
from sandesh import sandesh_db as sdb  # noqa: E402

_BIN_DIR = os.path.dirname(sys.executable)
_SANDESH = os.path.join(_BIN_DIR, "sandesh")
_SANDESH_AXI = os.path.join(_BIN_DIR, "sandesh-axi")

# `sandesh` as a whole word — not the `sandesh-axi` command, not `sandesh_db`.
_PLAIN_SANDESH = re.compile(r"(?<![\w-])sandesh(?![\w-])")
# The `sandesh-axi` command as a whole word.
_AXI_WORD = re.compile(r"(?<![\w-])sandesh-axi(?![\w-])")


def assert_hints_name_sandesh_axi(tc, helps, where):
    """AC3: `help[]` names `sandesh-axi`; no entry has `sandesh --` or starts `sandesh `."""
    tc.assertIsInstance(helps, list, f"{where}: help[] must be a list; got {helps!r}")
    tc.assertTrue(
        any(_AXI_WORD.search(h) for h in helps),
        f"{where}: help[] must name `sandesh-axi`; got {helps!r}",
    )
    for h in helps:
        tc.assertNotIn(
            "sandesh --", h,
            f"{where}: a help[] entry under sandesh-axi names plain `sandesh --`: {h!r}",
        )
        tc.assertFalse(
            h.startswith("sandesh "),
            f"{where}: a help[] entry under sandesh-axi starts with plain `sandesh `: {h!r}",
        )


def assert_hints_name_plain_sandesh(tc, helps, where):
    """AC3: under plain `sandesh`, `help[]` names `sandesh` and never `sandesh-axi`."""
    tc.assertIsInstance(helps, list, f"{where}: help[] must be a list; got {helps!r}")
    tc.assertTrue(
        any(_PLAIN_SANDESH.search(h) for h in helps),
        f"{where}: help[] under plain sandesh must name `sandesh`; got {helps!r}",
    )
    for h in helps:
        tc.assertNotIn(
            "sandesh-axi", h,
            f"{where}: a help[] entry under plain sandesh names `sandesh-axi`: {h!r}",
        )


class _CliSubprocessCase(unittest.TestCase):
    """A fresh temp store per test, and the two entry points run as subprocesses."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sandesh-axi-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.base_env = {k: v for k, v in os.environ.items() if not k.startswith("SANDESH_")}
        self.base_env["XDG_DATA_HOME"] = self.tmp

    def _run(self, script, argv, env=None):
        full_env = dict(self.base_env)
        full_env.update(env or {})
        full_env["XDG_DATA_HOME"] = self.tmp
        return subprocess.run(
            [script, *argv], env=full_env, capture_output=True, text=True, timeout=120,
        )

    def _axi_script(self):
        if not os.path.isfile(_SANDESH_AXI):
            self.fail(
                f"`sandesh-axi` is missing beside sys.executable ({_SANDESH_AXI}). "
                "Re-install the dev venv editable (e.g. `uv pip install -e '.[dev]'` "
                "into .venv) so it gains the `sandesh-axi` console script."
            )
        return _SANDESH_AXI

    def _setup_demo(self):
        result = self._run(_SANDESH, ["setup", "--project", "Demo"])
        self.assertEqual(
            result.returncode, 0,
            f"`sandesh setup --project Demo` failed: out={result.stdout!r} err={result.stderr!r}",
        )

    def _decode_toon(self, result):
        self.assertTrue(
            result.stdout.startswith("axi:"),
            f"expected a TOON envelope on stdout; got out={result.stdout!r} err={result.stderr!r}",
        )
        return _toon.decode(result.stdout)["axi"]

    def _decode_json(self, result):
        try:
            return json.loads(result.stdout)["axi"]
        except (json.JSONDecodeError, KeyError) as exc:
            self.fail(f"expected a JSON envelope on stdout ({exc}); "
                      f"got out={result.stdout!r} err={result.stderr!r}")


class SandeshAxiFormatTest(_CliSubprocessCase):
    """AC1 — `sandesh-axi` answers TOON by default, JSON on request, and refuses human."""

    def setUp(self):
        super().setUp()
        self.axi = self._axi_script()
        self._setup_demo()

    def _assert_addressbook_envelope(self, axi):
        self.assertEqual(axi["verb"], "addressbook")
        self.assertIs(axi["ok"], True)
        self.assertEqual(axi["participants"], "0 registered in Demo")
        self.assertEqual(axi["listening"], "0/0")
        self.assertEqual(axi["context"], {"project": "Demo"})

    def _assert_human_refused(self, result):
        self.assertEqual(
            result.returncode, 2,
            f"a human format under sandesh-axi must exit 2; out={result.stdout!r} err={result.stderr!r}",
        )
        axi = self._decode_toon(result)
        self.assertIs(axi["ok"], False)
        self.assertIsInstance(axi["error"], str)
        self.assertNotEqual(axi["error"].strip(), "", "the refusal must carry an error message")
        helps = axi["help"]
        self.assertTrue(
            any(_PLAIN_SANDESH.search(h) for h in helps),
            f"the refusal's help[] must name plain `sandesh` for human use; got {helps!r}",
        )
        self.assertNotIn("addressbook (Demo)", result.stdout, "the verb must not run in human mode")

    def test_addressbook_answers_toon_envelope_by_default(self):
        result = self._run(self.axi, ["--project", "Demo", "addressbook"])
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        self._assert_addressbook_envelope(self._decode_toon(result))
        self.assertFalse(result.stdout.lstrip().startswith("{"), "the default must not be JSON")

    def test_empty_sandesh_format_env_answers_toon(self):
        result = self._run(self.axi, ["--project", "Demo", "addressbook"], env={"SANDESH_FORMAT": ""})
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        self._assert_addressbook_envelope(self._decode_toon(result))

    def test_format_json_before_the_verb_answers_json_envelope(self):
        result = self._run(self.axi, ["--format", "json", "--project", "Demo", "addressbook"])
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        self._assert_addressbook_envelope(self._decode_json(result))

    def test_format_json_after_the_verb_answers_json_envelope(self):
        result = self._run(self.axi, ["--project", "Demo", "addressbook", "--format", "json"])
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        self._assert_addressbook_envelope(self._decode_json(result))

    def test_sandesh_format_env_json_answers_json_envelope(self):
        result = self._run(self.axi, ["--project", "Demo", "addressbook"], env={"SANDESH_FORMAT": "json"})
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        self._assert_addressbook_envelope(self._decode_json(result))

    def test_format_human_flag_is_refused_with_toon_envelope_naming_sandesh(self):
        result = self._run(self.axi, ["--format", "human", "--project", "Demo", "addressbook"])
        self._assert_human_refused(result)

    def test_sandesh_format_env_human_is_refused_with_toon_envelope_naming_sandesh(self):
        result = self._run(self.axi, ["--project", "Demo", "addressbook"], env={"SANDESH_FORMAT": "human"})
        self._assert_human_refused(result)


class SandeshAxiHomeViewTest(_CliSubprocessCase):
    """AC2 — `sandesh-axi` with no verb prints the `status` home view."""

    def test_no_verb_prints_status_envelope_whose_bin_is_sandesh_axi(self):
        axi_script = self._axi_script()
        self._setup_demo()
        result = self._run(
            axi_script, [],
            env={"SANDESH_PROJECT": "Demo", "SANDESH_ADDRESS": "Mainline - Demo"},
        )
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        axi = self._decode_toon(result)
        self.assertEqual(axi["verb"], "status")
        self.assertIs(axi["ok"], True)
        self.assertEqual(axi["project"], "Demo")
        self.assertEqual(axi["address"], "Mainline - Demo")
        self.assertTrue(
            axi["bin"].endswith("sandesh-axi"),
            f"the home view's bin: must be the invoked sandesh-axi entry point; got {axi['bin']!r}",
        )


class SandeshAxiVersionAndPlainSandeshTest(_CliSubprocessCase):
    """AC4 — `--version` names each command; plain `sandesh` stays human by default."""

    def setUp(self):
        super().setUp()
        self.version = importlib.metadata.version("sandesh-relay")

    def test_sandesh_axi_version_prints_its_name_and_the_package_version(self):
        result = self._run(self._axi_script(), ["--version"])
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        self.assertEqual(result.stdout.strip(), f"sandesh-axi {self.version}")

    def test_sandesh_version_still_prints_sandesh_and_the_package_version(self):
        result = self._run(_SANDESH, ["--version"])
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        self.assertEqual(result.stdout.strip(), f"sandesh {self.version}")

    def test_plain_sandesh_without_format_still_prints_human_text(self):
        self._setup_demo()
        result = self._run(_SANDESH, ["--project", "Demo", "addressbook"])
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        self.assertEqual(result.stdout, "addressbook (Demo): empty\n")
        self.assertNotIn("axi:", result.stdout)


class SandeshAxiHintsTest(_CliSubprocessCase):
    """AC3 / §S2 — under `sandesh-axi` every hint names `sandesh-axi`; under
    `sandesh --format toon` the same hints still name `sandesh`."""

    _IDENTITY = {"SANDESH_PROJECT": "Demo", "SANDESH_ADDRESS": "Mainline - Demo"}

    def setUp(self):
        super().setUp()
        self.axi = self._axi_script()
        self._setup_demo()

    # --- under sandesh-axi -------------------------------------------------

    def test_home_view_help_names_sandesh_axi(self):
        result = self._run(self.axi, [], env=self._IDENTITY)
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        axi = self._decode_toon(result)
        self.assertEqual(axi["verb"], "status")
        self.assertIs(axi["ok"], True)
        assert_hints_name_sandesh_axi(self, axi["help"], "home view")
        self.assertEqual(axi["help"], [
            "sandesh-axi --project Demo fetch --to <addr>",
            "sandesh-axi --project Demo notify --to <addr>",
        ])

    def test_home_view_without_identity_usage_help_names_sandesh_axi(self):
        result = self._run(self.axi, [])
        self.assertEqual(result.returncode, 2, f"out={result.stdout!r} err={result.stderr!r}")
        axi = self._decode_toon(result)
        self.assertEqual(axi["verb"], "status")
        self.assertIs(axi["ok"], False)
        self.assertIn("the home view needs your identity", axi["error"])
        assert_hints_name_sandesh_axi(self, axi["help"], "home-view usage error")
        self.assertEqual(axi["help"], ["sandesh-axi status --help"])

    def test_unknown_flag_usage_error_help_names_sandesh_axi(self):
        result = self._run(self.axi, ["--project", "Demo", "addressbook", "--bogus"])
        self.assertEqual(result.returncode, 2, f"out={result.stdout!r} err={result.stderr!r}")
        axi = self._decode_toon(result)
        self.assertIs(axi["ok"], False)
        self.assertEqual(axi["error"], "unrecognized arguments: --bogus")
        assert_hints_name_sandesh_axi(self, axi["help"], "unknown-flag usage error")
        self.assertIn("sandesh-axi --help", axi["help"])
        self.assertEqual(len(axi["help"]), 2, f"--help plus the global synopsis; got {axi['help']!r}")

    def test_unknown_project_refusal_help_names_sandesh_axi(self):
        result = self._run(self.axi, ["--project", "Nope", "inbox", "--to", "Mainline - Nope"])
        self.assertEqual(result.returncode, 1, f"out={result.stdout!r} err={result.stderr!r}")
        axi = self._decode_toon(result)
        self.assertEqual(axi["verb"], "inbox")
        self.assertIs(axi["ok"], False)
        self.assertIn("unknown project 'Nope'", axi["error"])
        assert_hints_name_sandesh_axi(self, axi["help"], "unknown-project refusal")
        self.assertEqual(len(axi["help"]), 1, f"one hint, naming `projects`; got {axi['help']!r}")
        self.assertTrue(
            axi["help"][0].startswith("sandesh-axi projects"),
            f"the refusal's hint must be `sandesh-axi projects …`; got {axi['help']!r}",
        )

    def test_help_usage_line_names_sandesh_axi(self):
        result = self._run(self.axi, ["--help"])
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        self.assertTrue(
            result.stdout.startswith("usage: sandesh-axi "),
            f"the usage line must name sandesh-axi; got {result.stdout[:120]!r}",
        )
        self.assertFalse(result.stdout.startswith("usage: sandesh "))

    # --- under plain sandesh --format toon: unchanged ------------------------

    def test_plain_sandesh_home_view_help_still_names_sandesh(self):
        result = self._run(_SANDESH, ["--format", "toon"], env=self._IDENTITY)
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        axi = self._decode_toon(result)
        self.assertEqual(axi["verb"], "status")
        assert_hints_name_plain_sandesh(self, axi["help"], "plain home view")
        self.assertEqual(axi["help"], [
            "sandesh --project Demo fetch --to <addr>",
            "sandesh --project Demo notify --to <addr>",
        ])

    def test_plain_sandesh_unknown_flag_usage_error_help_still_names_sandesh(self):
        result = self._run(_SANDESH, ["--format", "toon", "--project", "Demo", "addressbook", "--bogus"])
        self.assertEqual(result.returncode, 2, f"out={result.stdout!r} err={result.stderr!r}")
        axi = self._decode_toon(result)
        self.assertIs(axi["ok"], False)
        assert_hints_name_plain_sandesh(self, axi["help"], "plain unknown-flag usage error")
        self.assertIn("sandesh --help", axi["help"])

    def test_plain_sandesh_unknown_project_refusal_help_still_names_sandesh(self):
        result = self._run(
            _SANDESH, ["--format", "toon", "--project", "Nope", "inbox", "--to", "Mainline - Nope"],
        )
        self.assertEqual(result.returncode, 1, f"out={result.stdout!r} err={result.stderr!r}")
        axi = self._decode_toon(result)
        self.assertIs(axi["ok"], False)
        assert_hints_name_plain_sandesh(self, axi["help"], "plain unknown-project refusal")
        self.assertTrue(axi["help"][0].startswith("sandesh projects"), f"got {axi['help']!r}")


class SandeshAxiHintsInProcessTest(unittest.TestCase):
    """§S2 in-process — the CLI's hint builders, driven through `cli.axi_main`
    and `cli.main`, name the command that ran; running `sandesh-axi` leaves no
    program name behind for a later plain `sandesh` call in the same process."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sandesh-axi-inproc-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("SANDESH_")}
        env["XDG_DATA_HOME"] = self.tmp
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        sdb.setup("Demo")

    def _call(self, entry, argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = entry(argv)
            except SystemExit as exc:
                rc = exc.code
        self.assertTrue(
            out.getvalue().startswith("axi:"),
            f"expected a TOON envelope; got out={out.getvalue()!r} err={err.getvalue()!r}",
        )
        return rc, _toon.decode(out.getvalue())["axi"]

    def _plain_toon(self, argv, env=None):
        return self._call(cli.main, ["--format", "toon", *argv], env)

    def test_axi_main_home_view_templates_name_sandesh_axi(self):
        rc, axi = self._call(cli.axi_main, [], {"SANDESH_PROJECT": "Demo",
                                                "SANDESH_ADDRESS": "Mainline - Demo"})
        self.assertEqual(rc, 0)
        self.assertEqual(axi["help"], [
            "sandesh-axi --project Demo fetch --to <addr>",
            "sandesh-axi --project Demo notify --to <addr>",
        ])

    def test_axi_main_usage_and_refusal_hints_name_sandesh_axi(self):
        rc, axi = self._call(cli.axi_main, ["--project", "Demo", "addressbook", "--bogus"])
        self.assertEqual(rc, 2)
        assert_hints_name_sandesh_axi(self, axi["help"], "in-process unknown-flag usage error")
        rc, axi = self._call(cli.axi_main, ["--project", "Nope", "inbox", "--to", "Mainline - Nope"])
        self.assertEqual(rc, 1)
        assert_hints_name_sandesh_axi(self, axi["help"], "in-process unknown-project refusal")

    def test_plain_main_after_axi_main_still_names_sandesh(self):
        identity = {"SANDESH_PROJECT": "Demo", "SANDESH_ADDRESS": "Mainline - Demo"}
        self._call(cli.axi_main, [], identity)
        self._call(cli.axi_main, ["--project", "Nope", "inbox", "--to", "Mainline - Nope"])
        rc, axi = self._plain_toon([], identity)
        self.assertEqual(rc, 0)
        self.assertEqual(axi["help"], [
            "sandesh --project Demo fetch --to <addr>",
            "sandesh --project Demo notify --to <addr>",
        ])
        rc, axi = self._plain_toon(["--project", "Nope", "inbox", "--to", "Mainline - Nope"])
        self.assertEqual(rc, 1)
        assert_hints_name_plain_sandesh(self, axi["help"], "in-process plain refusal after axi")
        rc, axi = self._plain_toon(["--project", "Demo", "addressbook", "--bogus"])
        self.assertEqual(rc, 2)
        assert_hints_name_plain_sandesh(self, axi["help"], "in-process plain usage after axi")

    def test_axi_main_exiting_restores_the_program_name(self):
        """`--version` and a usage error leave `axi_main` by `SystemExit`; the
        program name is restored either way, so a later `cli.main` names `sandesh`."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                self.assertRaises(SystemExit) as raised:
            cli.axi_main(["--version"])
        self.assertEqual(raised.exception.code, 0)
        self.assertTrue(out.getvalue().startswith("sandesh-axi "), f"got {out.getvalue()!r}")
        self.assertEqual(cli._PROG, "sandesh")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                self.assertRaises(SystemExit) as raised:
            cli.axi_main(["--project", "Demo", "addressbook", "--bogus"])
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(cli._PROG, "sandesh")
        rc, axi = self._plain_toon(["--project", "Demo", "addressbook", "--bogus"])
        self.assertEqual(rc, 2)
        assert_hints_name_plain_sandesh(self, axi["help"], "in-process plain usage after axi exit")
        self.assertIn("sandesh --help", axi["help"])
        rc, axi = self._plain_toon(["--project", "Demo", "thread", "--id", "999", "--as", "a"])
        self.assertEqual(rc, 1)
        self.assertEqual(axi["help"], ["Resolve the reported error, then retry `sandesh thread`."])


class SandeshAxiGenericErrorHintTest(_CliSubprocessCase):
    """§S2 — the generic `ok:false` hint (no handler-specific help) names the
    command that was run: `sandesh-axi` under `sandesh-axi`, `sandesh` under
    `sandesh --format toon`."""

    def setUp(self):
        super().setUp()
        self.axi = self._axi_script()
        self._setup_demo()

    def _refusal(self, script, argv, verb, env=None):
        result = self._run(script, argv, env=env)
        self.assertEqual(result.returncode, 1, f"out={result.stdout!r} err={result.stderr!r}")
        axi = self._decode_toon(result)
        self.assertEqual(axi["verb"], verb)
        self.assertIs(axi["ok"], False)
        return axi

    def _assert_axi_only(self, helps, where):
        assert_hints_name_sandesh_axi(self, helps, where)
        for h in helps:
            self.assertIsNone(
                _PLAIN_SANDESH.search(h),
                f"{where}: a help[] entry under sandesh-axi names plain `sandesh`: {h!r}",
            )

    def test_thread_missing_message_hint_names_sandesh_axi(self):
        axi = self._refusal(self.axi, ["--project", "Demo", "thread", "--id", "999", "--as", "a"],
                            "thread")
        self.assertEqual(axi["error"], "no such message #999")
        self._assert_axi_only(axi["help"], "thread refusal")
        self.assertEqual(axi["help"], ["Resolve the reported error, then retry `sandesh-axi thread`."])

    def test_send_refusal_hint_names_sandesh_axi(self):
        axi = self._refusal(
            self.axi,
            ["--project", "Demo", "send", "--from", "Mainline - Demo", "--to", "b",
             "--subject", "s", "--body", "x"],
            "send",
        )
        self.assertIn("unknown or inactive recipient", axi["error"])
        self._assert_axi_only(axi["help"], "send refusal")
        self.assertEqual(axi["help"], ["Resolve the reported error, then retry `sandesh-axi send`."])

    def test_notify_startup_failure_hint_names_sandesh_axi(self):
        axi = self._refusal(self.axi, ["notify", "--to", "Mainline - Demo", "--timeout", "1"],
                            "notify")
        self.assertIn("pass --project", axi["error"])
        self._assert_axi_only(axi["help"], "notify startup failure")
        self.assertEqual(axi["help"], ["Resolve the reported error, then retry `sandesh-axi notify`."])

    def test_plain_sandesh_thread_missing_message_hint_still_names_sandesh(self):
        axi = self._refusal(
            _SANDESH, ["--format", "toon", "--project", "Demo", "thread", "--id", "999", "--as", "a"],
            "thread",
        )
        assert_hints_name_plain_sandesh(self, axi["help"], "plain thread refusal")
        self.assertEqual(axi["help"], ["Resolve the reported error, then retry `sandesh thread`."])

    def test_plain_sandesh_send_refusal_hint_still_names_sandesh(self):
        axi = self._refusal(
            _SANDESH,
            ["--format", "toon", "--project", "Demo", "send", "--from", "Mainline - Demo",
             "--to", "b", "--subject", "s", "--body", "x"],
            "send",
        )
        assert_hints_name_plain_sandesh(self, axi["help"], "plain send refusal")
        self.assertEqual(axi["help"], ["Resolve the reported error, then retry `sandesh send`."])

    def test_plain_sandesh_notify_startup_failure_hint_still_names_sandesh(self):
        axi = self._refusal(
            _SANDESH, ["--format", "toon", "notify", "--to", "Mainline - Demo", "--timeout", "1"],
            "notify",
        )
        assert_hints_name_plain_sandesh(self, axi["help"], "plain notify startup failure")
        self.assertEqual(axi["help"], ["Resolve the reported error, then retry `sandesh notify`."])


# A command-style reference to plain `sandesh`: `sandesh <verb>`, `sandesh --flag`,
# `sandesh fetch` — not `sandesh-axi`, not `sandesh.db`, not a bare `sandesh` name.
_PLAIN_SANDESH_COMMAND = re.compile(r"(?<![\w.-])sandesh [\w<\[-]")


class SandeshAxiHelpTextTest(_CliSubprocessCase):
    """§S2 — the `--help` epilogs name the command that was run, and under
    `sandesh-axi` say TOON is the default; plain `sandesh --help` is unchanged."""

    def _help(self, script, argv):
        result = self._run(script, argv)
        self.assertEqual(result.returncode, 0, f"out={result.stdout!r} err={result.stderr!r}")
        return result.stdout, " ".join(result.stdout.split())

    def _assert_axi_help(self, argv, where):
        raw, flat = self._help(self._axi_script(), argv)
        self.assertIsNone(
            _PLAIN_SANDESH_COMMAND.search(flat),
            f"{where}: names a plain `sandesh <verb>` command\n{raw}",
        )
        for line in raw.splitlines():
            if _PLAIN_SANDESH.search(line) and "sandesh.db" not in line:
                self.assertIn("human", line, f"{where}: plain `sandesh` outside the human pointer: {line!r}")
        self.assertIn("default toon", flat, f"{where}: must say TOON is the default\n{raw}")
        self.assertNotIn("default human", flat, f"{where}: must not say human is the default\n{raw}")
        return raw, flat

    def test_sandesh_axi_help_names_sandesh_axi_and_says_toon_by_default(self):
        raw, flat = self._assert_axi_help(["--help"], "sandesh-axi --help")
        self.assertIn("sandesh-axi <verb> --help", flat)
        self.assertRegex(raw, r"human[^\n]*`sandesh`|`sandesh`[^\n]*human",
                         "the human-use pointer must name plain `sandesh`")

    def test_sandesh_axi_notify_help_names_sandesh_axi_and_says_toon_by_default(self):
        _raw, flat = self._assert_axi_help(["notify", "--help"], "sandesh-axi notify --help")
        self.assertIn("`sandesh-axi fetch`", flat)

    def test_plain_sandesh_help_is_unchanged(self):
        raw, flat = self._help(_SANDESH, ["--help"])
        self.assertNotIn("sandesh-axi", raw)
        self.assertIn("  sandesh <verb> --help        the per-verb reference", raw)
        self.assertIn(
            "  --format {human,toon,json}   before or after the verb, or $SANDESH_FORMAT;\n"
            "                               default human. toon/json print one AXI envelope\n",
            raw,
        )
        self.assertIn("overrides $SANDESH_FORMAT; default human", flat)

    def test_plain_sandesh_notify_help_is_unchanged(self):
        raw, flat = self._help(_SANDESH, ["notify", "--help"])
        self.assertNotIn("sandesh-axi", raw)
        self.assertIn("mail arrived   new 'to' mail is waiting — resume and `sandesh fetch`.\n", raw)
        self.assertIn("overrides $SANDESH_FORMAT; default human", flat)


if __name__ == "__main__":
    unittest.main()
