import assert from "node:assert/strict";
import { after, test } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";
const server = await createServer({
  root: new URL("..", import.meta.url).pathname,
  configFile: false,
  logLevel: "silent",
  server: { middlewareMode: true, hmr: false },
  optimizeDeps: { noDiscovery: true },
});
after(() => server.close());
const { agentWindowEntries, AgentWindowTranscript, lineTapShowsTime, timeDividers } =
  await server.ssrLoadModule("/src/agentWindow/AgentWindowTranscript.tsx");
const { localClock, timeDividerLabel } = await server.ssrLoadModule(
  "/src/agents/agentThreadModel.ts",
);
const { reconstructTaskTranscript } = await server.ssrLoadModule("/src/agents/agentTasks.ts");
const { projectAgentWindowEndpoints, spaceAgentWindowEndpoints } = await server.ssrLoadModule(
  "/src/agentWindow/agentWindowEndpoints.ts",
);
const { useAgentWindowLines } = await server.ssrLoadModule(
  "/src/agentWindow/useAgentWindowLines.ts",
);
const { chatMessageTranscriptLine } = await server.ssrLoadModule("/src/agents/agentTasks.ts");

const line = (id, role, taskId, timestamp, extra = {}) => ({
  lineId: id,
  role,
  taskId,
  timestamp: `2026-11-01T10:00:${timestamp}Z`,
  text: id,
  ...extra,
});
const card = (extra = {}) => ({
  question_id: "q1",
  operation_id: "op1",
  created_at: "2026-11-01T10:00:05Z",
  state: "pending",
  card: { state: "pending" },
  ...extra,
});
const keys = (entries) =>
  entries.map((entry) =>
    entry.kind === "line"
      ? entry.line.lineId
      : entry.kind === "question"
        ? entry.question.question_id
        : entry.key,
  );

test("an open card sits after its turn's answer, and a resolved one before it", () => {
  const lines = [
    line("request", "human", "op1", "10"),
    line("answer", "agent", "op1", "10"),
    line("later", "human", "op2", "20"),
  ];
  assert.deepEqual(keys(agentWindowEntries(lines, [card()])), ["request", "answer", "q1", "later"]);
  assert.deepEqual(
    keys(agentWindowEntries(lines, [card({ state: "answered", card: { state: "approved" } })])),
    ["request", "q1", "answer", "later"],
  );
});
test("only a typed delivery for an approval card is hidden, regardless of answer text", () => {
  const lines = [
    line("request", "human", "op1", "00"),
    line("delivery", "human", "op2", "20", { questionId: "q1", text: "opaque action result" }),
    line("same-text", "human", "op3", "30", { text: "opaque action result" }),
    line("plain-question", "human", "op4", "40", { questionId: "plain" }),
  ];
  assert.deepEqual(keys(agentWindowEntries(lines, [card()])), [
    "request",
    "q1",
    "same-text",
    "plain-question",
  ]);
});
test("a question asked mid-turn waits after that turn's answer while open, then returns to its time", () => {
  const lines = [
    line("request", "human", "op1", "00"),
    line("answer", "agent", "op1", "30"),
    line("later", "human", "op2", "50"),
  ];
  const plain = (extra = {}) => card({ question_id: "plain", card: null, ...extra });
  assert.deepEqual(keys(agentWindowEntries(lines, [card(), plain()])), [
    "request",
    "answer",
    "plain",
    "q1",
    "later",
  ]);
  assert.deepEqual(keys(agentWindowEntries(lines, [plain({ state: "answered" })])), [
    "request",
    "plain",
    "answer",
    "later",
  ]);
  assert.deepEqual(keys(agentWindowEntries(lines, [card({ card: { state: "running" } })])), [
    "request",
    "q1",
    "answer",
    "later",
  ]);
});

