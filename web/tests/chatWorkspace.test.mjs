import assert from "node:assert/strict";
import { withTaskAnswers } from "./taskAnswers.mjs";
import test from "node:test";

import {
  AGENT_LIST_SECTIONS,
  CONVERSATION_AGENT_GROUPS,
  conversationHref,
  listedAgentConversations,
  conversationAgentStatus,
  chatIdForTask,
  chatIndicator,
  withEpisodeAttention,
  chatEntryConversationId,
  chatReadThrough,
  conversationTurnRequest,
  conversationHasUnread,
  groupChatConversations,
  groupConversationAgents,
  latestConversation,
  pickOrCreateConversation,
  conversationAgentConfig,
  latestPersistedChatConfig,
  newlyFinishedChatTaskIds,
  newlySteeredChatTaskIds,
  providerSwitchStartsFreshSession,
  retryRefillsComposer,
  startConversationTurn,
  mergeChatReads,
  unreadChatIdsFromReads,
  unsentConversation,
  orchestratorCanUnlock,
  orchestratorChatTurns,
} from "../src/chat/chatWorkspace.ts";
import { agentBoardColumn, agentBoardDrop } from "../src/chat/agentBoardModel.ts";
import { graphTargetFromHash } from "../src/core/graphTarget.ts";
import { parseProjectHash } from "../src/experiments/experimentBoardModel.ts";

function task(overrides) {
  return withTaskAnswers({
    operation_id: overrides.operation_id,
    project_id: "project",
    kind: "node_chat",
    status: "succeeded",
    request: {},
    created_at: "2026-07-28T00:00:00Z",
    updated_at: "2026-07-28T00:00:00Z",
    status_message: "Done",
    attempt: 1,
    estimate_seconds: 1,
    estimate_samples: 0,
    phase: "done",
    elapsed_seconds: 1,
    progress: 1,
    can_pause: false,
    can_resume: false,
    can_retry: false,
    ...overrides,
  });
}

test("conversations group by chat id rather than latest node", () => {
  const tasks = [
    task({ operation_id: "a1", request: { chat_id: "chat-a", node_id: "node/a" } }),
    task({
      operation_id: "b1",
      created_at: "2026-07-28T00:01:00Z",
      updated_at: "2026-07-28T00:01:00Z",
      request: { chat_id: "chat-b", node_id: "node/a" },
    }),
    task({
      operation_id: "p1",
      kind: "project_chat",
      created_at: "2026-07-28T00:02:00Z",
      updated_at: "2026-07-28T00:02:00Z",
      request: { chat_id: "chat-p" },
    }),
  ];
  const summaries = tasks.map((item) => ({
    chat_id: item.request.chat_id,
    kind: item.kind,
    node_id: item.request.node_id ?? null,
    title: item.kind === "project_chat" ? "Project question" : "Node question",
    updated_at: item.updated_at,
    message_count: 2,
    last_message_preview: "Answer",
  }));
  const conversations = groupChatConversations(summaries, tasks, { "node/a": "Node A" }, "Project");
  assert.deepEqual(
    conversations.map((item) => item.chatId),
    ["chat-p", "chat-b", "chat-a"],
  );
  assert.equal(conversations.find((item) => item.chatId === "chat-a")?.title, "Node question");
  assert.equal(latestConversation(conversations, "node_chat", "node/a")?.chatId, "chat-b");
  assert.equal(chatIdForTask(tasks[2]), "chat-p");
});

test("artifact edits continue the conversation their artifact came from", () => {
  const branch = { kind: "branch", branch_id: "chain" };
  const later = { created_at: "2026-07-28T00:05:00Z", updated_at: "2026-07-28T00:05:00Z" };
  const tasks = [
    task({ operation_id: "turn", request: { chat_id: "experiment", node_id: "exp" } }),
    task({
      operation_id: "chat-edit",
      kind: "artifact_edit",
      status: "running",
      active: true,
      request: { chat_id: "experiment", chat_scope: "node", node_id: "exp" },
      ...later,
    }),
    task({
      operation_id: "orchestrator",
      kind: "auto_research",
      graph_target: branch,
      request: { role: "orchestrator", instruction: "Start." },
    }),
    task({
      operation_id: "chain-edit",
      kind: "artifact_edit",
      graph_target: branch,
      request: { chat_id: null, artifact_edit: { reply_episode_id: "member" } },
      ...later,
    }),
    // An ordinary turn posted after the chain ended joins its card by chat id.
    task({
      operation_id: "chat-turn",
      kind: "project_chat",
      graph_target: branch,
      request: { chat_id: "chain", message: "Summarize." },
      created_at: "2026-07-28T00:06:00Z",
      updated_at: "2026-07-28T00:06:00Z",
    }),
  ];
  const conversations = groupChatConversations([], tasks, {}, "Project");
  const byId = new Map(conversations.map((item) => [item.chatId, item]));
  assert.deepEqual([...byId.keys()].sort(), ["chain", "experiment"]);
  assert.equal(byId.get("experiment").kind, "node_chat");
  assert.equal(conversationAgentStatus(byId.get("experiment"), new Set()).state, "working");
  const chain = byId.get("chain");
  assert.equal(chain.updatedAt, "2026-07-28T00:06:00Z");
  const turns = orchestratorChatTurns(chain, [
    { role: "user", operation_id: "chain-edit", text: "Relabel." },
  ]);
  assert.deepEqual(
    turns.tasks.map((item) => [item.operation_id, item.kind, item.request.message]),
    [
      ["orchestrator", "project_chat", "Start."],
      ["chain-edit", "artifact_edit", "Relabel."],
      ["chat-turn", "project_chat", "Summarize."],
    ],
  );
  assert.equal(turns.history.length, 0);
});

