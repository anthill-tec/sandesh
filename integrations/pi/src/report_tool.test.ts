/**
 * The `sandesh_report` tool (CR-SAN-058 §S1): it sets, clears and reads the
 * Crucible board a project reports to, through the `sandesh report` lifecycle
 * verb (Pi integration — production `registerExtension`, fake `pi`).
 *
 *   AC1: argv — `["--format","toon","report","--project",project_id, ...flags]`;
 *        `--by` / `--board` emitted when not `undefined` (an empty string is
 *        passed through), `--off` only for `off: true`; no combination is
 *        validated; `--project` after the verb, never `$SANDESH_PROJECT`;
 *        `project_id` required by the schema.
 *   AC2: the standing result mapping — exit 0 → stdout untouched; non-zero +
 *        an `ok:false` envelope → that envelope is the result; non-zero with
 *        no envelope → throws naming `report` and the exit code; `killed` →
 *        `aborted` / `timed out after <n>s`.
 *   AC5: the tool is registered and its description is at most 320 chars.
 */

import { test, expect, describe, mock, beforeEach, afterEach } from "bun:test";
import type { ExtensionAPI, ToolDefinition, ExecResult } from "@earendil-works/pi-coding-agent";
import { encode } from "@toon-format/toon";
import registerExtension, { resetExtensionState } from "./index";
import { decodeEnvelope } from "./toon";

// ---------------------------------------------------------------------------
// Test harness (mirrors surface_catchup.test.ts / axi_passthrough.test.ts)
// ---------------------------------------------------------------------------

type CapturedTool = ToolDefinition<any, any, any>;
type ExecOpts = { signal?: AbortSignal; timeout?: number } | undefined;

/** The standing CLI exec timeout (AGENTS.md "Timeouts": 240 s). */
const CLI_TIMEOUT_MS = 240_000;

function makeFakePi(execResult: ExecResult) {
  const capturedTools = new Map<string, CapturedTool>();
  const execMock = mock(
    async (_cmd: string, _args: string[], _opts?: ExecOpts): Promise<ExecResult> => execResult,
  );
  const fakePi = {
    registerCommand: mock(() => {}),
    registerTool: mock((tool: CapturedTool) => {
      capturedTools.set(tool.name, tool);
    }),
    exec: execMock,
    on: mock(() => {}),
  } as unknown as ExtensionAPI;
  return { fakePi, capturedTools, execMock };
}

function setup(execResult: ExecResult = { stdout: "ok-output", stderr: "", code: 0, killed: false }) {
  const harness = makeFakePi(execResult);
  registerExtension(harness.fakePi);
  function getTool(name: string): CapturedTool {
    const t = harness.capturedTools.get(name);
    if (!t) throw new Error(`Tool "${name}" not registered`);
    return t;
  }
  return { ...harness, getTool };
}

async function callExecute(
  tool: CapturedTool,
  params: Record<string, unknown>,
  signal?: AbortSignal,
) {
  return tool.execute("test-call-id", params, signal, undefined, {} as any);
}

/** The argv of the one and only exec call. */
function onlyArgs(execMock: ReturnType<typeof makeFakePi>["execMock"]): string[] {
  expect(execMock.mock.calls.length).toBe(1);
  return execMock.mock.calls[0][1] as string[];
}

/** A real TOON `report` envelope via the reference encoder. */
function reportEnvelope(axiFields: Record<string, unknown>): string {
  return encode({ axi: { verb: "report", ...axiFields, context: { project: "X" }, warnings: [] } });
}

// Each test owns its env: `$SANDESH_BIN` would replace the `sandesh` command,
// `$SANDESH_PROJECT` is set only where a test sets it.
const SAVED_ENV: Record<string, string | undefined> = {};

beforeEach(() => {
  SAVED_ENV.SANDESH_BIN = process.env.SANDESH_BIN;
  SAVED_ENV.SANDESH_PROJECT = process.env.SANDESH_PROJECT;
  delete process.env.SANDESH_BIN;
  delete process.env.SANDESH_PROJECT;
});

afterEach(() => {
  resetExtensionState();
  for (const key of ["SANDESH_BIN", "SANDESH_PROJECT"]) {
    if (SAVED_ENV[key] === undefined) delete process.env[key];
    else process.env[key] = SAVED_ENV[key];
  }
});