test("a relayed card sits at its time, and one whose turn is here sits after that turn", () => {
  const lines = [
    line("request", "human", "op1", "00"),
    line("answer", "agent", "op1", "30"),
    line("later", "human", "op2", "50"),
  ];
  const placed = (key, turnId, second) => ({
    key,
    turnId,
    at: `2026-11-01T10:00:${second}Z`,
    node: null,
  });
  assert.deepEqual(
    keys(
      agentWindowEntries(
        lines,
        [],
        [placed("relayed", "elsewhere", "40"), placed("own", "op1", "10")],
      ),
    ),
    ["request", "answer", "own", "relayed", "later"],
  );
  assert.deepEqual(keys(agentWindowEntries(lines, [], [placed("relayed", null, "55")])), [
    "request",
    "answer",
    "later",
    "relayed",
  ]);
});
test("project and Space endpoints keep capabilities and encoded owner routes separate", () => {
  const project = projectAgentWindowEndpoints("project/a", "chat/b");
  const space = spaceAgentWindowEndpoints({
    thread_id: "thread/a",
    kind: "space",
    project_id: null,
  });
  assert.equal(
    project.artifactUrl("op/a", "id/a", "viewer"),
    "/api/projects/project%2Fa/tasks/op%2Fa/artifacts/id%2Fa/viewer",
  );
  assert.equal(
    project.attachmentsUrl,
    "/api/agent-threads/chat%2Fb/attachments?project_id=project%2Fa",
  );
  assert.equal(
    space.artifactUrl("op/a", "id/a", "viewer"),
    "/api/agent-threads/thread%2Fa/tasks/op%2Fa/artifacts/id%2Fa/viewer",
  );
  assert.equal(space.attachmentsUrl, "/api/agent-threads/thread%2Fa/attachments");
  assert.equal(space.scopeKey, "space:thread/a");
  assert.deepEqual(space.artifactState("id/a").key, {
    backend: "",
    member: "",
    project: "",
    name: "agent_threads",
    entity: "thread/a",
    query: "artifact:id/a",
  });
  assert.equal(space.openArtifactPanel, null);
  assert.equal(space.canKeep, false);
  assert.equal(space.canCommentArtifacts, true);
  assert.equal(project.canKeep, true);
  assert.equal(project.canCommentArtifacts, true);
});
test("transcript projection preserves voice, schedule and question identity", () => {
  const projected = chatMessageTranscriptLine({
    message_id: "m",
    role: "user",
    timestamp: "now",
    source: "voice",
    question_id: "q",
    trigger: "schedule",
    text: "voice",
  });
  assert.equal(projected.source, "voice");
  assert.equal(projected.trigger, "schedule");
  assert.equal(projected.questionId, "q");
  const answered = chatMessageTranscriptLine({
    message_id: "a",
    role: "user",
    timestamp: "now",
    question_id: "q",
    trigger: "agent",
    text: "parent answer",
  });
  assert.equal(answered.role, "agent");
});
test("the shared lines hook appends one pending turn, but not a duplicate store overlay", () => {
  const pending = {
    clientId: "pending",
    text: "hello",
    timestamp: "2026-11-01T00:00:00Z",
    mode: "work",
    attachments: [],
  };
  let result;
  function Probe({ messages }) {
    result = useAgentWindowLines({ messages, tasks: [], pendingTurn: pending });
    return null;
  }
  renderToStaticMarkup(React.createElement(Probe, { messages: [] }));
  assert.equal(result.transcript.length, 1);
  renderToStaticMarkup(
    React.createElement(Probe, {
      messages: [
        {
          message_id: "m",
          operation_id: "pending",
          role: "user",
          text: "hello",
          timestamp: pending.timestamp,
        },
      ],
    }),
  );
  assert.equal(result.transcript.length, 1);
  assert.equal(result.transcript[0].lineId, "message:m");
});