test("opening a new chat reuses an unsent draft of the same kind and node only", () => {
  const draft = (chatId, kind = "project_chat", nodeId = null) => ({
    chatId,
    kind,
    nodeId,
    title: "Project",
  });
  const sent = task({
    operation_id: "sent",
    kind: "project_chat",
    request: { chat_id: "sent-draft" },
  });
  const conversations = groupChatConversations([], [sent], {}, "Project", [
    draft("sent-draft"),
    draft("empty"),
    draft("node-empty", "node_chat", "node/a"),
  ]);
  assert.equal(unsentConversation(conversations, "project_chat")?.chatId, "empty");
  assert.equal(unsentConversation(conversations, "node_chat", "node/a")?.chatId, "node-empty");
  assert.equal(unsentConversation(conversations, "node_chat", "node/b"), null);
  assert.equal(
    unsentConversation(
      groupChatConversations([], [sent], {}, "Project", [draft("sent-draft")]),
      "project_chat",
    ),
    null,
  );
});

test("draft conversations survive without tasks and indicators distinguish active and unread", () => {
  const draft = { chatId: "empty", kind: "project_chat", nodeId: null, title: "Project" };
  assert.equal(groupChatConversations([], [], {}, "Project", [draft])[0].chatId, "empty");
  const running = task({
    operation_id: "running",
    status: "running",
    request: { chat_id: "live", node_id: "node/a" },
  });
  const done = task({ operation_id: "done", request: { chat_id: "done", node_id: "node/a" } });
  const chats = (tasks) => groupChatConversations([], tasks, {}, "Project");
  assert.equal(chatIndicator(chats([done, running]), new Set(["done"])), "active");
  assert.equal(chatIndicator(chats([done]), new Set(["done"])), "unread");
  assert.equal(chatIndicator(chats([done]), new Set()), null);
});

test("a terminal task stays reachable when durable transcript persistence failed", () => {
  const completed = task({
    operation_id: "unpersisted",
    request: { chat_id: "task-only", node_id: "node/a", message: "Keep this answer" },
    result: { messages: ["Still available from the task receipt"] },
  });
  const conversations = groupChatConversations([], [completed], { "node/a": "Node A" }, "Project");
  assert.equal(conversations.length, 1);
  assert.equal(conversations[0].chatId, "task-only");
  assert.deepEqual(conversations[0].tasks, [completed]);
});

test("entry preserves the previous chat before routing active or unread work", () => {
  const active = task({
    operation_id: "active",
    status: "running",
    request: { chat_id: "active-chat", node_id: "node/a" },
  });
  const terminal = task({
    operation_id: "terminal",
    request: { chat_id: "read-chat", node_id: "node/a" },
  });
  const summaries = [
    {
      chat_id: "active-chat",
      kind: "node_chat",
      node_id: "node/a",
      title: "Active",
      updated_at: "2026-07-28T00:03:00Z",
      message_count: 1,
      last_message_preview: "",
    },
    {
      chat_id: "unread-chat",
      kind: "project_chat",
      node_id: null,
      title: "Unread",
      updated_at: "2026-07-28T00:02:00Z",
      message_count: 2,
      last_message_preview: "",
    },
    {
      chat_id: "read-chat",
      kind: "node_chat",
      node_id: "node/a",
      title: "Read",
      updated_at: "2026-07-28T00:01:00Z",
      message_count: 2,
      last_message_preview: "",
    },
  ];
  const unreadTask = task({
    operation_id: "unread",
    kind: "project_chat",
    request: { chat_id: "unread-chat" },
  });
  const conversations = groupChatConversations(
    summaries,
    [active, unreadTask, terminal],
    {},
    "Project",
  );
  assert.equal(
    chatEntryConversationId(conversations, active, new Set(["unread-chat"]), "read-chat"),
    "read-chat",
  );
  assert.equal(
    chatEntryConversationId(conversations, terminal, new Set(["unread-chat"]), "read-chat"),
    "read-chat",
  );
  assert.equal(
    chatEntryConversationId(conversations, active, new Set(["unread-chat"]), "missing-chat"),
    "active-chat",
  );
  assert.equal(
    chatEntryConversationId(conversations, terminal, new Set(["unread-chat"]), "missing-chat"),
    "unread-chat",
  );
});

