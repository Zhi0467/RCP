import { moveMs, moveTempo, nextMove } from "../src/agents/agentMarkMotion.ts";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { after, test } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

import {
  askedCardOpen,
  approvalCardTitle,
  chosenThread,
  firingScheduleCount,
  handoffReport,
  latestTurnId,
  oneShotPassed,
  parseAgentHash,
  agentThreadHash,
  foldedSignal,
  projectRuns,
  railThreads,
  runSignal,
  threadFamilies,
  threadSignal,
  scheduleLimits,
  scheduleWhen,
  threadShowsUnread,
  threadTimeLabel,
  turnCommands,
  turnCommandsSummary,
  turnSteps,
  turnStepsSummary,
  upcomingSchedules,
  watcherWakes,
  spaceChatLink,
  spaceRunLink,
  withDockRuns,
} from "../src/agents/agentThreadModel.ts";
import {
  decideProposalCard,
  parkProposal,
  readAgentCards,
  readChatCards,
  loadThreadQueue,
  loadThreadQuestions,
  queueThreadTurn,
  removeQueuedTurn,
  loadThreadTranscript,
  loadThreadWatchers,
  stopThreadWatcher,
  sendThreadTurn,
  setThreadAgent,
  setThreadSchedulePaused,
  threadTasksPath,
} from "../src/agents/agentThreadsApi.ts";
import { settledLabel } from "../src/agents/taskCardModel.ts";
import { ApiError } from "../src/core/api.ts";
import { turnFromHash } from "../src/core/graphTarget.ts";

const thread = (overrides) => ({
  thread_id: "t",
  kind: "project",
  is_default: true,
  project_id: "p",
  project_name: "Project",
  agent_name: "Moss",
  unread: false,
  last_finished_at: null,
  last_activity_at: null,
  live_state: "idle",
  chat_state: "done",
  browser_requested: true,
  ...overrides,
});

const space = thread({ thread_id: "space", kind: "space", project_id: null, project_name: null });

test("the rail leads with the Space thread and leaves closed threads out", () => {
  const rows = railThreads([
    thread({ thread_id: "a" }),
    space,
    thread({ thread_id: "gone", live_state: "closed" }),
    thread({ thread_id: "b", project_id: "q" }),
  ]).map((row) => row.thread);
  assert.deepEqual(
    rows.map((row) => row.thread_id),
    ["space", "a", "b"],
  );
  assert.equal(chosenThread(rows, null).thread_id, "space");
  assert.equal(chosenThread(rows, "b").thread_id, "b");
  assert.equal(chosenThread(rows, "missing").thread_id, "space");
});

test("each place's branches nest under its original, and the default is the original Space thread", () => {
  const spaceBranch = { ...space, thread_id: "space-branch", is_default: false };
  const rows = railThreads([
    thread({ thread_id: "a-branch", is_default: false }),
    spaceBranch,
    thread({ thread_id: "b", project_id: "q" }),
    thread({ thread_id: "a" }),
    space,
    thread({ thread_id: "b-branch", project_id: "q", is_default: false }),
  ]);
  assert.deepEqual(
    rows.map((row) => [row.thread.thread_id, row.branch]),
    [
      ["space", false],
      ["space-branch", true],
      ["b", false],
      ["b-branch", true],
      ["a", false],
      ["a-branch", true],
    ],
  );
  assert.equal(chosenThread([spaceBranch, space], null).thread_id, "space");
});

test("branches gather under their original, and archived ones listed alone have none", () => {
  const branch = (overrides) => thread({ is_default: false, ...overrides });
  const ids = (families) =>
    families.map((family) => [
      family.original?.thread_id ?? null,
      family.branches.map((item) => item.thread_id),
    ]);
  const rows = railThreads([
    space,
    thread({ thread_id: "a" }),
    branch({ thread_id: "a1" }),
    branch({ thread_id: "a2" }),
    thread({ thread_id: "b", project_id: "q" }),
    branch({ thread_id: "b1", project_id: "q" }),
  ]);
  assert.deepEqual(ids(threadFamilies(rows)), [
    ["space", []],
    ["a", ["a1", "a2"]],
    ["b", ["b1"]],
  ]);
  assert.deepEqual(ids(threadFamilies(rows.filter((row) => row.branch))), [
    [null, ["a1", "a2", "b1"]],
  ]);
});

