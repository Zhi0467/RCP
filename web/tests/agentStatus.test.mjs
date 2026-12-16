import assert from "node:assert/strict";
import test from "node:test";

import {
  agentContextTokens,
  chatStatusTasks,
  agentContextWindow,
  agentStatusTask,
  agentStatusView,
  chatCompactions,
  compactionAnchors,
  contextFraction,
  contextScale,
  formatTokens,
  nextTaskAction,
} from "../src/chat/agentStatusModel.ts";

function status(overrides = {}) {
  return {
    context_tokens: null,
    context_window: null,
    autocompact_tokens: null,
    compacting: false,
    compactions: [],
    subagents: [],
    ...overrides,
  };
}

function task(id, overrides = {}) {
  return {
    operation_id: id,
    active: false,
    finished: true,
    request: { provider: "claude", model: "opus" },
    agent_status: null,
    ...overrides,
  };
}

test("the active turn wins, else the latest finished turn", () => {
  const done = task("a");
  const running = task("b", { active: true, finished: false });
  const later = task("c");
  assert.equal(agentStatusTask([done, running, later]).operation_id, "b");
  assert.equal(agentStatusTask([done, later]).operation_id, "c");
  const paused = task("p", { finished: false });
  assert.equal(agentStatusTask([done, paused]).operation_id, "p");
  const retry = task("r", { parent_operation_id: "p" });
  assert.equal(agentStatusTask([done, paused, retry]).operation_id, "r");
});

test("a window falls back to an earlier turn of the same provider and model only", () => {
  const learned = task("a", { agent_status: status({ context_window: 200_000 }) });
  const otherModel = task("b", {
    request: { provider: "claude", model: "sonnet" },
    agent_status: status({ context_window: 1_000_000 }),
  });
  const current = task("c", {
    active: true,
    finished: false,
    agent_status: status({ context_tokens: 50_000 }),
  });
  assert.equal(agentContextWindow(current, [learned, otherModel, current]), 200_000);
  assert.equal(agentContextWindow(current, [otherModel, current]), null);
  // A later turn never lends its window to an earlier one.
  assert.equal(agentContextWindow(learned, [learned, current]), 200_000);
  const own = task("d", { agent_status: status({ context_window: 400_000 }) });
  assert.equal(agentContextWindow(own, [learned, own]), 400_000);
});

test("a turn shows the chat's last known context until it reports its own", () => {
  const previous = task("a", { agent_status: status({ context_tokens: 36_000 }) });
  for (const waiting of [
    task("b", { active: true, finished: false, request: { session_id: "s1" } }),
    task("c", { active: true, finished: false, request: {} }),
    task("e", { finished: true, runtime_id: "codex.exec-json.v1", request: {} }),
  ])
    assert.equal(agentContextTokens(waiting, [previous, waiting]), 36_000);
  const reported = task("d", { agent_status: status({ context_tokens: 38_000 }) });
  assert.equal(agentContextTokens(reported, [previous, reported]), 38_000);
  assert.equal(agentContextTokens(previous, [previous, reported]), 36_000);
});

test("a fresh session never shows the context of the session before it", () => {
  const before = task("a", { agent_status: status({ context_tokens: 136_000 }) });
  const fresh = { outcome: "fresh", reason_code: "provider_switch_compacted" };
  const unresolved = task("b", { active: true, request: { provider: "codex" } });
  assert.equal(agentContextTokens(unresolved, [before, unresolved]), null);
  const started = task("c", { active: true, chat_session_resolution: fresh });
  assert.equal(agentContextTokens(started, [before, started]), null);
  const next = task("d", { active: true });
  assert.equal(agentContextTokens(next, [before, started, next]), null);
  const reported = { ...started, agent_status: status({ context_tokens: 9_000 }) };
  assert.equal(agentContextTokens(next, [before, reported, next]), 9_000);
});

test("a turn names its runtime only once its session started", () => {
  const starting = task("a", { runtime_label: "Codex exec", native_session_id: null });
  assert.equal(agentStatusView([starting]).runtime, null);
  const started = { ...starting, runtime_label: "Codex app server", native_session_id: "s" };
  assert.equal(agentStatusView([started]).runtime, "Codex app server");
});

test("a turn without a sign-in reading shows the last one for its provider", () => {
  const reading = (used) => ({
    provider_label: "Claude",
    observed_at: "t",
    windows: [{ label: "5h", used }],
  });
  const earlier = task("a", { provider_limits: reading(0.3) });
  const otherProvider = task("b", {
    request: { provider: "codex" },
    provider_limits: reading(0.9),
  });
  const queued = task("c", { active: true, finished: false, provider_limits: null });
  assert.equal(agentStatusView([earlier, otherProvider, queued]).limits.windows[0].used, 0.3);
  const own = task("d", { provider_limits: reading(0.5) });
  assert.equal(agentStatusView([earlier, own]).limits.windows[0].used, 0.5);
  assert.equal(agentStatusView([otherProvider, queued]).limits, null);
});