test("a sent turn leaves once the turn it was admitted as shows", () => {
  const pending = {
    clientId: "request",
    operationId: "admitted",
    text: "hello",
    timestamp: "2026-11-01T00:00:00Z",
    mode: "work",
    attachments: [],
  };
  let result;
  function Probe() {
    result = useAgentWindowLines({
      messages: [
        {
          message_id: "m",
          operation_id: "admitted",
          role: "user",
          text: "hello",
          timestamp: pending.timestamp,
        },
      ],
      tasks: [],
      pendingTurn: pending,
    });
    return null;
  }
  renderToStaticMarkup(React.createElement(Probe));
  assert.deepEqual(
    result.transcript.map((line) => line.lineId),
    ["message:m"],
  );
});

test("multiple pending cards stay in order before an answer exists", () => {
  assert.deepEqual(
    keys(
      agentWindowEntries(
        [line("request", "human", "op1", "00")],
        [card(), card({ question_id: "q2", created_at: "2026-11-01T10:00:06Z" })],
      ),
    ),
    ["request", "q1", "q2"],
  );
});

test("task-only approval followups preserve the marker before history catches up", () => {
  let result;
  function Probe() {
    result = useAgentWindowLines({
      messages: [],
      tasks: [
        {
          operation_id: "followup",
          question_id: "q1",
          created_at: "2026-11-01T10:00:20Z",
          request: { message: "opaque delivery", mode: "work" },
          active: true,
          result: null,
        },
      ],
    });
    return null;
  }
  renderToStaticMarkup(React.createElement(Probe));
  assert.equal(result.transcript[0].questionId, "q1");
  assert.deepEqual(keys(agentWindowEntries(result.transcript, [card()])), ["q1"]);
});

test("human lead renders inside the bubble while turn markers stay outside", () => {
  const markup = renderToStaticMarkup(
    React.createElement(AgentWindowTranscript, {
      transcript: [line("spoken", "human", "op1", "00", { source: "voice" })],
      tasks: [],
      questions: [],
      endpoints: projectAgentWindowEndpoints("p", "chat"),
      artifacts: { renderArtifacts: () => null },
      comments: {},
      compactionByLine: new Map(),
      continuedTaskIds: new Set(),
      latestGraphReceiptLineIds: new Set(),
      lineLead: () => React.createElement("i", { "data-turn-marker": true }),
      humanLead: () => React.createElement("i", { "data-source-icon": true }),
    }),
  );
  assert.match(markup, /data-turn-marker="true"[^]*class="chat-human-message"/);
  assert.match(
    markup,
    /class="chat-human-message"><i data-source-icon="true"><\/i><span class="agent-chat-view-text">spoken<\/span><\/div>/,
  );
});

test("project task adapters preserve encoded routes and control idempotency", async () => {
  const original = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init });
    return new Response(JSON.stringify({ operation_id: "op/a" }));
  };
  try {
    const endpoints = projectAgentWindowEndpoints("project/a", "chat/b");
    assert.equal((await endpoints.loadTask("op/a")).operation_id, "op/a");
    await endpoints.control("op/a", "pause", "request-1");
    await endpoints.control("op/a", "resume", "request-2");
    await endpoints.control("op/a", "retry", "request-3");
    assert.deepEqual(
      calls.map(({ url }) => url),
      [
        "/api/agent-threads/chat%2Fb/tasks/op%2Fa",
        "/api/agent-threads/chat%2Fb/tasks/op%2Fa/pause",
        "/api/agent-threads/chat%2Fb/tasks/op%2Fa/resume",
        "/api/agent-threads/chat%2Fb/tasks/op%2Fa/retry",
      ],
    );
    assert.equal(calls[1].init.method, "POST");
    assert.deepEqual(
      calls.slice(1).map(({ init }) => new Headers(init.headers).get("Idempotency-Key")),
      [null, "request-2", "request-3"],
    );
  } finally {
    globalThis.fetch = original;
  }
});

