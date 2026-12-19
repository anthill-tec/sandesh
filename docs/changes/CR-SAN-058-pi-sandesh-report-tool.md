# CR-SAN-058 — sandesh-pi gains the `sandesh_report` tool

**Type:** feature
**Priority:** Medium (Pi parity for CR-SAN-056's verb)
**Depends on:** CR-SAN-056
**Labels:** pi, bun, reporting
**Wave:** 20 · **Release:** 0.5.0
**Design reference:** [DN-crucible-reporting](../research/DN-crucible-reporting.md) D2;
[AGENTS.md](../../AGENTS.md) "The Pi extension"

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
  result.
- The result mapping is the standing one: an envelope is returned, including an `ok:false` one.
- The tool `description` is at most 320 characters.

### §S2 — the CLI version gate

- `MIN_CLI_VERSION` rises to `0.5.0`, the first CLI with `report`.

### §S3 — docs

- The Pi README's tool table gains a `sandesh_report` row; the tool count in the README and in
  `index.ts`'s header reads 17.

## Acceptance criteria

- [ ] **AC1** — Pi integration (production `registerExtension`, fake `pi`):
  - `{project_id:"X", by:"Mainline - X", board:"http://localhost:3849"}` →
    `["--format","toon","report","--project","X","--by","Mainline - X","--board","http://localhost:3849"]`;
  - `{project_id:"X", by:"Mainline - X", off:true}` →
    `["--format","toon","report","--project","X","--by","Mainline - X","--off"]`;
  - `{project_id:"X"}` → `["--format","toon","report","--project","X"]`, with no `--by`,
    `--board` or `--off`;
  - `{project_id:"X", off:false}` emits no `--off`;
  - with `$SANDESH_PROJECT=Y` set, `{project_id:"X"}` still emits `--project X` once, after the
    verb, and never `Y`; `project_id` is required by the tool's schema.
- [ ] **AC2** — result mapping: a zero exit returns stdout untouched; a non-zero exit whose stdout
  is an `ok:false` envelope returns that envelope; a non-zero exit with no envelope throws an error
  naming `report` and the exit code.
- [ ] **AC3** — `MIN_CLI_VERSION` is `0.5.0`: a `sandesh 0.4.3` `--version` answer fails the gate,
  `sandesh 0.5.0` passes it.
- [ ] **AC4** — smoke (real binary, temp `XDG_DATA_HOME`, `skipIf`-guarded as the suite is): the
  tool sets the board of a freshly set-up project, reads it back, and clears it.
- [ ] **AC5** — the registered tool count is 17; the `sandesh_report` description is at most 320
  characters; the README row exists. Full `bun test` and `tsc --noEmit` green.

## Estimated size

Small — ~30 lines in `index.ts`; ~10 tests; a README row.

## Risk

- Raising `MIN_CLI_VERSION` makes sandesh-pi 0.5.0 refuse a 0.4.x CLI for every tool, not only
  `sandesh_report`; the README says to upgrade both together.

## Non-goals

- Any reporting logic in the extension; any change to the other tools.
