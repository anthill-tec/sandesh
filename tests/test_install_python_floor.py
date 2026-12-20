"""test_install_python_floor.py — install.sh refuses a python3 older than 3.14 (CR-SAN-065 AC2).

`install.sh` checks that `python3` is 3.14 or newer BEFORE it builds its venv, and
otherwise stops with a message naming the floor (instead of pip's resolution error).

The interpreter older than 3.14 is a stub `python3` placed first on PATH in a temp dir.
It answers the way a real Python 3.12 would to the probes an installer makes:

  - `python3 --version` / `-V`         → prints `Python 3.12.0`
  - `python3 -c CODE` / `python3 -`    → runs CODE on the real interpreter, with
                                          `sys.version_info`, `sys.version` and
                                          `sys.hexversion` reporting 3.12.0
  - `python3 -m venv PATH`             → records the call and lays down a fake venv
                                          (no network, no pip), so an installer that
                                          skips the check still runs to completion fast
  - anything else                      → recorded, exit 0

Every run uses a temp HOME and XDG_DATA_HOME — never the real store or install. The
happy path on a real 3.14 interpreter is covered by tests.test_install's InstallShTest.

  python-crucible.py test --tests tests.test_install_python_floor --agent <id>
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap

# isort: off
import tests._store_guard  # noqa: F401 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
# isort: on

import shutil
import subprocess
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_SH = os.path.join(REPO, "install.sh")

# The Python program behind the stub `python3`: impersonates CPython 3.12.0.
_FAKE_PY312 = r'''
import os
import sys

LOG = os.environ["FAKE_PY_LOG"]


def _log(argv):
    with open(LOG, "a") as fh:
        fh.write(" ".join(argv) + "\n")


class _VersionInfo(tuple):
    major = property(lambda self: self[0])
    minor = property(lambda self: self[1])
    micro = property(lambda self: self[2])
    releaselevel = property(lambda self: self[3])
    serial = property(lambda self: self[4])


def _impersonate_312():
    sys.version_info = _VersionInfo((3, 12, 0, "final", 0))
    sys.version = "3.12.0 (main, Oct  2 2023, 00:00:00) [GCC 13.2.0]"
    sys.hexversion = 0x030C00F0


def _run_code(code, argv0, rest):
    _impersonate_312()
    sys.argv = [argv0, *rest]
    exec(compile(code, "<string>", "exec"), {"__name__": "__main__"})


def _make_fake_venv(path):
    bindir = os.path.join(path, "bin")
    os.makedirs(bindir, exist_ok=True)
    with open(os.path.join(path, "pyvenv.cfg"), "w") as fh:
        fh.write("version = 3.12.0\n")
    for name in ("python", "python3", "sandesh"):
        exe = os.path.join(bindir, name)
        with open(exe, "w") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(exe, 0o700)


def main(argv):
    _log(["python3", *argv])
    args = list(argv)
    # Interpreter option flags an installer may put first (-I, -E, -s, -S, -B, -u).
    while args and args[0] in ("-I", "-E", "-s", "-S", "-B", "-u"):
        args.pop(0)
    if not args:
        _run_code(sys.stdin.read(), "", [])
        return 0
    head = args[0]
    if head in ("--version", "-V"):
        print("Python 3.12.0")
        return 0
    if head == "-c":
        _run_code(args[1], "-c", args[2:])
        return 0
    if head == "-":
        _run_code(sys.stdin.read(), "-", args[1:])
        return 0
    if head == "-m" and len(args) > 1 and args[1] == "venv":
        targets = [a for a in args[2:] if not a.startswith("-")]
        for target in targets:
            _make_fake_venv(target)
        return 0
    return 0


sys.exit(main(sys.argv[1:]))
'''


class InstallShPythonFloorTest(unittest.TestCase):
    """AC2: install.sh run with a python3 older than 3.14 (a stub reporting 3.12) exits
    non-zero before creating the venv, and its output names the 3.14 floor."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sandesh-install-pyfloor-")
        cls.home_dir = os.path.join(cls.tmp, "home")
        cls.xdg_data = os.path.join(cls.home_dir, ".local", "share")
        cls.stub_bin = os.path.join(cls.tmp, "stub-bin")
        cls.log_path = os.path.join(cls.tmp, "python3-calls.log")
        os.makedirs(cls.home_dir)
        os.makedirs(cls.stub_bin)

        fake_py = os.path.join(cls.tmp, "fake_python312.py")
        with open(fake_py, "w") as fh:
            fh.write(_FAKE_PY312)
        stub = os.path.join(cls.stub_bin, "python3")
        with open(stub, "w") as fh:
            fh.write(f'#!/bin/sh\nexec "{sys.executable}" "{fake_py}" "$@"\n')
        os.chmod(stub, 0o700)
        open(cls.log_path, "w").close()

        env = {
            **os.environ,
            "HOME": cls.home_dir,
            "XDG_DATA_HOME": cls.xdg_data,
            "PATH": cls.stub_bin + os.pathsep + os.environ.get("PATH", ""),
            "FAKE_PY_LOG": cls.log_path,
            # no surface prompt; no extras
            "SANDESH_INSTALL_EXTRAS": "",
        }
        env.pop("SANDESH_ADMIN", None)
        cls.result = subprocess.run(
            ["bash", INSTALL_SH],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
            stdin=subprocess.DEVNULL,
        )
        cls.output = cls.result.stdout + cls.result.stderr
        with open(cls.log_path) as fh:
            cls.python3_calls = [line.strip() for line in fh if line.strip()]
        cls.venv_dir = os.path.join(cls.xdg_data, "sandesh", ".venv")
        cls.venv_existed = os.path.exists(cls.venv_dir)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_install_sh_exits_nonzero_with_python_older_than_314(self):
        """A python3 reporting 3.12 makes install.sh exit non-zero."""
        self.assertNotEqual(
            self.result.returncode,
            0,
            "install.sh must refuse a python3 older than 3.14, but it exited 0.\n"
            f"python3 calls: {self.python3_calls!r}\noutput:\n{self.output}",
        )

    def test_install_sh_refusal_names_the_314_floor(self):
        """The refusal message names the 3.14 floor."""
        self.assertIn(
            "3.14",
            self.output,
            "install.sh output must name the 3.14 floor when python3 is older.\n"
            f"output:\n{self.output}",
        )

    def test_install_sh_refusal_creates_no_venv(self):
        """The check runs before the venv is built: no venv under the data home, and
        `python3 -m venv` is never invoked."""
        venv_calls = [c for c in self.python3_calls if "-m venv" in c]
        self.assertEqual(
            venv_calls,
            [],
            f"install.sh must not run `python3 -m venv` on a python3 older than 3.14; got {venv_calls!r}",
        )
        self.assertFalse(
            self.venv_existed,
            f"install.sh built a venv at {self.venv_dir} with a python3 older than 3.14",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