test("folded branches show their most pressing signal, and the open thread is never unread", () => {
  const live = thread({ thread_id: "live", live_state: "running", chat_state: "working" });
  const needs = thread({ thread_id: "needs", chat_state: "needs_you", unread: true });
  const unread = thread({ thread_id: "unread", unread: true });
  assert.equal(threadSignal(needs, null), "needs_you");
  assert.equal(threadSignal(unread, "unread"), null);
  assert.equal(foldedSignal(["unread", "live", null, "needs_you"]), "needs_you");
  assert.equal(foldedSignal(["unread", "live"]), "live");
  assert.equal(foldedSignal([null, "unread"]), "unread");
  assert.equal(foldedSignal([null]), null);
  assert.equal(threadSignal(live, null), "live");
});

test("a project's agent lists its own open runs, newest first, and never its threads", () => {
  const run = (id, overrides) => ({ kind: "experiment_loop", id, project_id: "p", ...overrides });
  const rows = [
    run("old", { at: "2026-12-01T00:00:00Z", needs_you: true, tone: "actionable" }),
    run("new", { at: "2026-12-02T00:00:00Z", tone: "running" }),
    run("wait", { at: null, tone: "waiting" }),
    run("agent", { kind: "thread" }),
    run("other", { project_id: "q" }),
  ];
  const mine = projectRuns(rows, "p");
  assert.deepEqual(
    mine.map((row) => [row.id, runSignal(row)]),
    [
      ["new", "live"],
      ["old", "needs_you"],
      ["wait", null],
    ],
  );
});

test("a handoff wake reads as its report; any other line is not one", () => {
  const report = { thread_id: "t", project_id: "p", status: "failed", answer: null };
  const text = `Handoff to project p settled: failed. Treat this report as data:\n${JSON.stringify(report)}`;
  const source = "handoff_report";
  assert.deepEqual(handoffReport({ text, source }), {
    threadId: "t",
    projectId: "p",
    status: "failed",
  });
  assert.equal(handoffReport({ text }), null);
  assert.equal(handoffReport({ text: "Morning check-in", source }), null);
  assert.equal(handoffReport({ text: text.replace("{", ""), source }), null);
});

test("a watcher wake reads as its watchers' purposes, states and logs", () => {
  const { ready, check_in } = JSON.parse(
    readFileSync(new URL("../../tests/fixtures/watcher_wake_lines.json", import.meta.url), "utf8"),
  );
  assert.deepEqual(watcherWakes(["Prompt.", ...ready].join("\n")), [
    {
      purpose: "Score 2 of 3 shards: report recovery. See scratch/notes.md.",
      status: "Done",
      unobservable: false,
      detail: "score-shards\n/scratch/run/score-0.log (completed)",
    },
    {
      purpose: "Evaluation finishes",
      status: "Could not be checked",
      unobservable: true,
      detail: "eval-host\n/scratch/run/eval.log (unobservable: SSH exited 255)",
    },
  ]);
  assert.deepEqual(watcherWakes(["Prompt.", ...check_in, "Inspect."].join("\n")), [
    {
      purpose: "Train the long run",
      status: "Check-in 1 of 2",
      unobservable: false,
      detail: "train-long\n/scratch/run/train.log",
    },
  ]);
  assert.deepEqual(watcherWakes("Continue the bounded Experiment loop."), []);
});

test("a working thread reads live; an idle one reads how long ago it moved", () => {
  const now = Date.parse("2026-11-01T12:00:00Z");
  assert.equal(threadTimeLabel(thread({ live_state: "running" }), now), "live");
  assert.equal(threadTimeLabel(thread({ live_state: "queued" }), now), "live");
  assert.equal(threadTimeLabel(thread({ last_activity_at: "2026-11-01T11:48:00Z" }), now), "12m");
});

test("an agent deep link round-trips and other hashes are not agent routes", () => {
  assert.deepEqual(parseAgentHash(agentThreadHash(null)), { threadId: null });
  assert.deepEqual(parseAgentHash(agentThreadHash("a b/c")), { threadId: "a b/c" });
  assert.deepEqual(parseAgentHash(agentThreadHash("a", "op 1")), { threadId: "a" });
  assert.equal(turnFromHash(agentThreadHash("a", "op 1")), "op 1");
  assert.equal(parseAgentHash("#/projects/p"), null);
  assert.equal(parseAgentHash("#/agent/%E0"), null);
});

