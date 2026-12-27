import assert from "node:assert/strict";
import { withTaskAnswers } from "./taskAnswers.mjs";
import test from "node:test";

import { TURN_REFUSAL_REASONS } from "../src/core/api.ts";

import {
  artifactUrl,
  chatMessageTranscriptLine,
  chatTasksMissingFromHistory,
  isNewestOfTurnClass,
  resolvedChatSessionId,
  orderTranscriptLines,
  projectActivityTask,
  reconcileChatHistoryArtifacts,
  reconstructTaskTranscript,
  relatedChatTasks,
  resumablePausedChatTask,
  versionedArtifactContentUrl,
  taskArtifactEditOutcomes,
  taskArtifactOmissions,
  taskArtifacts,
  transcriptRowKeys,
  withoutRepeatedTurnPrompts,
} from "../src/agents/agentTasks.ts";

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

function artifact(overrides = {}) {
  return {
    artifact_id: "a".repeat(24),
    name: "chart.html",
    media_type: "text/html",
    view: "html",
    available: true,
    unavailable_reason: null,
    can_open: true,
    can_download: true,
    can_keep: true,
    can_discuss: true,
    ...overrides,
  };
}

test("node chat reconstruction follows the latest chat id for that node", () => {
  const tasks = [
    task({
      operation_id: "old",
      request: { node_id: "node/a", chat_id: "old-chat", message: "Old question" },
    }),
    task({
      operation_id: "first",
      created_at: "2026-07-28T00:01:00Z",
      request: { node_id: "node/a", chat_id: "new-chat", message: "What does this mean?" },
      result: { messages: ["First answer"] },
      native_session_id: "native-1",
      current_chat_session_id: "native-1",
    }),
    task({
      operation_id: "other",
      created_at: "2026-07-28T00:02:00Z",
      request: { node_id: "node/b", chat_id: "other-chat", message: "Different node" },
    }),
    task({
      operation_id: "followup",
      created_at: "2026-07-28T00:03:00Z",
      request: { node_id: "node/a", chat_id: "new-chat", message: "Clarify it" },
      result: { messages: ["Clearer answer"] },
      native_session_id: "native-1",
      current_chat_session_id: "native-1",
    }),
  ];

  const related = relatedChatTasks(tasks, "node_chat", "node/a");
  assert.deepEqual(
    related.map((item) => item.operation_id),
    ["first", "followup"],
  );
  assert.deepEqual(
    reconstructTaskTranscript(related).map(({ role, text }) => ({ role, text })),
    [
      { role: "human", text: "What does this mean?" },
      { role: "agent", text: "First answer" },
      { role: "human", text: "Clarify it" },
      { role: "agent", text: "Clearer answer" },
    ],
  );
  assert.equal(resolvedChatSessionId(related), "native-1");
});

test("temporary input attachment metadata follows the human turn only", () => {
  const attachment = {
    attachment_id: "attachment-a",
    name: "evidence.csv",
    media_type: "text/csv",
    size: 42,
    expires_at: "2026-08-15T00:00:00Z",
  };
  const lines = reconstructTaskTranscript([
    task({
      operation_id: "with-attachment",
      request: { message: "Read this", attachments: [attachment] },
      result: { messages: ["Read"] },
    }),
  ]);
  assert.deepEqual(lines[0].attachments, [attachment]);
  assert.equal(lines[1].attachments, undefined);
});

test("a migrated Paper coach turn shows its rendered transcript as it is", () => {
  const transcript = "Tighten the abstract.\n\nShorter now.\n\nChanges accepted: abstract.md";
  const lines = reconstructTaskTranscript([
    task({
      operation_id: "old-coach",
      kind: "paper_coach",
      request: { message: "Tighten the abstract." },
      result: { messages: ["Shorter now."], transcript },
    }),
  ]);
  assert.deepEqual(
    lines.map(({ role, text }) => ({ role, text })),
    [{ role: "agent", text: transcript }],
  );
});

test("node chat reconstruction can select an older explicit chat id", () => {
  const tasks = [
    task({
      operation_id: "old",
      request: { node_id: "node/a", chat_id: "old-chat", message: "Old question" },
    }),
    task({
      operation_id: "new",
      created_at: "2026-07-28T00:01:00Z",
      request: { node_id: "node/a", chat_id: "new-chat", message: "New question" },
    }),
  ];
  assert.deepEqual(
    relatedChatTasks(tasks, "node_chat", "node/a", "old-chat").map((item) => item.operation_id),
    ["old"],
  );
});