test("a turn is unread when it ended after the viewer's marker for its chat", () => {
  const completed = task({
    operation_id: "done",
    request: { chat_id: "chat-b", node_id: "node/b" },
    finished: true,
    finished_at: "2026-09-27T12:00:00.500000+00:00",
  });
  const older = task({
    operation_id: "older",
    request: { chat_id: "chat-b", node_id: "node/b" },
    finished: true,
    finished_at: "2026-09-27T08:00:00+00:00",
  });
  const baseline = "2026-09-27T10:00:00+00:00";
  // Seen finishing or not, only the marker decides: this is what survives a reload.
  const unread = (tasks, reads, latest_finished = {}, archived = []) => [
    ...unreadChatIdsFromReads(tasks, { baseline, reads, latest_finished, archived }),
  ];
  assert.deepEqual(unread([completed, older], {}), ["chat-b"]);
  assert.deepEqual(unread([completed], {}, {}, ["chat-b"]), []);
  assert.deepEqual(unread([completed], { "chat-b": completed.finished_at }), []);
  assert.deepEqual([...unreadChatIdsFromReads([completed], null)], []);
  // A reply the bounded task list no longer holds is still found from the server.
  assert.deepEqual(unread([], {}, { "chat-old": "2026-09-27T11:00:00+00:00" }), ["chat-old"]);
  const reads = {
    baseline,
    reads: {},
    latest_finished: { "chat-b": older.finished_at },
    archived: [],
  };
  assert.equal(chatReadThrough([completed], reads, "chat-b"), completed.finished_at);
  assert.equal(chatReadThrough([completed], reads, "chat-a"), null);
  // A snapshot fetched before a read landed cannot move the marker back.
  const viewed = { ...reads, reads: { "chat-b": completed.finished_at } };
  const stale = { ...reads, reads: { "chat-b": older.finished_at, "chat-c": baseline } };
  assert.deepEqual(mergeChatReads(viewed, stale).reads, {
    "chat-b": completed.finished_at,
    "chat-c": baseline,
  });
  assert.deepEqual(newlyFinishedChatTaskIds([completed], new Map([["done", "running"]])), ["done"]);
  const conversations = groupChatConversations(
    [
      {
        chat_id: "chat-b",
        kind: "node_chat",
        node_id: "node/b",
        title: "B",
        updated_at: completed.updated_at,
        message_count: 2,
        last_message_preview: "done",
      },
    ],
    [completed],
    {},
    "Project",
  );
  assert.equal(conversationHasUnread(conversations[0], new Set(["chat-b"])), true);
});

test("chat provider configuration follows the persisted conversation over the project fallback", () => {
  const fallback = {
    provider: "codex",
    model: "",
    reasoning: "medium",
    fast: false,
    run_on: "local",
  };
  const claude = {
    provider: "claude",
    model: "opus",
    reasoning: "high",
    fast: false,
    run_on: "local",
  };
  assert.deepEqual(latestPersistedChatConfig([], [], fallback), fallback);
  assert.deepEqual(
    latestPersistedChatConfig(
      [
        {
          provider: "claude",
          model: "opus",
          reasoning: "high",
          execution_machine: "local",
          timestamp: "2026-07-28T00:02:00Z",
        },
      ],
      [],
      fallback,
    ),
    claude,
  );
});

test("an agent's setup is its newest turn, loaded or only in the chat summary", () => {
  const profile = {
    provider: "claude",
    model: "",
    reasoning: "medium",
    fast: false,
    run_on: "local",
  };
  const astra = {
    provider: "codex",
    model: "gpt-6-astra",
    reasoning: "high",
    fast: false,
    run_on: "gpu",
  };
  const summary = { ...astra, selected_at: "2026-10-25T02:00:00Z" };
  const turn = (request, created_at, kind = "project_chat") =>
    task({ operation_id: created_at, kind, created_at, request });
  const opus = { provider: "claude", model: "opus", reasoning: "low", fast: false, run_on: "gpu" };
  const agent = (tasks, agentSetup = summary, origin = null) =>
    conversationAgentConfig({ tasks, agentSetup, origin }, profile);
  // No loaded turn: the summary's newest turn, not the project default.
  assert.deepEqual(agent([]), astra);
  // Whichever is newer wins, since tasks and summaries refresh apart.
  assert.deepEqual(agent([turn(opus, "2026-10-25T01:00:00Z")]), astra);
  assert.deepEqual(agent([turn(opus, "2026-10-25T03:00:00Z")]), opus);
  // An artifact edit may run the artifact's own older agent; it is not the chat's.
  assert.deepEqual(agent([turn(opus, "2026-10-25T03:00:00Z", "artifact_edit")]), astra);
  // History cannot tell an artifact edit from a turn, so a summary setup replaces it.
  const editMessage = { ...opus, execution_machine: "gpu", timestamp: "2026-10-25T04:00:00Z" };
  assert.deepEqual(latestPersistedChatConfig([editMessage], [], profile, summary), astra);
  // An unstarted branch runs on the setup it was branched with.
  assert.deepEqual(agent([], null, { ...astra, model: null, reasoning: null }), {
    ...astra,
    model: "",
    reasoning: "",
  });
});