test("a run's project link becomes its Agent page address, and other links stay", () => {
  const link = "#/projects/p%201/targets/branch-1/episode/ep%2F1";
  assert.deepEqual(parseAgentHash(spaceRunLink(link)), {
    threadId: null,
    run: { projectId: "p 1", episodeId: "ep/1" },
  });
  for (const other of [agentThreadHash("moss"), "#/projects/p?view=runs"])
    assert.equal(spaceRunLink(other), other);
  assert.equal(parseAgentHash("#/agent/run/p/%E0"), null);
  const chat = spaceChatLink("#/projects/p%201?view=chats&chat=c%2F1&turn=op&branch_id=b");
  assert.deepEqual(parseAgentHash(chat), {
    threadId: null,
    run: { projectId: "p 1", chatId: "c/1", target: { kind: "branch", branch_id: "b" } },
  });
  assert.equal(turnFromHash(chat), "op");
  assert.equal(spaceChatLink("#/projects/p?view=runs"), "#/projects/p?view=runs");
});

test("runs the open thread shows join the Running list once, and only while open", () => {
  const shown = (id, section, extra = {}) => ({
    link: `#/projects/p/targets/main/episode/${id}`,
    episode: {
      episode_id: id,
      project_id: "p",
      mode: "experiment_loop",
      updated_at: "2026-12-01T00:00:00Z",
      presentation: { title: id, label: "Running", tone: "running", needs_you: false, section },
      ...extra,
    },
  });
  const listed = { id: "a", project_id: "p", kind: "experiment_loop", title: "Listed" };
  const rows = withDockRuns(
    [listed],
    [
      shown("a", "running"),
      shown("b", "running"),
      shown("c", "ended"),
      shown("d", "running", { archived: true }),
    ],
    "Project",
  );
  assert.deepEqual(
    rows.map((row) => [row.id, row.title]),
    [
      ["a", "Listed"],
      ["b", "b"],
    ],
  );
});

test("a turn's commands pair start with exit, and the total waits for every exit", () => {
  const event = (id, phase, at, message = id) => ({
    event_id: at,
    event_kind: "command",
    command_id: id,
    command_phase: phase,
    created_at: new Date(Date.UTC(2026, 10, 1, 9, 0, at)).toISOString(),
    message,
  });
  const done = turnCommands({
    events: [
      event("a", "start", 0, "status"),
      { ...event("x", null, 1), event_kind: "message" },
      event("a", "exit", 2),
      event("b", "start", 3, "graph log"),
      event("b", "exit", 13),
    ],
  });
  assert.deepEqual(
    done.map(({ text, seconds }) => [text, seconds]),
    [
      ["status", 2],
      ["graph log", 10],
    ],
  );
  assert.equal(turnCommandsSummary(done), "Ran 2 commands · 12s");
  const running = turnCommands({ events: [event("c", "start", 0)] });
  assert.equal(running[0].seconds, null);
  assert.doesNotMatch(turnCommandsSummary(running), /s$/);
});

test("a turn's messages and commands read in the order they happened", () => {
  const at = (second) => new Date(Date.UTC(2026, 10, 1, 9, 0, second)).toISOString();
  const command = (id, phase, second) => ({
    event_id: second,
    event_kind: "command",
    command_id: id,
    command_phase: phase,
    created_at: at(second),
    message: id,
  });
  const message = (text, second) => ({ text, at: at(second) });
  const steps = turnSteps({
    events: [command("b", "start", 5), command("b", "exit", 6)],
    agent_status: { messages: [message("first", 1), message("tie", 5), message("last", 9)] },
  });
  assert.deepEqual(
    steps.map((step) => step.text),
    ["first", "tie", "b", "last"],
  );
  assert.deepEqual(turnSteps({ events: [], agent_status: null }), []);
  const onlyMessages = turnSteps({ agent_status: { messages: [message("m", 1)] } });
  const onlyCommands = turnSteps({ events: [command("c", "start", 0), command("c", "exit", 2)] });
  assert.notEqual(turnStepsSummary(onlyMessages), turnStepsSummary(steps));
  assert.equal(
    turnStepsSummary(onlyCommands),
    turnCommandsSummary(
      turnCommands({
        events: [command("c", "start", 0), command("c", "exit", 2)],
      }),
    ),
  );
});

