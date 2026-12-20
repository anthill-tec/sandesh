/**
 * CLI version gate at MIN_CLI_VERSION [0,5,0] (CR-SAN-058 §S2/AC3; the suite
 * began as CR-SAN-054 AC11, when the minimum rose to [0,4,2]).
 *
 * 0.5.0 is the first CLI with `report`, so the session_start version probe
 * must reject anything below 0.5.0 — `sandesh 0.4.3`, the newest release
 * below, included — and name "0.5.0" in the too-old notice. The exact
 * minimum and any version above (e.g. 0.5.1) arm.
 *
 * Harness mirrors `version_gate.test.ts`'s exec-sequence harness (makeFakePi
 * / makeFakeCtx / fireSessionStart), just with different probe stdout
 * fixtures. `MIN_CLI_VERSION` is not exported from `src/index.ts`, so
 * the minimum is asserted via the notice text only, per spec.
 */

import { test, expect, describe, mock, beforeEach, afterEach } from "bun:test";
import type {
  ExtensionAPI,
  ExtensionContext,
  ExecResult,
  SessionStartEvent,
  ExtensionHandler,
  ToolDefinition,
} from "@earendil-works/pi-coding-agent";
import registerExtension from "./index";

// ─── Types ───────────────────────────────────────────────────────────────────

type SessionStartHandler = ExtensionHandler<SessionStartEvent>;
type CapturedTool = ToolDefinition<any, any, any>;

// ─── Exec-sequence harness (mirrors version_gate.test.ts / wake.test.ts) ────

function makeExecSequence(
  sequence: Array<ExecResult | "reject">,
): (cmd: string, args: string[], opts?: unknown) => Promise<ExecResult> {
  let index = 0;
  return async (_cmd, _args, _opts) => {
    const entry = sequence[index];
    if (index < sequence.length - 1) index++;
    if (entry === "reject") {
      throw new Error("sandesh: command not found");
    }
    return entry;
  };
}

function ok(stdout = "", stderr = "", code = 0): ExecResult {
  return { stdout, stderr, code, killed: false };
}

function exit(code: number, stderr = ""): ExecResult {
  return { stdout: "", stderr: stderr || `exit ${code}`, code, killed: false };
}

interface FakePiOptions {
  execSequence: Array<ExecResult | "reject">;
}

function makeFakePi(opts: FakePiOptions) {
  const capturedTools = new Map<string, CapturedTool>();
  let sessionStartHandler: SessionStartHandler | undefined;

  const execMock = mock(makeExecSequence(opts.execSequence));

  const onMock = mock((event: string, handler: unknown) => {
    if (event === "session_start") {
      sessionStartHandler = handler as SessionStartHandler;
    }
  });

  const fakePi = {
    registerCommand: mock(() => {}), // CR-SAN-048: the extension registers /sandesh-watcher
    registerTool: mock((tool: CapturedTool) => {
      capturedTools.set(tool.name, tool);
    }),
    on: onMock,
    exec: execMock,
    sendUserMessage: mock((_content: string | unknown[], _opts?: unknown): void => {}),
  } as unknown as ExtensionAPI;

  return {
    fakePi,
    capturedTools,
    execMock,
    getSessionStartHandler: () => sessionStartHandler,
  };
}

function makeFakeCtx() {
  const notifyCalls: Array<{ msg: string; type?: string }> = [];
  const fakeCtx = {
    ui: {
      notify: mock((msg: string, type?: "info" | "warning" | "error") => {
        notifyCalls.push({ msg, type });
      }),
    },
  } as unknown as ExtensionContext;
  return { fakeCtx, notifyCalls };
}

const fakeSessionStartEvent: SessionStartEvent = {
  type: "session_start",
} as SessionStartEvent;

async function drainMicrotasks(rounds = 20): Promise<void> {
  for (let i = 0; i < rounds; i++) {
    await new Promise<void>((r) => setTimeout(r, 0));
  }
}

async function fireSessionStart(
  handler: SessionStartHandler,
  fakeCtx: ExtensionContext,
) {
  await handler(fakeSessionStartEvent, fakeCtx);
  await drainMicrotasks();
}

function countNotifyExecCalls(execMock: ReturnType<typeof mock>): number {
  return (execMock.mock.calls as Array<[string, string[], unknown?]>).filter(
    ([, args]) => Array.isArray(args) && args.includes("notify"),
  ).length;
}

// ─── Env save/restore ────────────────────────────────────────────────────────

const SAVED_ENV: Partial<Record<string, string>> = {};

beforeEach(() => {
  SAVED_ENV.SANDESH_ADDRESS = process.env.SANDESH_ADDRESS;
  SAVED_ENV.SANDESH_PROJECT = process.env.SANDESH_PROJECT;
  SAVED_ENV.SANDESH_AUTOSTART = process.env.SANDESH_AUTOSTART; // CR-SAN-048 §S5 arming gate
});

afterEach(() => {
  if (SAVED_ENV.SANDESH_ADDRESS === undefined) {
    delete process.env.SANDESH_ADDRESS;
  } else {
    process.env.SANDESH_ADDRESS = SAVED_ENV.SANDESH_ADDRESS;
  }
  if (SAVED_ENV.SANDESH_PROJECT === undefined) {
    delete process.env.SANDESH_PROJECT;
  } else {
    process.env.SANDESH_PROJECT = SAVED_ENV.SANDESH_PROJECT;
  }
  if (SAVED_ENV.SANDESH_AUTOSTART === undefined) {
    delete process.env.SANDESH_AUTOSTART; // CR-SAN-048
  } else {
    process.env.SANDESH_AUTOSTART = SAVED_ENV.SANDESH_AUTOSTART;
  }
});

