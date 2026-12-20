# CR-SAN-058 — sandesh-pi gains the `sandesh_report` tool

**Type:** feature
**Priority:** Medium (Pi parity for CR-SAN-056's verb)
**Depends on:** CR-SAN-056
**Labels:** pi, bun, reporting
**Wave:** 20 · **Release:** 0.5.0
**Design reference:** [DN-crucible-reporting](../research/DN-crucible-reporting.md) D2;
[AGENTS.md](../../AGENTS.md) "The Pi extension"

**Status:** COMPLETED (2026-12-20) — merge approved by the owner. Pre-review: ran — its gap analysis needed a user ruling (raise the CLI gate to 0.5.0
for every tool, with the test edits that needs); findings P1–P6 folded in. Re-scored 2 → 3. Spec approved by the owner,
2026-12-20.

**Author:** Antony John
**Co-author:** Vidushi-Sandesh (Mainline — Sandesh)

## Context

CR-SAN-056 adds `sandesh report`, which sets, clears and reads the Crucible board a project
reports to. Sandesh's Mainline dogfoods its own Pi extension, so the verb gets a Pi tool, as every
other verb has. The extension stays a thin translator: the CLI owns every rule.

## Scope

### §S1 — the `sandesh_report` tool (bun)

- Registered with `pi.registerTool`, bringing the extension to 17 tools.
- Parameters (TypeBox): `project_id` (required), `by` (optional), `board` (optional), `off`
  (optional boolean).
- `report` is a lifecycle verb (CR-SAN-056 §S3): like `sandesh_archive`, the tool passes
  `--project` after the verb and never falls back to `$SANDESH_PROJECT`. argv:
  `["--format","toon","report","--project",project_id, ...flags]`, where `--by <by>`,
  `--board <board>` and `--off` are each emitted only when given (`off: true`). Both `board` and
  `off` are passed through when both are given; the CLI refuses that, and its envelope is the
  result. `--by` and `--board` are emitted when the parameter is not `undefined` (an empty string
  is passed through); the tool validates no combination — the CLI owns every rule.
- This departs from AGENTS.md's argv contract (`projectPrefix` before the verb, with a
  `$SANDESH_PROJECT` fallback) exactly as the lifecycle verbs do: no `projectPrefix`.
- The result mapping is the standing one: an envelope is returned, including an `ok:false` one.
- The tool `description` is at most 320 characters.

### §S2 — the CLI version gate