test("a paused attempt stays open until a later turn", () => {
  const paused = task({ operation_id: "paused", status: "paused", can_resume: true });
  assert.equal(resumablePausedChatTask([paused])?.operation_id, "paused");
  assert.equal(resumablePausedChatTask([{ ...paused, can_resume: false }]), null);
  const resumed = task({
    operation_id: "resumed",
    parent_operation_id: "paused",
    status: "succeeded",
  });
  assert.equal(resumablePausedChatTask([paused, resumed]), null);
  const followUp = task({ operation_id: "follow-up", status: "succeeded" });
  assert.equal(resumablePausedChatTask([paused, followUp]), null);
});

test("task identity, not repeated prompt text, decides reconstruction", () => {
  const older = task({
    operation_id: "older",
    created_at: "2026-07-28T00:00:00Z",
    request: { message: "Same prompt" },
  });
  const active = task({
    operation_id: "active",
    status: "running",
    created_at: "2026-07-28T01:00:00Z",
    request: { message: "Same prompt" },
  });
  const messages = [
    {
      message_id: "message",
      operation_id: "older",
      role: "user",
      text: "Same prompt",
      timestamp: "2026-07-28T00:00:01Z",
      native_session_id: null,
      provider: null,
      model: null,
      reasoning: null,
      execution_machine: null,
      applied_revision: null,
    },
  ];
  assert.deepEqual(
    chatTasksMissingFromHistory([older, active], messages).map((item) => item.operation_id),
    ["active"],
  );
});

test("two identical task prompts both remain visible when neither has durable history", () => {
  const first = task({
    operation_id: "first",
    created_at: "2026-07-28T00:00:00Z",
    request: { message: "Same prompt" },
  });
  const second = task({
    operation_id: "second",
    created_at: "2026-07-28T00:01:00Z",
    request: { message: "Same prompt" },
  });
  assert.deepEqual(
    chatTasksMissingFromHistory([first, second], []).map((item) => item.operation_id),
    ["first", "second"],
  );
});

test("an older failed repeated prompt remains beside a newer durable turn", () => {
  const failed = task({
    operation_id: "failed",
    created_at: "2026-07-28T00:00:00Z",
    status: "failed",
    request: { message: "Same prompt" },
    error: "Provider exited",
  });
  const durable = {
    message_id: "new-user",
    operation_id: "succeeded",
    role: "user",
    text: "Same prompt",
    timestamp: "2026-07-28T00:01:00Z",
    mode: null,
    graph_update: null,
  };
  const missing = chatTasksMissingFromHistory([failed], [durable]);
  assert.deepEqual(
    missing.map((item) => item.operation_id),
    ["failed"],
  );
  assert.deepEqual(
    orderTranscriptLines([
      ...reconstructTaskTranscript(missing),
      chatMessageTranscriptLine(durable),
    ]).map(({ role, text }) => ({ role, text })),
    [
      { role: "human", text: "Same prompt" },
      { role: "error", text: "Provider exited" },
      { role: "human", text: "Same prompt" },
    ],
  );
});

test("a turn's reply follows the steers sent into it, delivered or still sending", () => {
  const finished = task({
    operation_id: "turn",
    request: { message: "Prompt" },
    result: { messages: ["Reply"] },
  });
  const steer = {
    message_id: "steer",
    operation_id: "turn",
    role: "user",
    text: "Steered",
    timestamp: "2026-07-28T00:01:00Z",
    mode: null,
    graph_update: null,
    steering: { attempt: 1, turn_id: "t", status: "delivered", label: "Delivered", reason: null },
  };
  const sending = {
    lineId: "message:sending",
    role: "human",
    text: "Sending",
    taskId: "turn",
    timestamp: "2026-07-28T00:02:00Z",
    steerSending: true,
  };
  assert.deepEqual(
    orderTranscriptLines([
      ...reconstructTaskTranscript([finished]),
      chatMessageTranscriptLine(steer),
      sending,
    ]).map(({ text }) => text),
    ["Prompt", "Steered", "Sending", "Reply"],
  );
});