const at = (...parts) => new Date(...parts).toISOString();
const timed = (id, shownAt, extra = {}) => ({
  lineId: id,
  role: "human",
  taskId: id,
  timestamp: "2026-11-01T00:00:00Z",
  shownAt,
  text: id,
  ...extra,
});
const dividerIds = (lines, questions = []) => [
  ...timeDividers(agentWindowEntries(lines, questions)).keys(),
];

test("a divider opens the thread, then marks a 30 minute gap but not 29", () => {
  const lines = [
    timed("first", at(2026, 10, 2, 9, 0)),
    timed("after-29", at(2026, 10, 2, 9, 29)),
    timed("after-30", at(2026, 10, 2, 9, 59)),
  ];
  assert.deepEqual(dividerIds(lines), ["first", "after-30"]);
});

test("a divider marks a new local day even after a short gap", () => {
  const lines = [timed("late", at(2026, 10, 2, 23, 50)), timed("early", at(2026, 10, 3, 0, 5))];
  assert.deepEqual(dividerIds(lines), ["late", "early"]);
});

test("receipt-only lines, running replies and cards are not counted for dividers", () => {
  const graphUpdate = { status: "applied", proposal_ids: [], change_summary: [] };
  const lines = [
    timed("receipt", at(2026, 10, 2, 8, 0), { role: "agent", text: "", graphUpdate }),
    timed("first", at(2026, 10, 2, 9, 0)),
    timed("running", null, { role: "agent", text: "", running: true }),
    timed("receipt-later", at(2026, 10, 2, 9, 40), { role: "agent", text: "", graphUpdate }),
    timed("next", at(2026, 10, 2, 9, 20)),
  ];
  const question = card({ operation_id: "first", created_at: at(2026, 10, 2, 11, 0) });
  assert.deepEqual(dividerIds(lines, [question]), ["first"]);
});

test("a line without its own shown time falls back to its timestamp", () => {
  const lines = [
    timed("first", at(2026, 10, 2, 9, 0)),
    { ...timed("pending", undefined), timestamp: at(2026, 10, 2, 10, 0) },
  ];
  assert.deepEqual(dividerIds(lines), ["first", "pending"]);
});

test("divider labels name today, yesterday, a weekday date, and the year when it differs", () => {
  const now = new Date(2026, 10, 2, 20, 0);
  assert.equal(timeDividerLabel(new Date(2026, 10, 2, 19, 21), now), "Today · 19:21");
  assert.equal(timeDividerLabel(new Date(2026, 10, 1, 8, 2), now), "Yesterday · 08:02");
  assert.equal(timeDividerLabel(new Date(2026, 9, 26, 19, 21), now), "Mon 26 Oct · 19:21");
  assert.equal(timeDividerLabel(new Date(2025, 10, 2, 19, 21), now), "Sun 2 Nov 2025 · 19:21");
  assert.equal(
    timeDividerLabel(new Date(2026, 0, 31, 7, 5), new Date(2026, 1, 1, 0, 1)),
    "Yesterday · 07:05",
  );
  assert.equal(localClock(new Date(2026, 10, 2, 0, 7)), "00:07");
});

test("a tap shows the time unless it lands on a control or selects text", () => {
  const target = (matches) => ({ closest: (selector) => (matches(selector) ? {} : null) });
  const plain = target(() => false);
  const onLink = target((selector) => selector.includes("a,") || selector.startsWith("a"));
  const collapsed = { isCollapsed: true, toString: () => "" };
  const selecting = { isCollapsed: false, toString: () => "some words" };
  assert.equal(lineTapShowsTime(plain, collapsed), true);
  assert.equal(lineTapShowsTime(plain, null), true);
  assert.equal(lineTapShowsTime(onLink, collapsed), false);
  assert.equal(lineTapShowsTime(plain, selecting), false);
});

