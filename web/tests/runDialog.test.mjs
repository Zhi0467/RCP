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
const { ResourceRuntime, runtime } = await server.ssrLoadModule(
  "/tests/fixtures/resourceRuntime.ts",
);
after(() => runtime.scheduler.stop());
// Components that read backend data need the shared refresh runtime.
const renderMarkup = (element) =>
  renderToStaticMarkup(React.createElement(ResourceRuntime, null, element));
const { RunDialog, agentSelectionChanged } = await server.ssrLoadModule(
  "/src/experiments/RunDialog.tsx",
);
const { AgentTaskInspector } = await server.ssrLoadModule("/src/agents/AgentTaskInspector.tsx");
const { ProposalJudgmentSection } = await server.ssrLoadModule("/src/graph/AttentionRail.tsx");
const { DetailDrawer } = await server.ssrLoadModule("/src/graph/DetailDrawer.tsx");
const { chosenWorktreeRepository } = await server.ssrLoadModule(
  "/src/chat/worktreeRepositories.ts",
);
const { shouldStartWindowDrag } = await server.ssrLoadModule("/src/ui/DraggableWindow.tsx");
const { AgentChatView } = await server.ssrLoadModule("/src/chat/AgentChatView.tsx");
const { providerPathPresentation } = await server.ssrLoadModule("/src/projects/providerPaths.ts");
const { ChatsWorkspace } = await server.ssrLoadModule("/src/chat/ChatsWorkspace.tsx");

after(() => server.close());

const project = {
  agent_profiles: {
    node_chat: {
      provider: "codex",
      model: "",
      reasoning: "medium",
      run_on: "local",
      permissions: {},
    },
    project_chat: {
      provider: "codex",
      model: "",
      reasoning: "medium",
      run_on: "local",
      permissions: {},
    },
    paper_coach: {
      provider: "codex",
      model: "",
      reasoning: "medium",
      run_on: "local",
      permissions: {},
    },
    orchestrator: {
      provider: "codex",
      model: "",
      reasoning: "medium",
      run_on: "local",
      permissions: {},
    },
  },
  provider_readiness: {
    local: {
      codex: {
        provider: "codex",
        label: "Codex",
        installed: true,
        authenticated: true,
        models: [],
      },
    },
  },
  repositories: [{ alias: "repo", machine: "local", path: "/repo" }],
  project_truth_scope: ["repo"],
  state_repository: "repo",
  machines: [{ alias: "local", host: null }],
  id: "project",
  name: "Project",
};

test("a closed run dialog renders nothing", () => {
  const html = renderMarkup(
    React.createElement(RunDialog, {
      open: false,
      kind: "node_chat",
      project,
      initialConfig: { provider: "codex", model: "", reasoning: "medium", run_on: "local" },
      busy: false,
      onClose() {},
      onRun() {},
    }),
  );

  assert.equal(html, "");
});

test("experiment detail hides attempt history, shows the exact gate, and keeps Ask available", () => {
  const node = {
    id: "experiment/demo",
    type: "experiment",
    title: "Demo run",
    standing: "asserted",
    created_rev: 1,
    updated_rev: 1,
    source_refs: [],
    extension_fields: {},
    objective: "Test the mechanism",
    invocation_ceiling: 7,
    attempts: [
      {
        id: "attempt-1",
        sequence: 1,
        purpose: "Train the ablation",
        attempt_kind: "external_run",
        decision_bundle: [
          { decision_id: "decision/resource", decision_revision: 3, selected_option: "4xA100" },
        ],
        status: "running",
        job_refs: ["4471"],
      },
    ],
  };
  const previousWindow = globalThis.window;
  globalThis.window = { innerWidth: 1440, innerHeight: 900 };
  let html;
  try {
    html = renderMarkup(
      React.createElement(DetailDrawer, {
        node,
        edges: [],
        allNodes: { [node.id]: node },
        glossary: {},
        beliefTransitions: [],
        validationMessages: [],
        ontology: { types: [], fields: [], relations: [] },
        experimentControl: {
          ready: false,
          reasons: [
            "Decision decision/data is still open.",
            "An experiment loop is already active.",
          ],
          invocations_used: 2,
          invocation_ceiling: 3,
          invocations_remaining: 1,
          episode_id: "episode-1",
          paused: false,
          active: true,
          governing_decisions: [],
          decision_drift: [
            {
              decision_id: "decision/resource",
              pinned_option: "4xA100",
              pinned_revision: 3,
              current_option: "8xA100",
              current_status: "decided",
              proposed: false,
            },
          ],
        },
        onClose() {},
        onBeginEdit() {},
        onStanding() {},
        onStage() {},
        onRunExperiment() {},
        onOpenChat() {},
        onExploreRelations() {},
        onSelectNode() {},
      }),
    );
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }

  assert.match(html, /2 \/ 3/);

  assert.match(html, /<strong>7<\/strong>/);

  assert.match(html, /decision\/resource moved to 8xA100 after this episode was pinned to 4xA100/);
  assert.match(html, /Decision decision\/data is still open\./);
  assert.match(html, /<button[^>]*disabled=""/);
  // Semantic attempt history belongs in Runs detail, not the node drawer.
  assert.doesNotMatch(html, /Train the ablation/);
});