// ---------------------------------------------------------------------------
// AC1 — argv
// ---------------------------------------------------------------------------

describe("sandesh_report argv (AC1)", () => {
  test("by + board → report --project X --by <by> --board <board>, on the sandesh binary", async () => {
    const { getTool, execMock } = setup();
    await callExecute(getTool("sandesh_report"), {
      project_id: "X",
      by: "Mainline - X",
      board: "http://localhost:3849",
    });
    expect(execMock.mock.calls.length).toBe(1);
    const [cmd, args] = execMock.mock.calls[0] as [string, string[]];
    expect(cmd).toBe("sandesh");
    expect(args).toEqual([
      "--format", "toon", "report", "--project", "X",
      "--by", "Mainline - X", "--board", "http://localhost:3849",
    ]);
    expect(args).not.toContain("--off");
  });

  test("by + off:true → report --project X --by <by> --off, with no --board", async () => {
    const { getTool, execMock } = setup();
    await callExecute(getTool("sandesh_report"), { project_id: "X", by: "Mainline - X", off: true });
    const args = onlyArgs(execMock);
    expect(args).toEqual(["--format", "toon", "report", "--project", "X", "--by", "Mainline - X", "--off"]);
    expect(args).not.toContain("--board");
  });

  test("project_id alone → report --project X, with no --by, --board or --off", async () => {
    const { getTool, execMock } = setup();
    await callExecute(getTool("sandesh_report"), { project_id: "X" });
    const args = onlyArgs(execMock);
    expect(args).toEqual(["--format", "toon", "report", "--project", "X"]);
    expect(args).not.toContain("--by");
    expect(args).not.toContain("--board");
    expect(args).not.toContain("--off");
  });

  test("off:false emits no --off", async () => {
    const { getTool, execMock } = setup();
    await callExecute(getTool("sandesh_report"), { project_id: "X", off: false });
    const args = onlyArgs(execMock);
    expect(args).toEqual(["--format", "toon", "report", "--project", "X"]);
    expect(args).not.toContain("--off");
  });

  test("by alone → only --by is emitted (the tool adds no check; the CLI's usage error is the result)", async () => {
    const { getTool, execMock } = setup();
    await callExecute(getTool("sandesh_report"), { project_id: "X", by: "Mainline - X" });
    const args = onlyArgs(execMock);
    expect(args).toEqual(["--format", "toon", "report", "--project", "X", "--by", "Mainline - X"]);
    expect(args).not.toContain("--board");
    expect(args).not.toContain("--off");
  });

  test("an empty board string is passed through as --board \"\"", async () => {
    const { getTool, execMock } = setup();
    await callExecute(getTool("sandesh_report"), { project_id: "X", by: "Mainline - X", board: "" });
    const args = onlyArgs(execMock);
    expect(args).toEqual(["--format", "toon", "report", "--project", "X", "--by", "Mainline - X", "--board", ""]);
    expect(args).not.toContain("--off");
  });

  test("board + off:true are both passed through (the CLI refuses the combination, not the tool)", async () => {
    const { getTool, execMock } = setup();
    await callExecute(getTool("sandesh_report"), { project_id: "X", board: "u", off: true });
    const args = onlyArgs(execMock);
    expect(args).toEqual(["--format", "toon", "report", "--project", "X", "--board", "u", "--off"]);
    expect(args).not.toContain("--by");
  });

  test("with $SANDESH_PROJECT=Y set, --project X is emitted once, after the verb, and Y never appears", async () => {
    process.env.SANDESH_PROJECT = "Y";
    const { getTool, execMock } = setup();
    await callExecute(getTool("sandesh_report"), { project_id: "X" });
    const args = onlyArgs(execMock);
    expect(args).toEqual(["--format", "toon", "report", "--project", "X"]);
    // the verb directly follows `--format toon`: no `--project` prefix before it
    expect(args[2]).toBe("report");
    expect(args.filter((a) => a === "--project").length).toBe(1);
    expect(args.indexOf("--project")).toBe(3);
    expect(args).not.toContain("Y");
  });

  test("the schema requires project_id only; by, board and off are optional", () => {
    const { getTool } = setup();
    const params = getTool("sandesh_report").parameters as {
      properties: Record<string, { type?: string }>;
      required?: string[];
    };
    expect(Object.keys(params.properties).sort()).toEqual(["board", "by", "off", "project_id"]);
    expect(params.required).toEqual(["project_id"]);
    expect(params.properties.project_id.type).toBe("string");
    expect(params.properties.by.type).toBe("string");
    expect(params.properties.board.type).toBe("string");
    expect(params.properties.off.type).toBe("boolean");
  });

  test("the exec carries the caller's signal and the CLI timeout", async () => {
    const { getTool, execMock } = setup();
    const controller = new AbortController();
    await callExecute(getTool("sandesh_report"), { project_id: "X" }, controller.signal);
    expect(execMock.mock.calls.length).toBe(1);
    const opts = execMock.mock.calls[0][2] as ExecOpts;
    expect(opts?.signal).toBe(controller.signal);
    expect(opts?.timeout).toBe(CLI_TIMEOUT_MS);
  });
});

