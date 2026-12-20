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

import importlib.metadata  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402

from sandesh import _toon  # noqa: E402

_BIN_DIR = os.path.dirname(sys.executable)
_SANDESH = os.path.join(_BIN_DIR, "sandesh")
_SANDESH_AXI = os.path.join(_BIN_DIR, "sandesh-axi")

# `sandesh` as a whole word — not the `sandesh-axi` command, not `sandesh_db`.
_PLAIN_SANDESH = re.compile(r"(?<![\w-])sandesh(?![\w-])")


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


if __name__ == "__main__":
    unittest.main()