test("a never-run Experiment shows only its next episode limit", () => {
  const node = {
    id: "experiment/new",
    type: "experiment",
    title: "New experiment",
    standing: "asserted",
    created_rev: 1,
    updated_rev: 1,
    source_refs: [],
    extension_fields: {},
    objective: "Test the mechanism",
    invocation_ceiling: 6,
    attempts: [],
  };
  const previousWindow = globalThis.window;
  globalThis.window = { innerWidth: 1440, innerHeight: 900 };
  const render = (extra = {}) =>
    renderMarkup(
      React.createElement(DetailDrawer, {
        ...extra,
        node,
        edges: [],
        allNodes: { [node.id]: node },
        glossaryIndex: { entriesByInitial: new Map() },
        beliefTransitions: [],
        validationMessages: [],
        ontology: { types: [], fields: [], relations: [] },
        experimentControl: {
          ready: true,
          can_start: true,
          reasons: [],
          invocations_used: 0,
          invocation_ceiling: 6,
          invocations_remaining: 6,
          episode_id: null,
          paused: false,
          active: false,
          governing_decisions: [],
          decision_drift: [],
        },
        onClose() {},
        onBeginEdit() {},
        onStanding() {},
        onStage() {},
        onRunExperiment() {},
        onOpenChat() {},
        onExploreRelations() {},
        onSelectNode() {},
      }),
    );
  let html;
  let loading;
  let unavailable;
  let partial;
  try {
    html = render();
    loading = render({ projectId: "project-one", experimentEntriesStatus: "loading" });
    unavailable = render({ projectId: "project-one", experimentEntriesStatus: "unavailable" });
    partial = render({
      projectId: "project-one",
      experimentEntriesStatus: "loaded",
      experimentUnavailableLoops: [
        {
          project_id: "project-one",
          project_name: "Project one",
          graph_target: { kind: "branch", branch_id: "branch-unavailable" },
          control_node_id: node.id,
          episode_id: "episode-unavailable",
          detail: "Branch unavailable",
        },
      ],
    });
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }

  assert.doesNotMatch(html, /0 \/ 6/);
  assert.match(html, /<strong>6<\/strong>/);
  const startButton = html.match(
    /<button[^>]*class="[^"]*\bexperiment-run-button\b[^"]*"[^>]*>/,
  )?.[0];
  assert.ok(startButton);
  assert.doesNotMatch(startButton, /\bdisabled(?:=|\s|>)/);
  // Run waits until the live-loop inventory is known, so overlap is shown before submit.
  const waiting = loading.match(
    /<button[^>]*class="[^"]*\bexperiment-run-button\b[^"]*"[^>]*>/,
  )?.[0];
  assert.match(waiting, /\bdisabled(?:=|\s|>)/);
  assert.match(loading, /class="experiment-control[^"]*" aria-busy="true"/);
  // A failed inventory leaves overlap unknown but never holds Run.
  const offered = unavailable.match(
    /<button[^>]*class="[^"]*\bexperiment-run-button\b[^"]*"[^>]*>/,
  )?.[0];
  assert.doesNotMatch(offered, /\bdisabled(?:=|\s|>)/);
  assert.match(unavailable, /class="experiment-overlap-unavailable" role="status"/);
  const partialRun = partial.match(
    /<button[^>]*class="[^"]*\bexperiment-run-button\b[^"]*"[^>]*>/,
  )?.[0];
  assert.ok(partialRun);
  assert.doesNotMatch(partialRun, /\bdisabled(?:=|\s|>)/);
  assert.match(partial, /class="experiment-overlap-partial" role="status"/);
});

test("an invocation-limited episode offers a new episode for its pending watcher", () => {
  const node = {
    id: "experiment/paused",
    type: "experiment",
    title: "Paused run",
    standing: "asserted",
    created_rev: 1,
    updated_rev: 1,
    source_refs: [],
    extension_fields: {},
    objective: "Test the mechanism",
    invocation_ceiling: 3,
    attempts: [
      {
        id: "attempt-open",
        sequence: 1,
        purpose: "Interpret the pending run",
        attempt_kind: "external_run",
        decision_bundle: [],
        status: "running",
        job_refs: ["job-1"],
      },
    ],
  };
  const previousWindow = globalThis.window;
  globalThis.window = { innerWidth: 1440, innerHeight: 900 };
  let html;
  try {
    const props = {
      node,
      edges: [],
      allNodes: { [node.id]: node },
      glossary: {},
      beliefTransitions: [],
      validationMessages: [],
      ontology: { types: [], fields: [], relations: [] },
      experimentControl: {
        ready: true,
        reasons: [],
        invocations_used: 3,
        invocation_ceiling: 3,
        invocations_remaining: 0,
        episode_id: "episode-1",
        paused: true,
        active: false,
        governing_decisions: [],
        decision_drift: [],
      },
      onClose() {},
      onBeginEdit() {},
      onStanding() {},
      onStage() {},
      onRunExperiment() {},
      onOpenChat() {},
      onExploreRelations() {},
      onSelectNode() {},
    };
    html = renderMarkup(React.createElement(DetailDrawer, props));
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }

  assert.doesNotMatch(html, /Interpret the pending run/);
  assert.match(html, /<button/);
  assert.doesNotMatch(html, /class="button primary" disabled=""/);
});

