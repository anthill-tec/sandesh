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


if __name__ == "__main__":
    unittest.main()