test("older turns outside the task list come from the transcript, in time order", () => {
  const listed = task("b", { created_at: "2026-11-20T10:00:00Z" });
  const messages = [
    { role: "user", operation_id: "a", timestamp: "2026-11-20T09:00:00Z" },
    {
      role: "assistant",
      operation_id: "a",
      timestamp: "2026-11-20T09:05:00Z",
      agent_status: status({ context_window: 200_000 }),
    },
    {
      role: "assistant",
      operation_id: "b",
      timestamp: "2026-11-20T10:05:00Z",
      agent_status: status({ context_window: 1 }),
    },
    {
      role: "assistant",
      operation_id: "c",
      timestamp: "2026-11-20T11:05:00Z",
      agent_status: null,
    },
  ];
  const turns = chatStatusTasks([listed], messages);
  assert.deepEqual(
    turns.map((turn) => turn.operation_id),
    ["a", "b", "c"],
  );
  assert.equal(turns[1], listed);
  const defaulted = chatStatusTasks(
    [],
    [
      {
        role: "assistant",
        operation_id: "d",
        timestamp: "2026-11-20T09:00:00Z",
        model: "provider-default",
        agent_status: status(),
      },
    ],
  );
  assert.equal(defaulted[0].request.model, null);
  // The latest turn reported no status, so the strip shows none rather than an older one.
  assert.equal(agentStatusView(turns).contextTokens, null);
  assert.equal(agentStatusView(turns).task.operation_id, "c");
});

test("an old paused turn never holds the chip over a newer answer", () => {
  const paused = task("p", {
    finished: false,
    created_at: "2026-11-19T22:07:00Z",
    agent_status: status({ context_tokens: 90_000 }),
  });
  const newer = {
    role: "assistant",
    operation_id: "n",
    timestamp: "2026-11-20T10:12:00Z",
    agent_status: status({ context_tokens: 153_000 }),
  };
  const view = agentStatusView(chatStatusTasks([paused], [newer]));
  assert.equal(view.task.operation_id, "n");
  assert.equal(view.contextTokens, 153_000);
});

test("view counts running subagents and gathers compactions across turns", () => {
  const first = task("a", {
    agent_status: status({
      compactions: [{ trigger: "auto", before_tokens: 182_000, after_tokens: 31_000 }],
    }),
  });
  const current = task("b", {
    active: true,
    finished: false,
    agent_status: status({
      context_tokens: 119_000,
      context_window: 200_000,
      compactions: [{ trigger: "manual", before_tokens: null, after_tokens: 20_000 }],
      subagents: [
        { id: "1", kind: "Explore", label: "", state: "running", tokens: null },
        { id: "2", kind: "Explore", label: "", state: "completed", tokens: 29_000 },
        { id: "3", kind: "general", label: "", state: "running", tokens: null },
      ],
    }),
  });
  const view = agentStatusView([first, current]);
  assert.equal(view.task.operation_id, "b");
  assert.equal(view.runningSubagents, 2);
  assert.deepEqual(
    chatCompactions([first, current]).map((c) => [c.operationId, c.turn]),
    [
      ["a", 1],
      ["b", 2],
    ],
  );
  assert.equal(contextFraction(view), 0.595);
});

test("a runtime without context reports no fraction", () => {
  const view = agentStatusView([task("a", { agent_status: status() })]);
  assert.equal(view.contextTokens, null);
  assert.equal(contextFraction(view), null);
  const windowless = agentStatusView([task("b", { agent_status: status({ context_tokens: 10 }) })]);
  assert.equal(contextFraction(windowless), null);
});

test("a windowless runtime measures context against its auto-compact threshold", () => {
  const view = agentStatusView([
    task("a", { agent_status: status({ context_tokens: 60_000, autocompact_tokens: 120_000 }) }),
  ]);
  assert.equal(contextScale(view), 120_000);
  assert.equal(contextFraction(view), 0.5);
});

test("token counts scale to k and M", () => {
  assert.deepEqual([850, 119_400, 200_000, 1_000_000, 1_200_000].map(formatTokens), [
    "850",
    "119k",
    "200k",
    "1M",
    "1.2M",
  ]);
});

test("a compaction divider anchors before the reply, or after a lone human line", () => {
  const compactions = [{ trigger: "auto", before_tokens: 1, after_tokens: 0 }];
  const finished = task("a", { agent_status: status({ compactions }) });
  const running = task("b", { active: true, agent_status: status({ compactions }) });
  const quiet = task("c");
  const lines = [
    { lineId: "a:h", role: "human", taskId: "a" },
    { lineId: "a:r", role: "agent", taskId: "a" },
    { lineId: "b:h", role: "human", taskId: "b" },
    { lineId: "c:h", role: "human", taskId: "c" },
  ];
  const anchors = compactionAnchors(lines, [finished, running, quiet]);
  assert.deepEqual(
    [...anchors].map(([id, anchor]) => [id, anchor.placement]),
    [
      ["a:r", "before"],
      ["b:h", "after"],
    ],
  );
});

test("an agent card's one-press action is Resume, else a Retry that needs no composer", () => {
  const turn = (overrides = {}) => ({
    kind: "project_chat",
    request: { mode: "work" },
    can_resume: false,
    can_retry: false,
    ...overrides,
  });
  const next = (state, latest, refuses = false) => nextTaskAction({ state, latest }, refuses);

  for (const state of ["failed", "stopped"]) {
    assert.equal(next(state, turn({ can_resume: true, can_retry: true })), "resume");
    assert.equal(next(state, turn({ can_retry: true })), "retry");
    assert.equal(next(state, turn({ can_retry: true, request: { mode: "discuss" } })), null);
    assert.equal(next(state, turn()), null);
    assert.equal(next(state, turn({ can_resume: true }), true), null);
    assert.equal(next(state, null), null);
  }
  for (const state of ["working", "done", "unread", "draft"])
    assert.equal(next(state, turn({ can_resume: true, can_retry: true })), null);
});