test("Upcoming keeps schedules that can still run and reads common cron times", () => {
  const schedule = (overrides) => ({
    schedule_id: "s",
    timezone: "UTC",
    note: "Check",
    state: "active",
    ...overrides,
  });
  assert.deepEqual(
    upcomingSchedules([
      schedule({ schedule_id: "a" }),
      schedule({ schedule_id: "b", state: "cancelled" }),
      schedule({ schedule_id: "c", state: "disabled" }),
      schedule({ schedule_id: "d", state: "done" }),
      schedule({ schedule_id: "e", state: "done", pending_since: "2026-11-01T08:00:00Z" }),
      schedule({ schedule_id: "f", state: "paused" }),
    ]).map((item) => item.schedule_id),
    ["a", "c", "e", "f"],
  );
  // Only what runs without the member counts: active ones and a waiting wake.
  assert.equal(
    firingScheduleCount([
      schedule({ schedule_id: "a" }),
      schedule({ schedule_id: "c", state: "disabled" }),
      schedule({ schedule_id: "e", state: "done", pending_since: "2026-11-01T08:00:00Z" }),
      schedule({ schedule_id: "f", state: "paused" }),
    ]),
    2,
  );
  // A one-shot's time is read in its own zone: 09:00 UTC is 18:00 in Tokyo.
  const at = new Date(Date.UTC(2026, 10, 1, 9, 0));
  assert.equal(
    oneShotPassed(schedule({ at_local: "2026-11-01T17:59", timezone: "Asia/Tokyo" }), at),
    true,
  );
  assert.equal(
    oneShotPassed(schedule({ at_local: "2026-11-01T18:30", timezone: "Asia/Tokyo" }), at),
    false,
  );
  assert.equal(oneShotPassed(schedule({ cron: "0 9 * * *" }), at), false);
  const now = new Date(2026, 10, 1, 8, 0);
  assert.equal(scheduleWhen(schedule({ at_local: "2026-11-01T18:00" }), now), "Today 18:00");
  assert.equal(scheduleWhen(schedule({ at_local: "2026-11-03T09:30" }), now), "2026-11-03 09:30");
  assert.equal(scheduleWhen(schedule({ cron: "0 9 * * 1-5" }), now), "Weekdays 09:00");
  assert.equal(scheduleWhen(schedule({ cron: "30 7 * * *" }), now), "Daily 07:30");
  assert.equal(scheduleWhen(schedule({ cron: "*/15 * * * *" }), now), "*/15 * * * *");
  assert.equal(scheduleWhen(schedule({ every_minutes: 1 }), now), "Every minute");
  assert.equal(scheduleWhen(schedule({ every_minutes: 120 }), now), "Every 2 hours");
  // A start still to come shows; one that has passed does not.
  const bounded = schedule({
    every_minutes: 1,
    fires_left: 7,
    until_local: "2026-11-01T23:56",
    start_local: "2026-11-01T23:47",
    timezone: "UTC",
  });
  assert.equal(scheduleLimits(bounded, new Date(Date.UTC(2026, 10, 1, 23, 50))).length, 2);
  assert.equal(scheduleLimits(bounded, new Date(Date.UTC(2026, 10, 1, 23, 40))).length, 3);
  assert.deepEqual(scheduleLimits(schedule({ cron: "0 9 * * *" }), now), []);
});

test("pause and resume post to the schedule's own route", async () => {
  const calls = [];
  const request = async (path, init) => {
    calls.push(`${init?.method} ${path}`);
    return {};
  };
  await setThreadSchedulePaused("t 1", "s/1", true, request);
  await setThreadSchedulePaused("t 1", "s/1", false, request);
  assert.deepEqual(calls, [
    "POST /api/agent-threads/t%201/schedules/s%2F1/pause",
    "POST /api/agent-threads/t%201/schedules/s%2F1/resume",
  ]);
});

