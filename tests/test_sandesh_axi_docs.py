"""test_sandesh_axi_docs.py — the guides name ``sandesh-axi`` as the agent entry point.

``sandesh-axi`` is the CLI with TOON output by default: the entry point for an agent in any
harness with a shell, beside ``sandesh-mcp`` (MCP hosts) and sandesh-pi (Pi). The docs an
operator and an agent read must say so:

- ``README.md``, ``docs/INSTALL.md`` and ``docs/USER_GUIDE.md`` each mention ``sandesh-axi`` and,
  near a mention, say it is the agent entry point, that it speaks TOON by default, and set it
  beside ``sandesh-mcp`` and the Pi extension;
- ``CLAUDE.md``'s commands section ("How to run") lists ``sandesh-axi``.

Covers CR-SAN-060 §S4 and AC6. Each pin matches the meaning, not exact prose (markdown marks
removed, whitespace collapsed, lower-cased), inside a window around a ``sandesh-axi`` mention.
"""

import os, sys; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # noqa: E401, E702, I001 — repo root, CR-SAN-049 guard bootstrap
import tests._store_guard  # noqa: F401, I001 — real-store guard (CR-SAN-049): must be the first non-bootstrap import
import os
import re
import unittest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_README = os.path.join(_REPO_ROOT, "README.md")
_INSTALL = os.path.join(_REPO_ROOT, "docs", "INSTALL.md")
_USER_GUIDE = os.path.join(_REPO_ROOT, "docs", "USER_GUIDE.md")
_CLAUDE_MD = os.path.join(_REPO_ROOT, "CLAUDE.md")

# How far either side of a ``sandesh-axi`` mention the surrounding claims may sit (normalized chars).
_WINDOW = 600


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _normalized(text):
    """Markdown emphasis and code marks removed, whitespace collapsed, lower-cased —
    so a pin survives line wrapping and formatting."""
    text = text.replace("`", "").replace("*", "")
    return re.sub(r"\s+", " ", text).strip().lower()


def _axi_windows(text):
    """The normalized text around each ``sandesh-axi`` mention."""
    return [text[max(0, m.start() - _WINDOW):m.end() + _WINDOW]
            for m in re.finditer(r"sandesh-axi", text)]


def _heading_section(markdown, word):
    """The first ``##`` or ``###`` section whose heading contains ``word`` (any case),
    with its subsections, up to the next heading of the same or a higher level.
    ``None`` when no such heading exists."""
    lines = markdown.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"^(#{2,3}) (.*)$", line)
        if m and word in m.group(2).lower():
            level = len(m.group(1))
            out = [line]
            for nxt in lines[i + 1:]:
                h = re.match(r"^(#{1,6}) ", nxt)
                if h and len(h.group(1)) <= level:
                    break
                out.append(nxt)
            return "\n".join(out)
    return None


class _GuideNamesSandeshAxi(unittest.TestCase):
    """Shared pins; each subclass names one guide. The base itself is removed from the module
    namespace below, so the loader runs only the subclasses."""

    PATH: str = ""

    def setUp(self):
        self.name = os.path.relpath(self.PATH, _REPO_ROOT)
        self.text = _normalized(_read(self.PATH))
        self.windows = _axi_windows(self.text)

    def _assert_near_axi(self, pattern, why):
        if not self.windows:
            self.fail(f"{self.name} never mentions sandesh-axi")
        if not any(re.search(pattern, w) for w in self.windows):
            self.fail(f"{self.name}: {why}: no match for /{pattern}/ "
                      f"within {_WINDOW} chars of a sandesh-axi mention")

    def test_mentions_sandesh_axi(self):
        if "sandesh-axi" not in self.text:
            self.fail(f"{self.name} must mention sandesh-axi")

    def test_calls_sandesh_axi_the_agent_entry_point(self):
        self._assert_near_axi(r"\bagents?\b", "sandesh-axi must be named the agent entry point")

    def test_says_sandesh_axi_prints_toon_by_default(self):
        self._assert_near_axi(r"\btoon\b", "sandesh-axi must be said to speak TOON by default")

    def test_sets_sandesh_axi_beside_sandesh_mcp(self):
        self._assert_near_axi(r"sandesh-mcp", "sandesh-axi must be set beside sandesh-mcp (MCP hosts)")

    def test_sets_sandesh_axi_beside_the_pi_extension(self):
        self._assert_near_axi(r"sandesh-pi|\bpi\b", "sandesh-axi must be set beside sandesh-pi (Pi)")

    def test_sandesh_axi_mention_is_a_command_not_a_substring(self):
        """``sandesh-axi`` stands as its own name — not, e.g., the tail of ``foo-sandesh-axis``."""
        if not re.search(r"(?<![\w-])sandesh-axi(?![\w-])", self.text):
            self.fail(f"{self.name} must name the sandesh-axi command on its own")


class ReadmeNamesSandeshAxiTest(_GuideNamesSandeshAxi):
    PATH = _README


class InstallGuideNamesSandeshAxiTest(_GuideNamesSandeshAxi):
    PATH = _INSTALL


class UserGuideNamesSandeshAxiTest(_GuideNamesSandeshAxi):
    PATH = _USER_GUIDE


del _GuideNamesSandeshAxi  # the shared base names no guide; only its subclasses run


class ClaudeMdCommandsListSandeshAxiTest(unittest.TestCase):
    """§S4: ``CLAUDE.md``'s commands section lists ``sandesh-axi``."""

    def test_how_to_run_section_lists_sandesh_axi(self):
        section = _heading_section(_read(_CLAUDE_MD), "how to run")
        self.assertIsNotNone(section, "CLAUDE.md must keep its 'How to run' commands section")
        if not re.search(r"(?<![\w-])sandesh-axi(?![\w-])", _normalized(section)):
            self.fail("CLAUDE.md's 'How to run' section must list sandesh-axi")


if __name__ == "__main__":
    unittest.main()