test("the transcript renders each divider once and a time on every timed line but a wake", () => {
  const markup = renderToStaticMarkup(
    React.createElement(AgentWindowTranscript, {
      transcript: [
        timed("first", at(2026, 10, 2, 9, 0)),
        timed("soon", at(2026, 10, 2, 9, 5)),
        timed("wake", at(2026, 10, 2, 9, 7), { trigger: "schedule" }),
        timed("running", null, { role: "agent", text: "", running: true }),
      ],
      tasks: [],
      questions: [],
      endpoints: projectAgentWindowEndpoints("p", "chat"),
      artifacts: { renderArtifacts: () => null },
      comments: {},
      compactionByLine: new Map(),
      continuedTaskIds: new Set(),
      latestGraphReceiptLineIds: new Set(),
    }),
  );
  assert.equal(markup.match(/class="chat-time-divider"/g)?.length, 1);
  assert.equal(markup.match(/<time class="chat-line-time"/g)?.length, 2);
  assert.ok(markup.indexOf("chat-time-divider") < markup.indexOf('data-task-id="first"'));
});

test("reconstructed replies show when they finished and nothing while running", () => {
  const task = (extra) => ({
    operation_id: "op",
    created_at: "2026-11-02T09:00:00Z",
    request: { message: "go", mode: "work" },
    result: { messages: ["done"] },
    active: false,
    ...extra,
  });
  const shown = (lines) => lines.map((item) => [item.role, item.shownAt]);
  assert.deepEqual(
    shown(reconstructTaskTranscript([task({ finished_at: "2026-11-02T09:04:00Z" })])),
    [
      ["human", "2026-11-02T09:00:00Z"],
      ["agent", "2026-11-02T09:04:00Z"],
    ],
  );
  assert.deepEqual(shown(reconstructTaskTranscript([task({ finished_at: null })])), [
    ["human", "2026-11-02T09:00:00Z"],
    ["agent", null],
  ]);
  assert.deepEqual(
    shown(reconstructTaskTranscript([task({ result: null, error: "boom", finished_at: null })])),
    [
      ["human", "2026-11-02T09:00:00Z"],
      ["error", "2026-11-02T09:00:00Z"],
    ],
  );
  assert.equal(
    chatMessageTranscriptLine({ message_id: "m", role: "user", timestamp: "t", text: "x" }).shownAt,
    "t",
  );
  assert.equal(
    chatMessageTranscriptLine({
      message_id: "m",
      role: "user",
      timestamp: "t",
      shown_at: "s",
      text: "x",
    }).shownAt,
    "s",
  );
});

test("each asked card renders through renderQuestion, and an owner's card draws its node", () => {
  const props = (extra) => ({
    transcript: [line("request", "human", "op1", "00"), line("answer", "agent", "op1", "30")],
    tasks: [],
    questions: [card(), card({ question_id: "q2", created_at: "2026-11-01T10:00:06Z" })],
    endpoints: projectAgentWindowEndpoints("p", "chat"),
    artifacts: { renderArtifacts: () => null, repositoryFileErrors: new Map() },
    comments: {},
    compactionByLine: new Map(),
    continuedTaskIds: new Set(),
    latestGraphReceiptLineIds: new Set(),
    readOnly: true,
    renderQuestion: (question) =>
      React.createElement("i", { "data-question": question.question_id }),
    ...extra,
  });
  const plain = renderToStaticMarkup(React.createElement(AgentWindowTranscript, props({})));
  assert.match(plain, /<i data-question="q1"><\/i><i data-question="q2"><\/i>/);
  const relayed = renderToStaticMarkup(
    React.createElement(
      AgentWindowTranscript,
      props({
        cards: [
          {
            key: "relayed",
            turnId: null,
            at: "2026-11-01T10:00:40Z",
            node: React.createElement("b", { "data-relayed": "" }),
          },
        ],
      }),
    ),
  );
  assert.ok(relayed.indexOf("data-relayed") > relayed.indexOf(">answer<"));
});

