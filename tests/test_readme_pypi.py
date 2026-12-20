"""test_readme_pypi.py — README.md is the PyPI long description (0.5.1 hotfix).

PyPI renders README.md with no repository context, so a relative link (`docs/X.md`,
`LICENSE`, `integrations/pi/`) resolves against pypi.org and 404s. Every link and image in
README.md must therefore be absolute (http/https) or an in-page anchor (`#…`).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root — CR-SAN-049 guard bootstrap

# isort: off
import tests._store_guard  # noqa: F401 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
# isort: on

import re
import unittest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_README = os.path.join(_REPO_ROOT, "README.md")

# Inline markdown links and images: [text](target) / ![alt](target); reference-style
# definitions: [label]: target. Code spans are stripped first so `x](y)` in code is ignored.
_INLINE = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)")
_REFDEF = re.compile(r"^\s*\[[^\]]+\]:\s*<?(\S+?)>?\s*$", re.MULTILINE)
_CODE_SPAN = re.compile(r"`[^`]*`")
_FENCE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)


def _targets(text):
    text = _FENCE.sub("", text)
    text = _CODE_SPAN.sub("", text)
    return _INLINE.findall(text) + _REFDEF.findall(text)


class ReadmeLinksWorkOnPyPITest(unittest.TestCase):

    def test_every_link_is_absolute_or_an_anchor(self):
        with open(_README, encoding="utf-8") as fh:
            targets = _targets(fh.read())
        self.assertTrue(targets, "README.md must contain links (the parser found none)")
        relative = [t for t in targets if not (t.startswith(("http://", "https://", "#")))]
        self.assertEqual(
            relative, [],
            "README.md is the PyPI long description: these relative links 404 on pypi.org — "
            f"use absolute https://github.com/anthill-tec/sandesh/... URLs: {relative}")

    def test_the_parser_catches_a_relative_link(self):
        sample = "See [the guide](docs/USER_GUIDE.md) and ![x](img.png).\n[ref]: LICENSE\n"
        self.assertEqual(_targets(sample), ["docs/USER_GUIDE.md", "img.png", "LICENSE"])

    def test_the_parser_ignores_code(self):
        sample = "`[a](b)`\n```\n[c](d)\n```\n[ok](https://x)\n"
        self.assertEqual(_targets(sample), ["https://x"])


def _readme():
    with open(_README, encoding="utf-8") as fh:
        return fh.read()


def _section(text, heading):
    """The body of the first `## <heading>` section (up to the next `## `)."""
    m = re.search(rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    return m.group(1) if m else ""


class ReadmeNamesTheTwoAgentEntryPointsTest(unittest.TestCase):
    """CR-SAN-064 §S2 / AC2: agents have two entry points over two protocols."""

    def test_names_sandesh_axi_and_its_protocol(self):
        flat = " ".join(_readme().split()).lower()
        self.assertRegex(flat, r"sandesh-axi[^.]{0,200}\b(axi|toon)\b",
                         "README must say sandesh-axi speaks AXI envelopes (TOON)")

    def test_names_sandesh_mcp_and_its_protocol(self):
        flat = " ".join(_readme().split()).lower()
        self.assertRegex(flat, r"sandesh-mcp[^.]{0,200}\b(mcp server|json-rpc|stdio)\b",
                         "README must say sandesh-mcp is an MCP server (JSON-RPC over stdio)")

    def test_says_there_are_two_agent_entry_points(self):
        flat = " ".join(_readme().split()).lower()
        self.assertRegex(flat, r"\btwo agent entry points\b",
                         "README must state plainly that agents have two entry points")

    def test_use_examples_run_sandesh_axi_including_report(self):
        use = _section(_readme(), "Use")
        self.assertTrue(use, "README must have a '## Use' section")
        self.assertIn("sandesh-axi --project Atlas send", use)
        self.assertIn("sandesh-axi report --project Atlas", use)
        self.assertNotRegex(use, r"(?m)^sandesh (--project|setup|report)\b",
                            "the Use examples must not run plain `sandesh` for agent verbs")


if __name__ == "__main__":
    unittest.main()