test("an explicit empty effort survives persisted chat config while an omitted one inherits", () => {
  const fallback = {
    provider: "codex",
    model: "old-model",
    reasoning: "high",
    fast: false,
    run_on: "local",
  };
  const selected = {
    provider: "codex",
    model: "no-effort-model",
    reasoning: "",
    fast: false,
    run_on: "local",
  };
  const at = "2026-11-06T00:00:00Z";
  assert.deepEqual(
    latestPersistedChatConfig([], [task({ request: selected, created_at: at })], fallback),
    selected,
  );
  assert.deepEqual(
    latestPersistedChatConfig([{ ...selected, timestamp: at }], [], fallback),
    selected,
  );
  assert.deepEqual(
    latestPersistedChatConfig([], [], fallback, { ...selected, selected_at: at }),
    selected,
  );
  assert.equal(
    latestPersistedChatConfig(
      [],
      [task({ request: { provider: "codex", model: "next-model" }, created_at: at })],
      fallback,
    ).reasoning,
    "high",
  );
});

test("only a provider switch away from the session's holder starts a fresh session", () => {
  const holder = { native_session_id: "session-1", request: { provider: "codex" } };
  const failedAttempt = { native_session_id: null, request: { provider: "claude" } };
  const tasks = [holder, failedAttempt];
  assert.equal(providerSwitchStartsFreshSession(tasks, "session-1", "claude"), true);
  assert.equal(providerSwitchStartsFreshSession(tasks, "session-1", "codex"), false);
  assert.equal(providerSwitchStartsFreshSession(tasks, null, "claude"), false);
});

test("continuing a chat translates the stored provider-default sentinel back to a real default", () => {
  // The transcript writes "provider-default" where a request writes "". Sending
  // the sentinel onward makes the provider reject it as an unknown model name.
  const fallback = {
    provider: "codex",
    model: "",
    reasoning: "medium",
    fast: false,
    run_on: "local",
  };
  assert.deepEqual(
    latestPersistedChatConfig(
      [
        {
          provider: "codex",
          model: "provider-default",
          reasoning: "medium",
          execution_machine: "local",
          timestamp: "2026-08-06T00:01:00Z",
        },
      ],
      [],
      fallback,
    ),
    fallback,
  );
  assert.deepEqual(
    latestPersistedChatConfig(
      [],
      [
        {
          operation_id: "t1",
          created_at: "2026-08-06T00:02:00Z",
          request: {
            chat_id: "chat",
            provider: "codex",
            model: "provider-default",
            reasoning: "medium",
            run_on: "local",
          },
        },
      ],
      fallback,
    ),
    fallback,
  );
});

test("a Retry of a Discuss chat turn refills the composer; other retries take the route", () => {
  const turn = (kind, request) => task({ operation_id: "t", kind, request });
  assert.equal(retryRefillsComposer(turn("node_chat", { mode: "discuss" })), true);
  assert.equal(retryRefillsComposer(turn("project_chat", {})), true);
  assert.equal(retryRefillsComposer(turn("project_chat", { mode: "work" })), false);
  assert.equal(
    retryRefillsComposer(turn("node_chat", { mode: "discuss", artifact_edit: { id: "e" } })),
    false,
  );
  assert.equal(retryRefillsComposer(turn("artifact_edit", { mode: "discuss" })), false);
  assert.equal(retryRefillsComposer(turn("paper_coach", {})), false);
});

