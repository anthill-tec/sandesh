# CR-SAN-060 — `sandesh-axi`: the AXI command, TOON by default

**Type:** feature
**Priority:** Medium (the agent entry point for harnesses without the Pi extension)
**Depends on:** CR-SAN-047
**Labels:** cli, axi, packaging
**Wave:** 20 · **Release:** 0.5.0
**Design reference:** [PRD-axi-toon](../research/PRD-axi-toon.md) §4.0; the AXI standard,
<https://axi.md>

**Status:** COMPLETED (2026-12-20) — merge approved by the owner. Pre-review: none — no trigger (2 points; it touches no contract, hook or other
project's surface; its gap analysis needed no ruling). Spec approved by the owner, 2026-12-20.

**Author:** Antony John
**Co-author:** Vidushi-Sandesh (Mainline — Sandesh)

## Context

Sandesh's CLI already follows the ten AXI principles, but only when asked: an agent must pass
`--format toon` (or set `$SANDESH_FORMAT`) on every call, and the `help[]` templates it is handed
name plain `sandesh`, which answers in human text. The fleet's other AXIs are `*-axi` commands
that speak TOON by default (`gh-axi`, `chrome-devtools-axi`, `modelb-axi`). This CR adds
`sandesh-axi`: the same CLI, TOON by default, whose every hint names `sandesh-axi`.

The session hooks and Agent Skill of AXI principle 7 (ambient context) are a separate CR, designed
per harness.

## Scope

### §S1 — the command

- A console script `sandesh-axi` (`[project.scripts]`), running the same CLI as `sandesh`.
- Format: TOON unless `--format json` or `$SANDESH_FORMAT=json` asks for JSON. `--format human`,
  or `$SANDESH_FORMAT=human`, is refused with an `ok:false` envelope (exit 2) whose `help[]` names
  `sandesh` for human use. An unset or empty `$SANDESH_FORMAT` means TOON.
- With no verb, it prints the home view, as `sandesh` does in machine mode.
- `--version` prints `sandesh-axi <version>`.
- Plain `sandesh` is unchanged: human by default.

### §S2 — every hint names the command that was run

- Under `sandesh-axi`, every `help[]` template and usage string the CLI builds names
  `sandesh-axi`: the parser's `prog`, the home view's and usage envelopes' `help[]`, and the
  `help[]` command templates (`cli.py`'s template builder and the literal templates beside it).
  Under `sandesh`, they still name `sandesh`.
- The program name is carried by the CLI only; `sandesh_db`, `migrate`, `notify` and the MCP
  server gain no parameter for it (see Non-goals).
- The home view's `bin:` is the invoked entry point, as today.

### §S3 — packaging

- `install.sh` links `sandesh-axi` beside `sandesh` and `sandesh-mcp`, and `--uninstall` removes
  it.
- The AUR `PKGBUILD` needs no change: it installs the wheel, whose entry points carry
  `sandesh-axi` (so `.SRCINFO` is untouched).
- The development venv (`.venv`, an editable install) is re-installed so it gains the
  `sandesh-axi` script; that also refreshes its stale `0.3.7.dev92` version metadata. Tests find
  `sandesh-axi` beside `sys.executable` and fail, never skip, when it is missing.

### §S4 — docs

- `README.md`, `docs/INSTALL.md` and `docs/USER_GUIDE.md` name `sandesh-axi` as the agent entry
  point for any harness with a shell, beside `sandesh-mcp` (MCP hosts) and sandesh-pi (Pi).
- `CLAUDE.md`'s commands section lists it.

## Acceptance criteria

All criteria run against a temp store (`XDG_DATA_HOME` in the subprocess env), with the
`sandesh-axi` and `sandesh` entry points run as real subprocesses.

- [ ] **AC1** — format: `sandesh-axi --project Demo addressbook` prints a TOON envelope
  (`axi:` … `ok: true`); with `--format json` (before or after the verb) or `$SANDESH_FORMAT=json`
  it prints the JSON envelope; `--format human`, and `$SANDESH_FORMAT=human`, each exit 2 with an
  `ok:false` TOON envelope whose `help[]` names `sandesh`.
- [ ] **AC2** — home view: `sandesh-axi` with no verb prints the `status` envelope, whose `bin:`
  ends in `sandesh-axi`.
- [ ] **AC3** — hints: under `sandesh-axi`, the `help[]` of the home view, of an `ok:false` usage
  error (an unknown flag) and of an unknown-project refusal each name `sandesh-axi`, and none
  contains `sandesh --` or starts with `sandesh `; the same three under `sandesh --format toon`
  still name `sandesh`.
- [ ] **AC4** — `sandesh-axi --version` prints `sandesh-axi <version>` with the package's version;
  `sandesh --version` still prints `sandesh <version>`; `sandesh` with no `--format` and no
  `$SANDESH_FORMAT` still prints human text.
- [ ] **AC5** — packaging: `[project.scripts]` maps `sandesh-axi` to the CLI's AXI entry function
  (pinned beside `sandesh` and `sandesh-mcp` in `tests/test_pyproject.py`); `install.sh` creates
  the `sandesh-axi` link and `--uninstall` removes it (run with a temp `HOME`, as
  `tests/test_install.py` does).
- [ ] **AC6** — docs pins: `README.md`, `docs/INSTALL.md` and `docs/USER_GUIDE.md` each mention
  `sandesh-axi`. Full Python gate green.

## Estimated size

Small — an entry function and a program-name parameter threaded through the CLI's hint builders;
a script line; installer and PKGBUILD lines; ~12 tests; doc edits.

## Risk

- The hint builders hardcode `sandesh` in a handful of places (`cli.py`); a missed one sends an
  agent back to human text. AC3 pins the three paths that produce hints.

## Non-goals

- Session hooks and the Agent Skill (AXI principle 7); a separate CR.
- Any change to the envelopes' content, or to plain `sandesh`'s defaults.
- Error messages raised below the CLI (`sandesh_db`, `migrate`, `notify`) and the MCP server's
  texts keep naming `sandesh <verb>`; the same verb runs under `sandesh-axi`.
- The `PKGBUILD` and `.SRCINFO`.
- Pi: sandesh-pi keeps calling `sandesh --format toon`.
