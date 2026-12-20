/**
 * CR-SAN-048 §S4/§S2/§4.7 — RED: sandesh_notify_start/status/stop tools, the
 * /sandesh-watcher command, the wake path end-to-end through the tool, and the
 * sandesh_status home view's appended `watcher: running|stopped` line
 * (PRD-axi-toon.md §4.6 "Home view" P8, §4.7 "Tools"; AC4, AC7, AC3b).
 *
 * REWRITE (§S5/AC9): this file previously tested the OLD module-level
 * `wakeLoop` in index.ts (probe-gated auto-arm, seams `__setWakeSleepFn` /
 * env-gated session_start). Cycle 216 replaces `wakeLoop` with the already-
 * shipped `WakeSupervisor` (src/wake.ts, GREEN'd in C3 — see
 * wake_supervisor.test.ts for its own state-machine unit tests) wired into
 * index.ts behind three new tools + a slash command. This file drives that
 * wiring exclusively through `registerExtension(fakePi)`'s captured
 * tools/commands — it never imports `./wake` directly (that seam is already
 * covered).
 *
 * RED reason: none of sandesh_notify_start/status/stop or sandesh_status are
 * registered yet (registerTool is never called with those names today), so
 * every `getTool(...)` lookup in this file throws "Tool ... not registered" —
 * a not-yet-existing-SUT-symbol RED (Mode 1).
 */

import { test, expect, describe, mock, beforeAll, afterAll, beforeEach } from "bun:test";
import { encode } from "@toon-format/toon";
import type {
  ExecResult,
  ExtensionAPI,
  ExtensionContext,
  ToolDefinition,
} from "@earendil-works/pi-coding-agent";
import registerExtension, { __setStartSettleMs } from "./index";
import { decodeEnvelope } from "./toon";

// CR-SAN-053 \u00a7S3: the production `sandesh_notify_start` path now awaits
// `settle(address, START_SETTLE_MS)` after a successful `start()`. This file
// drives several scenarios with a pending (never-resolved) notify child, so
// the settle window is forced to 0 for the whole file \u2014 otherwise those
// `await callExecute(...)` calls would block for the real default (2000 ms)
// before returning.
beforeAll(() => {
  __setStartSettleMs(0);
});

// ─── Envelope fixtures ──────────────────────────────────────────────────────

/** Mirrors notify.py's `_finish` — PRD §4.5 (same shape used in wake_supervisor.test.ts). */
function notifyEnvelope(opts: {
  exit: number;
  address: string;
  project: string;
  unread?: number[];
  error?: string;
  ok?: boolean;
}): string {
  const ok = opts.ok ?? (opts.exit === 0 || opts.exit === 2 || opts.exit === 5);
  const axi: Record<string, unknown> = {
    verb: "notify",
    ok,
    exit: opts.exit,
    address: opts.address,
    project: opts.project,
    unread: opts.unread ?? [],
  };
  if (opts.error !== undefined) axi.error = opts.error;
  axi.context = { project: opts.project, address: opts.address };
  axi.warnings = [];
  return encode({ axi });
}

/** A `sandesh --format toon status` fixture — the CLI's home view (§4.6 P8). */
function statusEnvelope(opts: { address?: string; listening?: boolean; unread?: number } = {}): string {
  const axi: Record<string, unknown> = {
    verb: "status",
    ok: true,
    bin: "sandesh",
    address: opts.address ?? "Mainline - Demo",
    listening: opts.listening ?? true,
    unread: opts.unread ?? 0,
    context: { project: "Demo" },
    warnings: [],
  };
  return encode({ axi });
}

// ─── Deferred helper (mirrors wake_supervisor.test.ts) ─────────────────────

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
}

function makeDeferred<T>(): Deferred<T> {
  let resolveFn!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolveFn = res;
  });
  return { promise, resolve: resolveFn };
}

async function flush(rounds = 10): Promise<void> {
  for (let i = 0; i < rounds; i++) {
    await new Promise<void>((r) => setTimeout(r, 0));
  }
}

// ─── Fake exec — routes by argv content. --version / init --check / status
// calls resolve immediately (status is scriptable via setStatusResult);
// "notify" calls are deferred so the test can drive exit codes/relaunch and
// observe the AbortSignal. ────────────────────────────────────────────────

interface ExecCall {
  cmd: string;
  args: string[];
  signal?: AbortSignal;
}

interface NotifyDeferred {
  args: string[];
  signal?: AbortSignal;
  resolve: (r: ExecResult) => void;
}

function makeFakeExec() {
  const calls: ExecCall[] = [];
  const notifyDeferreds: NotifyDeferred[] = [];
  let statusResult: ExecResult = { stdout: statusEnvelope(), stderr: "", code: 0, killed: false };

  const exec = mock((cmd: string, args: string[], opts?: { signal?: AbortSignal }): Promise<ExecResult> => {
    calls.push({ cmd, args, signal: opts?.signal });
    if (args.includes("--version")) {
      return Promise.resolve({ stdout: "sandesh 0.5.0", stderr: "", code: 0, killed: false });
    }
    if (args.includes("init")) {
      return Promise.resolve({ stdout: "", stderr: "", code: 0, killed: false });
    }
    if (args.includes("notify")) {
      const d = makeDeferred<ExecResult>();
      notifyDeferreds.push({ args, signal: opts?.signal, resolve: d.resolve });
      return d.promise;
    }
    if (args.includes("status")) {
      return Promise.resolve(statusResult);
    }
    return Promise.resolve({ stdout: "", stderr: "", code: 0, killed: false });
  });

  return {
    exec,
    calls,
    notifyDeferreds,
    setStatusResult: (r: ExecResult) => {
      statusResult = r;
    },
  };
}