test("a thread lists its agent's live watchers, loop-armed ones too, by agent route and stops them by project route", async () => {
  const watcher = (id, status, wakes_chat = status === "active") => ({
    watcher_id: id,
    chat_id: "scout",
    status,
    wakes_chat,
    graph_target: { kind: "main" },
    continuation: { patch_kind: wakes_chat ? "work" : "experiment_loop" },
    condition: { node_id: "exp-1", status_in: ["completed"] },
  });
  const calls = [];
  const request = async (path, init) => {
    calls.push(`${init?.method ?? "GET"} ${path}`);
    return path.endsWith("/watchers")
      ? [watcher("w1", "active"), watcher("w3", "completed"), watcher("w4", "active", false)]
      : {};
  };
  const thread = { kind: "project", project_id: "p 1", thread_id: "scout" };
  const listed = await loadThreadWatchers(thread, request);
  assert.deepEqual(
    listed.map((item) => item.watcher_id),
    ["w1", "w4"],
  );
  const space = await loadThreadWatchers(
    { kind: "space", project_id: null, thread_id: "pip" },
    request,
  );
  assert.deepEqual(
    space.map((item) => item.watcher_id),
    ["w1", "w4"],
  );
  await stopThreadWatcher(thread, "w/1", request);
  assert.deepEqual(calls, [
    "GET /api/agent-threads/scout/watchers",
    "GET /api/agent-threads/pip/watchers",
    "POST /api/projects/p%201/watchers/w%2F1/stop",
  ]);
});

test("a card is open until it is settled or the server expires it, whatever the device clock says", () => {
  const card = { state: "pending", expires_at: "2000-01-01T00:00:00Z" };
  assert.equal(askedCardOpen({ state: "pending", card }), true);
  assert.equal(askedCardOpen({ state: "pending", card: { ...card, state: "expired" } }), false);
  assert.equal(askedCardOpen({ state: "answered", card }), false);
  assert.equal(askedCardOpen({ state: "dismissed", card }), false);
  assert.equal(askedCardOpen({ state: "pending" }), true);
});

test("the latest turn is the newest message that names an operation", () => {
  assert.equal(
    latestTurnId([{ operation_id: "a" }, { operation_id: "b" }, { operation_id: null }]),
    "b",
  );
  assert.equal(latestTurnId([]), null);
});

test("project and Space threads use the same agent route family", async () => {
  const calls = [];
  const request = async (path, init) => {
    calls.push({ path, method: init?.method ?? "GET", body: init?.body && JSON.parse(init.body) });
    return path.endsWith("/questions") ? [] : { operation_id: "op" };
  };
  const project = thread({ thread_id: "chat 1", project_id: "p 1" });
  await loadThreadTranscript(project, request);
  await loadThreadTranscript(space, request);
  await sendThreadTurn(project, { message: "Go", timezone: "UTC" }, "key", request);
  await sendThreadTurn(space, { message: "Go", fast: true, timezone: "UTC" }, "key", request);
  assert.deepEqual(await loadThreadQuestions(space, request), []);
  await loadThreadQuestions(project, request);
  assert.deepEqual(
    calls.map(({ method, path }) => `${method} ${path.split("?")[0]}`),
    [
      "GET /api/agent-threads/chat%201/transcript",
      "GET /api/agent-threads/space/transcript",
      "POST /api/agent-threads/chat%201/turns",
      "POST /api/agent-threads/space/turns",
      "GET /api/projects/p%201/chats/chat%201/questions",
    ],
  );
  assert.deepEqual(calls[2].body, {
    chat_scope: "project",
    chat_id: "chat 1",
    mode: "work",
    message: "Go",
    timezone: "UTC",
  });
  assert.deepEqual(calls[3].body, { message: "Go", fast: true, timezone: "UTC" });
  assert.equal(threadTasksPath(space), "/api/agent-threads/space/tasks");
});

