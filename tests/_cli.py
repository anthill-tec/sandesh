"""_cli.py — the shared in-process CLI runner for tests.

``run_cli(argv, env=None)`` runs ``sandesh.cli.main(argv)`` inside the test process and
returns ``(code, stdout, stderr)``. It reads the store from the caller's environment:
the caller's ``setUp`` points ``XDG_DATA_HOME`` at its own temp directory before
calling it.
"""

import io
import os
from contextlib import redirect_stderr, redirect_stdout

from sandesh import cli


def run_cli(argv, env=None):
    """Run cli.main(argv) in-process; returns (code, stdout, stderr).

    Handles both ways `main()` signals its outcome:
      - a plain return value (int, e.g. 0 from cmd_addressbook), and
      - `SystemExit` (argparse errors -> exit(2); `sys.exit(<int>)`; and the
        house `sys.exit(f"[sandesh] {msg}")` single-arg idiom used by
        cmd_register/cmd_unregister/cmd_send/cmd_reply/cmd_thread/cmd_notify
        on their ValueError/PermissionError/FileNotFoundError paths).

    For the single-arg-string form, CPython's own top-level SystemExit
    handler (Modules/main.c `handle_system_exit`) prints the string to
    stderr and exits status 1 -- but that conversion only happens when the
    exception is left to propagate out of the real process. Since this
    harness catches SystemExit itself, it reproduces that exact conversion
    here so "exit code" in these tests means what a real subprocess would
    report.

    `env` (if given) is set in `os.environ` for the call and restored after it.
    """
    prev = {}
    if env:
        for k, v in env.items():
            prev[k] = os.environ.get(k)
            os.environ[k] = v
    out_buf, err_buf = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            try:
                rc = cli.main(argv)
                if rc is None:
                    rc = 0
            except SystemExit as exc:
                code = exc.code
                if code is None:
                    rc = 0
                elif isinstance(code, int):
                    rc = code
                else:
                    text = str(code)
                    err_buf.write(text if text.endswith("\n") else text + "\n")
                    rc = 1
    finally:
        if env:
            for k, v in prev.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    return rc, out_buf.getvalue(), err_buf.getvalue()