test("a mailbox wake's instruction is a wake line, from the task or the transcript", () => {
  const woken = task({
    operation_id: "wake",
    request: {
      message: "Read your open mentions.",
      trigger: "human",
      chat_wake: { kind: "bulletin_mention" },
    },
  });
  const recorded = chatMessageTranscriptLine({
    message_id: "m",
    operation_id: "wake",
    role: "user",
    text: "Read your open mentions.",
    timestamp: "2026-07-28T00:01:00Z",
    trigger: "human",
    mailbox_wake: "bulletin_mention",
  });
  for (const line of [reconstructTaskTranscript([woken])[0], recorded])
    assert.deepEqual([line.role, line.mailboxWake], ["wake", "bulletin_mention"]);
});

test("task-only failures are merged into chronological chat history", () => {
  const durable = {
    message_id: "answer",
    operation_id: "later",
    role: "assistant",
    text: "Later answer",
    timestamp: "2026-07-28T00:02:00Z",
    mode: null,
    graph_update: null,
  };
  const failed = task({
    operation_id: "earlier",
    created_at: "2026-07-28T00:01:00Z",
    status: "failed",
    request: { message: "Earlier prompt" },
    error: "Provider exited",
  });
  assert.deepEqual(
    orderTranscriptLines([
      ...reconstructTaskTranscript([failed]),
      chatMessageTranscriptLine(durable),
    ]).map(({ role, text }) => ({ role, text })),
    [
      { role: "human", text: "Earlier prompt" },
      { role: "error", text: "Provider exited" },
      { role: "agent", text: "Later answer" },
    ],
  );
});

test("an assistant-only repair receipt suppresses reconstruction of its child task", () => {
  const repair = task({
    operation_id: "repair",
    parent_operation_id: "original",
    request: { message: "Original work", mode: "work" },
  });
  const messages = [
    {
      message_id: "receipt",
      operation_id: "repair",
      role: "assistant",
      text: "",
      timestamp: "2026-07-28T00:01:00Z",
      mode: "work",
      graph_update: null,
    },
  ];
  assert.deepEqual(chatTasksMissingFromHistory([repair], messages), []);
});

test("failed tasks preserve the human prompt and surfaced error", () => {
  const failed = task({
    operation_id: "failed",
    status: "failed",
    request: { node_id: "node/a", chat_id: "chat", message: "Rewrite this" },
    result: null,
    error: "Provider exited",
  });

  assert.deepEqual(
    reconstructTaskTranscript([failed]).map(({ role, text }) => ({ role, text })),
    [
      { role: "human", text: "Rewrite this" },
      { role: "error", text: "Provider exited" },
    ],
  );
});

test("failed chat tasks render a preserved answer before the error", () => {
  const failed = task({
    operation_id: "rejected-change",
    status: "failed",
    request: {
      node_id: "node/a",
      chat_id: "chat",
      message: "Explain this and update the graph",
    },
    result: { messages: ["Here is the explanation that completed before the edit failed."] },
    error: "The graph moved while this patch was being written",
  });

  assert.deepEqual(
    reconstructTaskTranscript([failed]).map(({ role, text }) => ({ role, text })),
    [
      { role: "human", text: "Explain this and update the graph" },
      { role: "agent", text: "Here is the explanation that completed before the edit failed." },
      { role: "error", text: "The graph moved while this patch was being written" },
    ],
  );
});

test("a refusal code on a failed turn reads as its shared reason", () => {
  for (const code of [
    "chat_fork_source_moved",
    "chat_fork_source_unavailable",
    "graph_branch_archived",
  ]) {
    const failed = task({
      operation_id: code,
      status: "failed",
      request: { chat_id: "chat", message: "Continue" },
      error: code,
    });
    const line = reconstructTaskTranscript([failed]).find(({ role }) => role === "error");
    assert.equal(line.text, TURN_REFUSAL_REASONS[code]);
  }
});

test("artifacts stay attached to the answer when a later task error is present", () => {
  const artifacts = [artifact()];
  const failed = task({
    operation_id: "artifact-change-rejected",
    status: "failed",
    request: { node_id: "node/a", chat_id: "chat", message: "Show it and update the graph" },
    result: { messages: ["The result is **ready**."], artifacts },
    error: "Graph change rejected",
  });

  const transcript = reconstructTaskTranscript([failed]);
  assert.deepEqual(
    transcript.map(({ role, text }) => ({ role, text })),
    [
      { role: "human", text: "Show it and update the graph" },
      { role: "agent", text: "The result is **ready**." },
      { role: "error", text: "Graph change rejected" },
    ],
  );
  assert.deepEqual(transcript[1].artifacts, artifacts);
});