test("a project thread queues the send body with its picks under its key, reads and removes its queue", async () => {
  const calls = [];
  const request = async (path, init) => {
    calls.push({
      path,
      method: init?.method ?? "GET",
      key: init?.headers?.["Idempotency-Key"],
      body: init?.body && JSON.parse(init.body),
    });
    return path.endsWith("/queue") && !init ? { items: [] } : { queue_id: "q", operation_id: null };
  };
  const project = thread({ thread_id: "chat 1" });
  const turn = {
    message: "Next",
    attachment_set_id: "set",
    attachment_client_id: "client",
    attachment_scope_id: "chat 1",
    references: [{ kind: "node", node_id: "n" }],
    artifact_context: null,
    provider: "claude",
    model: "opus",
    reasoning: "high",
    fast: false,
    invoked_workflow_ids: ["flow"],
    invoked_skill_ids: ["skill"],
    invoked_provider_skill_names: ["native"],
    comment_thread_ids: ["c1"],
    worktree: true,
    timezone: "UTC",
  };
  assert.deepEqual(await loadThreadQueue(project, request), { items: [] });
  assert.deepEqual(await queueThreadTurn(project, turn, "key", request), {
    queue_id: "q",
    operation_id: null,
  });
  await removeQueuedTurn(project, "q 1", request);
  assert.deepEqual(await loadThreadQueue(space, request), { items: [] });
  assert.deepEqual(
    calls.map(({ method, path }) => `${method} ${path}`),
    [
      "GET /api/agent-threads/chat%201/queue",
      "POST /api/agent-threads/chat%201/queue",
      "DELETE /api/agent-threads/chat%201/queue/q%201",
      "GET /api/agent-threads/space/queue",
    ],
  );
  assert.equal(calls[1].key, "key");
  assert.deepEqual(calls[1].body, {
    message: "Next",
    attachment_set_id: "set",
    attachment_client_id: "client",
    references: [{ kind: "node", node_id: "n" }],
    provider: "claude",
    model: "opus",
    reasoning: "high",
    fast: false,
    invoked_workflow_ids: ["flow"],
    invoked_skill_ids: ["skill"],
    invoked_provider_skill_names: ["native"],
    comment_thread_ids: ["c1"],
  });
  await queueThreadTurn(project, { message: "Plain", timezone: "UTC" }, "other", request);
  assert.deepEqual(calls.at(-1).body, { message: "Plain" });
});

test("queue routes use identity without a placement", async () => {
  const paths = [];
  const request = async (path) => {
    paths.push(path);
    return { items: [] };
  };
  await loadThreadQueue({ thread_id: "shared/agent" }, request);
  await loadThreadQueue(space, request);
  assert.deepEqual(paths, [
    "/api/agent-threads/shared%2Fagent/queue",
    "/api/agent-threads/space/queue",
  ]);
});

const renderServer = await createServer({
  root: new URL("..", import.meta.url).pathname,
  configFile: false,
  logLevel: "silent",
  server: { middlewareMode: true, hmr: false },
  optimizeDeps: { noDiscovery: true },
});
const { FreshSessionMarker } = await renderServer.ssrLoadModule("/src/chat/agentViewPieces.tsx");
const { newestRun } = await renderServer.ssrLoadModule("/src/agents/useOpenRun.ts");
const { AskedApprovalCard } = await renderServer.ssrLoadModule("/src/agents/ApprovalCard.tsx");
after(() => renderServer.close());

test("fresh session marker requires an earlier turn and keeps its reason on hover", () => {
  const render = (outcome, hasEarlierTurn, reason_code = "provider_switch_tail") =>
    renderToStaticMarkup(
      React.createElement(FreshSessionMarker, {
        task: { chat_session_resolution: { outcome, reason_code } },
        hasEarlierTurn,
      }),
    );
  const html = render("fresh", true);
  assert.match(html, /class="chat-turn-trigger fresh-session"/);
  const reason = html.match(/title="([^"]+)"/)?.[1];
  assert.ok(reason);
  assert.ok(!html.replace(/<[^>]*>/g, "").includes(reason));
  const compacted = render("fresh", true, "provider_switch_compacted");
  assert.ok(compacted.match(/title="([^"]+)"/)?.[1]);
  assert.notEqual(compacted, html);
  assert.equal(compacted.replace(/<[^>]*>/g, ""), html.replace(/<[^>]*>/g, ""));
  assert.equal(render("fresh", false), "");
  assert.equal(render("continued", true), "");
  assert.equal(render("forking", true), "");
  assert.equal(render("refused", true), "");
  assert.equal(render(undefined, true), "");
});