test("a plan card draws inside its turn's last answer, other cards in their place", () => {
  const plan = card({
    question_id: "plan",
    card: { state: "pending", action: { kind: "experiment_start", node_id: "exp/a" } },
  });
  const other = card({
    question_id: "other",
    created_at: "2026-11-01T10:00:06Z",
    card: { state: "pending", action: { kind: "proposal" } },
  });
  const transcript = [
    line("request", "human", "op1", "00"),
    line("first", "agent", "op1", "10"),
    line("answer", "agent", "op1", "30"),
  ];
  const markup = renderToStaticMarkup(
    React.createElement(AgentWindowTranscript, {
      transcript,
      tasks: [],
      questions: [plan, other],
      endpoints: projectAgentWindowEndpoints("p", "chat"),
      artifacts: { renderArtifacts: () => null, repositoryFileErrors: new Map() },
      comments: {},
      compactionByLine: new Map(),
      continuedTaskIds: new Set(),
      latestGraphReceiptLineIds: new Set(),
      readOnly: true,
      renderQuestion: (question) =>
        React.createElement("b", { "data-question": question.question_id }),
      renderPlanCard: (question) => React.createElement("i", { "data-plan": question.question_id }),
    }),
  );
  assert.equal(markup.match(/data-plan=/g)?.length, 1);
  const answer = markup.indexOf(">answer<");
  const plan_at = markup.indexOf('data-plan="plan"');
  assert.ok(answer > 0 && plan_at > answer);
  const region = markup.lastIndexOf("chat-annotatable-answer", plan_at);
  assert.ok(region > markup.indexOf(">first<"));
  assert.doesNotMatch(markup.slice(region, plan_at), /<\/div>/);
  assert.match(markup, /<b data-question="other"><\/b>/);
});

test("a plan card whose turn has no answer keeps the card place, still as a plan card", () => {
  const plan = card({
    question_id: "plan",
    card: { state: "pending", action: { kind: "experiment_start", node_id: "exp/a" } },
  });
  const markup = renderToStaticMarkup(
    React.createElement(AgentWindowTranscript, {
      transcript: [line("request", "human", "op1", "00")],
      tasks: [],
      questions: [plan],
      endpoints: projectAgentWindowEndpoints("p", "chat"),
      artifacts: { renderArtifacts: () => null, repositoryFileErrors: new Map() },
      comments: {},
      compactionByLine: new Map(),
      continuedTaskIds: new Set(),
      latestGraphReceiptLineIds: new Set(),
      readOnly: true,
      renderQuestion: () => React.createElement("b", { "data-question": "" }),
      renderPlanCard: (question) => React.createElement("i", { "data-plan": question.question_id }),
    }),
  );
  assert.match(markup, /data-plan="plan"/);
  assert.doesNotMatch(markup, /data-question/);
});

test("the owner's banner turn leaves no status or error row in the transcript", () => {
  const render = (task, bannerTaskId) =>
    renderToStaticMarkup(
      React.createElement(AgentWindowTranscript, {
        transcript: [
          line("request", "human", "op1", "00"),
          line("status-row", "status", "op1", "10"),
          line("error-row", "error", "op1", "11"),
        ],
        tasks: [{ operation_id: "op1", kind: "project_chat", request: {}, ...task }],
        questions: [],
        endpoints: projectAgentWindowEndpoints("p", "chat"),
        artifacts: { renderArtifacts: () => null, repositoryFileErrors: new Map() },
        comments: {},
        compactionByLine: new Map(),
        continuedTaskIds: new Set(),
        bannerTaskId,
        latestGraphReceiptLineIds: new Set(),
        readOnly: false,
        onResumeTask() {},
        onRetryTask() {},
      }),
    );
  const paused = render({ paused: true, can_resume: true }, null);
  assert.doesNotMatch(paused, /data-line-id="status-row"|data-line-id="error-row"/);
  assert.doesNotMatch(paused, /chat-task-inline/);
  const failed = render({ failed: true, can_retry: true }, "op1");
  assert.doesNotMatch(failed, /data-line-id="error-row"/);
  assert.match(failed, /data-line-id="status-row"/);
  assert.match(render({ failed: true, can_retry: true }, null), /data-line-id="error-row"/);
});