test("persisted chat reconciliation keeps task artifacts on the assistant answer", () => {
  const artifacts = [artifact({ artifact_id: "b".repeat(24), name: "preview.html" })];
  const completed = task({
    operation_id: "artifact-turn",
    request: { chat_id: "chat", message: "Build a preview" },
    result: { messages: ["Preview ready."], artifacts },
  });
  const messages = [
    {
      message_id: "human-message",
      operation_id: "artifact-turn",
      role: "user",
      text: "Build a preview",
      timestamp: "2026-07-28T00:00:01Z",
      mode: "discuss",
      graph_update: null,
      attachments: [],
      trigger: "human",
    },
    {
      message_id: "agent-message",
      operation_id: "artifact-turn",
      role: "assistant",
      text: "Preview ready.",
      timestamp: "2026-07-28T00:00:02Z",
      mode: "discuss",
      graph_update: null,
      attachments: [],
      trigger: "human",
    },
  ];

  assert.deepEqual(chatTasksMissingFromHistory([completed], messages), []);
  assert.deepEqual(reconcileChatHistoryArtifacts(messages, [completed])[1].artifacts, artifacts);
});

test("historical artifact decisions survive transcript reconciliation without UI inference", () => {
  const unavailable = artifact({
    artifact_id: "c".repeat(24),
    name: "expired.html",
    available: false,
    unavailable_reason: "Artifact bytes were not retained with this task history.",
    can_open: false,
    can_download: false,
    can_keep: false,
  });
  const completed = task({
    operation_id: "historical-artifact",
    history_only: true,
    native_session_id: null,
    result: { messages: ["Historical result."], artifacts: [unavailable] },
  });

  assert.deepEqual(reconstructTaskTranscript([completed])[0].artifacts, [unavailable]);
  assert.equal(resolvedChatSessionId([completed]), null);
});

test("artifact metadata without backend decisions is not rendered", () => {
  const incomplete = {
    artifact_id: "d".repeat(24),
    name: "legacy.html",
    media_type: "text/html",
  };
  const completed = task({
    operation_id: "incomplete-artifact",
    result: { messages: ["Legacy result."], artifacts: [incomplete] },
  });

  assert.equal(reconstructTaskTranscript([completed])[0].artifacts, undefined);
});

test("conversation reconstruction preserves immutable mode and graph receipt metadata", () => {
  const graphUpdate = {
    status: "applied",
    applied_revision: 12,
    change_summary: ["Recorded attempt exp/demo/attempt-2"],
    proposal_ids: ["proposal/decision"],
    validation_messages: [],
    correction_rounds: 1,
    repairable: false,
  };
  const completed = task({
    operation_id: "work-turn",
    request: { chat_id: "chat", message: "Run it", mode: "work" },
    result: { messages: ["The experiment completed."], graph_update: graphUpdate },
  });

  const transcript = reconstructTaskTranscript([completed]);
  assert.equal(transcript[0].mode, "work");
  assert.equal(transcript[1].mode, "work");
  assert.deepEqual(transcript[1].graphUpdate, graphUpdate);
});

test("legacy turns remain unlabelled and graph-only rejection is not an operational error", () => {
  const completed = task({
    operation_id: "rejected-reflection",
    request: { chat_id: "chat", message: "Run it" },
    status: "succeeded",
    error: "Graph update rejected",
    result: {
      messages: ["The experiment completed."],
      graph_update: {
        status: "rejected",
        applied_revision: null,
        change_summary: [],
        proposal_ids: [],
        validation_messages: ["The graph moved."],
        correction_rounds: 2,
        repairable: true,
      },
    },
  });

  const transcript = reconstructTaskTranscript([completed]);
  assert.equal(transcript[0].mode, null);
  assert.deepEqual(
    transcript.map(({ role, text }) => ({ role, text })),
    [
      { role: "human", text: "Run it" },
      { role: "agent", text: "The experiment completed." },
    ],
  );
  assert.equal(transcript[1].graphUpdate.status, "rejected");
});

test("durable chat lines retain their task identity with a legacy message fallback", () => {
  const record = {
    message_id: "message-id",
    operation_id: "task-id",
    role: "assistant",
    text: "Done",
    mode: "work",
    graph_update: null,
  };
  assert.equal(chatMessageTranscriptLine(record).taskId, "task-id");
  assert.equal(chatMessageTranscriptLine({ ...record, operation_id: null }).taskId, "message-id");
});