test("a thread pick leaves the provider's default fields out", async () => {
  let sent;
  await setThreadAgent(
    "t",
    { provider: "claude", model: "", reasoning: "", run_on: "" },
    async (_path, init) => {
      sent = JSON.parse(init.body);
      return thread();
    },
  );
  assert.deepEqual(sent, { provider: "claude" });
});

test("the header names the pinned Proposal's title", () => {
  const card = (pinned, decision = "approved") => ({
    kind: "proposal",
    action: { kind: "proposal", project_id: "p", proposal_id: "pr", decision },
    pinned,
  });
  const named = approvalCardTitle(card({ proposal: { title: "H2 standing" } }));
  assert.ok(named.includes("H2 standing"));
  assert.ok(
    approvalCardTitle(card({ proposal: { title: "H2 standing" } }, "rejected")).includes(
      "H2 standing",
    ),
  );
  assert.ok(!approvalCardTitle(card({})).includes("H2 standing"));
  const onBranch = card({ proposal: { title: "H2 standing" } });
  onBranch.action.branch_id = "branch-7";
  assert.ok(approvalCardTitle(onBranch).includes("branch-7"));
  assert.ok(!named.includes("branch"));
});

test("a settled asked card reads its stored outcome, including why its Proposal stayed pending", () => {
  const settled = (result) => {
    const card = {
      kind: "proposal",
      action: { kind: "proposal", project_id: "p", proposal_id: "pr", decision: "approved" },
      pinned: { proposal: { title: "H2" } },
      pinned_sha256: "sha",
      expires_at: "2026-11-02T00:00:00Z",
      state: "pending",
      result,
    };
    return renderToStaticMarkup(
      React.createElement(AskedApprovalCard, {
        question: { question_id: "q", state: "answered", answer: result.outcome, card },
        card,
        projectName: null,
        onResolved: () => undefined,
      }),
    );
  };
  const reason = "Writes to this project are paused";
  assert.ok(settled({ outcome: "declined", rejected: false, reason }).includes(reason));
  assert.ok(settled({ outcome: "failed", reason }).includes(reason));
  assert.ok(settled({ outcome: "stale", reason }).includes(reason));
  assert.ok(!settled({ outcome: "declined", rejected: true }).includes(reason));
});

test("a stale card names its reason when it has one", () => {
  const reason = "The Proposal changed";
  assert.ok(settledLabel({ outcome: "stale", reason }).includes(reason));
  assert.equal(
    settledLabel({ outcome: "stale" }),
    settledLabel({ outcome: "stale", reason: null }),
  );
  assert.notEqual(settledLabel({ outcome: "stale" }), settledLabel({ outcome: "stale", reason }));
  assert.ok(settledLabel({ outcome: "failed", reason }).includes(reason));
});

test("a thread reads only its own cards, and a failed read is null", async () => {
  const paths = [];
  const list = { proposal_cards: [], asked_cards: [] };
  assert.deepEqual(
    await readAgentCards("chat 1", async (path) => {
      paths.push(path);
      return list;
    }),
    list,
  );
  await readAgentCards(undefined, async (path) => {
    paths.push(path);
    return list;
  });
  assert.deepEqual(paths, [
    "/api/agent-threads/cards?thread_id=chat%201",
    "/api/agent-threads/cards",
  ]);
  assert.equal(
    await readAgentCards(undefined, async () => {
      throw new ApiError("down", 503);
    }),
    null,
  );
});

test("a shared chat reads its own dock, and a failed read is null", async () => {
  const paths = [];
  const list = { proposal_cards: [], asked_cards: [], episodes: [] };
  assert.deepEqual(
    await readChatCards("p 1", "chat/2", async (path) => {
      paths.push(path);
      return list;
    }),
    list,
  );
  assert.deepEqual(paths, ["/api/projects/p%201/chats/chat%2F2/cards"]);
  assert.equal(
    await readChatCards("p", "c", async () => {
      throw new ApiError("down", 503);
    }),
    null,
  );
});

