# DN — Sandesh reports each message's record to Crucible

**Status:** DRAFT (2026-12-19). The owner has ruled on the design forks below; the endpoint's
contract is still to be agreed with Crucible.
**Type:** Design Note
**Release:** 0.5.0 (wave 20): CR-SAN-056 (D2, the setting), CR-SAN-057 (D1, D3, D4, the
reporting; specified once the endpoint contract is agreed), CR-SAN-058 (the Pi tool)
**Owner:** Mainline - Sandesh
**Asked by:** Model B (Sandesh #1885) and Crucible (Sandesh #1888), for Crucible 1.1.0's
actor timeline. Crucible's own draft is its `docs/research/DN-crucible-agent-activity.md`.

---

## The need

Crucible 1.1.0 draws a timeline of a project's actors, and a message between orchestrators is
one of its edges. Crucible never reads Sandesh's store. So Sandesh reports each message it
delivers to the Crucible board itself, as one tool reporting its own events to another.

Sandesh does this, not the agents:

- no orchestrator spends tokens reporting its own mail;
- no message is missed because an agent forgot;
- it works for every project that uses Sandesh and Crucible, whatever workflow tooling it has.

## The record

One report per message, per board. It carries only what both users approved:

| field | from |
|---|---|
| message id | `message.id` |
| the id it replies to | `message.in_reply_to` (absent for a top-level message) |
| sender address and its Sandesh project | `message.from_addr`, `address.project` |
| each recipient's address, its role (`to` or `cc`) and its Sandesh project | `message_recipient` (after `all-tracks` expansion), `address.project` |
| kind | `message.kind`: `request`, `directive`, `fyi`, `reply`, or absent |
| subject | `message.subject` |
| time sent | `message.created_at`, as UTC |

It **never** carries the body, the body's path, or any summary of it. The message stays in
Sandesh, and anyone who needs it fetches it by its id and project.

## The owner's rulings (2026-12-19)

### D1 — Delivery: one POST after commit, short timeout, no retry

- `send()` commits the message first. Only then does the sending process make one POST to each
  board concerned.
- The POST has a short timeout (proposed: 1 s) and is never retried. There is no local spool.
- Every failure is swallowed: an unreachable board, a timeout, a refusal, an unexpected answer.
  The send has already succeeded and returns its id as before. A failed report is lost.
- The cost is bounded: a refused connection costs nothing, and an unreachable host costs at most
  the timeout. A project that reports nowhere pays nothing at all.
- **Trade-off accepted:** a message sent while its board is down never reaches the timeline.

### D2 — Where the board is named: a per-project setting in Sandesh's tracker

- Each project's row in Sandesh's `project` table gains the board URL it reports to. Absent
  means reporting is off. It is **off by default**, so a machine with no Crucible never makes a
  call.
- A send knows only its `--project`, not the project's directory, so Sandesh cannot read the
  project's own `crucible.toml` or `.env`; the setting lives in Sandesh.
- Projects on one machine can report to different boards (Crucible's development board is one).
- Set and cleared by the project's own Mainline, as with archive: a new verb, for example
  `sandesh report --project P --by "Mainline - P" --board <url>` and `--off`, with a read-back.
  Exposed on the CLI, MCP and Pi surfaces as the other lifecycle verbs are.
- The column needs a schema migration.

### D3 — Cross-project messages: every party's board, once each

- The boards concerned are the distinct board URLs configured among the sender's project and
  every recipient's project.
- Each gets exactly one report, carrying the whole record. The board files each end into its
  own project and draws an address it does not map as an external lane (Crucible's proposal).

### D4 — Sandesh reports raw addresses; the board maps them

- Sandesh sends addresses and their Sandesh projects, never an orchestrator id.
- Mapping `Mainline - P` or `Track N - P` to an actor is the board's job, from the metadata each
  project records on it (`SANDESH_PROJECT`, `SANDESH_ADDRESS`, `WORKFLOW_ORCHESTRATOR`).
  Sandesh does not encode Model B's `track<N>-<PROJECT_TOKEN>` rule.

## Placement

- `send()` in `sandesh_db.py` is the single path: the CLI's and MCP's `send` and `reply` both
  reach it (`reply()` calls `send()`), and the Pi extension goes through the CLI.
- The reporting itself lives in a new stdlib-only module, `sandesh/report.py` (`urllib.request`
  and `json`), called by `send()` after its commit. `sandesh_db` gains no HTTP code, and the core
  keeps no runtime dependency.
- Tests never call a real board. They point the setting at a local stub server, or patch the
  module's post, always against a temp store.

## Open — to settle with Crucible

1. **The endpoint:** its path, its version, and the JSON shape of the record above.
2. **Identity across machines:** a message id is unique within one machine's store, not across
   machines. If a board can hear from more than one machine, the record also needs a store
   identifier. Whether Sandesh mints one (a random id kept in the store) is for this contract.
3. **Authentication:** whether the endpoint needs a token. If it does, the token sits beside the
   board URL in D2.
4. **The answer Sandesh reads:** under D1, Sandesh needs only that the endpoint answers fast. It
   ignores the answer's body. An idempotent endpoint, keyed by store and message id, makes any
   future retry safe.
5. **The timeout value:** 1 s is proposed; Crucible says the endpoint answers fast.

## Out of scope

- Reporting reads, fetches, registrations or any event other than a sent message.
- Any change to how a message is stored or delivered.
- A spool or retry; D1 rules it out. A later change can add one; the idempotent key of open
  point 4 keeps that door open.