test("a watcher wake reconstructs only an attributed agent line", () => {
  const wake = task({
    operation_id: "watcher-wake",
    request: {
      chat_id: "chat",
      trigger: "watcher",
      message: "Inspect watcher/one and watcher/two",
      mode: "work",
    },
    result: { messages: ["Both detached jobs are finished."] },
  });
  const transcript = reconstructTaskTranscript([wake]);
  assert.deepEqual(
    transcript.map(({ role, text, trigger }) => ({ role, text, trigger })),
    [
      {
        role: "agent",
        text: "Both detached jobs are finished.",
        trigger: "watcher",
      },
    ],
  );
});

test("durable watcher messages never occupy the human side of a conversation", () => {
  const line = chatMessageTranscriptLine({
    message_id: "watcher-message",
    operation_id: "watcher-task",
    role: "assistant",
    text: "The watched work is gone.",
    mode: "work",
    graph_update: null,
    trigger: "watcher",
  });
  assert.equal(line.role, "agent");
  assert.equal(line.trigger, "watcher");
});

test("artifact URLs contain only RCP identifiers and the explicit action", () => {
  assert.equal(
    artifactUrl("project/id", "task id", "artifact#id", "content"),
    "/api/projects/project%2Fid/tasks/task%20id/artifacts/artifact%23id/content",
  );
  assert.equal(
    artifactUrl("project/id", "task id", "artifact#id", "preview"),
    "/api/projects/project%2Fid/tasks/task%20id/artifacts/artifact%23id/preview",
  );
  assert.equal(
    artifactUrl("project/id", "task id", "artifact#id", "download"),
    "/api/projects/project%2Fid/tasks/task%20id/artifacts/artifact%23id/download",
  );
  assert.equal(
    versionedArtifactContentUrl(
      "project/id",
      "task id",
      "artifact#id",
      "2026-09-02T20:01:02+00:00",
    ),
    "/api/projects/project%2Fid/tasks/task%20id/artifacts/artifact%23id/content?task_updated_at=2026-09-02T20%3A01%3A02%2B00%3A00",
  );
  assert.notEqual(
    versionedArtifactContentUrl("project", "task", "artifact", "before-conflict"),
    versionedArtifactContentUrl("project", "task", "artifact", "after-conflict"),
  );
});

test("project entry does not promote terminal task history into the activity strip", () => {
  const failed = task({ operation_id: "failed", status: "failed", error: "Provider exited" });
  const succeeded = task({ operation_id: "succeeded" });

  assert.equal(projectActivityTask([failed, succeeded], null), null);
});

test("project entry does not promote a paused attempt that already has a child", () => {
  const oldestPaused = task({ operation_id: "oldest-paused", status: "paused" });
  const pausedAncestor = task({
    operation_id: "paused-ancestor",
    status: "paused",
    parent_operation_id: "oldest-paused",
  });
  const failedChild = task({
    operation_id: "failed-child",
    status: "failed",
    parent_operation_id: "paused-ancestor",
    error: "Provider exited",
  });
  const laterTurn = task({ operation_id: "later-turn" });

  assert.equal(
    projectActivityTask([laterTurn, failedChild, pausedAncestor, oldestPaused], null),
    null,
  );
});

test("project activity follows ongoing work and keeps its observed terminal result", () => {
  const running = task({ operation_id: "running", status: "running" });
  const paused = task({ operation_id: "paused", status: "paused" });
  const failed = task({ operation_id: "running", status: "failed", error: "Provider exited" });

  assert.equal(projectActivityTask([running], null)?.operation_id, "running");
  assert.equal(projectActivityTask([paused], null)?.operation_id, "paused");
  assert.equal(projectActivityTask([failed], "running")?.status, "failed");
});

test("a completed retry clears its failed parent, while a failed retry stays actionable", () => {
  const failedTurn = task({
    operation_id: "failed-turn",
    status: "failed",
    created_at: "2026-07-28T00:00:00Z",
  });
  const completedRetry = task({
    operation_id: "completed-retry",
    status: "succeeded",
    parent_operation_id: "failed-turn",
    created_at: "2026-07-28T01:00:00Z",
  });
  assert.equal(projectActivityTask([completedRetry, failedTurn], "failed-turn"), null);

  const failedRetry = withTaskAnswers({
    ...completedRetry,
    operation_id: "failed-retry",
    status: "failed",
  });
  assert.equal(
    projectActivityTask([failedRetry, failedTurn], "failed-turn")?.operation_id,
    "failed-retry",
  );
});