function makeFakePi() {
  const capturedTools = new Map<string, ToolDefinition<any, any, any>>();
  const capturedCommands = new Map<string, { description?: string; handler: (args: string, ctx: ExtensionContext) => Promise<void> }>();
  const handlers = new Map<string, (event: unknown, ctx: ExtensionContext) => unknown>();
  const { exec, calls: execCalls, notifyDeferreds, setStatusResult } = makeFakeExec();
  const sendUserMessageMock = mock((_text: string, _opts?: { deliverAs: string }): void => {});
  const sendMessageMock = mock((_msg: unknown, _opts?: unknown): void => {});

  const fakePi = {
    registerTool: mock((tool: ToolDefinition<any, any, any>) => {
      capturedTools.set(tool.name, tool);
    }),
    registerCommand: mock((name: string, opts: any) => {
      capturedCommands.set(name, opts);
    }),
    on: mock((event: string, handler: unknown) => {
      handlers.set(event, handler as (event: unknown, ctx: ExtensionContext) => unknown);
    }),
    exec,
    sendUserMessage: sendUserMessageMock,
    sendMessage: sendMessageMock,
  } as unknown as ExtensionAPI;

  return {
    fakePi,
    capturedTools,
    capturedCommands,
    handlers,
    execCalls,
    notifyDeferreds,
    setStatusResult,
    sendUserMessageMock,
    sendMessageMock,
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

function getTool(tools: Map<string, ToolDefinition<any, any, any>>, name: string): ToolDefinition<any, any, any> {
  const t = tools.get(name);
  if (!t) throw new Error(`Tool "${name}" not registered`);
  return t;
}

async function callExecute(tool: ToolDefinition<any, any, any>, params: Record<string, unknown>, ctx: ExtensionContext) {
  return tool.execute("test-call-id", params, undefined, undefined, ctx);
}

function text(result: { content: unknown[] }): string {
  return (result.content[0] as { type: "text"; text: string }).text;
}

// ─── Env save/restore ───────────────────────────────────────────────────────

const SAVED_ENV: Partial<Record<string, string>> = {};

function saveEnv(): void {
  SAVED_ENV.SANDESH_ADDRESS = process.env.SANDESH_ADDRESS;
  SAVED_ENV.SANDESH_PROJECT = process.env.SANDESH_PROJECT;
}

function restoreEnv(): void {
  if (SAVED_ENV.SANDESH_ADDRESS === undefined) delete process.env.SANDESH_ADDRESS;
  else process.env.SANDESH_ADDRESS = SAVED_ENV.SANDESH_ADDRESS;
  if (SAVED_ENV.SANDESH_PROJECT === undefined) delete process.env.SANDESH_PROJECT;
  else process.env.SANDESH_PROJECT = SAVED_ENV.SANDESH_PROJECT;
}

// ============================================================================
// A — sandesh_notify_start / notify_status / notify_stop tools + command (§S4, AC7)
// ============================================================================

describe("A — sandesh_notify_start/status/stop tools + /sandesh-watcher command", () => {
  test("registerExtension registers 17 tools total (12 verbs + sandesh_status + 3 notify tools + sandesh_report)", () => {
    const { fakePi, capturedTools } = makeFakePi();
    registerExtension(fakePi);
    expect(capturedTools.size).toBe(17);
    expect(capturedTools.has("sandesh_notify_start")).toBe(true);
    expect(capturedTools.has("sandesh_notify_status")).toBe(true);
    expect(capturedTools.has("sandesh_notify_stop")).toBe(true);
    expect(capturedTools.has("sandesh_status")).toBe(true);
    expect(capturedTools.has("sandesh_report")).toBe(true); // CR-SAN-058
  });

  test("sandesh_notify_start spawns notify with the exact argv and returns an ok envelope with already:false", async () => {
    const { fakePi, capturedTools, notifyDeferreds } = makeFakePi();
    registerExtension(fakePi);
    const { fakeCtx } = makeFakeCtx();
    const tool = getTool(capturedTools, "sandesh_notify_start");

    const result = await callExecute(tool, { address: "Mainline - Demo", project: "Demo" }, fakeCtx);
    const env = decodeEnvelope(text(result));

    expect(env.verb).toBe("notify_start");
    expect(env.ok).toBe(true);
    expect(env.fields.already).toBe(false);
    expect(notifyDeferreds.length).toBe(1);
    expect(notifyDeferreds[0].args).toEqual([
      "--project",
      "Demo",
      "--format",
      "toon",
      "notify",
      "--to",
      "Mainline - Demo",
    ]);
  });

  test("sandesh_notify_start rejects a running address under another project with an error envelope", async () => {
    const { fakePi, capturedTools, notifyDeferreds } = makeFakePi();
    registerExtension(fakePi);
    const { fakeCtx } = makeFakeCtx();
    const tool = getTool(capturedTools, "sandesh_notify_start");

    await callExecute(tool, { address: "Mainline - Alpha", project: "Alpha" }, fakeCtx);
    const result = await callExecute(tool, { address: "Mainline - Alpha", project: "Beta" }, fakeCtx);
    const env = decodeEnvelope(text(result));

    expect(env.ok).toBe(false);
    expect(String(env.error)).toContain("does not belong to project 'Beta'");
    expect(env.help?.length).toBeGreaterThan(0);
    expect(notifyDeferreds.length).toBe(1);
  });

  test("sandesh_notify_start returns watcher rows only for its project", async () => {
    const { fakePi, capturedTools } = makeFakePi();
    registerExtension(fakePi);
    const { fakeCtx } = makeFakeCtx();
    const tool = getTool(capturedTools, "sandesh_notify_start");
    const fields = ["address", "project", "running", "pid", "startedAt", "lastExit", "lastIds", "timeoutExits"];

    await callExecute(tool, { address: "Mainline - Alpha", project: "Alpha", fields }, fakeCtx);
    const result = await callExecute(
      tool, { address: "Mainline - Beta", project: "Beta", fields }, fakeCtx);
    const env = decodeEnvelope(text(result));
    const watchers = env.fields.watchers as Array<{ address: string; project: string; lastIds: number[] }>;

    expect(env.context.project).toBe("Beta");
    expect(env.fields.already).toBe(false);
    expect(watchers).toHaveLength(1);
    expect(watchers[0].address).toBe("Mainline - Beta");
    expect(watchers[0].project).toBe("Beta");
    expect(watchers[0].lastIds).toEqual([]);

    const repeated = decodeEnvelope(text(await callExecute(
      tool, { address: "Mainline - Beta", project: "Beta", fields }, fakeCtx)));
    const repeatedWatchers = repeated.fields.watchers as Array<{ address: string; project: string }>;
    expect(repeated.fields.already).toBe(true);
    expect(repeatedWatchers).toHaveLength(1);
    expect(repeatedWatchers[0].address).toBe("Mainline - Beta");
    expect(repeatedWatchers[0].project).toBe("Beta");
  });

  test("a second sandesh_notify_start for the same address reports already:true and spawns no second child", async () => {
    const { fakePi, capturedTools, notifyDeferreds } = makeFakePi();
    registerExtension(fakePi);
    const { fakeCtx } = makeFakeCtx();
    const tool = getTool(capturedTools, "sandesh_notify_start");

    await callExecute(tool, { address: "Mainline - Demo", project: "Demo" }, fakeCtx);
    expect(notifyDeferreds.length).toBe(1);

    const second = await callExecute(tool, { address: "Mainline - Demo", project: "Demo" }, fakeCtx);
    const env = decodeEnvelope(text(second));
    expect(env.fields.already).toBe(true);
    expect(notifyDeferreds.length).toBe(1); // no second spawn
  });

  test("sandesh_notify_start with no params falls back to $SANDESH_ADDRESS / $SANDESH_PROJECT", async () => {
    saveEnv();
    process.env.SANDESH_ADDRESS = "Track 1 - TestProj";
    process.env.SANDESH_PROJECT = "TestProj";
    try {
      const { fakePi, capturedTools, notifyDeferreds } = makeFakePi();
      registerExtension(fakePi);
      const { fakeCtx } = makeFakeCtx();
      const tool = getTool(capturedTools, "sandesh_notify_start");

      const result = await callExecute(tool, {}, fakeCtx);
      const env = decodeEnvelope(text(result));
      expect(env.ok).toBe(true);
      expect(notifyDeferreds[0].args).toEqual([
        "--project",
        "TestProj",
        "--format",
        "toon",
        "notify",
        "--to",
        "Track 1 - TestProj",
      ]);
    } finally {
      restoreEnv();
    }
  });

  test("sandesh_notify_start with no params and no env vars returns ok:false naming both SANDESH_ADDRESS and SANDESH_PROJECT", async () => {
    saveEnv();
    delete process.env.SANDESH_ADDRESS;
    delete process.env.SANDESH_PROJECT;
    try {
      const { fakePi, capturedTools, notifyDeferreds } = makeFakePi();
      registerExtension(fakePi);
      const { fakeCtx } = makeFakeCtx();
      const tool = getTool(capturedTools, "sandesh_notify_start");

      const result = await callExecute(tool, {}, fakeCtx);
      const env = decodeEnvelope(text(result));
      expect(env.ok).toBe(false);
      expect(env.error).toBeDefined();
      expect(env.error as string).toContain("SANDESH_ADDRESS");
      expect(env.error as string).toContain("SANDESH_PROJECT");
      expect(env.help?.join(" ")).toContain("sandesh_notify_start");
      expect(notifyDeferreds.length).toBe(0); // nothing spawned — an error result, not a throw
    } finally {
      restoreEnv();
    }
  });

  test("sandesh_notify_status reports one watcher entry {address, running, lastExit} after a start", async () => {
    const { fakePi, capturedTools } = makeFakePi();
    registerExtension(fakePi);
    const { fakeCtx } = makeFakeCtx();
    const startTool = getTool(capturedTools, "sandesh_notify_start");
    const statusTool = getTool(capturedTools, "sandesh_notify_status");

    await callExecute(startTool, { address: "Mainline - Demo", project: "Demo" }, fakeCtx);
    const result = await callExecute(statusTool, {}, fakeCtx);
    const env = decodeEnvelope(text(result));

    expect(env.verb).toBe("notify_status");
    expect(env.context.project).toBe("Demo"); // AC7b: context.project always (watcher's project)
    const watchers = env.fields.watchers as Array<{ address: string; running: boolean; lastExit: number | null }>;
    expect(Array.isArray(watchers)).toBe(true);
    expect(watchers.length).toBe(1);
    expect(watchers[0].address).toBe("Mainline - Demo");
    expect(watchers[0].running).toBe(true);
  });

  test("mixed-project aggregate tools require and honor project filters", async () => {
    saveEnv();
    process.env.SANDESH_PROJECT = "Ambient";
    try {
      const { fakePi, capturedTools, notifyDeferreds } = makeFakePi();
      registerExtension(fakePi);
      const { fakeCtx } = makeFakeCtx();
      const startTool = getTool(capturedTools, "sandesh_notify_start");
      const statusTool = getTool(capturedTools, "sandesh_notify_status");
      const stopTool = getTool(capturedTools, "sandesh_notify_stop");

      await callExecute(startTool, { address: "Mainline - Alpha", project: "Alpha" }, fakeCtx);
      await callExecute(startTool, { address: "Mainline - Beta", project: "Beta" }, fakeCtx);

      const unscopedStatus = decodeEnvelope(text(await callExecute(statusTool, {}, fakeCtx)));
      expect(unscopedStatus.ok).toBe(false);
      expect(unscopedStatus.error as string).toContain("pass project");
      expect(unscopedStatus.help?.join(" ")).toContain("sandesh_notify_status");

      const unscopedStop = decodeEnvelope(text(await callExecute(stopTool, {}, fakeCtx)));
      expect(unscopedStop.ok).toBe(false);
      expect(unscopedStop.error as string).toContain("pass project");
      expect(unscopedStop.help?.join(" ")).toContain("sandesh_notify_stop");
      expect(notifyDeferreds.every((deferred) => !deferred.signal?.aborted)).toBe(true);

      const alphaStatus = decodeEnvelope(text(await callExecute(
        statusTool, { project: "Alpha", fields: ["address", "project"] }, fakeCtx)));
      expect(alphaStatus.context.project).toBe("Alpha");
      expect((alphaStatus.fields.watchers as Array<{ address: string; project: string }>))
        .toEqual([{ address: "Mainline - Alpha", project: "Alpha" }]);

      const alphaStop = decodeEnvelope(text(await callExecute(stopTool, { project: "Alpha" }, fakeCtx)));
      expect(alphaStop.context.project).toBe("Alpha");
      expect(alphaStop.fields.stopped).toBe(1);
      expect(notifyDeferreds[0].signal?.aborted).toBe(true);
      expect(notifyDeferreds[1].signal?.aborted).toBe(false);

      const betaStatus = decodeEnvelope(text(await callExecute(statusTool, { project: "Beta" }, fakeCtx)));
      expect((betaStatus.fields.watchers as Array<{ address: string }>).map((w) => w.address))
        .toEqual(["Mainline - Beta"]);
      const betaStop = decodeEnvelope(text(await callExecute(stopTool, { project: "Beta" }, fakeCtx)));
      expect(betaStop.fields.stopped).toBe(1);
      expect(notifyDeferreds[1].signal?.aborted).toBe(true);
    } finally {
      restoreEnv();
    }
  });

  test("aggregate status and stop retain context for watchers in one project", async () => {
    const { fakePi, capturedTools } = makeFakePi();
    registerExtension(fakePi);
    const { fakeCtx } = makeFakeCtx();
    const startTool = getTool(capturedTools, "sandesh_notify_start");
    const statusTool = getTool(capturedTools, "sandesh_notify_status");
    const stopTool = getTool(capturedTools, "sandesh_notify_stop");

    await callExecute(startTool, { address: "Mainline - Demo", project: "Demo" }, fakeCtx);
    await callExecute(startTool, { address: "Track 1 - Demo", project: "Demo" }, fakeCtx);

    const status = decodeEnvelope(text(await callExecute(statusTool, {}, fakeCtx)));
    expect(status.context.project).toBe("Demo");
    const stop = decodeEnvelope(text(await callExecute(stopTool, {}, fakeCtx)));
    expect(stop.context.project).toBe("Demo");
    expect(stop.fields.stopped).toBe(2);
  });

  test("sandesh_notify_stop({address}) aborts the running child's signal and reports stopped:1", async () => {
    const { fakePi, capturedTools, notifyDeferreds } = makeFakePi();
    registerExtension(fakePi);
    const { fakeCtx } = makeFakeCtx();
    const startTool = getTool(capturedTools, "sandesh_notify_start");
    const stopTool = getTool(capturedTools, "sandesh_notify_stop");

    await callExecute(startTool, { address: "Mainline - Demo", project: "Demo" }, fakeCtx);
    expect(notifyDeferreds[0].signal?.aborted).toBe(false);

    const result = await callExecute(stopTool, { address: "Mainline - Demo" }, fakeCtx);
    const env = decodeEnvelope(text(result));
    expect(env.verb).toBe("notify_stop");
    expect(env.context.project).toBe("Demo"); // AC7b: context.project always (watcher's project)
    expect(env.fields.stopped).toBe(1);
    expect(notifyDeferreds[0].signal?.aborted).toBe(true);
  });

  test("sandesh_notify_stop() with nothing running reports ok:true stopped:0", async () => {
    const { fakePi, capturedTools } = makeFakePi();
    registerExtension(fakePi);
    const { fakeCtx } = makeFakeCtx();
    const stopTool = getTool(capturedTools, "sandesh_notify_stop");

    const result = await callExecute(stopTool, {}, fakeCtx);
    const env = decodeEnvelope(text(result));
    expect(env.ok).toBe(true);
    expect(env.fields.stopped).toBe(0);
  });

  test("notify_status / notify_stop with no watcher fall back to $SANDESH_PROJECT for context.project (AC7b)", async () => {
    saveEnv();
    process.env.SANDESH_PROJECT = "Demo";
    try {
      const { fakePi, capturedTools } = makeFakePi();
      registerExtension(fakePi);
      const { fakeCtx } = makeFakeCtx();

      const status = decodeEnvelope(text(await callExecute(getTool(capturedTools, "sandesh_notify_status"), {}, fakeCtx)));
      expect(status.context.project).toBe("Demo");
      const stop = decodeEnvelope(text(await callExecute(getTool(capturedTools, "sandesh_notify_stop"), {}, fakeCtx)));
      expect(stop.context.project).toBe("Demo");
    } finally {
      restoreEnv();
    }
  });

  test("omits empty SANDESH_PROJECT from status and stop context when no watcher exists", async () => {
    saveEnv();
    process.env.SANDESH_PROJECT = "";
    try {
      const { fakePi, capturedTools } = makeFakePi();
      registerExtension(fakePi);
      const { fakeCtx } = makeFakeCtx();
      const status = decodeEnvelope(text(await callExecute(getTool(capturedTools, "sandesh_notify_status"), {}, fakeCtx)));
      const stop = decodeEnvelope(text(await callExecute(getTool(capturedTools, "sandesh_notify_stop"), {}, fakeCtx)));
      expect(status.context.project).toBeUndefined();
      expect(stop.context.project).toBeUndefined();
    } finally {
      restoreEnv();
    }
  });

  test("/sandesh-watcher requires a project for mixed-project aggregates and scopes filtered operations", async () => {
    const { fakePi, capturedCommands, capturedTools, notifyDeferreds } = makeFakePi();
    registerExtension(fakePi);
    const { fakeCtx, notifyCalls } = makeFakeCtx();
    const startTool = getTool(capturedTools, "sandesh_notify_start");
    const cmd = capturedCommands.get("sandesh-watcher")!;

    await callExecute(startTool, { address: "Mainline - Alpha", project: "Alpha" }, fakeCtx);
    await callExecute(startTool, { address: "Mainline - Beta", project: "Beta" }, fakeCtx);

    await cmd.handler("status", fakeCtx);
    expect(notifyCalls[notifyCalls.length - 1].msg).toContain("pass project");
    await cmd.handler("status --project Alpha", fakeCtx);
    expect(notifyCalls[notifyCalls.length - 1].msg).toContain("Mainline - Alpha");
    expect(notifyCalls[notifyCalls.length - 1].msg).not.toContain("Mainline - Beta");

    await cmd.handler("stop", fakeCtx);
    expect(notifyCalls[notifyCalls.length - 1].msg).toContain("pass project");
    expect(notifyDeferreds.every((deferred) => !deferred.signal?.aborted)).toBe(true);
    await cmd.handler("stop --project Alpha", fakeCtx);
    expect(notifyDeferreds[0].signal?.aborted).toBe(true);
    expect(notifyDeferreds[1].signal?.aborted).toBe(false);
  });

  test("registers a /sandesh-watcher command whose status/stop subcommands both call ctx.ui.notify", async () => {
    const { fakePi, capturedCommands } = makeFakePi();
    registerExtension(fakePi);
    expect(capturedCommands.has("sandesh-watcher")).toBe(true);

    const { fakeCtx, notifyCalls } = makeFakeCtx();
    const cmd = capturedCommands.get("sandesh-watcher")!;

    await cmd.handler("status", fakeCtx);
    expect(notifyCalls.length).toBeGreaterThanOrEqual(1);

    const beforeStop = notifyCalls.length;
    await cmd.handler("stop", fakeCtx);
    expect(notifyCalls.length).toBeGreaterThan(beforeStop);
  });
});

// ============================================================================
// B — wake path end-to-end through the tool (AC4)
// ============================================================================

describe("B — wake path end-to-end through sandesh_notify_start (AC4)", () => {
  test("exit 0 with ids [12,13] sends a followUp message naming them and relaunches", async () => {
    const { fakePi, capturedTools, notifyDeferreds, sendUserMessageMock } = makeFakePi();
    registerExtension(fakePi);
    const { fakeCtx } = makeFakeCtx();
    const startTool = getTool(capturedTools, "sandesh_notify_start");

    await callExecute(startTool, { address: "Mainline - Demo", project: "Demo" }, fakeCtx);
    expect(notifyDeferreds.length).toBe(1);

    notifyDeferreds[0].resolve({
      code: 0,
      stdout: notifyEnvelope({ exit: 0, address: "Mainline - Demo", project: "Demo", unread: [12, 13] }),
      stderr: "",
      killed: false,
    });
    await flush();

    expect(sendUserMessageMock.mock.calls.length).toBe(1);
    const [msgText, opts] = sendUserMessageMock.mock.calls[0] as [string, { deliverAs: string }];
    expect(msgText).toContain("12, 13");
    expect(opts).toEqual({ deliverAs: "followUp" });

    expect(notifyDeferreds.length).toBe(2); // relaunch registered a second notify call
  });
});

// ============================================================================
// E — sandesh_status home tool: appends watcher: running|stopped (§S2/P8, AC3b)
// ============================================================================

describe("E — sandesh_status appends watcher: running|stopped without breaking the TOON envelope", () => {
  test("before any start, sandesh_status() decodes with fields.watcher === 'stopped'", async () => {
    saveEnv();
    process.env.SANDESH_ADDRESS = "Mainline - Demo";
    process.env.SANDESH_PROJECT = "Demo";
    try {
      const { fakePi, capturedTools } = makeFakePi();
      registerExtension(fakePi);
      const { fakeCtx } = makeFakeCtx();
      const statusTool = getTool(capturedTools, "sandesh_status");

      const result = await callExecute(statusTool, {}, fakeCtx);
      const env = decodeEnvelope(text(result));
      expect(env.verb).toBe("status");
      expect(env.fields.watcher).toBe("stopped");
    } finally {
      restoreEnv();
    }
  });

  test("after sandesh_notify_start for the session's own address, sandesh_status() decodes with fields.watcher === 'running'", async () => {
    saveEnv();
    process.env.SANDESH_ADDRESS = "Mainline - Demo";
    process.env.SANDESH_PROJECT = "Demo";
    try {
      const { fakePi, capturedTools } = makeFakePi();
      registerExtension(fakePi);
      const { fakeCtx } = makeFakeCtx();
      const startTool = getTool(capturedTools, "sandesh_notify_start");
      const statusTool = getTool(capturedTools, "sandesh_status");

      // No params — resolves from $SANDESH_ADDRESS/$SANDESH_PROJECT, so this is
      // unambiguously "my own watcher" under either a self-address or
      // any-running-watcher interpretation of the appended field.
      await callExecute(startTool, {}, fakeCtx);
      const result = await callExecute(statusTool, {}, fakeCtx);
      const env = decodeEnvelope(text(result));
      expect(env.verb).toBe("status");
      expect(env.fields.watcher).toBe("running");
    } finally {
      restoreEnv();
    }
  });

  test("with SANDESH_ADDRESS set but EMPTY, a watcher started with explicit params makes sandesh_status() report watcher === 'running'", async () => {
    saveEnv();
    process.env.SANDESH_ADDRESS = "";
    process.env.SANDESH_PROJECT = "Demo";
    try {
      const { fakePi, capturedTools } = makeFakePi();
      registerExtension(fakePi);
      const { fakeCtx } = makeFakeCtx();
      const startTool = getTool(capturedTools, "sandesh_notify_start");
      const statusTool = getTool(capturedTools, "sandesh_status");

      const started = decodeEnvelope(text(await callExecute(startTool, { address: "Mainline - Demo", project: "Demo" }, fakeCtx)));
      expect(started.ok).toBe(true);
      const env = decodeEnvelope(text(await callExecute(statusTool, {}, fakeCtx)));
      expect(env.verb).toBe("status");
      expect(env.fields.watcher).toBe("running");
    } finally {
      restoreEnv();
    }
  });
});

// ============================================================================
// F — a stale extension ctx on relaunch halts the watcher (CR-SAN-052 AC6)
// ============================================================================

describe("F — stale pi.exec on relaunch through sandesh_notify_start (CR-SAN-052 AC6)", () => {
  const STALE_MESSAGE = "This extension ctx is stale after session replacement or reload.";
  const unhandled: unknown[] = [];
  const onUnhandled = (reason: unknown): void => {
    unhandled.push(reason);
  };

  beforeAll(() => {
    process.on("unhandledRejection", onUnhandled);
  });
  afterAll(() => {
    process.off("unhandledRejection", onUnhandled);
  });
  beforeEach(() => {
    unhandled.length = 0;
  });

  test("exit-2 first spawn then a synchronously throwing pi.exec: start is ok:true already:false, then the watcher is running:false lastExit:1 with nothing unhandled", async () => {
    const { fakePi, capturedTools } = makeFakePi();
    let notifySpawns = 0;
    const scriptedExec = mock((_cmd: string, args: string[], _opts?: { signal?: AbortSignal }): Promise<ExecResult> => {
      if (!args.includes("notify")) {
        return Promise.resolve({ stdout: "", stderr: "", code: 0, killed: false });
      }
      notifySpawns += 1;
      if (notifySpawns === 1) {
        return Promise.resolve({
          stdout: notifyEnvelope({ exit: 2, address: "Mainline - Demo", project: "Demo" }),
          stderr: "",
          code: 2,
          killed: false,
        });
      }
      throw new Error(STALE_MESSAGE);
    });
    (fakePi as unknown as { exec: typeof scriptedExec }).exec = scriptedExec;
    registerExtension(fakePi);
    const { fakeCtx } = makeFakeCtx();

    const startResult = await callExecute(
      getTool(capturedTools, "sandesh_notify_start"),
      { address: "Mainline - Demo", project: "Demo" },
      fakeCtx,
    );
    const startEnv = decodeEnvelope(text(startResult));
    expect(startEnv.ok).toBe(true);
    expect(startEnv.fields.already).toBe(false);

    await flush();

    expect(notifySpawns).toBe(2); // first spawn + the throwing relaunch attempt, nothing more
    expect(unhandled).toEqual([]);
    const statusResult = await callExecute(getTool(capturedTools, "sandesh_notify_status"), {}, fakeCtx);
    const watchers = decodeEnvelope(text(statusResult)).fields.watchers as Array<{
      address: string;
      running: boolean;
      lastExit: number | null;
    }>;
    expect(watchers.length).toBe(1);
    expect(watchers[0].address).toBe("Mainline - Demo");
    expect(watchers[0].running).toBe(false);
    expect(watchers[0].lastExit).toBe(1);
  });
});

// ============================================================================
// G \u2014 CR-SAN-053 \u00a7S1: each registration owns its own supervisor and UI route
// ============================================================================
//
// A Pi sub-agent session loads the SAME module instance as its parent and
// calls registerExtension() again. Today registerExtension() starts with
// resetExtensionState(), which stops the PREVIOUS registration's supervisor
// (the parent's), and every tool/command/session handler overwrites the
// shared module-level `latestUi`, so a later exit from the parent's watcher
// is either swallowed (entry already marked stopped) or routed to whichever
// ctx was last used. These tests drive two fake `pi` registrations (A then
// B) through the production `registerExtension` and assert A's watcher and
// UI route survive B's registration untouched.

describe("G \u2014 CR-SAN-053 \u00a7S1: per-registration supervisor + UI route isolation", () => {
  test("AC1 \u2014 registering pi B (and running B's session_shutdown) does not stop pi A's running watcher", async () => {
    const piA = makeFakePi();
    registerExtension(piA.fakePi);
    const ctxA = makeFakeCtx();
    const startToolA = getTool(piA.capturedTools, "sandesh_notify_start");

    const startEnv = decodeEnvelope(
      text(await callExecute(startToolA, { address: "Mainline - Demo", project: "Demo" }, ctxA.fakeCtx)),
    );
    expect(startEnv.ok).toBe(true);
    expect(piA.notifyDeferreds.length).toBe(1);

    const piB = makeFakePi();
    registerExtension(piB.fakePi);
    const ctxB = makeFakeCtx();
    const shutdownB = piB.handlers.get("session_shutdown");
    if (!shutdownB) throw new Error('pi B never registered a "session_shutdown" handler');
    await shutdownB({ type: "session_shutdown", reason: "quit" }, ctxB.fakeCtx);
    await flush();

    // A's own watcher must still be running: B's registration/shutdown must
    // never touch A's supervisor.
    const statusA = decodeEnvelope(
      text(await callExecute(getTool(piA.capturedTools, "sandesh_notify_status"), {}, ctxA.fakeCtx)),
    );
    const watchersA = statusA.fields.watchers as Array<{ address: string; running: boolean }>;
    expect(watchersA).toHaveLength(1);
    expect(watchersA[0].address).toBe("Mainline - Demo");
    expect(watchersA[0].running).toBe(true);
    expect(piA.notifyDeferreds[0].signal?.aborted).toBe(false);

    // B never started anything of its own.
    const statusB = decodeEnvelope(
      text(await callExecute(getTool(piB.capturedTools, "sandesh_notify_status"), {}, ctxB.fakeCtx)),
    );
    expect(statusB.fields.watchers).toEqual([]);
  });

  test("AC2 \u2014 pi B registering before A's watcher exits must not swallow or misroute A's exit-1 error", async () => {
    const piA = makeFakePi();
    registerExtension(piA.fakePi);
    const ctxA = makeFakeCtx();
    const startToolA = getTool(piA.capturedTools, "sandesh_notify_start");
    await callExecute(startToolA, { address: "Mainline - Demo", project: "Demo" }, ctxA.fakeCtx);
    expect(piA.notifyDeferreds.length).toBe(1);

    // B registers while A's child is still pending.
    const piB = makeFakePi();
    registerExtension(piB.fakePi);
    const ctxB = makeFakeCtx();

    // Now A's pending notify child exits with a terminal error.
    piA.notifyDeferreds[0].resolve({
      stdout: notifyEnvelope({ exit: 1, address: "Mainline - Demo", project: "Demo", error: "x", ok: false }),
      stderr: "",
      code: 1,
      killed: false,
    });
    await flush();

    expect(ctxA.notifyCalls.length).toBe(1);
    expect(ctxA.notifyCalls[0].type).toBe("error");
    expect(ctxA.notifyCalls[0].msg).toContain("Mainline - Demo");
    expect(ctxB.notifyCalls.length).toBe(0);
  });

  describe("AC3 \u2014 requested stops stay quiet (regression pin \u2014 may already pass today)", () => {
    test("session_shutdown stops the watcher (running:false) and posts no notify", async () => {
      const { fakePi, capturedTools, handlers } = makeFakePi();
      registerExtension(fakePi);
      const { fakeCtx, notifyCalls } = makeFakeCtx();
      const startTool = getTool(capturedTools, "sandesh_notify_start");
      await callExecute(startTool, { address: "Mainline - Demo", project: "Demo" }, fakeCtx);

      const shutdown = handlers.get("session_shutdown");
      if (!shutdown) throw new Error('registerExtension never registered a "session_shutdown" handler');
      await shutdown({ type: "session_shutdown", reason: "quit" }, fakeCtx);
      await flush();

      const status = decodeEnvelope(
        text(await callExecute(getTool(capturedTools, "sandesh_notify_status"), {}, fakeCtx)),
      );
      const watchers = status.fields.watchers as Array<{ running: boolean }>;
      expect(watchers).toHaveLength(1);
      expect(watchers[0].running).toBe(false);
      expect(notifyCalls).toEqual([]);
    });

    test("sandesh_notify_stop({address}) stops the watcher and posts no notify", async () => {
      const { fakePi, capturedTools } = makeFakePi();
      registerExtension(fakePi);
      const { fakeCtx, notifyCalls } = makeFakeCtx();
      const startTool = getTool(capturedTools, "sandesh_notify_start");
      const stopTool = getTool(capturedTools, "sandesh_notify_stop");
      await callExecute(startTool, { address: "Mainline - Demo", project: "Demo" }, fakeCtx);

      const stopEnv = decodeEnvelope(
        text(await callExecute(stopTool, { address: "Mainline - Demo" }, fakeCtx)),
      );
      expect(stopEnv.fields.stopped).toBe(1);
      await flush();
      expect(notifyCalls).toEqual([]);
    });

    test("/sandesh-watcher stop posts no warning/error notify (only its own info toast)", async () => {
      const { fakePi, capturedTools, capturedCommands } = makeFakePi();
      registerExtension(fakePi);
      const { fakeCtx, notifyCalls } = makeFakeCtx();
      const startTool = getTool(capturedTools, "sandesh_notify_start");
      await callExecute(startTool, { address: "Mainline - Demo", project: "Demo" }, fakeCtx);

      const cmd = capturedCommands.get("sandesh-watcher")!;
      await cmd.handler("stop Mainline - Demo", fakeCtx);
      await flush();

      expect(notifyCalls.some((c) => c.type === "warning" || c.type === "error")).toBe(false);
    });
  });
});

// ============================================================================
// H \u2014 CR-SAN-053 \u00a7S3: sandesh_notify_start reports a watcher that dies at start
// ============================================================================

describe("H \u2014 sandesh_notify_start reports a watcher that dies at start (\u00a7S3, AC6)", () => {
  test("notify exits 1 'is not registered' inside the settle window \u2192 ok:false naming the address, exit 1, the reason, with addressbook/register help", async () => {
    const { fakePi, capturedTools } = makeFakePi();
    const scriptedExec = mock(
      (_cmd: string, args: string[], _opts?: { signal?: AbortSignal }): Promise<ExecResult> => {
        if (!args.includes("notify")) {
          return Promise.resolve({ stdout: "", stderr: "", code: 0, killed: false });
        }
        return Promise.resolve({
          stdout: notifyEnvelope({
            exit: 1,
            ok: false,
            address: "Mainline - Demo",
            project: "Demo",
            error: "address 'Mainline - Demo' is not registered",
          }),
          stderr: "",
          code: 1,
          killed: false,
        });
      },
    );
    (fakePi as unknown as { exec: typeof scriptedExec }).exec = scriptedExec;
    registerExtension(fakePi);
    const { fakeCtx } = makeFakeCtx();

    const result = await callExecute(
      getTool(capturedTools, "sandesh_notify_start"),
      { address: "Mainline - Demo", project: "Demo" },
      fakeCtx,
    );
    const env = decodeEnvelope(text(result));

    expect(env.ok).toBe(false);
    expect(String(env.error)).toContain("Mainline - Demo");
    expect(String(env.error)).toContain("exit 1");
    expect(String(env.error)).toContain("is not registered");
    expect(env.help?.join(" ")).toContain("sandesh_addressbook");
    expect(env.help?.join(" ")).toContain("sandesh_register");
  });

  test("notify stays running through the settle window \u2192 ok:true, already:false, watcher running:true", async () => {
    const { fakePi, capturedTools, notifyDeferreds } = makeFakePi();
    registerExtension(fakePi);
    const { fakeCtx } = makeFakeCtx();

    const result = await callExecute(
      getTool(capturedTools, "sandesh_notify_start"),
      { address: "Mainline - Demo", project: "Demo" },
      fakeCtx,
    );
    const env = decodeEnvelope(text(result));

    expect(env.ok).toBe(true);
    expect(env.fields.already).toBe(false);
    const watchers = env.fields.watchers as Array<{ address: string; running: boolean }>;
    expect(watchers).toHaveLength(1);
    expect(watchers[0].address).toBe("Mainline - Demo");
    expect(watchers[0].running).toBe(true);
    expect(notifyDeferreds.length).toBe(1); // still pending \u2014 never resolved
  });
});