test("the node card shows a failed turn's Runs state and controls", () => {
  const node = {
    id: "experiment/failed",
    type: "experiment",
    title: "Failed turn",
    standing: "asserted",
    created_rev: 1,
    updated_rev: 1,
    source_refs: [],
    extension_fields: {},
    objective: "Test the mechanism",
    invocation_ceiling: 3,
  };
  const task = { operation_id: "turn-1", project_id: "project", episode_id: "episode-1" };
  const action = (kind, fields = {}) => ({
    kind,
    episode_id: "episode-1",
    operation_id: null,
    report_episode_id: null,
    node_id: null,
    ...fields,
  });
  const presentation = {
    phase: "needs_action",
    title: "Failed turn",
    label: "Needs action",
    state_line: "Needs action · 1 / 3 turns",
    tone: "actionable",
    section: "needs_you",
    needs_you: true,
    recommendation: "retry",
    actions: [action("retry", { operation_id: "turn-1" }), action("stop")],
  };
  const previousWindow = globalThis.window;
  globalThis.window = { innerWidth: 1440, innerHeight: 900 };
  let html;
  try {
    html = renderMarkup(
      React.createElement(DetailDrawer, {
        node,
        edges: [],
        allNodes: { [node.id]: node },
        glossary: {},
        beliefTransitions: [],
        validationMessages: [],
        ontology: { types: [], fields: [], relations: [] },
        experimentControl: {
          ready: false,
          reasons: [],
          invocations_used: 1,
          invocation_ceiling: 3,
          invocations_remaining: 2,
          episode_id: "episode-1",
          episode: { episode_id: "episode-1", project_id: "project", tasks: [task] },
          presentation,
          active: true,
          paused: false,
          can_switch_provider: true,
          governing_decisions: [],
          decision_drift: [],
        },
        experimentTask: task,
        onClose() {},
        onBeginEdit() {},
        onStanding() {},
        onStage() {},
        onRunExperiment() {},
        onOperateExperimentTask: async () => {},
        onSwitchExperimentProvider() {},
        onStopExperiment: async () => {},
        onOpenChat() {},
        onSelectNode() {},
      }),
    );
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }

  assert.match(html, /class="status-pill task-state actionable"/);
  assert.match(html, /experiment-recovery-button/);
  assert.match(html, /experiment-stop-loop/);
});