test("a steer receipt preserves the original turn and the unfinished answer", () => {
  const active = task({
    operation_id: "running-task",
    status: "running",
    request: { message: "Original prompt", mode: "discuss" },
    result: { messages: ["Answer in progress"] },
  });
  const receipt = {
    message_id: "steer-uuid",
    operation_id: active.operation_id,
    role: "user",
    trigger: "human",
    text: "Steer text",
    steering: {
      attempt: 1,
      turn_id: "turn",
      status: "delivered",
      label: "Delivered",
      reason: null,
    },
  };
  assert.deepEqual(chatTasksMissingFromHistory([active], [receipt]), [active]);
  assert.deepEqual(chatMessageTranscriptLine(receipt).steering, receipt.steering);
  const history = [
    {
      message_id: "original",
      operation_id: active.operation_id,
      role: "user",
      trigger: "human",
      text: "Original prompt",
    },
    receipt,
  ];
  const lines = reconcileChatHistoryArtifacts(history, [active]);
  assert.deepEqual(
    lines.map(({ role, text }) => ({ role, text })),
    [
      { role: "human", text: "Original prompt" },
      { role: "human", text: "Steer text" },
      { role: "agent", text: "Answer in progress" },
    ],
  );
  const completedHistory = [
    ...history,
    {
      message_id: "final-answer",
      operation_id: active.operation_id,
      role: "assistant",
      text: "Final answer",
    },
  ];
  assert.deepEqual(
    reconcileChatHistoryArtifacts(completedHistory, [active]).map((line) => line.text),
    ["Original prompt", "Steer text", "Final answer"],
  );
});

test("artifact view validation retains download-only files and rejects unknown views", () => {
  const file = artifact({ view: "file", media_type: "application/octet-stream", can_open: false });
  const video = artifact({ view: "video", media_type: "video/mp4" });
  assert.deepEqual(
    taskArtifacts(
      task({
        result: {
          artifacts: [file, video, artifact({ view: "unknown" }), artifact({ view: undefined })],
        },
      }),
    ),
    [file, video],
  );
});

test("omissions retain only known nonnegative integer counts and a boolean failure flag", () => {
  const value = {
    discovery_failed: false,
    empty: 2,
    count_limit: -1,
    total_size_limit: 1.5,
    file_size_limit: "2",
    invalid_or_unavailable: 0,
    path: "private",
    unsupported_type: 1,
  };
  assert.deepEqual(taskArtifactOmissions(task({ result: { artifact_omissions: value } })), {
    discovery_failed: false,
    empty: 2,
    invalid_or_unavailable: 0,
  });
  for (const value of [
    null,
    [],
    {},
    { discovery_failed: "true" },
    { discovery_failed: false, empty: 0 },
  ]) {
    assert.equal(taskArtifactOmissions(task({ result: { artifact_omissions: value } })), undefined);
  }
});

test("artifact outcomes reach the reply, published ones included for classification", () => {
  const outcome = (status, artifact_id = "a1") => ({ status, artifact_id });
  const lines = reconstructTaskTranscript([
    task({
      operation_id: "outcomes",
      request: {},
      result: {
        messages: ["Done"],
        artifact_edit_outcomes: [
          outcome("published", "a0"),
          outcome("unchanged", "a1"),
          outcome("failed", "a2"),
          outcome("forked", "a3"),
        ],
      },
    }),
  ]);
  assert.deepEqual(
    lines.at(-1).artifactEditOutcomes.map((item) => item.artifact_id),
    ["a0", "a1", "a2", "a3"],
  );
  for (const value of [[outcome("other")], null, outcome("failed")]) {
    assert.deepEqual(
      taskArtifactEditOutcomes(task({ result: { artifact_edit_outcomes: value } })),
      [],
    );
  }
});