// ═══════════════════════════════════════════════════════════════════════════
// AC11 — version gate at 0.5.0 (CR-SAN-058 §S2/AC3; raised from 0.4.2)
// ═══════════════════════════════════════════════════════════════════════════

describe("AC11 — version gate: MIN_CLI_VERSION is [0,5,0]", () => {
  test("probe stdout 'sandesh 0.3.6' (below the 0.5.0 minimum) → too-old notice naming '0.5.0'", async () => {
    process.env.SANDESH_ADDRESS = "Mainline - Demo";
    process.env.SANDESH_PROJECT = "Demo";

    const { fakePi, execMock, getSessionStartHandler } = makeFakePi({
      execSequence: [ok("sandesh 0.3.6"), exit(3)],
    });
    registerExtension(fakePi);

    const handler = getSessionStartHandler()!;
    const { fakeCtx, notifyCalls } = makeFakeCtx();
    await fireSessionStart(handler, fakeCtx);

    expect(notifyCalls.length).toBe(1);
    expect(notifyCalls[0].msg).toContain("0.5.0");
    expect(["warning", "error"]).toContain(notifyCalls[0].type ?? "");
    // Too old: the wake loop must not have armed (no `notify` exec call).
    expect(countNotifyExecCalls(execMock)).toBe(0);
  });

  test("probe stdout 'sandesh 0.4.1' (below the 0.5.0 minimum) → too-old path, notice names '0.5.0'", async () => {
    process.env.SANDESH_ADDRESS = "Track 1 - Demo";
    process.env.SANDESH_PROJECT = "Demo";

    const { fakePi, execMock, getSessionStartHandler } = makeFakePi({
      execSequence: [ok("sandesh 0.4.1"), exit(5)],
    });
    registerExtension(fakePi);

    const handler = getSessionStartHandler()!;
    const { fakeCtx, notifyCalls } = makeFakeCtx();
    await fireSessionStart(handler, fakeCtx);

    expect(notifyCalls.length).toBe(1);
    expect(notifyCalls[0].msg).toContain("0.5.0");
    expect(["warning", "error"]).toContain(notifyCalls[0].type ?? "");
    expect(countNotifyExecCalls(execMock)).toBe(0);
  });

  test("probe stdout 'sandesh 0.4.3' (newest release below the 0.5.0 minimum, CR-SAN-058 AC3) → too-old path, notice names '0.5.0'", async () => {
    process.env.SANDESH_ADDRESS = "Track 1 - Demo";
    process.env.SANDESH_PROJECT = "Demo";
    process.env.SANDESH_AUTOSTART = "1"; // would arm if the gate passed

    const { fakePi, execMock, getSessionStartHandler } = makeFakePi({
      execSequence: [ok("sandesh 0.4.3"), exit(5)],
    });
    registerExtension(fakePi);

    const handler = getSessionStartHandler()!;
    const { fakeCtx, notifyCalls } = makeFakeCtx();
    await fireSessionStart(handler, fakeCtx);

    expect(notifyCalls.length).toBe(1);
    expect(notifyCalls[0].msg).toContain("too old");
    expect(notifyCalls[0].msg).toContain("0.5.0");
    expect(["warning", "error"]).toContain(notifyCalls[0].type ?? "");
    expect(countNotifyExecCalls(execMock)).toBe(0);
  });

  test("probe stdout 'sandesh 0.5.0' (exact minimum, CR-SAN-058 AC3) → armed, no too-old notice", async () => {
    process.env.SANDESH_ADDRESS = "Mainline - Demo";
    process.env.SANDESH_PROJECT = "Demo";
    process.env.SANDESH_AUTOSTART = "1"; // CR-SAN-048 §S5: arming is opt-in

    const { fakePi, execMock, getSessionStartHandler } = makeFakePi({
      execSequence: [ok("sandesh 0.5.0"), exit(3)],
    });
    registerExtension(fakePi);

    const handler = getSessionStartHandler()!;
    const { fakeCtx, notifyCalls } = makeFakeCtx();
    await fireSessionStart(handler, fakeCtx);

    const gateNotice = notifyCalls.find((c) => c.msg.includes("too old"));
    expect(gateNotice).toBeUndefined();
    expect(countNotifyExecCalls(execMock)).toBeGreaterThanOrEqual(1);
  });

  test("probe stdout 'sandesh 0.5.1' (above the 0.5.0 minimum) → armed, no too-old notice", async () => {
    process.env.SANDESH_ADDRESS = "Track 1 - Demo";
    process.env.SANDESH_PROJECT = "Demo";
    process.env.SANDESH_AUTOSTART = "1"; // CR-SAN-048 §S5: arming is opt-in

    const { fakePi, execMock, getSessionStartHandler } = makeFakePi({
      execSequence: [ok("sandesh 0.5.1"), exit(5)],
    });
    registerExtension(fakePi);

    const handler = getSessionStartHandler()!;
    const { fakeCtx, notifyCalls } = makeFakeCtx();
    await fireSessionStart(handler, fakeCtx);

    const gateNotice = notifyCalls.find((c) => c.msg.includes("too old"));
    expect(gateNotice).toBeUndefined();
    expect(countNotifyExecCalls(execMock)).toBeGreaterThanOrEqual(1);
  });
});
