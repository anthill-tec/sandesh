"""test_docs_lead_agents_to_axi.py — CR-SAN-064 §S3 / AC3.

- docs/INSTALL.md has an Upgrade matrix: an upgrade command for every install route (uv, pipx,
  pip, install.sh, uvx on demand) and the Pi extension, and a verify step; its Pi note names the
  0.5.0 CLI minimum.
- docs/USER_GUIDE.md's agent examples (the background listener, sending/replying/reading,
  reporting) and AGENTS.md's "How to run" run `sandesh-axi`; human-only commands stay `sandesh`.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap

# isort: off
import tests._store_guard  # noqa: F401 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
# isort: on

import re
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(_ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def _section(text, heading, level=2):
    """The lines under the `#`*level heading that starts with `heading`, up to the next heading of
    that level or higher — headings inside fenced code (bash `# comments`) do not count."""
    out, inside, in_fence = [], False, False
    for line in text.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
        m = None if in_fence else re.match(r"^(#{1,6}) (.*)$", line)
        if m and inside and len(m.group(1)) <= level:
            break
        if m and len(m.group(1)) == level and m.group(2).startswith(heading):
            inside = True
            continue
        if inside:
            out.append(line)
    return "\n".join(out)


class InstallGuideCanUpgradeTest(unittest.TestCase):

    def setUp(self):
        self.upgrade = _section(_read("docs/INSTALL.md"), "Upgrade matrix")

    def test_has_an_upgrade_matrix(self):
        self.assertTrue(self.upgrade, "docs/INSTALL.md must have a '## Upgrade matrix' section")

    def test_every_route_has_an_upgrade_command(self):
        for cmd in ("uv tool upgrade sandesh-relay", "pipx upgrade sandesh-relay",
                    "pip install --upgrade", "./install.sh", "uvx --refresh",
                    # a bare `pi update` updates pi only; the extension needs its source named
                    "pi update --extension npm:@anthill-tec/sandesh-pi"):
            with self.subTest(cmd=cmd):
                self.assertIn(cmd, self.upgrade)

    def test_has_a_verify_step(self):
        self.assertIn("sandesh-axi --version", self.upgrade)
        self.assertIn("sandesh init --check", self.upgrade)

    def test_pi_note_names_the_050_minimum(self):
        self.assertRegex(_read("docs/INSTALL.md"), r"CLI ≥ 0\.5\.0",
                         "the Pi note must name the 0.5.0 CLI minimum")


class GuidesLeadAgentsToAxiTest(unittest.TestCase):

    def _code_lines(self, text):
        return [ln.strip() for ln in text.splitlines() if re.match(r"\s*sandesh(-axi)?\s", ln)]

    def test_user_guide_agent_examples_run_sandesh_axi(self):
        guide = _read("docs/USER_GUIDE.md")
        for heading in ("Getting woken: run the listener in the background",
                        "Re-reading mail you have already read",
                        "Reporting a project to a Crucible board"):
            with self.subTest(section=heading):
                body = _section(guide, heading, level=3)
                lines = self._code_lines(body)
                self.assertTrue(lines, f"no command example found in '{heading}'")
                self.assertTrue(all(ln.startswith("sandesh-axi ") for ln in lines),
                                f"'{heading}' examples must run sandesh-axi: {lines}")
        common = _section(guide, "Common: sending, replying, reading")
        lines = self._code_lines(common.split("### ")[0])
        self.assertTrue(lines and all(ln.startswith("sandesh-axi ") for ln in lines),
                        f"send/reply/fetch examples must run sandesh-axi: {lines}")

    def test_agents_md_how_to_run_uses_sandesh_axi(self):
        how = _section(_read("AGENTS.md"), "How to run")
        lines = self._code_lines(how)
        self.assertTrue(lines, "AGENTS.md 'How to run' must show commands")
        self.assertTrue(all(ln.startswith("sandesh-axi ") for ln in lines),
                        f"AGENTS.md 'How to run' examples must run sandesh-axi: {lines}")


if __name__ == "__main__":
    unittest.main()