test("omission-only turns survive reconstruction and persisted history reconciliation", () => {
  for (const omissions of [{ discovery_failed: true }, { discovery_failed: false, empty: 2 }]) {
    const completed = task({
      operation_id: "omitted",
      request: {},
      result: { artifact_omissions: omissions },
    });
    const lines = reconstructTaskTranscript([completed]);
    assert.equal(lines.length, 1);
    assert.equal(lines[0].role, "agent");
    assert.deepEqual(lines[0].artifactOmissions, omissions);
    const human = {
      message_id: "human",
      role: "user",
      operation_id: "omitted",
      text: "",
      timestamp: completed.created_at,
    };
    const reconciled = reconcileChatHistoryArtifacts([human], [completed]);
    assert.equal(reconciled.length, 2);
    assert.deepEqual(reconciled[1].artifactOmissions, omissions);
    const answer = { ...human, message_id: "answer", role: "assistant" };
    const persisted = reconcileChatHistoryArtifacts([human, answer], [completed]);
    assert.equal(persisted.length, 2);
    assert.deepEqual(persisted[1].artifactOmissions, omissions);
  }
});

test("a failed turn with a persisted human message keeps its error row", () => {
  const failed = task({
    operation_id: "failed",
    request: {},
    status: "failed",
    error: "Provider disconnected.",
  });
  const human = {
    message_id: "human",
    role: "user",
    operation_id: "failed",
    text: "Run it",
    timestamp: failed.created_at,
  };
  const lines = reconcileChatHistoryArtifacts([human], [failed]);
  assert.deepEqual(
    lines.map(({ role }) => role),
    ["human", "error"],
  );
});

test("artifact edit tasks follow their resolved chat and exclude the orchestrator thread", () => {
  const tasks = [
    task({
      operation_id: "node-edit",
      kind: "artifact_edit",
      request: { chat_scope: "node", chat_id: "node-chat", node_id: "experiment" },
    }),
    task({
      operation_id: "project-edit",
      kind: "artifact_edit",
      request: { chat_scope: "project", chat_id: "project-chat" },
    }),
    task({
      operation_id: "orchestrator-edit",
      kind: "artifact_edit",
      request: { chat_scope: "project", chat_id: null },
    }),
  ];
  assert.deepEqual(
    relatedChatTasks(tasks, "node_chat", "experiment", "node-chat").map(
      (item) => item.operation_id,
    ),
    ["node-edit"],
  );
  assert.deepEqual(
    relatedChatTasks(tasks, "project_chat", null, "project-chat").map((item) => item.operation_id),
    ["project-edit"],
  );
  assert.deepEqual(relatedChatTasks(tasks, "project_chat", null, "another-chat"), []);
});

test("a chat window keeps every turn of its chat, whatever scope the turn was labelled", () => {
  const tasks = [
    task({
      operation_id: "on-node",
      kind: "node_chat",
      created_at: "2026-11-20T10:00:00Z",
      request: { chat_scope: "node", chat_id: "chat", node_id: "experiment" },
    }),
    task({
      operation_id: "mislabelled",
      kind: "project_chat",
      created_at: "2026-11-20T11:00:00Z",
      request: { chat_scope: "project", chat_id: "chat" },
    }),
    task({
      operation_id: "started-experiment",
      kind: "experiment",
      created_at: "2026-11-20T12:00:00Z",
      request: { chat_id: "chat" },
    }),
  ];
  assert.deepEqual(
    relatedChatTasks(tasks, "node_chat", "experiment", "chat").map((item) => item.operation_id),
    ["on-node", "mislabelled"],
  );
});

test("chat session follows the server projection without reviving historical native sessions", () => {
  const previous = task({
    operation_id: "previous",
    native_session_id: "old-session",
    current_chat_session_id: "old-session",
  });
  const wake = task({
    operation_id: "wake",
    created_at: "2026-07-28T00:01:00Z",
    native_session_id: "wake-session",
    current_chat_session_id: "server-session",
    request: { trigger: "watcher" },
  });
  assert.equal(resolvedChatSessionId([wake, previous]), "server-session");
  assert.equal(resolvedChatSessionId([previous, { ...wake, current_chat_session_id: null }]), null);
  assert.equal(resolvedChatSessionId([{ ...wake, current_chat_session_id: undefined }]), null);
});

