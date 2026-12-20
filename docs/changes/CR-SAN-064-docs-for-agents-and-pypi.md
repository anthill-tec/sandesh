# CR-SAN-064 — the docs work on PyPI and lead agents to `sandesh-axi`

**Type:** docs (release fix)
**Priority:** High (the 0.5.0 README shipped broken on PyPI; owner, 2026-12-20)
**Depends on:** CR-SAN-060
**Labels:** docs, release
**Wave:** 21 · **Release:** 0.5.1 (hotfix)

**Status:** COMPLETED (2026-12-20) — close approved by the owner. Pre-review: none — no trigger (docs plus one test; no contract, hook or other
project's surface; no ruling needed). Scores 2.

**Author:** Antony John
**Co-author:** Vidushi-Sandesh (Mainline — Sandesh)

## Context

0.5.0 shipped `sandesh-axi` (CR-SAN-060), but its README — the PyPI long description — still ran
every example with plain `sandesh`, never showed `sandesh report`, and linked other files with
relative paths that 404 on pypi.org. The guides kept agent examples on plain `sandesh` too, and the
install guide had no upgrade commands. This release fix corrects the docs, on `hotfix/0.5.1`.

## Scope

### §S1 — the README works on PyPI

- Every link and image in `README.md` is an absolute URL (`https://github.com/anthill-tec/sandesh/…`)
  or an in-page anchor; `tests/test_readme_pypi.py` fails on any relative one.

### §S2 — the README names the two agent entry points

- The README states plainly that agents have two entry points, over two different protocols:
  `sandesh-axi` — a shell command speaking AXI envelopes (TOON by default) for any harness with a
  shell; `sandesh-mcp` — an MCP server (JSON-RPC over stdio) for MCP hosts — plus sandesh-pi for
  Pi, and `sandesh` for humans.
- Its examples run `sandesh-axi`, including `sandesh report`; `tombstone`'s interactive form stays
  on `sandesh` (its y/N prompt is human-only).
- The README stays under CR-SAN-040's lean ceiling (`tests/test_user_guide.py`).

### §S3 — the guides lead agents to `sandesh-axi`; the install guide can upgrade

- `docs/USER_GUIDE.md` (the background listener, sending/replying/reading, reporting) and
  `AGENTS.md` ("How to run", the Model-B usage pattern) run `sandesh-axi` in their agent examples;
  human-only commands (`init`, `grant`, interactive `tombstone`) stay on `sandesh`.
- `docs/INSTALL.md` gains an **Upgrade matrix**: the upgrade command per route (uv, pipx, pip,
  `install.sh`, uvx on demand, the Pi extension) and a verify step; its Pi note names the 0.5.0
  CLI minimum.

## Acceptance criteria

- [ ] **AC1** — `tests/test_readme_pypi.py` passes: no relative link or image in `README.md`.
- [ ] **AC2** — `README.md` names `sandesh-axi` and `sandesh-mcp` as the two agent entry points and
  says each one's protocol; its Use examples run `sandesh-axi` and include `sandesh-axi report`;
  the lean ceiling holds. Pinned by a doc test.
- [ ] **AC3** — `docs/INSTALL.md` has an upgrade command for every install route and the Pi
  extension; the USER_GUIDE and AGENTS.md agent examples run `sandesh-axi`. Pinned by doc tests.
- [ ] **AC4** — the full Python suite and the bun docs tests are green; the 0.5.1 rehearsal shows the
  README rendering on TestPyPI with working links.

## Non-goals

- Any code change; the MCP server's texts; the Pi extension (it calls `sandesh --format toon`).