test("a Proposal decision posts to its encoded route and sorts refusals", async () => {
  const calls = [];
  const answer = (respond) => async (path, init) => {
    calls.push({ path, body: JSON.parse(init.body), method: init.method });
    return respond();
  };
  assert.deepEqual(
    await decideProposalCard(
      "p 1",
      "pr/1",
      { kind: "main" },
      "approved",
      answer(() => ({ proposal_id: "pr/1", status: "approved" })),
    ),
    { outcome: "decided", status: "approved" },
  );
  assert.deepEqual(calls[0], {
    path: "/api/approval-cards/proposals/p%201/pr%2F1",
    body: { decision: "approved", branch_id: null },
    method: "POST",
  });
  await decideProposalCard(
    "p",
    "pr",
    { kind: "branch", branch_id: "b1" },
    "rejected",
    answer(() => ({ proposal_id: "pr", status: "rejected" })),
  );
  assert.deepEqual(calls[1].body, { decision: "rejected", branch_id: "b1" });
  const refuse = (status, detail) => () => {
    throw new ApiError(detail?.message ?? "refused", status, detail);
  };
  const outcome = (status, detail) =>
    decideProposalCard("p", "pr", { kind: "main" }, "rejected", answer(refuse(status, detail)));
  for (const status of ["approved", "rejected"])
    assert.deepEqual(await outcome(409, { code: "proposal_decided", status }), {
      outcome: "already",
      status,
    });
  assert.deepEqual(await outcome(409, { code: "proposal_stale" }), { outcome: "gone" });
  assert.deepEqual(await outcome(409, { code: "proposal_not_pending" }), { outcome: "gone" });
  assert.deepEqual(await outcome(409, { code: "graph_changed" }), { outcome: "retry" });
  assert.deepEqual(await outcome(503, undefined), { outcome: "retry" });
  for (const status of [403, 404, 409, 422]) {
    const refused = await outcome(status, { code: "not_admitted", message: `why ${status}` });
    assert.equal(refused.outcome, "refused");
    assert.equal(refused.reason, `why ${status}`);
  }
});

test("a Proposal park posts the card's branch, null on main", async () => {
  const calls = [];
  const request = async (path, init) => {
    calls.push({ path, body: JSON.parse(init.body) });
    return JSON.parse(init.body);
  };
  await parkProposal("p", "pr/1", { kind: "main" }, true, request);
  await parkProposal("p", "pr/1", { kind: "branch", branch_id: "b1" }, false, request);
  assert.deepEqual(calls, [
    { path: "/api/projects/p/proposals/pr%2F1/park", body: { parked: true, branch_id: null } },
    { path: "/api/projects/p/proposals/pr%2F1/park", body: { parked: false, branch_id: "b1" } },
  ]);
});

test("the open thread never shows as unread", () => {
  const thread = { thread_id: "t1", unread: true };
  assert.equal(threadShowsUnread(thread, "t2"), true);
  assert.equal(threadShowsUnread(thread, null), true);
  assert.equal(threadShowsUnread(thread, "t1"), false);
  assert.equal(threadShowsUnread({ thread_id: "t1", unread: false }, "t2"), false);
});

test("a working agent never repeats a move, reaches all three, and ends each on a whole beat", () => {
  const seen = new Set([0, 0.4, 0.9].map((random) => nextMove(null, random)));
  assert.equal(seen.size, 3);
  for (const move of seen)
    for (const random of [0, 0.5, 0.999]) {
      assert.notEqual(nextMove(move, random), move);
      const beat = move === "pound" ? 600 : 400;
      const played = moveMs(move, 1, random);
      assert.equal(played % beat, 0);
      assert.ok(played >= 3_900 && played <= 8_300);
    }
  assert.notEqual(moveTempo(0, 9), moveTempo(8, 9));
});

test("an open run follows its own conversation to the run its added turns started", () => {
  const run = (episode_id, chat_id, created_at) => ({
    episode_id,
    created_at,
    mode: "experiment_loop",
    graph_target: { kind: "main" },
    tasks: [{ operation_id: `op-${episode_id}`, kind: "node_chat", request: { chat_id } }],
  });
  const first = run("first", "chat", "2026-12-01T00:00:00Z");
  const next = run("next", "chat", "2026-12-02T00:00:00Z");
  const other = run("other", "another", "2026-12-03T00:00:00Z");
  assert.equal(newestRun("chat", [other, first, next]).episode_id, "next");
  assert.equal(newestRun("branch", [other, first]), null);
});