// ---------------------------------------------------------------------------
// AC2 — result mapping
// ---------------------------------------------------------------------------

describe("sandesh_report result mapping (AC2)", () => {
  test("exit 0 → stdout returned untouched as the text result", async () => {
    const stdout = reportEnvelope({ ok: true, project: "X", board: "http://localhost:3849" });
    const { getTool } = setup({ stdout, stderr: "", code: 0, killed: false });
    const result = await callExecute(getTool("sandesh_report"), { project_id: "X" });
    expect(result.content).toEqual([{ type: "text", text: stdout }]);
  });

  test("non-zero exit with an ok:false envelope on stdout → that envelope is returned, not thrown", async () => {
    const stdout = reportEnvelope({
      ok: false,
      error: "--board and --off are mutually exclusive",
      help: ["sandesh report --help"],
    });
    const { getTool } = setup({ stdout, stderr: "[sandesh] usage error", code: 2, killed: false });
    const result = await callExecute(getTool("sandesh_report"), { project_id: "X", board: "u", off: true });
    expect(result.content).toEqual([{ type: "text", text: stdout }]);
    const env = decodeEnvelope((result.content[0] as { text: string }).text);
    expect(env.verb).toBe("report");
    expect(env.ok).toBe(false);
  });

  test("non-zero exit with no envelope → throws naming report, the exit code and stderr", async () => {
    const { getTool } = setup({ stdout: "", stderr: "Traceback: boom", code: 1, killed: false });
    await expect(callExecute(getTool("sandesh_report"), { project_id: "X" })).rejects.toThrow(
      "sandesh report failed (exit 1): Traceback: boom",
    );
  });

  test("killed with the signal not aborted → throws 'sandesh report timed out after 240s'", async () => {
    const { getTool } = setup({ stdout: "", stderr: "", code: 0, killed: true });
    const controller = new AbortController();
    let caught: unknown;
    try {
      await callExecute(getTool("sandesh_report"), { project_id: "X" }, controller.signal);
    } catch (err) {
      caught = err;
    }
    expect(caught).toBeInstanceOf(Error);
    expect((caught as Error).message).toBe("sandesh report timed out after 240s");
  });

  test("killed with the signal aborted → throws 'sandesh report aborted'", async () => {
    const { getTool } = setup({ stdout: "", stderr: "", code: 0, killed: true });
    const controller = new AbortController();
    controller.abort();
    let caught: unknown;
    try {
      await callExecute(getTool("sandesh_report"), { project_id: "X" }, controller.signal);
    } catch (err) {
      caught = err;
    }
    expect(caught).toBeInstanceOf(Error);
    expect((caught as Error).message).toBe("sandesh report aborted");
  });
});

// ---------------------------------------------------------------------------
// AC5 — registration and description
// ---------------------------------------------------------------------------

describe("sandesh_report registration (AC5)", () => {
  test("sandesh_report is registered with a non-empty description of at most 320 characters", () => {
    const { capturedTools } = setup();
    const tool = capturedTools.get("sandesh_report");
    expect(tool).toBeDefined();
    expect(tool!.description.length).toBeGreaterThan(0);
    expect(tool!.description.length).toBeLessThanOrEqual(320);
  });
});