- `MIN_CLI_VERSION` rises to `0.5.0`, the first CLI with `report` (owner ruling, 2026-12-20).
- What the gate does (unchanged by this CR): a CLI below the minimum gets one too-old warning at
  session start, and the wake watcher, `init --check` and the ambient context are not armed; the
  verb tools stay registered and still run against the old CLI (so `sandesh_report` on 0.4.x
  returns that CLI's unknown-verb error).

### §S3 — docs

- The Pi README's tool table gains a `sandesh_report` row; the tool count in the README and in
  `index.ts`'s header reads 17.
- The minimum CLI version reads `0.5.0` wherever it is stated: the Pi README's prerequisite
  heading and text, and `docs/USER_GUIDE.md`'s Pi section; both say to upgrade the CLI and the
  extension together.

## Acceptance criteria

- [ ] **AC1** — Pi integration (production `registerExtension`, fake `pi`):
  - `{project_id:"X", by:"Mainline - X", board:"http://localhost:3849"}` →
    `["--format","toon","report","--project","X","--by","Mainline - X","--board","http://localhost:3849"]`;
  - `{project_id:"X", by:"Mainline - X", off:true}` →
    `["--format","toon","report","--project","X","--by","Mainline - X","--off"]`;
  - `{project_id:"X"}` → `["--format","toon","report","--project","X"]`, with no `--by`,
    `--board` or `--off`;
  - `{project_id:"X", off:false}` emits no `--off`;
  - `{project_id:"X", by:"Mainline - X"}` → `[…,"report","--project","X","--by","Mainline - X"]`
    (the CLI's usage error is the result; the tool adds no check);
  - `{project_id:"X", by:"Mainline - X", board:""}` → `[…,"--by","Mainline - X","--board",""]`;
  - `{project_id:"X", board:"u", off:true}` emits both `--board u` and `--off`;
  - with `$SANDESH_PROJECT=Y` set, `{project_id:"X"}` still emits `--project X` once, after the
    verb, and never `Y`; `project_id` is required by the tool's schema.
- [ ] **AC2** — result mapping: a zero exit returns stdout untouched; a non-zero exit whose stdout
  is an `ok:false` envelope returns that envelope; a non-zero exit with no envelope throws an error
  naming `report` and the exit code.
- [ ] **AC3** — `MIN_CLI_VERSION` is `0.5.0`: a `sandesh 0.4.3` `--version` answer fails the gate,
  `sandesh 0.5.0` passes it.
- [ ] **AC4** — smoke (real binary, temp `XDG_DATA_HOME`): the tool sets the board of a freshly
  set-up project, reads it back, and clears it. `skipIf`-guarded on the resolved binary answering
  `report --help` with exit 0 (a CLI without `report` skips this suite and fails no other). VERIFY
  confirms the suite ran and was not skipped.
- [ ] **AC5** — the registered tool count is 17; the `sandesh_report` description is at most 320
  characters; the README row exists. Full `bun test` and `tsc --noEmit` green.

**Approved existing-test edits** (all in `integrations/pi/src/`; no assertion's intent changes):

- **Tool count 16 → 17**, the expected name lists gaining `sandesh_report`: `index.test.ts`,
  `prereq.test.ts`, `uvx_provision.test.ts` (AC4a, AC4f), `wake.test.ts`, `docs.test.ts` (the
  README's registered-names list).
- **A mocked `--version` answer meant to pass the gate** (`sandesh 0.4.2` / `0.4.3`) becomes
  `sandesh 0.5.0`: `ambient.test.ts`, `cli_timeout.test.ts`, `env_nudge.test.ts`,
  `notify_fields.test.ts`, `unregister_stops_watcher.test.ts`, `uvx_provision.test.ts`,
  `wake_lifecycle.test.ts`, `wake.test.ts`. A mock meant to fail the gate stays below it.
- **The gate's boundary suites** move to the new minimum: `version_gate.test.ts` (AC3) and
  `version_gate_040.test.ts` (AC11). The exact minimum `0.5.0` arms; `0.4.3` (the newest release
  below it) takes the too-old path; a version above (`0.5.1`, `1.0.0`) arms; every too-old notice
  names `0.5.0`. Their test names and the describe titles follow; `version_gate.test.ts` AC3j2
  (`0.4.3`) reverses from "armed" to "too-old". Every non-boundary case is kept.
- **Docs pins**: `docs.test.ts`'s "names the raised 0.4.2 minimum CLI version" pins (README and
  the USER_GUIDE Pi section) name `0.5.0`.

- **`uvx_provision.test.ts` "AC3-regression-a"** (owner ruling, 2026-12-20, found in cycle
  281): its too-old notice pin names `0.5.0` instead of `0.4.2`.

Any other existing test that needs an edit is escalated.

## Estimated size

Small — ~30 lines in `index.ts`; ~10 new tests; a README row; ~40 mechanical edits across 13
existing test files for the raised gate.

## Risk

- Raising `MIN_CLI_VERSION`: with a 0.4.x CLI, sandesh-pi 0.5.0 warns at every session start and
  arms no wake watcher or ambient context, though the tools still run; the README says to upgrade
  both together.
- The uvx fallback resolves the latest PyPI `sandesh-relay`, so the PyPI CLI 0.5.0 is published
  before sandesh-pi 0.5.0 (release order).

## Non-goals

- Any reporting logic in the extension; any change to the other tools.
- `package.json` / `server.json` versions: `scripts/release.sh set-version` sets them to 0.5.0 at
  release.