test("limit failures replace the error with only their permitted recovery controls", () => {
  const renderLimit = (limit, permissions = {}) =>
    renderToStaticMarkup(
      React.createElement(AgentWindowTranscript, {
        transcript: [line("request", "human", "op1", "00"), line("quota", "error", "op1", "10")],
        tasks: [
          {
            operation_id: "op1",
            kind: "project_chat",
            request: {},
            failed: true,
            provider_label: "Codex",
            can_resume: true,
            can_retry: true,
            ...permissions,
            limit_reset: limit,
          },
        ],
        questions: [],
        endpoints: projectAgentWindowEndpoints("p", "chat"),
        artifacts: { renderArtifacts: () => null, repositoryFileErrors: new Map() },
        comments: {},
        compactionByLine: new Map(),
        continuedTaskIds: new Set(),
        latestGraphReceiptLineIds: new Set(),
        readOnly: false,
        onResumeTask() {},
        onRetryTask() {},
        onDeclineLimitResume: async () => {},
      }),
    );
  const reset = {
    resets_at: new Date(Date.now() + 3600_000).toISOString(),
    estimated: false,
    state: "waiting",
    reason: null,
  };
  const waiting = renderLimit(reset);
  assert.match(waiting, /data-limit-state="waiting"/);
  assert.match(waiting, /data-limit-action="decline"/);
  assert.doesNotMatch(waiting, /data-task-action="(?:resume|retry)"/);
  assert.doesNotMatch(waiting, />quota</);
  assert.match(renderLimit({ ...reset, estimated: true }), /Resumes later/);
  const stopped = renderLimit({ ...reset, state: "stopped", reason: "Lost access" });
  assert.match(stopped, /title="Lost access"/);
  assert.match(stopped, /data-task-action="resume"/);
  assert.match(stopped, /data-task-action="retry"/);
  assert.doesNotMatch(stopped, /data-limit-action="decline"/);
  assert.doesNotMatch(
    renderLimit({ ...reset, state: "stopped" }, { can_resume: false, can_retry: false }),
    /data-task-action=/,
  );
});

test("limit decline sends one encoded POST for project and Space threads", async () => {
  const { declineLimitResume } = await server.ssrLoadModule("/src/agents/agentThreadsApi.ts");
  const calls = [];
  const request = async (...args) => {
    calls.push(args);
    return { ok: true };
  };
  for (const kind of ["project", "space"])
    assert.deepEqual(
      await declineLimitResume(
        { kind, project_id: kind === "project" ? "p" : null, thread_id: `${kind}/chat` },
        "op/a",
        request,
      ),
      { ok: true },
    );
  assert.deepEqual(
    calls,
    ["project", "space"].map((kind) => [
      `/api/agent-threads/${kind}%2Fchat/tasks/op%2Fa/limit-resume/decline`,
      { method: "POST" },
    ]),
  );
});

test("a windowed transcript holds back settled questions from unloaded turns", async () => {
  const { questionsInWindow } = await server.ssrLoadModule(
    "/src/agentWindow/AgentWindowTranscript.tsx",
  );
  const question = (id, state, created_at) => ({ question_id: id, state, created_at });
  const questions = [
    question("old-answered", "answered", "2026-12-01T00:00:00Z"),
    question("old-waiting", "pending", "2026-12-01T00:00:00Z"),
    question("new-answered", "answered", "2026-12-05T00:00:00Z"),
  ];
  const first = { timestamp: "2026-12-03T00:00:00Z" };
  const ids = (list) => list.map((item) => item.question_id);
  assert.deepEqual(ids(questionsInWindow(questions, first, true)), ["old-waiting", "new-answered"]);
  assert.equal(questionsInWindow(questions, first, false), questions);
});