test("the shared conversation-turn owner preserves the visible composer's request contract", async () => {
  const submission = {
    kind: "node_chat",
    config: { provider: "codex", model: "", reasoning: "high", run_on: "gpu" },
    nodeId: "hyp-1",
    message: "  Compare the held-out curves.  ",
    chatId: "chat-1",
    sessionId: "session-1",
    skills: { workflow_ids: ["analyze"], skill_ids: ["plot"] },
    providerSkillNames: ["browser"],
  };
  assert.deepEqual(conversationTurnRequest(submission), {
    provider: "codex",
    model: null,
    reasoning: "high",
    run_on: "gpu",
    chat_scope: "node",
    node_id: "hyp-1",
    message: "Compare the held-out curves.",
    chat_id: "chat-1",
    session_id: "session-1",
    mode: "work",
    invoked_workflow_ids: ["analyze"],
    invoked_skill_ids: ["plot"],
    invoked_provider_skill_names: ["browser"],
  });
  const calls = [];
  const result = await startConversationTurn(async (kind, request) => {
    calls.push([kind, request]);
    return { operation_id: "task-1" };
  }, submission);
  assert.equal(result.operation_id, "task-1");
  assert.deepEqual(calls, [["node_chat", conversationTurnRequest(submission)]]);
  assert.equal(
    conversationTurnRequest({ ...submission, kind: "project_chat", nodeId: null }).chat_scope,
    "project",
  );
  assert.equal(
    conversationTurnRequest({ ...submission, supersedes: "old-discuss" }).supersedes,
    "old-discuss",
  );
});

test("the shared conversation-turn owner rejects a blank message before dispatch", async () => {
  const submission = {
    kind: "project_chat",
    config: { provider: "codex", model: "", reasoning: "medium", run_on: "local" },
    nodeId: null,
    message: "  ",
    chatId: "chat-1",
    sessionId: null,
  };
  let called = false;
  await assert.rejects(
    startConversationTurn(async () => {
      called = true;
    }, submission),
    /non-blank message/,
  );
  assert.equal(called, false);
});

test("worktree creation and integration preserve the ordinary conversation dispatch binding", async () => {
  const submission = {
    kind: "project_chat",
    config: { provider: "codex", model: "", reasoning: "medium", run_on: "local" },
    nodeId: null,
    message: "Worktree instruction",
    chatId: "chat-one",
    sessionId: "native-session",
  };
  const calls = [];
  const start = async (kind, request) => {
    calls.push({ kind, request });
    return { operation_id: `task-${calls.length}` };
  };
  await startConversationTurn(start, { ...submission, worktree: true, worktreeRepository: "repo" });
  await startConversationTurn(start, { ...submission, worktreeIntegration: "starting_branch" });
  assert.equal(calls[0].request.worktree, true);
  assert.equal(calls[0].request.worktree_integration, undefined);
  // Only the first worktree turn names its repository; a bound chat's server keeps it.
  assert.deepEqual(calls[0].request.run_truth_scope, ["repo"]);
  assert.equal(calls[1].request.worktree, undefined);
  assert.equal(calls[1].request.worktree_integration, "starting_branch");
  assert.equal("run_truth_scope" in calls[1].request, false);
  for (const { kind, request } of calls) {
    assert.equal(kind, "project_chat");
    assert.equal(request.session_id, "native-session");
    assert.equal(request.chat_id, "chat-one");
    assert.equal(request.run_on, "local");
    assert.equal(request.mode, "work");
    assert.equal(request.writable_roots, undefined);
  }
});

for (const [id, statuses, unread, state, group] of [
  ["reply", ["succeeded"], true, "unread", "done"],
  ["failed", ["failed"], false, "failed", "needs_you"],
  ["failed-unread", ["failed"], true, "failed", "needs_you"],
  ["paused", ["paused"], false, "stopped", "needs_you"],
  ["interrupted-unread", ["interrupted"], true, "stopped", "needs_you"],
  ["queued", ["queued"], false, "working", "working"],
  ["running", ["succeeded", "running"], true, "working", "working"],
  ["pausing", ["pausing"], false, "working", "working"],
  ["recovered", ["failed", "succeeded"], false, "done", "done"],
  ["summary", [], false, "done", "done"],
  ["summary-unread", [], true, "unread", "done"],
  ["draft", [], false, "draft", "done"],
]) {
  test(`agent grouping: ${id}`, () => {
    const conversation = {
      chatId: id,
      kind: "project_chat",
      nodeId: null,
      title: id,
      updatedAt: id === "draft" ? "" : "2026-07-28T00:00:00Z",
      tasks: statuses.map((status, index) =>
        task({ operation_id: `${id}-${index}`, kind: "project_chat", status }),
      ),
    };
    const groups = groupConversationAgents([conversation], new Set(unread ? [id] : []));
    assert.deepEqual(CONVERSATION_AGENT_GROUPS, ["needs_you", "working", "waiting", "done"]);
    assert.deepEqual(Object.keys(groups), AGENT_LIST_SECTIONS);
    assert.deepEqual(
      Object.values(groups).map((rows) => rows.length),
      AGENT_LIST_SECTIONS.map((key) => (key === group ? 1 : 0)),
    );
    const row = groups[group][0];
    assert.equal(row.conversation.chatId, id);
    assert.equal(row.status.state, state);
    assert.equal(row.status.group, group);
    assert.equal(row.status.unread, unread);
    assert.equal(row.status.latest, conversation.tasks.at(-1) ?? null);
  });
}

