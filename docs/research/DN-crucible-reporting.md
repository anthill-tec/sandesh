# DN — Sandesh reports each message's record to Crucible

**Status:** AGREED (2026-12-19). The owner ruled on the design forks below; Crucible's user
approved the endpoint contract (Sandesh #1891).
**Type:** Design Note
**Release:** 0.5.0 (wave 20): CR-SAN-056 (D2, the setting), CR-SAN-057 (D1, D3, D4, the
reporting, with the store identity), CR-SAN-058 (the Pi tool), CR-SAN-059 (test hygiene)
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
| --- | --- |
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

## The agreed contract (Crucible, #1891)

- **Endpoint:** `POST <board>/api/v2/messages`, board-level. The path carries the API version;
  the body carries the record's version.
- **Record** (JSON, UTF-8), version 1:

  ```json
  {
    "version": 1,
    "store": "<a UUID Sandesh creates once per store>",
    "id": 1890,
    "inReplyTo": 1888,
    "sentAt": "2026-12-19T03:22:56Z",
    "kind": "reply",
    "subject": "…",
    "from": { "address": "Mainline - Sandesh", "project": "Sandesh" },
    "recipients": [
      { "address": "Mainline - Crucible", "project": "Crucible", "role": "to" }
    ]
  }
  ```

  `inReplyTo` is absent for a top-level message; `kind` (request, directive, fyi, reply) is
  absent when the sender gave none; `sentAt` is UTC ISO-8601 ending in `Z`; `role` is `to` or
  `cc`. Never a body or a summary.
- **Identity:** the board keys a message on (`store`, `id`). Sandesh creates the store's UUID
  once and never changes it, so ids from different machines never collide.
- **Answers:** 201 for a new record; 200 with `changed:false` for a repeat (idempotent on
  (`store`, `id`), so a retry can be added safely later); 400 with the reason for a malformed
  record. Sandesh ignores the body. The board answers before it files anything, so 1 s is
  comfortable.
- **Authentication:** none; the board is a local service. A future token sits beside the board
  URL (D2).
- **Before Crucible 1.1.0:** a 1.0.x board answers 404, ignored like any other failure (D1).
- **The board's side:** it maps each address to an actor from each project's metadata, files
  each end into its own project, and records a project it does not know as an external party.

## Out of scope

- Reporting reads, fetches, registrations or any event other than a sent message.
- Any change to how a message is stored or delivered.
- A spool or retry; D1 rules it out. A later change can add one; the board's idempotent key
  keeps that door open.