test("node standing presents Contest and Agree as independent three-state toggles", () => {
  const baseNode = {
    id: "hyp/demo",
    type: "hypothesis",
    title: "Demo hypothesis",
    created_rev: 1,
    updated_rev: 1,
    source_refs: [],
    extension_fields: {},
  };
  const renderNode = (standing, props = {}) =>
    renderMarkup(
      React.createElement(DetailDrawer, {
        node: { ...baseNode, standing },
        edges: [],
        allNodes: { [baseNode.id]: { ...baseNode, standing } },
        glossary: {},
        beliefTransitions: [],
        validationMessages: [],
        ontology: { types: [], fields: [], relations: [] },
        onClose() {},
        onDock() {},
        onBeginEdit() {},
        onStanding() {},
        onStage() {},
        onOpenChat() {},
        onExploreRelations() {},
        onSelectNode() {},
        ...props,
      }),
    );

  const previousWindow = globalThis.window;
  globalThis.window = { innerWidth: 1440, innerHeight: 900 };
  try {
    const asserted = renderNode("asserted");
    assert.match(asserted, /data-text-selectable="true"/);
    assert.match(
      asserted,
      /class="button judgment node-standing-toggle contest"[^>]*aria-pressed="false"/,
    );
    assert.match(
      asserted,
      /class="button judgment node-standing-toggle agree"[^>]*aria-pressed="false"/,
    );

    const accepted = renderNode("accepted");
    assert.match(
      accepted,
      /class="button judgment node-standing-toggle contest"[^>]*aria-pressed="false"/,
    );
    assert.match(
      accepted,
      /class="button judgment node-standing-toggle agree selected agree"[^>]*aria-pressed="true"/,
    );

    const stagedAccepted = renderNode("accepted", { canonicalStanding: "asserted" });

    const contested = renderNode("contested");
    assert.match(
      contested,
      /class="button judgment node-standing-toggle contest selected disagree"[^>]*aria-pressed="true"/,
    );
    assert.match(
      contested,
      /class="button judgment node-standing-toggle agree"[^>]*aria-pressed="false"/,
    );
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test("proposal decisions present Reject and Approve as independent three-state toggles", () => {
  const proposal = {
    id: "prop/example",
    title: "Choose the next experiment",
    base_rev: 4,
    card: {
      situation_cold: "Two experiment paths remain plausible.",
      why_human_now: "The next run depends on this choice.",
      consequences: "One path becomes the active plan.",
      decision_needed: "Approve or reject the proposed path.",
    },
  };
  const renderProposal = (decision) =>
    renderMarkup(
      React.createElement(ProposalJudgmentSection, {
        proposals: [proposal],
        graph: { proposals: { [proposal.id]: proposal } },
        proposalActions: { [proposal.id]: [{ text: proposal.card.decision_needed }] },
        draft: decision ? { proposals: { [proposal.id]: { decision } } } : null,
        onDecision() {},
      }),
    );

  const undecided = renderProposal(null);
  assert.match(
    undecided,
    /class="button judgment proposal-decision-toggle reject"[^>]*aria-pressed="false"/,
  );
  assert.match(
    undecided,
    /class="button judgment proposal-decision-toggle approve"[^>]*aria-pressed="false"/,
  );

  const approved = renderProposal("approved");
  assert.match(
    approved,
    /class="button judgment proposal-decision-toggle reject"[^>]*aria-pressed="false"/,
  );
  assert.match(
    approved,
    /class="button judgment proposal-decision-toggle approve selected agree"[^>]*aria-pressed="true"/,
  );

  const rejected = renderProposal("rejected");
  assert.match(
    rejected,
    /class="button judgment proposal-decision-toggle reject selected disagree"[^>]*aria-pressed="true"/,
  );
  assert.match(
    rejected,
    /class="button judgment proposal-decision-toggle approve"[^>]*aria-pressed="false"/,
  );
});

test("node removal is separate, guarded by canonical truth and active loops, and remains visible", () => {
  const node = {
    id: "hyp/remove",
    type: "hypothesis",
    title: "Remove this hypothesis",
    standing: "contested",
    created_rev: 1,
    updated_rev: 1,
    source_refs: [],
    extension_fields: {},
  };
  const renderNode = (props = {}) =>
    renderMarkup(
      React.createElement(DetailDrawer, {
        node,
        edges: [{ id: "edge/1", source: node.id, target: "hyp/other" }],
        allNodes: { [node.id]: node },
        glossary: {},
        beliefTransitions: [],
        validationMessages: [],
        ontology: { types: [], fields: [], relations: [] },
        onClose() {},
        onDock() {},
        onBeginEdit() {},
        onStanding() {},
        onStage() {},
        onRemove() {},
        onUndoRemoval() {},
        onOpenChat() {},
        onExploreRelations() {},
        onSelectNode() {},
        ...props,
      }),
    );

  const previousWindow = globalThis.window;
  globalThis.window = { innerWidth: 1440, innerHeight: 900 };
  try {
    const removable = renderNode();

    assert.match(removable, /class="node-removal-confirmation" role="alert" hidden=""/);
    assert.match(removable, /<strong>“Remove this hypothesis”<\/strong>/);

    assert.match(removable, /class="node-removal-action"><button/);
    assert.equal(
      (
        removable
          .match(/class="node-removal-confirmation"[^]*?<\/div><\/div>/)?.[0]
          .match(/<button/g) ?? []
      ).length,
      2,
    );
    const accepted = renderNode({ canonicalStanding: "accepted" });

    assert.match(accepted, /class="node-removal-action"><button[^>]*disabled=""/);
    const active = renderNode({ experimentControl: { active: true } });
    assert.match(active, /class="node-removal-action"><button[^>]*disabled=""/);

    const staged = renderNode({ stagedForRemoval: true });

    assert.match(staged, /aria-pressed="true" disabled=""/);
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test("selectable node banner text never starts floating-window drag", () => {
  const target = (...matches) => ({
    closest(selector) {
      return matches.includes(selector) ? {} : null;
    },
  });

  assert.equal(shouldStartWindowDrag(target("[data-drag-handle]")), true);
  assert.equal(
    shouldStartWindowDrag(target("[data-drag-handle]", "[data-text-selectable]")),
    false,
  );
  assert.equal(
    shouldStartWindowDrag(target("[data-drag-handle]", "button, input, select, textarea, a")),
    false,
  );
});

test("conversation watcher status and wake attribution stay operational", () => {
  const watcher = {
    watcher_id: "watcher-1",
    chat_id: "chat",
    status: "degraded",
    check_command: "check job",
    cwd: "/tmp",
    log_path: "/tmp/train.log",
    last_checked_at: "2026-08-01T04:00:00Z",
    last_error: "SSH exited 255",
  };
  const props = {
    project,
    node: null,
    tasks: [],
    activeTask: null,
    historyMessages: [
      {
        message_id: "message-1",
        operation_id: "wake-1",
        role: "assistant",
        text: "The watched work finished.",
        timestamp: "2026-08-01T04:01:00Z",
        native_session_id: null,
        provider: "codex",
        model: null,
        reasoning: null,
        execution_machine: "local",
        applied_revision: null,
        mode: "work",
        graph_update: null,
        trigger: "watcher",
      },
    ],
    chatId: "chat",
    graphTarget: { kind: "main" },
    onStartTask() {},
    onInspectTask() {},
    onOpenInbox() {},
    onRepairGraphUpdate() {},
    onStopWatcher() {},
    onClose() {},
  };
  const html = renderMarkup(
    React.createElement(AgentChatView, {
      ...props,
      watchers: [
        { ...watcher, continuation: { patch_kind: "work" } },
        {
          ...watcher,
          watcher_id: "watcher-stopped",
          status: "stopped",
          continuation: { patch_kind: "work" },
        },
      ],
    }),
  );
  const experimentHtml = renderMarkup(
    React.createElement(AgentChatView, {
      ...props,
      watchers: [{ ...watcher, continuation: { patch_kind: "experiment_loop" } }],
    }),
  );
  // The watcher list is disclosed by the count control, so it is absent until opened.
  assert.match(html, /class="chat-watcher-count"[^>]*aria-expanded="false"/);

  assert.doesNotMatch(html, /train\.log/);
  assert.doesNotMatch(html, /SSH exited 255/);
  assert.doesNotMatch(html, /chat-watchers/);
  assert.equal(html.match(/chat-watcher-count/g).length, 1);
  assert.equal(experimentHtml.match(/chat-watcher-count/g).length, 1);
  assert.match(html, /chat-turn-trigger watcher/);
  assert.doesNotMatch(html, /agent-chat-view-line human/);
});

test("a new Experiment chat sees the node loop and only its own generic watcher", () => {
  const node = {
    id: "experiment/shared-loop",
    type: "experiment",
    title: "Shared loop",
    standing: "asserted",
    created_rev: 1,
    updated_rev: 1,
    source_refs: [],
    extension_fields: {},
  };
  const watcher = {
    watcher_id: "loop-active",
    chat_id: "creator-chat",
    status: "active",
    check_command: "check job",
    cwd: "/tmp",
    log_path: "/tmp/loop-active.log",
    last_checked_at: null,
    last_error: null,
    continuation: {
      patch_kind: "experiment_loop",
      control_node_id: node.id,
    },
  };
  const props = {
    project,
    node,
    tasks: [],
    historyMessages: [],
    chatId: "new-session-chat",
    graphTarget: { kind: "main" },
    onStartTask() {},
    onInspectTask() {},
    onOpenInbox() {},
    onRepairGraphUpdate() {},
    onStopWatcher() {},
    onNewSession() {},
    onClose() {},
    onResumeTask() {},
    onRetryTask() {},
  };
  const html = renderMarkup(
    React.createElement(AgentChatView, {
      ...props,
      watchers: [
        watcher,
        { ...watcher, watcher_id: "loop-degraded", status: "degraded" },
        { ...watcher, watcher_id: "loop-stopped", status: "stopped" },
        { ...watcher, watcher_id: "loop-completed", status: "completed" },
        {
          ...watcher,
          watcher_id: "other-node-loop",
          continuation: {
            patch_kind: "experiment_loop",
            control_node_id: "experiment/other",
          },
        },
        {
          ...watcher,
          watcher_id: "self-wake",
          chat_id: "new-session-chat",
          continuation: { patch_kind: "work", control_node_id: null },
        },
        {
          ...watcher,
          watcher_id: "other-chat-self-wake",
          continuation: { patch_kind: "work", control_node_id: null },
        },
      ],
    }),
  );
  const projectChatHtml = renderMarkup(
    React.createElement(AgentChatView, {
      ...props,
      node: null,
      watchers: [watcher],
    }),
  );

  // Active, degraded, and the chat's own watcher; ended loop watchers stay in Runs.
  assert.match(html, /<svg[^>]*>.*<\/svg> 3<\/button>/s);
  assert.doesNotMatch(projectChatHtml, /chat-watcher-count/);
});

test("long human chat messages render a bounded preview control", () => {
  const longMessage = "Please compare each of these constraints carefully. ".repeat(8);
  const html = renderMarkup(
    React.createElement(AgentChatView, {
      project,
      node: null,
      tasks: [],
      activeTask: null,
      historyMessages: [
        {
          message_id: "message-human-long",
          operation_id: "task-human-long",
          role: "user",
          text: longMessage,
          timestamp: "2026-08-01T04:00:00Z",
          native_session_id: null,
          provider: null,
          model: null,
          reasoning: null,
          execution_machine: null,
          applied_revision: null,
          mode: "discuss",
          graph_update: null,
          trigger: "human",
        },
        {
          message_id: "message-agent-long",
          operation_id: "task-agent-long",
          role: "assistant",
          text: longMessage,
          timestamp: "2026-08-01T04:01:00Z",
          native_session_id: null,
          provider: "codex",
          model: null,
          reasoning: null,
          execution_machine: "local",
          applied_revision: null,
          mode: "discuss",
          graph_update: null,
          trigger: "human",
        },
      ],
      chatId: "chat-long-message",
      graphTarget: { kind: "main" },
      onStartTask() {},
      onInspectTask() {},
      onOpenInbox() {},
      onRepairGraphUpdate() {},
      onClose() {},
    }),
  );

  assert.match(html, /chat-human-message collapsed/);
  assert.match(html, /class="chat-message-toggle"[^>]*aria-expanded="false"/);
  assert.match(html, /chat-markdown/);
  assert.equal(html.match(/chat-human-message collapsed/g)?.length, 1);
});

test("a running chat turn streams its messages and current step in its own agent row", () => {
  const now = "2026-09-02T16:00:00Z";
  const activeTask = {
    operation_id: "task-active-chat",
    project_id: project.id,
    kind: "project_chat",
    status: "running",
    request: {
      message: "Inspect the current evidence.",
      chat_id: "chat-active",
      mode: "discuss",
      trigger: "human",
    },
    created_at: now,
    updated_at: now,
    status_message: "Reading the project graph.",
    attempt: 1,
    runtime_id: "local",
    runtime_label: "Local",
    history_only: false,
    graph_target: { kind: "main", branch_id: null },
    estimate_seconds: 60,
    estimate_samples: 0,
    phase: "agent",
    elapsed_seconds: 10,
    progress: 0.2,
    can_pause: true,
    can_resume: false,
    can_retry: false,
    active: true,
    queued: false,
    pausing: false,
    awaiting_human: false,
    paused: false,
    failed: false,
    settled: false,
    finished: false,
    status_label: "Running",
    agent_status: {
      messages: [{ text: "Found a problem: 992 turns failed. Checking why.", at: now }],
    },
  };
  const html = renderMarkup(
    React.createElement(AgentChatView, {
      project,
      node: null,
      tasks: [activeTask],
      activeTask,
      historyMessages: [],
      chatId: "chat-active",
      graphTarget: { kind: "main" },
      onStartTask() {},
      onInspectTask() {},
      onOpenInbox() {},
      onRepairGraphUpdate() {},
      onClose() {},
    }),
  );

  const agentRow = html.slice(html.indexOf('class="agent-chat-view-line agent"'));
  assert.ok(html.indexOf("Inspect the current evidence.") < html.indexOf(agentRow));
  assert.match(agentRow, /class="chat-progress live"/);
  assert.match(agentRow, /Found a problem: 992 turns failed\. Checking why\./);
  assert.match(agentRow, /class="agent-turn-live"[^]*Reading the project graph\./);
  assert.match(
    agentRow,
    /<span class="chat-task-live" role="status" aria-live="polite" aria-atomic="true">/,
  );
  assert.doesNotMatch(html, /<details/);
  assert.doesNotMatch(html, /role="progressbar"/);
});

test("a running watcher wake or episode turn shows its live row before any answer", () => {
  const now = "2026-09-02T16:00:00Z";
  for (const trigger of ["watcher", "experiment_run"]) {
    const running = {
      operation_id: `task-${trigger}`,
      project_id: project.id,
      kind: "project_chat",
      status: "running",
      request: { message: "Automatic prompt", chat_id: "chat-auto", mode: "work", trigger },
      created_at: now,
      updated_at: now,
      status_message: "Reading the job output.",
      attempt: 1,
      runtime_id: "local",
      runtime_label: "Local",
      history_only: false,
      graph_target: { kind: "main", branch_id: null },
      estimate_seconds: 60,
      estimate_samples: 0,
      phase: "agent",
      elapsed_seconds: 10,
      progress: 0.2,
      can_pause: false,
      can_resume: false,
      can_retry: false,
      active: true,
      queued: false,
      pausing: false,
      awaiting_human: false,
      paused: false,
      failed: false,
      settled: false,
      finished: false,
      status_label: "Running",
    };
    const html = renderMarkup(
      React.createElement(AgentChatView, {
        project,
        node: null,
        tasks: [running],
        activeTask: running,
        historyMessages: [],
        chatId: "chat-auto",
        graphTarget: { kind: "main" },
        onStartTask() {},
        onInspectTask() {},
        onOpenInbox() {},
        onRepairGraphUpdate() {},
        onClose() {},
      }),
    );
    assert.equal(html.split('class="agent-turn-live"').length - 1, 1, trigger);
    assert.match(html, /Reading the job output\./);
    // The automatic prompt is not shown as if the human had typed it.
    assert.doesNotMatch(html, /Automatic prompt/);
    assert.equal(html.includes('class="chat-turn-trigger watcher"'), trigger === "watcher");
  }
});

test("Experiment provider switch exposes provider controls and no machine choice", () => {
  const html = renderMarkup(
    React.createElement(RunDialog, {
      open: true,
      kind: "node_chat",
      project,
      initialConfig: {
        provider: "codex",
        model: "",
        reasoning: "medium",
        run_on: "local",
      },
      busy: false,
      onClose() {},
      onRun() {},
    }),
  );

  assert.doesNotMatch(html, /<option value="local"/);
  assert.match(html, /<button class="button primary" disabled=""/);
});

test("every switch dialog holds its submit until the binding actually changes", () => {
  // Every kind gets here through a switch control, where an unchanged selection
  // is a no-op.
  const initialConfig = { provider: "codex", model: "", reasoning: "medium", run_on: "local" };
  const render = (kind, config) =>
    renderMarkup(
      React.createElement(RunDialog, {
        open: true,
        kind,
        project,
        initialConfig: config ?? initialConfig,
        busy: false,
        onClose() {},
        onRun() {},
      }),
    );

  for (const kind of ["orchestrator", "node_chat", "project_chat", "paper_coach"]) {
    const html = render(kind);
    assert.match(html, /<button class="button primary" disabled=""/);
  }
});

test("Experiment provider switch requires an agent selection change and ignores run_on", () => {
  const initial = {
    provider: "codex",
    model: "gpt-5.6",
    reasoning: "high",
    run_on: "cluster",
  };

  assert.equal(agentSelectionChanged({ ...initial, run_on: "local" }, initial), false);
  assert.equal(agentSelectionChanged({ ...initial, provider: "claude" }, initial), true);
  assert.equal(agentSelectionChanged({ ...initial, model: "gpt-5.6-mini" }, initial), true);
  assert.equal(agentSelectionChanged({ ...initial, reasoning: "medium" }, initial), true);
});

test("task inspector names every provider launch by its continuation cause", () => {
  const now = new Date().toISOString();
  const promptReceipt = (receipt_id, continuation_cause) => ({
    receipt_id,
    operation_id: "task-1",
    created_at: now,
    tier: "diagnostic",
    category: "agent_prompt",
    payload: { prompt: "Open the contract.\n", continuation_cause, line_count: 1 },
  });
  const task = {
    operation_id: "task-1",
    project_id: "project-1",
    kind: "seed",
    status: "running",
    request: {
      provider: "codex",
      run_on: "local",
      resolved_provider_skills: [
        {
          provider: "codex",
          machine: "local",
          provider_version: "0.146.1",
          inventory_hash: "inventory-hash",
          name: "frontend-design:frontend-design",
          label: "Frontend design",
          description: "Shape a distinctive interface.",
          stale: true,
        },
      ],
    },
    created_at: now,
    updated_at: now,
    status_message: "Correcting the graph update.",
    attempt: 1,
    estimate_seconds: 60,
    estimate_samples: 0,
    phase: "agent",
    elapsed_seconds: 10,
    progress: 0.2,
    can_pause: true,
    can_resume: false,
    can_retry: false,
    debug_receipts: [
      promptReceipt(1, "fresh"),
      promptReceipt(2, "correction"),
      promptReceipt(3, "resume"),
      promptReceipt(4, "handoff"),
    ],
    contracts: [
      {
        operation_id: "task-1",
        role: "base",
        created_at: now,
        sha256: "contract-digest",
        content: "# RCP seed task contract\n\nInstruction and trust boundary.",
      },
    ],
    events: [],
  };
  const html = renderMarkup(
    React.createElement(AgentTaskInspector, {
      tasks: [task],
      task,
      loading: false,
      actionBusy: false,
      onSelect() {},
      onPause() {},
      onResume() {},
      onRetry() {},
      onClose() {},
    }),
  );

  assert.match(html, /contract-digest/);
  assert.match(html, /# RCP seed task contract/);

  assert.match(html, /frontend-design:frontend-design/);
  assert.match(html, /0\.146\.1/);
});

test("provider path state distinguishes a stale recorded executable", () => {
  assert.deepEqual(
    providerPathPresentation({ path_state: "missing" }, "/old/codex", "/old/codex").kind,
    "error",
  );
  assert.deepEqual(
    providerPathPresentation({ path_state: "resolved" }, "/new/codex", "/old/codex").kind,
    "pending",
  );
  assert.deepEqual(
    providerPathPresentation({ path_state: "denied" }, "/protected/codex", "/protected/codex").kind,
    "error",
  );
  assert.equal(
    providerPathPresentation({ path_state: "unconfigured", installed: false }, "", "").kind,
    "absent",
  );
});

test("a failed automatic CLI update shows on a usable provider", () => {
  const state = providerPathPresentation(
    { path_state: "resolved", update_warning: "the updater exited 1" },
    "/home/rcp/.local/bin/codex",
    "/home/rcp/.local/bin/codex",
  );
  assert.equal(state.kind, "warning");
  assert.equal(state.note, "the updater exited 1");
  assert.equal(
    providerPathPresentation({ path_state: "resolved" }, "/bin/codex", "/bin/codex").kind,
    "ready",
  );
});

const orchestratorOnClaude = {
  ...project,
  agent_profiles: {
    ...project.agent_profiles,
    orchestrator: { ...project.agent_profiles.orchestrator, provider: "claude" },
  },
  provider_readiness: {
    local: {
      ...project.provider_readiness.local,
      claude: {
        provider: "claude",
        label: "Claude",
        installed: true,
        authenticated: true,
        models: [],
      },
    },
  },
};

test("an isolated closed experiment stays disabled with its server reason", () => {
  const node = {
    id: "experiment/closed",
    type: "experiment",
    title: "Closed",
    status: "completed",
    standing: "asserted",
    source_refs: [],
    extension_fields: {},
    attempts: [],
    invocation_ceiling: 3,
  };
  const previousWindow = globalThis.window;
  globalThis.window = { innerWidth: 1440, innerHeight: 900 };
  try {
    const html = renderMarkup(
      React.createElement(DetailDrawer, {
        node,
        edges: [],
        allNodes: { [node.id]: node },
        glossaryIndex: { entriesByInitial: new Map() },
        beliefTransitions: [],
        validationMessages: [],
        ontology: { types: [], fields: [], relations: [] },
        graphTarget: { kind: "main", branch_id: null },
        inheritedIsolation: { graph_isolation: true, code_worktree: false },
        experimentControl: {
          can_start: false,
          node_closed: true,
          graph_reasons: [],
          reasons: ["source-loop-active-code", "closed-status-code"],
          isolated_start_reasons: ["closed-status-code"],
          invocations_used: 0,
          invocation_ceiling: 3,
          invocations_remaining: 3,
          governing_decisions: [],
          decision_drift: [],
        },
        onRunExperiment() {},
      }),
    );
    assert.match(html, /class="[^"]*experiment-run-button[^"]*"[^>]*disabled=""/);
    const requirements = html.match(/<ul class="experiment-gate-reasons"[^>]*>(.*?)<\/ul>/s)?.[1];
    assert.ok(requirements);
    assert.deepEqual(
      [...requirements.matchAll(/<li>(.*?)<\/li>/g)].map((match) => match[1]),
      ["closed-status-code"],
    );
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test("isolation choices live in the agent picker, not beside it", () => {
  const node = {
    id: "experiment/toggles",
    type: "experiment",
    title: "Toggles",
    status: "planned",
    standing: "asserted",
    source_refs: [],
    extension_fields: {},
    attempts: [],
    invocation_ceiling: 3,
  };
  const toggles = (graphTarget, inheritedIsolation) => {
    const html = renderMarkup(
      React.createElement(DetailDrawer, {
        node,
        edges: [],
        allNodes: { [node.id]: node },
        glossaryIndex: { entriesByInitial: new Map() },
        beliefTransitions: [],
        validationMessages: [],
        ontology: { types: [], fields: [], relations: [] },
        graphTarget,
        inheritedIsolation,
        experimentControl: {
          can_start: true,
          graph_reasons: [],
          reasons: [],
          isolated_start_reasons: [],
          invocations_used: 0,
          invocation_ceiling: 3,
          invocations_remaining: 3,
          governing_decisions: [],
          decision_drift: [],
        },
        onRunExperiment() {},
      }),
    );
    // The folded picker holds On a new branch and Code worktree, so no checkbox shows.
    return (html.match(/type="checkbox"/g) ?? []).length;
  };
  const previousWindow = globalThis.window;
  globalThis.window = { innerWidth: 1440, innerHeight: 900 };
  try {
    assert.equal(toggles({ kind: "main" }, null), 0);
    assert.equal(
      toggles(
        { kind: "branch", branch_id: "branch-1" },
        { graph_isolation: true, code_worktree: false },
      ),
      0,
    );
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test("an inherited worktree keeps its owner's repository over any pick", () => {
  assert.equal(chosenWorktreeRepository(["repo-a", "repo-b"], "repo-a", "repo-b"), "repo-b");
  assert.equal(chosenWorktreeRepository(["repo-a", "repo-b"], "repo-b", null), "repo-b");
  assert.equal(chosenWorktreeRepository(["repo-a", "repo-b"], "gone", null), "repo-a");
});

test("Run presents other-target live episodes before submission without disabling admission", () => {
  const node = {
    id: "experiment/shared",
    type: "experiment",
    title: "Shared",
    status: "planned",
    standing: "asserted",
    source_refs: [],
    extension_fields: {},
    attempts: [],
    invocation_ceiling: 3,
  };
  const main = { kind: "main" };
  const branch = { kind: "branch", branch_id: "sibling" };
  const previousWindow = globalThis.window;
  globalThis.window = { innerWidth: 1440, innerHeight: 900 };
  try {
    const html = renderMarkup(
      React.createElement(DetailDrawer, {
        node,
        projectId: "project-one",
        graphTarget: main,
        edges: [],
        allNodes: { [node.id]: node },
        glossaryIndex: { entriesByInitial: new Map() },
        beliefTransitions: [],
        validationMessages: [],
        ontology: { types: [], fields: [], relations: [] },
        experimentControl: { can_start: true, reasons: [], decision_drift: [] },
        experimentEntries: [
          {
            project_id: "project-one",
            node,
            graph_target: branch,
            control: { live: true },
            episode: {
              episode_id: "sibling-episode",
              started_by: {
                kind: "human",
                human: { user_id: "private-user-id", display_name: null },
              },
              checkout: { kind: "shared", execution_host: "local", repository_paths: ["/repo"] },
            },
          },
        ],
        onRunExperiment() {
          assert.fail("render must not submit");
        },
      }),
    );
    assert.match(html, /data-overlap-episode-id="sibling-episode"/);
    const runButton = html.match(/<button[^>]*class="[^"]*experiment-run-button[^"]*"[^>]*>/)?.[0];
    assert.ok(runButton);
    assert.ok(!runButton.includes("disabled"));
    assert.ok(!html.includes("private-user-id"));
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test("A locked Auto-research child keeps its transcript and Runs route without a composer", () => {
  const graphTarget = { kind: "branch", branch_id: "child-branch" };
  const conversation = {
    chatId: "child-worker",
    kind: "project_chat",
    nodeId: null,
    title: "Child",
    tasks: [],
    updatedAt: "",
    graphTarget,
    conversationKind: "auto_research_child",
    orchestratorEpisodeId: "parent-run",
    // While its lineage runs, the backend refuses a human turn on the child.
    humanTurnRefusal: { code: "auto_research_child_read_only", detail: "Locked" },
  };
  const common = {
    project: { ...project, id: "project" },
    conversations: [conversation],
    selectedChatId: conversation.chatId,
    board: false,
    nodes: {},
    graphTarget,
    glossaryIndex: { entriesByInitial: new Map() },
    tasks: [],
    watchers: [],
    graphChangesDisabled: false,
    unreadChatIds: new Set(),
    chatTranscripts: new Map([
      [
        conversation.chatId,
        {
          messages: [
            {
              message_id: "child-answer",
              operation_id: "child-turn",
              role: "assistant",
              text: "Evidence",
              timestamp: "2026-10-01T00:00:00Z",
              trigger: "human",
            },
          ],
        },
      ],
    ]),
    onStartTask() {
      assert.fail("child cannot start a human turn");
    },
  };
  const child = renderMarkup(React.createElement(ChatsWorkspace, common));
  assert.doesNotMatch(child, /<textarea/);
  assert.match(child, /class="agent-chat-view-line agent"/);
  const link = [...child.matchAll(/href="([^"]+)"/g)].map((match) =>
    match[1].replaceAll("&amp;", "&"),
  );
  assert.ok(
    link.includes(
      "#/projects/project?view=runs&mode=auto_research&episode=parent-run&branch_id=child-branch",
    ),
  );
});

test("a selected inventory row cannot mount the composer on another target", () => {
  const common = {
    project: { ...project, id: "project" },
    conversations: [
      {
        chatId: "branch-chat",
        kind: "project_chat",
        nodeId: null,
        title: "Branch",
        tasks: [],
        updatedAt: "",
        graphTarget: { kind: "branch", branch_id: "b" },
        conversationKind: "chat",
      },
    ],
    selectedChatId: "branch-chat",
    board: false,
    nodes: {},
    glossaryIndex: { entriesByInitial: new Map() },
    tasks: [],
    watchers: [],
    graphChangesDisabled: false,
    unreadChatIds: new Set(),
    chatTranscripts: new Map(),
  };
  const render = (graphTarget) =>
    renderMarkup(React.createElement(ChatsWorkspace, { ...common, graphTarget }));
  assert.doesNotMatch(render({ kind: "main" }), /class="chat-composer/);
  assert.match(render({ kind: "branch", branch_id: "b" }), /class="chat-composer/);
});

test("the Working chip counts only running agents; waiting rows show their watchers", () => {
  const turn = (chatId, status) => ({
    operation_id: `${chatId}-turn`,
    project_id: "project",
    kind: "project_chat",
    status,
    active: status === "running",
    settled: status === "succeeded",
    request: {},
    phase: status,
    elapsed_seconds: 60,
  });
  const conversation = (chatId, status, chatState) => ({
    chatId,
    kind: "project_chat",
    nodeId: null,
    title: chatId,
    tasks: [turn(chatId, status)],
    updatedAt: "2026-12-01T00:00:00Z",
    graphTarget: { kind: "main" },
    conversationKind: "chat",
    chatState,
  });
  const html = renderMarkup(
    React.createElement(ChatsWorkspace, {
      project: { ...project, id: "project" },
      conversations: [
        conversation("running", "running", "working"),
        conversation("watching", "succeeded", "waiting"),
        conversation("finished", "succeeded", "done"),
      ],
      selectedChatId: null,
      board: false,
      nodes: {},
      graphTarget: { kind: "main" },
      glossaryIndex: { entriesByInitial: new Map() },
      tasks: [],
      watchers: ["train", "eval"].map((purpose) => ({
        watcher_id: purpose,
        chat_id: "watching",
        status: "active",
        wakes_chat: true,
        check_command: "true",
        log_path: `/runs/${purpose}.log`,
        purpose,
      })),
      graphChangesDisabled: false,
      unreadChatIds: new Set(),
      chatTranscripts: new Map(),
    }),
  );
  assert.match(html, /data-filter="working"[^>]*>[^<]*<span>1<\/span>/);
  assert.match(html, /data-group="waiting"/);
  assert.match(html, /class="agent-row-waiting" title="train\neval"[^>]*>.*?2<\/span>/s);
});

test("a provider update takes precedence over the previous update warning", () => {
  assert.deepEqual(
    providerPathPresentation(
      { updating: true, path_state: "resolved", update_warning: "Previous failure" },
      "/bin/provider",
      "/bin/provider",
    ),
    { label: "Updating", kind: "pending" },
  );
});

test("waiting and stopped limit rows hide estimated reset clocks", async () => {
  const { LimitTaskRow } = await server.ssrLoadModule("/src/agents/LimitTaskRow.tsx");
  for (const state of ["waiting", "stopped"]) {
    for (const estimated of [false, true]) {
      const html = renderMarkup(
        React.createElement(LimitTaskRow, {
          task: { operation_id: "limited", provider_label: "Codex" },
          limit: { state, estimated, resets_at: "2026-11-27T16:10:00Z" },
          disabled: false,
          onResume() {},
          onRetry() {},
          async onDecline() {},
        }),
      );
      assert.equal(/\d{2}:\d{2}/.test(html), !estimated);
    }
  }
});