test("pinned conversations leave their status group, newest pin first", () => {
  const conversation = (chatId, status) => ({
    chatId,
    kind: "project_chat",
    nodeId: null,
    title: chatId,
    updatedAt: "2026-07-28T00:00:00Z",
    tasks: [task({ operation_id: `${chatId}-turn`, kind: "project_chat", status })],
  });
  const groups = groupConversationAgents(
    [
      conversation("failed", "failed"),
      conversation("done", "succeeded"),
      conversation("other", "succeeded"),
    ],
    new Set(),
    "",
    ["done", "failed"],
  );
  assert.deepEqual(
    groups.pinned.map((row) => [row.conversation.chatId, row.status.group]),
    [
      ["done", "done"],
      ["failed", "needs_you"],
    ],
  );
  assert.deepEqual(groups.needs_you, []);
  assert.deepEqual(
    groups.done.map((row) => row.conversation.chatId),
    ["other"],
  );
});

test("the server's chat state groups a row, and an unread reply never moves it", () => {
  const conversation = (chatId, chatState, status = "succeeded") => ({
    chatId,
    kind: "project_chat",
    nodeId: null,
    title: chatId,
    updatedAt: "2026-07-28T00:00:00Z",
    chatState,
    tasks: [task({ operation_id: `${chatId}-turn`, kind: "project_chat", status })],
  });
  const conversations = [
    conversation("episode-watcher", "waiting"),
    conversation("unread-waiting", "waiting"),
    conversation("unread-done", "done"),
    conversation("card", "needs_you"),
    conversation("running", "working", "running"),
  ];
  const unread = new Set(["unread-waiting", "unread-done"]);
  const groups = groupConversationAgents(conversations, unread);
  const ids = (group) => groups[group].map((row) => row.conversation.chatId);
  assert.deepEqual(ids("waiting"), ["episode-watcher", "unread-waiting"]);
  assert.deepEqual(ids("done"), ["unread-done"]);
  assert.deepEqual(ids("needs_you"), ["card"]);
  assert.deepEqual(ids("working"), ["running"]);
  assert.equal(groups.waiting[1].status.unread, true);
  assert.equal(agentBoardColumn("waiting"), "waiting");
  assert.equal(chatIndicator(conversations.slice(0, 3), unread), "unread");
});

test("agent search matches every word against what the card already holds", () => {
  const conversation = {
    chatId: "chat",
    kind: "node_chat",
    nodeId: "exp/loss-sweep",
    title: "Loss sweep",
    updatedAt: "2026-07-28T00:00:00Z",
    preview: "The learning rate diverged at step 400.",
    tasks: [
      task({
        operation_id: "turn",
        kind: "node_chat",
        status: "succeeded",
        provider_label: "Codex",
        request: { message: "rerun with warmup", model: "gpt-6", run_truth_scope: ["trainer"] },
      }),
    ],
  };
  const found = (query) =>
    Object.values(groupConversationAgents([conversation], new Set(), query)).flat().length;
  for (const query of ["diverged", "WARMUP", "codex trainer", "exp/loss", "node chat"])
    assert.equal(found(query), 1, query);
  assert.equal(found("codex claude"), 0);
});

test("inventory retains every target while latest selection cannot reuse another target or a child", () => {
  const main = { kind: "main" };
  const branch = { kind: "branch", branch_id: "branch-a" };
  const summary = (chat_id, graph_target, conversation_kind, updated_at) => ({
    chat_id,
    graph_target,
    conversation_kind,
    kind: "node_chat",
    node_id: "node/a",
    title: chat_id,
    graph_title: graph_target.kind,
    updated_at,
    last_message_preview: "",
    orchestrator_episode_id: conversation_kind === "auto_research_child" ? "parent" : null,
  });
  const conversations = groupChatConversations(
    [
      summary("child", main, "auto_research_child", "2026-10-08T03:00:00Z"),
      summary("branch-chat", branch, "experiment", "2026-10-08T02:00:00Z"),
      summary("main-chat", main, "chat", "2026-10-08T01:00:00Z"),
      summary("orchestrator", branch, "auto_research", "2026-10-08T00:00:00Z"),
      summary(
        "other-orchestrator",
        { kind: "branch", branch_id: "other" },
        "auto_research",
        "2026-10-07T00:00:00Z",
      ),
    ],
    [],
    { "node/a": "Main node" },
    "Project",
  );
  assert.deepEqual(
    listedAgentConversations(
      conversations,
      main,
      new Set(["orchestrator", "other-orchestrator"]),
    ).map((c) => c.chatId),
    ["child", "main-chat", "orchestrator", "other-orchestrator"],
  );
  // An orchestrator without a known current episode (e.g. an archived branch) stays off main.
  assert.deepEqual(
    listedAgentConversations(conversations, main, new Set(["orchestrator"])).map((c) => c.chatId),
    ["child", "main-chat", "orchestrator"],
  );
  assert.deepEqual(
    listedAgentConversations(conversations, branch).map((c) => c.chatId),
    ["branch-chat", "orchestrator"],
  );
  assert.equal(latestConversation(conversations, "node_chat", "node/a", main).chatId, "main-chat");
  assert.equal(
    latestConversation(conversations, "node_chat", "node/a", branch).chatId,
    "branch-chat",
  );
  assert.equal(conversations[0].orchestratorEpisodeId, "parent");
  assert.equal(conversations[1].title, "branch-chat");
  for (const conversation of conversations) {
    const route = parseProjectHash(conversationHref("p", conversation));
    assert.equal(route.chatId, conversation.chatId);
    assert.deepEqual(
      graphTargetFromHash(conversationHref("p", conversation)),
      conversation.graphTarget,
    );
  }
});