test("a running turn the human did not type holds one progress line until it has output", () => {
  for (const trigger of ["watcher", "experiment_run"]) {
    const running = task({
      operation_id: `run-${trigger}`,
      status: "running",
      active: true,
      request: { trigger, message: "Automatic prompt", chat_id: "chat" },
    });
    assert.deepEqual(
      reconstructTaskTranscript([running]).map(({ role, running: holds }) => ({ role, holds })),
      [{ role: "agent", holds: true }],
    );
    const answered = withTaskAnswers({ ...running, result: { messages: ["Partial"] } });
    assert.equal(
      reconstructTaskTranscript([answered]).some((line) => line.running),
      false,
    );
  }
  const human = task({
    operation_id: "human",
    status: "running",
    active: true,
    request: { message: "Hi", chat_id: "chat" },
  });
  assert.equal(
    reconstructTaskTranscript([human]).some((line) => line.running),
    false,
  );
});

test("browser status stays on one turn line, including a turn with no answer", () => {
  const browser_status = { status: "lost", reason_code: "session_unreachable", detail: null };
  const message = (message_id, operation_id, role, extra = {}) => ({
    message_id,
    operation_id,
    role,
    text: "",
    browser_status,
    ...extra,
  });
  const lines = reconcileChatHistoryArtifacts(
    [
      message("human", "turn-1", "user"),
      message("steering", "turn-1", "user", { steering: { label: "delivered" } }),
      message("answer", "turn-1", "assistant"),
      message("answer-2", "turn-1", "assistant"),
      message("failed", "turn-2", "user"),
    ],
    [],
  );
  assert.deepEqual(
    lines.filter((line) => line.browserStatus).map((line) => line.lineId),
    ["message:answer", "message:failed"],
  );
  assert.equal(
    lines.find((line) => line.lineId === "message:answer").browserStatus,
    browser_status,
  );
});

test("a later artifact edit leaves Retry on the newest failed turn", () => {
  const turn = task({ operation_id: "turn", status: "failed" });
  const edit = task({ operation_id: "edit", kind: "artifact_edit" });
  const tasks = [task({ operation_id: "older" }), turn, edit];
  assert.equal(isNewestOfTurnClass(turn, tasks), true);
  assert.equal(isNewestOfTurnClass(edit, tasks), true);
  assert.equal(isNewestOfTurnClass(tasks[0], tasks), false);
});

test("a retry shows its turn's member message once, from the attempt that recorded it", () => {
  const prompt = { message: "Say hi", mode: "work" };
  const retry = task({
    operation_id: "third",
    status: "running",
    parent_operation_id: "second",
    created_at: "2026-07-28T00:02:00Z",
    request: prompt,
  });
  const recorded = chatMessageTranscriptLine({
    message_id: "m",
    operation_id: "first",
    role: "user",
    trigger: "human",
    text: "Say hi",
    timestamp: "2026-07-28T00:00:00Z",
  });
  const reconstructed = reconstructTaskTranscript([retry]);
  const parents = new Map([
    ["third", "second"],
    ["second", "first"],
  ]);
  assert.deepEqual(
    withoutRepeatedTurnPrompts([recorded, ...reconstructed], parents).map((line) => line.lineId),
    ["message:m"],
  );
  // With no earlier attempt shown, the continuation carries the message itself.
  assert.deepEqual(
    withoutRepeatedTurnPrompts(reconstructed, parents).map((line) => line.role),
    ["human"],
  );
});

test("a settled turn's answer shows from its task until the transcript carries it, as one row", () => {
  const done = task({
    operation_id: "op",
    request: { message: "Run it" },
    result: { messages: ["Loss fell."] },
  });
  const human = {
    message_id: "human",
    role: "user",
    operation_id: "op",
    text: "Run it",
    timestamp: done.created_at,
  };
  const answer = { ...human, message_id: "answer", role: "assistant", text: "Loss fell." };
  const pending = { clientId: "client", operationId: "op" };
  const sent = [
    { lineId: "pending:client", role: "human", text: "Run it", taskId: "client", timestamp: "" },
  ];
  const fromTask = reconcileChatHistoryArtifacts([human], [done]);
  const fromTranscript = reconcileChatHistoryArtifacts([human, answer], [done]);
  const running = reconstructTaskTranscript([{ ...done, request: {} }]);
  assert.deepEqual(
    fromTask.map((line) => line.text),
    fromTranscript.map((line) => line.text),
  );
  const keys = (lines) => [...transcriptRowKeys(lines, pending).values()];
  assert.deepEqual(keys(fromTask), keys(fromTranscript));
  assert.deepEqual(keys(sent), keys(reconstructTaskTranscript([done])).slice(0, 1));
  assert.equal(keys(running)[0], keys(fromTranscript)[1]);
});