test("a nightly consolidation chat stays reachable but is never listed, counted, or reused", () => {
  const main = { kind: "main" };
  const summary = (chat_id, conversation_kind, updated_at) => ({
    chat_id,
    conversation_kind,
    graph_target: main,
    kind: "project_chat",
    node_id: null,
    title: chat_id,
    updated_at,
    last_message_preview: "",
    chat_state: "needs_you",
  });
  const night = task({
    operation_id: "night",
    kind: "project_chat",
    status: "failed",
    graph_target: main,
    request: {
      chat_id: "nightly",
      trigger: "schedule",
      invoked_workflow_ids: ["graph-consolidation"],
    },
  });
  const chat = summary("chat", "chat", "2026-10-08T01:00:00Z");
  const listedInventory = [summary("nightly", "consolidation", "2026-10-08T03:00:00Z"), chat];
  for (const summaries of [listedInventory, [chat]]) {
    const conversations = groupChatConversations(summaries, [night], {}, "Project");
    const unread = new Set(["nightly"]);
    assert.ok(conversations.some((item) => item.chatId === "nightly"));
    assert.deepEqual(
      listedAgentConversations(conversations, main).map((item) => item.chatId),
      ["chat"],
    );
    assert.equal(latestConversation(conversations, "project_chat", null, main).chatId, "chat");
    assert.equal(chatEntryConversationId(conversations, night, unread, null), "chat");
    assert.equal(chatEntryConversationId(conversations, night, unread, "nightly"), "nightly");
  }
});

test("a moved steer revision marks a running chat task for refresh", () => {
  const running = {
    operation_id: "turn",
    kind: "node_chat",
    request: { chat_id: "chat-a" },
    status: "running",
    steer_revision: 1,
  };
  assert.deepEqual(newlySteeredChatTaskIds([running], new Map([["turn", 0]])), ["turn"]);
  assert.deepEqual(newlySteeredChatTaskIds([running], new Map([["turn", 1]])), []);
  // A turn first seen with steers already queued has history this page lacks.
  assert.deepEqual(newlySteeredChatTaskIds([running], new Map()), ["turn"]);
  assert.deepEqual(newlySteeredChatTaskIds([{ ...running, steer_revision: 0 }], new Map()), []);
});

test("child conversation inventory preserves admission refusal and later unlock", () => {
  const summary = {
    chat_id: "child",
    kind: "node_chat",
    node_id: "node/a",
    title: "Child",
    updated_at: "",
    message_count: 1,
    last_message_preview: "",
    conversation_kind: "auto_research_child",
    orchestrator_episode_id: "parent",
    human_turn_refusal: { code: "auto_research_child_read_only", detail: "running" },
  };
  const locked = groupChatConversations([summary], [], {}, "Project")[0];
  assert.deepEqual(locked.humanTurnRefusal, summary.human_turn_refusal);
  assert.equal(locked.orchestratorEpisodeId, "parent");
  const unlocked = groupChatConversations(
    [{ ...summary, human_turn_refusal: null }],
    [],
    {},
    "Project",
  )[0];
  assert.equal(unlocked.humanTurnRefusal, null);
  assert.equal(unlocked.conversationKind, "auto_research_child");
});

test("only a running-lineage lock offers messaging the orchestrator", () => {
  assert.equal(orchestratorCanUnlock({ code: "auto_research_child_read_only", detail: "" }), true);
  for (const code of ["episode_isolation_unavailable", "episode_merge_reserved"]) {
    assert.equal(orchestratorCanUnlock({ code, detail: "" }), false);
  }
  assert.equal(orchestratorCanUnlock(null), false);
});

test("locked children stay visible without human attention across turn states", () => {
  for (const status of ["succeeded", "failed", "paused", "interrupted", "running"]) {
    const child = {
      chatId: "child",
      conversationKind: "auto_research_child",
      humanTurnRefusal: { code: "auto_research_child_read_only", detail: "" },
      tasks: [task({ operation_id: status, status })],
    };
    const unread = new Set(["child"]);
    assert.equal(conversationHasUnread(child, unread), false);
    assert.equal(
      conversationAgentStatus(child, unread).group,
      status === "running" ? "working" : "done",
    );
    const group = conversationAgentStatus(child, unread).group;
    assert.notEqual(agentBoardColumn(group), "needs_you");
    assert.equal(groupConversationAgents([child], unread)[group].length, 1);
    assert.equal(chatIndicator([child], new Set()), null);
    assert.deepEqual(listedAgentConversations([child], { kind: "main" }), [child]);
    // Once the lineage ends, the human's own follow-up turns get ordinary attention.
    const unlocked = { ...child, humanTurnRefusal: null };
    assert.equal(conversationHasUnread(unlocked, unread), true);
    assert.equal(conversationAgentStatus(unlocked, unread).unread, true);
    assert.equal(
      conversationAgentStatus(unlocked, unread).group,
      { succeeded: "done", running: "working" }[status] ?? "needs_you",
    );
    // A merge reservation is not lineage ownership.
    const reserved = { ...child, humanTurnRefusal: { code: "episode_merge_reserved", detail: "" } };
    assert.equal(conversationHasUnread(reserved, unread), true);
  }
});

test("an orchestrator whose chain needs action lights the Agents indicator", () => {
  const orchestrator = { chatId: "b", conversationKind: "auto_research", tasks: [] };
  const episode = (phase) => ({
    graph_target: { kind: "branch", branch_id: "b" },
    presentation: { phase },
  });
  assert.equal(
    chatIndicator(withEpisodeAttention([orchestrator], [episode("running")]), new Set()),
    null,
  );
  assert.equal(
    chatIndicator(withEpisodeAttention([orchestrator], [episode("needs_you")]), new Set()),
    "active",
  );
});

test("a runner row takes its run's published name and phase, not its own name or episode health", () => {
  const runner = {
    chatId: "runner",
    conversationKind: "episode",
    title: "M06 Residual Adapter",
    chatState: "working",
    tasks: [task({ status: "running", request: { chat_id: "runner" } })],
  };
  const run = (phase, created_at) => ({
    created_at,
    health: "ok",
    run_section: "running",
    presentation: { phase, title: "M06: Qwen4 steering on RoboLab" },
    tasks: [{ request: { chat_id: "runner" } }],
  });
  const shown = withEpisodeAttention(
    [runner],
    [],
    [run("ended", "2026-12-01T00:00:00Z"), run("needs_you", "2026-12-02T00:00:00Z")],
  );
  assert.equal(shown[0].title, "M06: Qwen4 steering on RoboLab");
  const groups = groupConversationAgents(shown, new Set());
  assert.equal(groups.working.length, 0);
  assert.equal(groups.needs_you.length, 1);
  const done = { ...runner, chatState: "done" };
  const running = groupConversationAgents(
    withEpisodeAttention([done], [], [run("running", "2026-12-02T00:00:00Z")]),
    new Set(),
  );
  assert.equal(running.working.length, 1);
});

test("node Ask and New session skip archived conversations and drafts", () => {
  const rows = groupChatConversations([], [], {}, "Project", [
    { chatId: "archived", kind: "node_chat", nodeId: "node/a", title: "Node" },
    { chatId: "open", kind: "node_chat", nodeId: "node/a", title: "Node" },
  ]);
  for (const reuse of ["latest", "draft"]) {
    const choose = (archived) =>
      pickOrCreateConversation(rows, archived, "node_chat", "node/a", () => "fresh", { reuse });
    assert.equal(choose(["archived"]), "open");
    assert.equal(choose(["archived", "open"]), "fresh");
  }
  const sent = rows.map((row) => ({ ...row, updatedAt: "2026-10-01T00:00:00Z" }));
  assert.equal(
    pickOrCreateConversation(sent, ["archived"], "node_chat", "node/a", () => "fresh"),
    "open",
  );
  assert.equal(
    pickOrCreateConversation(sent, ["archived", "open"], "node_chat", "node/a", () => "fresh"),
    "fresh",
  );
  assert.equal(
    pickOrCreateConversation(sent, [], "node_chat", "node/a", () => "fresh", { reuse: "draft" }),
    "fresh",
  );
});

test("dropping an unsent draft into Archived removes it", () => {
  assert.equal(agentBoardDrop("done", "archived", false, true), "remove");
  assert.equal(agentBoardDrop("done", "archived", false, false), "archive");
  assert.equal(agentBoardDrop("working", "archived", true, true), null);
});
