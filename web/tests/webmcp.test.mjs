import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createServer } from "vite";

const server = await createServer({
  root: new URL("..", import.meta.url).pathname,
  configFile: false,
  logLevel: "silent",
  server: { middlewareMode: true, hmr: false },
  optimizeDeps: { noDiscovery: true },
});

const {
  WEBMCP_NODE_CONTENT_MAX_CHARS,
  WEBMCP_RESULT_MAX_CHARS,
  RCP_PLAYBOOK,
  authorizeProjectAutoResearch,
  boundJsonToBudget,
  createWebMcpToolRegistry,
  currentWebMcpContext,
  inspectProjectConversation,
  inspectProjectExperiment,
  inspectProjectNode,
  listProjectConversations,
  listProjectsForWebMcp,
  listProjectArtifacts,
  modelContextFromDocument,
  openProjectFromIndex,
  openProjectArtifact,
  openProjectView,
  playbookToolDefinitions,
  projectArtifactToolDefinitions,
  projectAutoResearchToolDefinitions,
  projectConversationSendToolDefinitions,
  projectConversationToolDefinitions,
  projectEpisodeStopToolDefinitions,
  projectExperimentToolDefinitions,
  projectIndexToolDefinitions,
  projectOverview,
  projectReadToolDefinitions,
  projectViewToolDefinitions,
  providerLoginToolDefinitions,
  registerWebMcpTools,
  sendProjectConversationMessage,
  startProjectExperiment,
  stopProjectAutoResearchEpisode,
  stopProjectExperimentEpisode,
  webMcpSurface,
  webMcpTextResult,
} = await server.ssrLoadModule("/src/webmcp/index.ts");
const { catalog, catalogAsFunctionTools, publishToolSurface, resolve, webMcpHostDefinitions } =
  await server.ssrLoadModule("/src/voice/toolCatalog.ts");
const { projectBroadReadToolDefinitions } = await server.ssrLoadModule("/src/webmcp/reads.ts");
const { TERMINAL_OUTPUT_MAX_CHARS, voiceTerminalToolDefinitions } = await server.ssrLoadModule(
  "/src/voice/voiceTerminal.ts",
);
const { VOICE_THREAD_TOOLS, threadToolDefinitions } = await server.ssrLoadModule(
  "/src/voice/voiceThread.ts",
);
const { parseProjectHash } = await server.ssrLoadModule("/src/experiments/experimentBoardModel.ts");
const { graphTargetFromHash } = await server.ssrLoadModule("/src/core/graphTarget.ts");

after(() => server.close());

function definition(name = "rcp_probe") {
  return {
    name,
    description: "Return a local probe.",
    inputSchema: { type: "object", additionalProperties: false },
    annotations: { readOnlyHint: true },
    execute: (input) => webMcpTextResult(input),
  };
}

function projectFixture() {
  const nodes = {
    "rq-1": {
      id: "rq-1",
      type: "research_question",
      title: "Which drift predicts retained plasticity?",
      question: "Which measurable change predicts later held-out learning?",
      extension_fields: {},
      standing: "asserted",
      created_rev: 1,
      updated_rev: 2,
      source_refs: [],
    },
    "hyp-1": {
      id: "hyp-1",
      type: "hypothesis",
      title: "Functional drift is predictive",
      statement: "Functional drift should outperform weight distance.",
      extension_fields: {},
      standing: "asserted",
      created_rev: 1,
      updated_rev: 3,
      source_refs: [],
    },
    "exp-1": {
      id: "exp-1",
      type: "experiment",
      title: "Held-out plasticity replicate",
      objective: "Run one bounded synthetic replicate.",
      status: "planned",
      extension_fields: {},
      standing: "asserted",
      created_rev: 1,
      updated_rev: 4,
      source_refs: [],
    },
    "blocker-1": {
      id: "blocker-1",
      type: "blocker",
      title: "Calibration reliability",
      description: "Confirm the fixed probe remains reliable.",
      status: "open",
      extension_fields: {},
      standing: "asserted",
      created_rev: 1,
      updated_rev: 5,
      source_refs: [],
    },
  };
  return {
    id: "project-1",
    name: "Synthetic plasticity project",
    revision: 5,
    snapshot_freshness: "fresh",
    primary_question: nodes["rq-1"],
    counts: {
      pending_proposals: 0,
      decisions_awaiting_choice: 0,
      open_blockers: 1,
      asserted: 4,
      accepted: 0,
      contested: 0,
    },
    attention: {
      open_blocker_ids: ["blocker-1"],
      decisions_awaiting_choice_ids: [],
      pending_proposal_ids: [],
    },
    graph: {
      revision: 5,
      nodes,
      edges: {
        "edge-1": {
          id: "edge-1",
          source: "hyp-1",
          target: "rq-1",
          relation: "answers",
          layer: "epistemic",
          explanation: "The hypothesis proposes one answer.",
        },
      },
    },
    experiment_control: { "exp-1": { can_start: true, can_stop: false } },
    default_run_truth_scope: ["plasticity"],
    agent_profiles: {
      node_chat: {
        provider: "codex",
        runtime: "exec",
        model: "",
        reasoning: "high",
        run_on: "local",
      },
      project_chat: {
        provider: "codex",
        runtime: "exec",
        model: "",
        reasoning: "high",
        run_on: "local",
      },
    },
    provider_readiness: {
      local: {
        codex: {
          provider: "codex",
          label: "Codex",
          installed: true,
          authenticated: true,
          default_runtime: "exec",
        },
      },
    },
    skill_catalog: [
      {
        id: "analyze",
        kind: "workflow",
        version: "1",
        label: "Analyze",
        description: "Analyze one result.",
        dependencies: [],
      },
      {
        id: "plot",
        kind: "skill",
        version: "1",
        label: "Plot",
        description: "Build one plot.",
        dependencies: [],
      },
    ],
    skill_defaults: { workflow_ids: ["analyze"], skill_ids: ["plot"] },
    provider_skill_inventories: {
      local: {
        codex: {
          status: "fresh",
          stale: false,
          skills: [
            {
              name: "browser",
              label: "Browser",
              description: "Inspect a web page.",
              enabled: true,
            },
          ],
        },
      },
    },
  };
}

function projectCardFixtures() {
  return [
    {
      id: "project-1",
      home_space_id: null,
      name: "Synthetic plasticity project",
      locator: "/private/research/plasticity",
      state_location: "/private/research/plasticity/.research",
      remote: false,
      revision: 5,
      primary_question: "Which drift predicts retained plasticity?",
      attention_count: 1,
      reachable: true,
      error: null,
      can_delete: true,
      delete_unavailable_reason: null,
    },
    {
      id: "project-2",
      home_space_id: null,
      name: "Remote calibration study",
      locator: "researcher@example.test:/secret/calibration",
      state_location: "/secret/calibration/.research",
      remote: true,
      revision: 8,
      primary_question: "Does calibration transfer?",
      attention_count: 0,
      reachable: false,
      error: "SSH host details must remain private.",
      can_delete: false,
      delete_unavailable_reason: "Remote project",
    },
  ];
}

function conversationFixtures() {
  const task = {
    operation_id: "task-chat-1",
    project_id: "project-1",
    kind: "node_chat",
    status: "succeeded",
    request: {
      node_id: "hyp-1",
      chat_id: "chat-1",
      provider: "codex",
      model: null,
      reasoning: "high",
      run_on: "local",
      run_truth_scope: ["plasticity"],
      mode: "discuss",
    },
    result: {
      messages: ["The held-out curve remains stable."],
      graph_update: {
        status: "none",
        applied_revision: null,
        change_summary: [],
        proposal_ids: [],
        validation_messages: [],
        correction_rounds: 0,
        repairable: false,
      },
      artifacts: [
        {
          artifact_id: "artifact-1",
          name: "calibration.html",
          media_type: "text/html",
          view: "html",
          kept_filename: null,
          available: true,
          unavailable_reason: null,
          can_open: true,
          can_download: true,
          can_keep: true,
          can_discuss: true,
          can_revise: true,
        },
      ],
    },
    created_at: "2026-08-31T10:00:00Z",
    updated_at: "2026-08-31T10:01:00Z",
    status_message: "Completed",
    runtime_id: "exec",
    runtime_label: "Codex exec",
    native_session_id: "session-1",
    current_chat_session_id: "session-1",
    graph_target: { kind: "main" },
    active: false,
    awaiting_human: false,
    paused: false,
    failed: false,
    settled: true,
    status_label: "Finished",
  };
  const transcript = {
    chat_id: "chat-1",
    kind: "node_chat",
    node_id: "hyp-1",
    title: "Functional drift is predictive",
    updated_at: "2026-08-31T10:01:00Z",
    message_count: 2,
    last_message_preview: "The held-out curve remains stable.",
    messages: [
      {
        message_id: "message-1",
        operation_id: "task-chat-1",
        role: "user",
        text: "Does the calibration remain stable?",
        timestamp: "2026-08-31T10:00:00Z",
        native_session_id: "session-1",
        provider: "codex",
        model: "provider-default",
        reasoning: "high",
        execution_machine: "local",
        mode: "discuss",
        trigger: "human",
        graph_update: null,
        attachments: [],
      },
      {
        message_id: "message-2",
        operation_id: "task-chat-1",
        role: "assistant",
        text: "The held-out curve remains stable.",
        timestamp: "2026-08-31T10:01:00Z",
        native_session_id: "session-1",
        provider: "codex",
        model: "provider-default",
        reasoning: "high",
        execution_machine: "local",
        mode: "discuss",
        trigger: "human",
        graph_update: null,
        attachments: [],
      },
    ],
  };
  return { task, transcript };
}

function conversationSource(transcript, loadTask = async () => null) {
  return { loadTranscript: async () => transcript, loadTask };
}

function artifactFixtures() {
  const tasks = [
    {
      operation_id: "task-1",
      project_id: "project-1",
      request: { node_id: "hyp-1", chat_id: "chat-1" },
      result: {
        artifacts: [
          {
            artifact_id: "artifact-1",
            name: "calibration.html",
            media_type: "text/html",
            view: "html",
            kept_filename: "calibration.html",
            available: true,
            unavailable_reason: null,
            can_open: true,
            can_download: true,
            can_keep: false,
            can_discuss: true,
            can_revise: true,
          },
        ],
      },
      created_at: "2026-08-30T10:00:00Z",
      updated_at: "2026-08-30T10:01:00Z",
    },
    {
      operation_id: "task-2",
      project_id: "project-1",
      request: { control_node_id: "exp-1", chat_id: "chat-2" },
      episode_id: "episode-1",
      result: {
        artifacts: [
          {
            artifact_id: "artifact-2",
            name: "expired.png",
            media_type: "image/png",
            view: "image",
            available: false,
            unavailable_reason: "Artifact bytes expired.",
            can_open: false,
            can_download: false,
            can_keep: false,
            can_discuss: false,
            can_revise: false,
          },
        ],
      },
      created_at: "2026-08-31T10:00:00Z",
      updated_at: "2026-08-31T10:01:00Z",
    },
  ];
  const episodes = [
    {
      episode_id: "episode-1",
      project_id: "project-1",
      control_node_id: "exp-1",
      wrapup_state: "ready",
      ending: "completed",
      updated_at: "2026-08-31T10:02:00Z",
      report: {
        report_id: "report-1",
        ending: "completed",
        created_at: "2026-08-31T10:03:00Z",
      },
    },
  ];
  return { tasks, episodes };
}

test("feature detection rejects absent and partial hosts", () => {
  assert.equal(modelContextFromDocument(null), null);
  assert.equal(modelContextFromDocument({}), null);
  assert.equal(modelContextFromDocument({ modelContext: {} }), null);
  assert.equal(currentWebMcpContext(), null);
});

test("one controller owns every registration and abort removes them together", () => {
  const registered = new Map();
  const context = {
    registerTool(tool, options) {
      registered.set(tool.name, tool);
      options.signal.addEventListener("abort", () => registered.delete(tool.name), { once: true });
    },
  };
  assert.equal(modelContextFromDocument({ modelContext: context }), context);

  const registration = registerWebMcpTools([definition("one"), definition("two")], context);
  assert.deepEqual([...registered.keys()], ["one", "two"]);
  assert.equal(registration.controller.signal.aborted, false);

  registration.dispose();
  assert.equal(registration.controller.signal.aborted, true);
  assert.deepEqual([...registered.keys()], []);
  registration.dispose();
});

test("live tool updates do not abort an in-flight WebMCP call", async () => {
  const registered = new Map();
  const signals = new Map();
  const context = {
    registerTool(tool, options) {
      registered.set(tool.name, tool);
      signals.set(tool.name, options.signal);
      options.signal.addEventListener("abort", () => registered.delete(tool.name), { once: true });
    },
  };
  let finish;
  const pendingResult = new Promise((resolve) => {
    finish = resolve;
  });
  const first = {
    ...definition("one"),
    execute: () => pendingResult,
  };
  const registry = createWebMcpToolRegistry([definition("one")], context);
  const registeredProxy = registered.get("one");
  registry.update([first]);
  assert.strictEqual(registered.get("one"), registeredProxy);
  assert.equal(signals.get("one").aborted, false);
  const call = registeredProxy.execute({});

  registry.update([definition("two")]);
  assert.equal(signals.get("one").aborted, false);
  assert.ok(registered.has("two"));
  assert.throws(() => registeredProxy.execute({}), /is not currently available/);
  finish(webMcpTextResult({ accepted: true }));
  assert.deepEqual(
    await call.then((result) => {
      assert.equal(signals.get("one").aborted, false);
      return result;
    }),
    webMcpTextResult({ accepted: true }),
  );
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(signals.get("one").aborted, true);
  assert.equal(registered.has("one"), false);

  registry.update([
    {
      ...definition("one"),
      execute: () => webMcpTextResult({ version: 2 }),
    },
    definition("two"),
  ]);
  const replacementProxy = registered.get("one");
  assert.notStrictEqual(replacementProxy, registeredProxy);
  assert.deepEqual(replacementProxy.execute({}), webMcpTextResult({ version: 2 }));
  assert.ok(registered.has("two"));

  registry.dispose();
  assert.equal(signals.get("one").aborted, true);
  assert.equal(signals.get("two").aborted, true);
  assert.deepEqual([...registered.keys()], []);
});

test("registration promises consume expected aborts and report other failures", () => {
  const rejectionHandlers = [];
  const context = {
    registerTool() {
      return {
        catch(handler) {
          rejectionHandlers.push(handler);
          return Promise.resolve();
        },
      };
    },
  };
  const errors = [];
  const originalError = console.error;
  console.error = (...args) => errors.push(args);
  try {
    const registration = registerWebMcpTools([definition("one"), definition("two")], context);
    assert.equal(rejectionHandlers.length, 2);

    registration.dispose();
    rejectionHandlers[0]({ name: "AbortError" });
    assert.deepEqual(errors, []);

    const failure = new Error("late registration failure");
    rejectionHandlers[1](failure);
    assert.equal(errors.length, 1);
    assert.equal(errors[0][1], failure);
  } finally {
    console.error = originalError;
  }
});

test("unsupported hosts and empty definitions register nothing", () => {
  assert.equal(registerWebMcpTools([definition()], null), null);
  assert.equal(
    registerWebMcpTools([], {
      registerTool() {
        assert.fail("empty registration must not call the host");
      },
    }),
    null,
  );
});

test("a partial registration is aborted when the host rejects a later tool", () => {
  let firstSignal;
  const context = {
    registerTool(tool, options) {
      if (tool.name === "two") throw new Error("duplicate tool");
      firstSignal = options.signal;
    },
  };

  assert.throws(
    () => registerWebMcpTools([definition("one"), definition("two")], context),
    /duplicate tool/,
  );
  assert.equal(firstSignal.aborted, true);
});

test("tool results are compact JSON and fail loudly beyond the bound", () => {
  assert.deepEqual(webMcpTextResult({ ok: true }), {
    content: [{ type: "text", text: '{"ok":true}' }],
  });
  assert.throws(
    () => webMcpTextResult({ text: "x".repeat(WEBMCP_RESULT_MAX_CHARS) }),
    /exceeds 1500 characters/,
  );
  assert.throws(() => webMcpTextResult(undefined), /not JSON serializable/);
});

test("project listing is bounded, searchable, and never exposes storage locators", () => {
  const cards = projectCardFixtures();
  const listed = listProjectsForWebMcp(cards, {});
  assert.equal(listed.total, 2);
  assert.equal(listed.matched, 2);
  assert.equal(listed.truncated, false);
  assert.deepEqual(listed.projects[1], {
    id: "project-2",
    name: "Remote calibration study",
    primary_question: "Does calibration transfer?",
    remote: true,
    reachable: false,
    revision: 8,
    attention_count: 0,
  });
  assert.equal(JSON.stringify(listed).includes("/secret/calibration"), false);
  assert.equal(JSON.stringify(listed).includes("SSH host details"), false);
  assert.deepEqual(
    listProjectsForWebMcp(cards, { query: "plasticity" }).projects.map((project) => project.id),
    ["project-1"],
  );
  const crowded = Array.from({ length: 10 }, (_, index) => ({
    ...cards[0],
    id: `project-${index}`,
  }));
  assert.equal(listProjectsForWebMcp(crowded, {}).projects.length, 8);
  assert.equal(listProjectsForWebMcp(crowded, {}).truncated, true);
  assert.throws(
    () => listProjectsForWebMcp(cards, { query: " " }),
    /query must be a non-blank string/,
  );
});

test("project opening revalidates the exact current id and uses the shared navigation owner", async () => {
  const cards = projectCardFixtures();
  const opened = [];
  const result = await openProjectFromIndex(cards, { project_id: "project-1" }, (projectId) => {
    opened.push(projectId);
    return true;
  });
  assert.deepEqual(opened, ["project-1"]);
  assert.equal(result.navigation_requested, true);
  assert.equal(result.target_view, "project");
  assert.equal(result.project.id, "project-1");
  await assert.rejects(
    openProjectFromIndex(cards, { project_id: "missing" }, () => assert.fail()),
    /not present in the current project index/,
  );
  await assert.rejects(
    openProjectFromIndex(cards, { project_id: "project-2" }, () => false),
    /requires the existing desktop access review/,
  );
});

test("the stable project-index tools read the current cards at invocation time", async () => {
  let cards = projectCardFixtures();
  const tools = projectIndexToolDefinitions(
    () => cards,
    () => true,
  );
  assert.deepEqual(
    tools.map((tool) => [
      tool.name,
      tool.annotations?.readOnlyHint,
      tool.annotations?.untrustedContentHint,
    ]),
    [
      ["rcp_list_projects", true, true],
      ["rcp_open_project", true, true],
    ],
  );
  assert.deepEqual(Object.keys(tools[0].inputSchema.properties), ["query"]);
  assert.deepEqual(tools[1].inputSchema.required, ["project_id"]);
  assert.equal(tools[1].inputSchema.additionalProperties, false);
  cards = cards.slice(1);
  const listed = JSON.parse((await tools[0].execute({})).content[0].text);
  assert.deepEqual(
    listed.projects.map((project) => project.id),
    ["project-2"],
  );
});

test("project overview returns bounded saved facts without an AI summary", () => {
  const overview = projectOverview(projectFixture());
  assert.deepEqual(overview.project, {
    id: "project-1",
    name: "Synthetic plasticity project",
    revision: 5,
    freshness: "fresh",
  });
  assert.equal(overview.primary_question.id, "rq-1");
  assert.deepEqual(overview.suggested_node_ids, ["blocker-1"]);
  assert.deepEqual(
    overview.recent.experiments.map((node) => node.id),
    ["exp-1"],
  );
  assert.equal("summary" in overview, false);
  assert.deepEqual(Object.keys(overview.agents), Object.keys(projectFixture().agent_profiles));
});

test("the overview tool fits every agent role, long recent titles, and many episodes", async () => {
  const project = projectFixture();
  for (const role of ["node_chat", "project_chat", "paper_coach", "orchestrator"]) {
    project.agent_profiles[role] = { ...project.agent_profiles.node_chat, model: "m".repeat(40) };
  }
  for (const type of ["hypothesis", "experiment", "evidence", "blocker"]) {
    for (const n of [1, 2]) {
      const id = `${type}-long-${n}`;
      project.graph.nodes[id] = {
        ...project.graph.nodes["rq-1"],
        id,
        type,
        title: "t".repeat(200),
      };
    }
  }
  const episodes = Array.from({ length: 40 }, (_, n) => ({
    episode_id: `auto-${n}`.padEnd(36, "0"),
    mode: "auto_research",
    can_stop: true,
  }));
  const result = await projectReadToolDefinitions(project, episodes)[0].execute({});
  assert.equal(JSON.parse(result.content[0].text).recent.blockers.length, 2);
});

test("project overview lists only stoppable Auto-research episode ids", () => {
  const overview = projectOverview(projectFixture(), [
    { episode_id: "auto-live", mode: "auto_research", can_stop: true },
    { episode_id: "auto-ended", mode: "auto_research", can_stop: false },
    { episode_id: "exp-live", mode: "experiment_loop", can_stop: true },
  ]);
  assert.deepEqual(overview.stoppable_auto_research_episode_ids, ["auto-live"]);
});

test("node inspection returns exact saved content and direct relation identities", () => {
  const project = projectFixture();
  const inspected = inspectProjectNode(project, { node_id: "hyp-1" });
  assert.deepEqual(inspected.node, project.graph.nodes["hyp-1"]);
  assert.equal(inspected.node_truncation, null);
  assert.equal(inspected.relation_count, 1);
  assert.equal(inspected.relations_truncated, false);
  assert.deepEqual(inspected.related_node_ids, ["rq-1"]);
  assert.equal(inspected.related_node_ids_truncated, false);
  assert.deepEqual(inspected.relations, [
    {
      edge_id: "edge-1",
      source_id: "hyp-1",
      target_id: "rq-1",
      relation: "answers",
      layer: "epistemic",
    },
  ]);
  assert.equal("experiment_control" in inspected, false);
});

test("node inspection bounds high-degree relation indices without losing the exact node", () => {
  const project = projectFixture();
  project.graph.edges = Object.fromEntries(
    Array.from({ length: 40 }, (_, index) => [
      `edge-${String(index).padStart(2, "0")}`,
      {
        id: `edge-${String(index).padStart(2, "0")}`,
        source: "hyp-1",
        target: `evidence-${index}`,
        relation: "supported_by",
        layer: "epistemic",
      },
    ]),
  );

  const inspected = inspectProjectNode(project, { node_id: "hyp-1" });

  assert.deepEqual(inspected.node, project.graph.nodes["hyp-1"]);
  assert.equal(inspected.relation_count, 40);
  assert.equal(inspected.relations.length, 32);
  assert.equal(inspected.relations_truncated, true);
  assert.equal(inspected.related_node_ids.length, 32);
  assert.equal(inspected.related_node_ids_truncated, true);
});

test("node inspection refuses stale ids and includes backend Experiment control", () => {
  const project = projectFixture();
  assert.throws(
    () => inspectProjectNode(project, { node_id: "missing" }),
    /not present in the current project graph/,
  );
  assert.throws(() => inspectProjectNode(project, {}), /node_id must be a non-blank string/);
  project.experiment_control["exp-1"] = {
    can_start: true,
    can_stop: false,
    reasons: ["r".repeat(400)],
    operational: null,
    episode: null,
  };
  const control = inspectProjectNode(project, { node_id: "exp-1" }).experiment_control;
  assert.equal(control.can_start, true);
  assert.equal(control.can_stop, false);
  assert.equal(control.reasons[0].length, 180);
  assert.equal(control.operational, null);
});

test("node inspection bounds oversized saved content and names every shortened path", () => {
  const project = projectFixture();
  project.graph.nodes["exp-1"] = {
    ...project.graph.nodes["exp-1"],
    objective: "o".repeat(5_000),
    current_summary: "s".repeat(5_000),
    source_refs: Array.from({ length: 40 }, (_, index) => ({
      machine: "local",
      truth_repository: "plasticity",
      source: "codex",
      session_id: `session-${index}`,
      record_uuid: `record-${index}`,
      timestamp: "2026-08-31T10:00:00Z",
      excerpt: "e".repeat(2_000),
    })),
    attempts: Array.from({ length: 30 }, (_, index) => ({
      id: `attempt-${index}`,
      sequence: index + 1,
      purpose: "p".repeat(1_500),
      attempt_kind: "external_run",
      decision_bundle: [],
      status: "completed",
      outcome: "x".repeat(1_500),
      failure_reason: null,
      job_refs: [],
    })),
  };
  project.experiment_control["exp-1"] = {
    can_start: false,
    can_stop: false,
    reasons: Array.from({ length: 8 }, () => "reason".repeat(80)),
    operational: null,
    episode: null,
  };
  const exact = JSON.stringify(project.graph.nodes["exp-1"]);
  assert.ok(exact.length > 100_000);

  const tool = projectReadToolDefinitions(project)[1];
  const result = tool.execute({ node_id: "exp-1" });
  const text = result.content[0].text;
  const parsed = JSON.parse(text);

  assert.ok(text.length <= 16_000);
  assert.ok(JSON.stringify(parsed.node).length <= WEBMCP_NODE_CONTENT_MAX_CHARS);
  assert.equal(parsed.node.id, "exp-1");
  assert.equal(parsed.node.title, "Held-out plasticity replicate");
  assert.ok(parsed.node.objective.length < 5_000);
  assert.ok(parsed.node.source_refs.length < 40);
  assert.ok(parsed.node.attempts.length < 30);
  assert.ok(parsed.node_truncation.path_count >= 4);
  assert.ok(parsed.node_truncation.paths.length <= 24);
  assert.ok(parsed.node_truncation.paths.includes("objective"));
  assert.ok(parsed.node_truncation.paths.includes("source_refs"));
  assert.ok(parsed.node_truncation.paths.includes("attempts"));
  assert.ok(parsed.node_truncation.text_limit >= 64);
  assert.ok(parsed.node_truncation.list_limit >= 2);
  assert.equal(parsed.experiment_control.reasons.length, 4);

  const small = boundJsonToBudget({ text: "short", items: [1, 2, 3] }, 1_000);
  assert.deepEqual(small, { value: { text: "short", items: [1, 2, 3] }, truncation: null });
});

test("node inspection bounds runaway extension-field maps and long keys", () => {
  const project = projectFixture();
  const longKey = "k".repeat(500);
  project.graph.nodes["hyp-1"] = {
    ...project.graph.nodes["hyp-1"],
    extension_fields: Object.fromEntries([
      [longKey, "long-key value"],
      ...Array.from({ length: 2_000 }, (_, index) => [`field_${index}`, `value ${index}`]),
    ]),
  };
  assert.ok(JSON.stringify(project.graph.nodes["hyp-1"]).length > 40_000);

  const tool = projectReadToolDefinitions(project)[1];
  const parsed = JSON.parse(tool.execute({ node_id: "hyp-1" }).content[0].text);

  assert.ok(JSON.stringify(parsed.node).length <= WEBMCP_NODE_CONTENT_MAX_CHARS);
  assert.equal(parsed.node.id, "hyp-1");
  assert.equal(parsed.node.title, "Functional drift is predictive");
  const keys = Object.keys(parsed.node.extension_fields);
  assert.ok(keys.length <= parsed.node_truncation.entry_limit);
  assert.ok(keys.every((key) => key.length <= 96));
  assert.ok(parsed.node_truncation.paths.includes("extension_fields"));
  assert.ok(parsed.node_truncation.paths.includes(`extension_fields.${longKey}`));
  assert.ok(parsed.node_truncation.entry_limit >= 8);
});

test("the project read surface registers exactly the two confirmed tools", () => {
  const tools = projectReadToolDefinitions(projectFixture());
  assert.deepEqual(
    tools.map((tool) => [
      tool.name,
      tool.annotations?.readOnlyHint,
      tool.annotations?.untrustedContentHint,
    ]),
    [
      ["rcp_get_project_overview", true, true],
      ["rcp_inspect_node", true, true],
    ],
  );
  assert.equal(tools[1].inputSchema.additionalProperties, false);
  assert.deepEqual(tools[1].inputSchema.required, ["node_id"]);
});

test("provider logins report each state and never a credential", async () => {
  const [tool] = providerLoginToolDefinitions(async () => [
    {
      provider: "codex",
      label: "Codex",
      host: "",
      machines: ["laptop"],
      state: "signed_in",
      detail: null,
      token: { pasted_at: "t", pasted_by: "m", verified_at: null, estimated_expiry_at: null },
      login_command: "codex login",
    },
  ]);
  const result = JSON.parse((await tool.execute({})).content[0].text);
  assert.deepEqual(
    result.providers.map((item) => [item.provider, item.state]),
    [["codex", "signed_in"]],
  );
  assert.equal("token" in result.providers[0], false);
});

const noEpisodeFetch = async () => {
  throw new Error("the recent-episode window should have answered without a fetch");
};
const noTaskFetch = async () => {
  throw new Error("the recent-task window should have answered without a fetch");
};
const noSavedArtifacts = async () => [];
const noArtifactFetch = {
  loadEpisode: noEpisodeFetch,
  loadTask: noTaskFetch,
  loadSavedArtifacts: noSavedArtifacts,
};

test("artifact listing returns current task artifacts, kept state, and episode reports", async () => {
  const project = projectFixture();
  const { tasks, episodes } = artifactFixtures();
  const listed = await listProjectArtifacts(project, tasks, episodes, {}, noArtifactFetch);
  assert.equal(listed.total, 3);
  assert.equal(listed.truncated, false);
  assert.equal(listed.recent_episode_count, 1);
  assert.equal(listed.recent_task_count, 2);
  assert.deepEqual(
    listed.artifacts.map((artifact) => artifact.viewer_id),
    ["report:episode-1", "task:task-2:artifact-2", "task:task-1:artifact-1"],
  );
  assert.equal(listed.artifacts[2].kept_filename, "calibration.html");
  assert.equal("viewer_url" in listed.artifacts[0], false);
});

test("artifact listing narrows to one exact current owner and rejects stale filters", async () => {
  const project = projectFixture();
  const { tasks, episodes } = artifactFixtures();
  assert.deepEqual(
    (
      await listProjectArtifacts(project, tasks, episodes, { node_id: "hyp-1" }, noArtifactFetch)
    ).artifacts.map((artifact) => artifact.viewer_id),
    ["task:task-1:artifact-1"],
  );
  assert.deepEqual(
    (
      await listProjectArtifacts(
        project,
        tasks,
        episodes,
        { episode_id: "episode-1" },
        noArtifactFetch,
      )
    ).artifacts.map((artifact) => artifact.viewer_id),
    ["report:episode-1", "task:task-2:artifact-2"],
  );
  await assert.rejects(
    listProjectArtifacts(
      project,
      tasks,
      episodes,
      { task_id: "missing" },
      {
        loadEpisode: noEpisodeFetch,
        loadTask: async () => null,
        loadSavedArtifacts: noSavedArtifacts,
      },
    ),
    /Task missing is not present/,
  );
  await assert.rejects(
    listProjectArtifacts(project, tasks, episodes, { chat_id: "missing" }, noArtifactFetch),
    /Conversation missing is not present/,
  );
  await assert.rejects(
    listProjectArtifacts(
      project,
      tasks,
      episodes,
      { node_id: "hyp-1", chat_id: "chat-1" },
      noArtifactFetch,
    ),
    /at most one artifact filter/,
  );
});

test("an exact episode outside the recent window is fetched once from the backend", async () => {
  const project = projectFixture();
  const { tasks, episodes } = artifactFixtures();
  const older = {
    ...episodes[0],
    episode_id: "episode-old",
    updated_at: "2026-07-01T10:02:00Z",
    report: { report_id: "report-old", ending: "completed", created_at: "2026-07-01T10:03:00Z" },
  };
  const fetched = [];
  const loadEpisode = async (episodeId) => {
    fetched.push(episodeId);
    return episodeId === "episode-old" ? older : null;
  };

  const listed = await listProjectArtifacts(
    project,
    tasks,
    episodes,
    { episode_id: "episode-old" },
    { loadEpisode, loadTask: noTaskFetch, loadSavedArtifacts: noSavedArtifacts },
  );
  assert.deepEqual(
    listed.artifacts.map((artifact) => artifact.viewer_id),
    ["report:episode-old"],
  );
  assert.equal(listed.recent_episode_count, 1);
  await assert.rejects(
    listProjectArtifacts(
      project,
      tasks,
      episodes,
      { episode_id: "episode-none" },
      { loadEpisode, loadTask: noTaskFetch, loadSavedArtifacts: noSavedArtifacts },
    ),
    /Episode episode-none is not present/,
  );

  const opened = [];
  const receipt = await openProjectArtifact(
    project,
    tasks,
    episodes,
    { viewer_id: "report:episode-old" },
    (record) => {
      opened.push(record.viewer_url);
      return true;
    },
    { loadEpisode, loadTask: noTaskFetch, loadSavedArtifacts: noSavedArtifacts },
  );
  assert.equal(receipt.viewer_id, "report:episode-old");
  assert.deepEqual(opened, ["/api/projects/project-1/episodes/episode-old/report/viewer"]);
  await assert.rejects(
    openProjectArtifact(
      project,
      tasks,
      episodes,
      { viewer_id: "report:episode-none" },
      () => true,
      { loadEpisode, loadTask: noTaskFetch, loadSavedArtifacts: noSavedArtifacts },
    ),
    /Artifact viewer report:episode-none is not present/,
  );
  assert.deepEqual(fetched, ["episode-old", "episode-none", "episode-old", "episode-none"]);
});

test("an exact task outside the recent window is fetched once for listing and opening", async () => {
  const project = projectFixture();
  const { tasks, episodes } = artifactFixtures();
  const older = {
    ...tasks[0],
    operation_id: "task-old",
    request: { node_id: "hyp-1", chat_id: "chat-old" },
    created_at: "2026-07-01T10:00:00Z",
    updated_at: "2026-07-01T10:01:00Z",
  };
  const fetched = [];
  const source = {
    loadEpisode: noEpisodeFetch,
    loadSavedArtifacts: noSavedArtifacts,
    loadTask: async (operationId) => {
      fetched.push(operationId);
      return operationId === "task-old" ? older : null;
    },
  };

  const listed = await listProjectArtifacts(
    project,
    tasks,
    episodes,
    { task_id: "task-old" },
    source,
  );
  assert.deepEqual(
    listed.artifacts.map((artifact) => artifact.viewer_id),
    ["task:task-old:artifact-1"],
  );
  assert.equal(listed.recent_task_count, 2);
  await assert.rejects(
    listProjectArtifacts(project, tasks, episodes, { task_id: "task-none" }, source),
    /Task task-none is not present/,
  );

  const opened = [];
  const receipt = await openProjectArtifact(
    project,
    tasks,
    episodes,
    { viewer_id: "task:task-old:artifact-1" },
    (record) => {
      opened.push(record.viewer_url);
      return true;
    },
    source,
  );
  assert.equal(receipt.viewer_id, "task:task-old:artifact-1");
  assert.deepEqual(opened, ["/api/projects/project-1/tasks/task-old/artifacts/artifact-1/viewer"]);
  await assert.rejects(
    openProjectArtifact(
      project,
      tasks,
      episodes,
      { viewer_id: "task:task-none:artifact-1" },
      () => true,
      source,
    ),
    /Artifact viewer task:task-none:artifact-1 is not present/,
  );
  await assert.rejects(
    openProjectArtifact(project, tasks, episodes, { viewer_id: "task::artifact-1" }, () => true, {
      loadEpisode: noEpisodeFetch,
      loadTask: noTaskFetch,
      loadSavedArtifacts: noSavedArtifacts,
    }),
    /is not present/,
  );
  assert.deepEqual(fetched, ["task-old", "task-none", "task-old", "task-none"]);
});

test("artifact opening revalidates availability and opens only the existing viewer URL", async () => {
  const project = projectFixture();
  const { tasks, episodes } = artifactFixtures();
  const opened = [];
  assert.deepEqual(
    await openProjectArtifact(
      project,
      tasks,
      episodes,
      { viewer_id: "task:task-1:artifact-1" },
      (record) => {
        opened.push([record.viewer_url, record.content_url]);
        return true;
      },
      noArtifactFetch,
    ),
    {
      project_id: "project-1",
      viewer_id: "task:task-1:artifact-1",
      kind: "task_artifact",
      opened: true,
    },
  );
  assert.deepEqual(opened, [
    [
      "/api/projects/project-1/tasks/task-1/artifacts/artifact-1/viewer",
      "/api/projects/project-1/tasks/task-1/artifacts/artifact-1/content",
    ],
  ]);
  await assert.rejects(
    openProjectArtifact(
      project,
      tasks,
      episodes,
      { viewer_id: "task:task-2:artifact-2" },
      () => true,
      noArtifactFetch,
    ),
    /Artifact bytes expired/,
  );
  await assert.rejects(
    openProjectArtifact(
      project,
      tasks,
      episodes,
      { viewer_id: "report:episode-1" },
      () => false,
      noArtifactFetch,
    ),
    /could not be shown/,
  );
});

test("artifact tools expose only list and visual-open schemas", () => {
  const project = projectFixture();
  const { tasks, episodes } = artifactFixtures();
  const tools = projectArtifactToolDefinitions(
    project,
    tasks,
    episodes,
    () => true,
    noArtifactFetch,
  );
  assert.deepEqual(
    tools.map((tool) => [
      tool.name,
      tool.annotations?.readOnlyHint,
      tool.annotations?.untrustedContentHint,
    ]),
    [
      ["rcp_list_artifacts", true, true],
      ["rcp_open_artifact", true, true],
    ],
  );
  assert.deepEqual(Object.keys(tools[0].inputSchema.properties), [
    "node_id",
    "chat_id",
    "task_id",
    "episode_id",
  ]);
  assert.deepEqual(tools[1].inputSchema.required, ["viewer_id"]);
});

test("conversation inspection returns bounded transcript, latest result, and current Send options", async () => {
  const project = projectFixture();
  const { task, transcript } = conversationFixtures();
  const inspected = await inspectProjectConversation(
    project,
    [task],
    { chat_id: "chat-1" },
    conversationSource(transcript),
  );
  assert.equal(inspected.chat_id, "chat-1");
  assert.equal(inspected.node_id, "hyp-1");
  assert.equal(inspected.transcript_truncated, false);
  assert.equal(inspected.recent_messages.length, 2);
  assert.deepEqual(inspected.latest_task, {
    task_id: "task-chat-1",
    status: "Finished",
    status_message: "Completed",
    active: false,
    awaiting_human: false,
    paused: false,
    failed: false,
    settled: true,
    runtime_used: "exec",
    final_answer: "The held-out curve remains stable.",
    graph_update: {
      status: "none",
      applied_revision: null,
      change_summary: [],
      proposal_ids: [],
      validation_messages: [],
      correction_rounds: 0,
      repairable: false,
    },
    artifacts: [
      {
        viewer_id: "task:task-chat-1:artifact-1",
        name: "calibration.html",
        media_type: "text/html",
        view: "html",
        can_download: true,
        available: true,
        can_open: true,
        kept_filename: null,
      },
    ],
  });
  assert.equal(inspected.send_options.can_send, true);
  assert.equal(inspected.send_options.provider, "codex");
  assert.equal(inspected.send_options.configured_runtime, "exec");
  assert.equal(inspected.send_options.stable_session_id, "session-1");
  assert.deepEqual(
    inspected.send_options.workflows.map((item) => item.id),
    ["analyze"],
  );
  assert.deepEqual(
    inspected.send_options.skills.map((item) => item.id),
    ["plot"],
  );
  assert.deepEqual(
    inspected.send_options.provider_skills.items.map((item) => item.name),
    ["browser"],
  );
  assert.equal(inspected.send_options.workflows_total, 1);
  assert.equal(inspected.send_options.workflows_truncated, false);
  assert.equal(inspected.send_options.skills_total, 1);
  assert.equal(inspected.send_options.skills_truncated, false);
});

test("conversation inspection stays within its result budget at every declared list bound", async () => {
  const project = projectFixture();
  const workflows = Array.from({ length: 20 }, (_, index) => ({
    id: `workflow-${index}`,
    kind: "workflow",
    version: "1",
    label: `Workflow ${index} ${"w".repeat(180)}`,
    description: "d".repeat(500),
    dependencies: [],
  }));
  const skills = Array.from({ length: 20 }, (_, index) => ({
    id: `skill-${index}`,
    kind: "skill",
    version: "1",
    label: `Skill ${index} ${"s".repeat(180)}`,
    description: "d".repeat(500),
    dependencies: [],
  }));
  project.skill_catalog = [...workflows, ...skills];
  project.skill_defaults = {
    workflow_ids: workflows.map((item) => item.id),
    skill_ids: skills.map((item) => item.id),
  };
  project.provider_skill_inventories.local.codex.skills = Array.from(
    { length: 20 },
    (_, index) => ({
      name: `provider-skill-${index}-${"n".repeat(180)}`,
      label: `Provider skill ${index} ${"l".repeat(180)}`,
      description: "unused",
      enabled: true,
    }),
  );
  const { task, transcript } = conversationFixtures();
  task.result.messages = ["a".repeat(4_000)];
  task.result.graph_update.change_summary = Array.from({ length: 10 }, () => "c".repeat(500));
  task.result.graph_update.validation_messages = Array.from({ length: 10 }, () => "v".repeat(500));
  transcript.messages = Array.from({ length: 12 }, (_, index) => ({
    ...transcript.messages[index % 2],
    message_id: `message-${index}`,
    role: index % 2 ? "assistant" : "user",
    text: "m".repeat(2_000),
    timestamp: `2026-08-31T10:${String(index).padStart(2, "0")}:00Z`,
  }));
  transcript.message_count = transcript.messages.length;

  const tool = projectConversationToolDefinitions(
    project,
    [],
    0,
    [task],
    conversationSource(transcript),
  )[1];
  const result = await tool.execute({ chat_id: "chat-1" });
  const parsed = JSON.parse(result.content[0].text);

  assert.ok(result.content[0].text.length <= 12_000);
  assert.equal(parsed.transcript_truncated, true);
  assert.equal(parsed.recent_messages.length, 6);
  assert.ok(parsed.recent_messages.every((message) => message.text_truncated));
  assert.equal(parsed.send_options.workflows_total, 20);
  assert.equal(parsed.send_options.workflows.length, 4);
  assert.equal(parsed.send_options.workflows_truncated, true);
  assert.equal(parsed.send_options.skills_total, 20);
  assert.equal(parsed.send_options.skills.length, 4);
  assert.equal(parsed.send_options.skills_truncated, true);
  assert.equal(parsed.send_options.provider_skills.total, 20);
  assert.equal(parsed.send_options.provider_skills.items.length, 6);
  assert.equal(parsed.send_options.provider_skills.truncated, true);
});

test("conversation inspection names branch, active, and stale-transcript refusals", async () => {
  const project = projectFixture();
  const { task, transcript } = conversationFixtures();
  const branch = await inspectProjectConversation(
    project,
    [{ ...task, graph_target: { kind: "branch", branch_id: "branch-1" } }],
    { chat_id: "chat-1" },
    conversationSource(transcript),
  );
  assert.equal(branch.send_options.can_send, false);

  const active = await inspectProjectConversation(
    project,
    [{ ...task, active: true, settled: false, status_message: "Running provider turn" }],
    { chat_id: "chat-1" },
    conversationSource(transcript),
  );
  assert.equal(active.send_options.refusal_reason, "Running provider turn");
  await assert.rejects(
    inspectProjectConversation(
      project,
      [task],
      { chat_id: "chat-1" },
      {
        loadTranscript: async () => ({ ...transcript, chat_id: "different" }),
        loadTask: async () => null,
      },
    ),
    /mismatched transcript/,
  );

  assert.match(branch.send_options.refusal_reason, /branch conversation is read-only/);
});

test("a branch conversation stays read-only when its tasks have aged out of the page window", async () => {
  const project = projectFixture();
  const { task, transcript } = conversationFixtures();
  const branchTask = { ...task, graph_target: { kind: "branch", branch_id: "branch-1" } };
  const fetched = [];
  const source = conversationSource(transcript, async (operationId) => {
    fetched.push(operationId);
    return operationId === "task-chat-1" ? branchTask : null;
  });

  const inspected = await inspectProjectConversation(project, [], { chat_id: "chat-1" }, source);
  assert.equal(inspected.latest_task.task_id, "task-chat-1");
  assert.equal(inspected.send_options.can_send, false);

  assert.equal(inspected.send_options.stable_session_id, "session-1");

  const started = [];
  await assert.rejects(
    sendProjectConversationMessage(
      project,
      [],
      { message: "continue", chat_id: "chat-1" },
      source,
      false,
      () => {
        throw new Error("must not create a conversation");
      },
      async (submission) => {
        started.push(submission);
        return { operation_id: "task-next" };
      },
    ),
    /branch conversation is read-only/,
  );
  assert.deepEqual(started, []);
  assert.deepEqual(fetched, ["task-chat-1", "task-chat-1"]);

  const foreign = conversationSource(transcript, async () => ({
    ...branchTask,
    request: { ...branchTask.request, chat_id: "chat-other" },
  }));
  const mismatched = await inspectProjectConversation(project, [], { chat_id: "chat-1" }, foreign);
  assert.equal(mismatched.latest_task, null);
  assert.equal(mismatched.send_options.can_send, true);

  const inWindow = conversationSource(transcript, async () => {
    throw new Error("the page window already holds this conversation's task");
  });
  const cached = await inspectProjectConversation(project, [task], { chat_id: "chat-1" }, inWindow);
  assert.equal(cached.send_options.can_send, true);

  assert.match(inspected.send_options.refusal_reason, /branch conversation is read-only/);
});

function conversationSummaryFixtures() {
  return [
    {
      chat_id: "chat-1",
      kind: "node_chat",
      node_id: "hyp-1",
      title: "Functional drift is predictive",
      updated_at: "2026-08-31T10:01:00Z",
      message_count: 2,
      last_message_preview: "The held-out curve remains stable.",
    },
    {
      chat_id: "chat-2",
      kind: "project_chat",
      node_id: null,
      title: "Planning the replicate",
      updated_at: "2026-09-01T08:00:00Z",
      message_count: 5,
      last_message_preview: "p".repeat(400),
    },
    {
      chat_id: "chat-3",
      kind: "node_chat",
      node_id: "exp-1",
      title: "Replicate run notes",
      updated_at: "2026-08-30T08:00:00Z",
      message_count: 1,
      last_message_preview: "Calibration looked fine.",
    },
  ];
}

test("conversation listing exposes exact saved chat ids, newest first, with bounded previews", () => {
  const project = projectFixture();
  const summaries = conversationSummaryFixtures();
  const listed = listProjectConversations(project, summaries, 12, {});
  assert.equal(listed.total, 12);
  assert.equal(listed.loaded, 3);
  assert.equal(listed.matched, 3);
  assert.equal(listed.truncated, false);
  assert.deepEqual(
    listed.conversations.map((item) => item.chat_id),
    ["chat-2", "chat-1", "chat-3"],
  );
  assert.equal(listed.conversations[1].node_title, "Functional drift is predictive");
  assert.equal(listed.conversations[0].node_title, null);
  assert.equal(listed.conversations[0].last_message_preview.length, 160);
  assert.deepEqual(
    listProjectConversations(project, summaries, 3, { node_id: "exp-1" }).conversations.map(
      (item) => item.chat_id,
    ),
    ["chat-3"],
  );
  assert.deepEqual(
    listProjectConversations(project, summaries, 3, { query: "calibration" }).conversations.map(
      (item) => item.chat_id,
    ),
    ["chat-3"],
  );
  assert.throws(
    () => listProjectConversations(project, summaries, 3, { node_id: "missing" }),
    /Node missing is not present/,
  );
  const many = Array.from({ length: 30 }, (_, index) => ({
    ...summaries[0],
    chat_id: `chat-${index}`,
    title: "t".repeat(500),
    updated_at: `2026-08-${String((index % 28) + 1).padStart(2, "0")}T10:00:00Z`,
  }));
  const tool = projectConversationToolDefinitions(project, many, 200, [], async () => {
    throw new Error("unused");
  })[0];
  const result = tool.execute({});
  const parsed = JSON.parse(result.content[0].text);
  assert.ok(result.content[0].text.length <= 6_000);
  assert.equal(parsed.total, 200);
  assert.equal(parsed.returned, 8);
  assert.equal(parsed.truncated, true);
});

test("the conversation read tools are one bounded listing and one exact inspection", async () => {
  const project = projectFixture();
  const { task, transcript } = conversationFixtures();
  const tools = projectConversationToolDefinitions(
    project,
    conversationSummaryFixtures(),
    3,
    [task],
    conversationSource(transcript),
  );
  assert.deepEqual(
    tools.map((tool) => [
      tool.name,
      tool.annotations?.readOnlyHint,
      tool.annotations?.untrustedContentHint,
    ]),
    [
      ["rcp_list_conversations", true, true],
      ["rcp_inspect_conversation", true, true],
    ],
  );
  assert.deepEqual(Object.keys(tools[0].inputSchema.properties), ["node_id", "query"]);
  assert.equal(tools[0].inputSchema.required, undefined);
  assert.deepEqual(tools[1].inputSchema.required, ["chat_id"]);
  const result = await tools[1].execute({ chat_id: "chat-1" });
  assert.match(result.content[0].text, /"chat_id":"chat-1"/);
});

test("a keyed fresh Send that replays its first turn reports that turn's chat", async () => {
  const project = projectFixture();
  const { transcript } = conversationFixtures();
  const result = await sendProjectConversationMessage(
    project,
    [],
    { message: "Draw the curve." },
    conversationSource(transcript),
    false,
    () => "chat-minted-on-retry",
    async () => ({ operation_id: "task-first", request: { chat_id: "chat-first" } }),
    "request-one",
  );
  assert.equal(result.chat_id, "chat-first");
  assert.equal(result.task_id, "task-first");
});

test("conversation Send resumes the exact saved route and returns after durable task acceptance", async () => {
  const project = projectFixture();
  const { task, transcript } = conversationFixtures();
  const created = [];
  const submissions = [];
  const receipt = await sendProjectConversationMessage(
    project,
    [task],
    {
      chat_id: "chat-1",
      message: "  Compare the next replicate.  ",
      workflow_ids: ["analyze"],
      skill_ids: ["plot"],
      provider_skill_names: ["browser"],
    },
    conversationSource(transcript),
    false,
    (kind, node) => {
      created.push([kind, node]);
      return "new-chat";
    },
    async (submission, requestId) => {
      assert.equal(requestId, "request-one");
      submissions.push(submission);
      return {
        operation_id: "task-chat-2",
        request: { chat_id: submission.chatId },
        status_label: "Queued",
        active: true,
        queued: true,
      };
    },
    "request-one",
  );
  assert.deepEqual(created, []);
  assert.deepEqual(submissions, [
    {
      kind: "node_chat",
      config: { provider: "codex", model: "", reasoning: "high", fast: false, run_on: "local" },
      nodeId: "hyp-1",
      message: "Compare the next replicate.",
      chatId: "chat-1",
      sessionId: "session-1",
      skills: { workflow_ids: ["analyze"], skill_ids: ["plot"] },
      providerSkillNames: ["browser"],
    },
  ]);
  assert.deepEqual(receipt, {
    project_id: "project-1",
    chat_id: "chat-1",
    task_id: "task-chat-2",
    kind: "node_chat",
    node_id: "hyp-1",
    accepted: true,
    status: "Queued",
    active: true,
    queued: true,
  });
});

test("conversation Send creates only one fresh project or node conversation after validation", async () => {
  const project = projectFixture();
  const created = [];
  const submissions = [];
  const send = (input) =>
    sendProjectConversationMessage(
      project,
      [],
      input,
      async () => {
        throw new Error("fresh Send must not load a transcript");
      },
      false,
      (kind, node) => {
        const chatId = `new-${created.length + 1}`;
        created.push([kind, node?.id ?? null, chatId]);
        return chatId;
      },
      async (submission) => {
        submissions.push(submission);
        return {
          operation_id: `task-${submissions.length}`,
          request: { chat_id: submission.chatId },
          status_label: "Queued",
          active: true,
          queued: true,
        };
      },
    );
  await send({ message: "Ask about the project." });
  await send({ message: "Work on this node.", node_id: "hyp-1" });
  assert.deepEqual(created, [
    ["project_chat", null, "new-1"],
    ["node_chat", "hyp-1", "new-2"],
  ]);
  assert.deepEqual(
    submissions.map((item) => [item.kind, item.nodeId, item.chatId, item.sessionId]),
    [
      ["project_chat", null, "new-1", null],
      ["node_chat", "hyp-1", "new-2", null],
    ],
  );
});

test("conversation Send fails before dispatch for ambiguous targets, busy state, and disabled skills", async () => {
  const project = projectFixture();
  const { task, transcript } = conversationFixtures();
  const unreachable = () => {
    throw new Error("dispatch must not be reached");
  };
  await assert.rejects(
    sendProjectConversationMessage(
      project,
      [task],
      {
        chat_id: "chat-1",
        node_id: "hyp-1",
        message: "Ambiguous.",
      },
      conversationSource(transcript),
      false,
      unreachable,
      unreachable,
    ),
    /cannot be supplied together/,
  );
  await assert.rejects(
    sendProjectConversationMessage(
      project,
      [{ ...task, active: true, settled: false, status_message: "Still running" }],
      { chat_id: "chat-1", message: "Too soon." },
      conversationSource(transcript),
      false,
      unreachable,
      unreachable,
    ),
    /Still running/,
  );
  await assert.rejects(
    sendProjectConversationMessage(
      project,
      [],
      { message: "Ask.", mode: "discuss" },
      conversationSource(transcript),
      false,
      unreachable,
      unreachable,
    ),
  );
  await assert.rejects(
    sendProjectConversationMessage(
      project,
      [],
      { message: "Use it.", skill_ids: ["not-enabled"] },
      conversationSource(transcript),
      false,
      unreachable,
      unreachable,
    ),
    /Unknown or disabled RCP skill ids/,
  );
});

test("conversation Send refuses supplied references before invoking any callback", async () => {
  const project = projectFixture();
  const calls = [];
  const callback = () => {
    calls.push("invoked");
    throw new Error("callback must not run");
  };
  for (const references of [[], [{ kind: "paper" }], null, undefined]) {
    for (const chat_id of [undefined, "chat-1"]) {
      await assert.rejects(
        sendProjectConversationMessage(
          project,
          [],
          { message: "Read the reference.", chat_id, references },
          callback,
          false,
          callback,
          callback,
        ),
      );
    }
  }
  assert.equal(calls.length, 0);
});

test("the one Send tool exposes only semantic target, message, and skill inputs", () => {
  const project = projectFixture();
  const tools = projectConversationSendToolDefinitions(
    project,
    [],
    async () => conversationFixtures().transcript,
    false,
    () => "chat-1",
    async () => ({ operation_id: "task-1" }),
  );
  assert.deepEqual(
    tools.map((tool) => [tool.name, tool.annotations?.readOnlyHint]),
    [["rcp_send_conversation_message", false]],
  );
  assert.deepEqual(Object.keys(tools[0].inputSchema.properties), [
    "message",
    "chat_id",
    "node_id",
    "workflow_ids",
    "skill_ids",
    "provider_skill_names",
  ]);
  assert.deepEqual(tools[0].inputSchema.required, ["message"]);
  assert.equal(tools[0].inputSchema.additionalProperties, false);
  assert.equal("provider" in tools[0].inputSchema.properties, false);
  assert.equal("attachment_ids" in tools[0].inputSchema.properties, false);
});

test("Experiment inspection compacts backend decisions and scopes work and watchers exactly", () => {
  const project = projectFixture();
  project.experiment_control["exp-1"] = {
    can_start: true,
    can_stop: false,
    reasons: [],
    can_open_report: false,
    report_episode_id: null,
  };
  const { task } = conversationFixtures();
  const experimentTask = {
    ...task,
    operation_id: "experiment-task-1",
    request: {
      control_node_id: "exp-1",
      control_episode_id: "episode-1",
      control_invocation: 1,
      patch_kind: "experiment_loop",
    },
    episode_id: "episode-1",
  };
  const watcher = {
    graph_target: { kind: "main" },
    watcher_id: "watcher-1",
    continuation: { control_node_id: "exp-1" },
    episode_id: "episode-1",
    status: "active",
    created_at: "2026-08-31T10:02:00Z",
    completed_at: null,
    stop_reason: null,
    check_command: "true",
    last_error: null,
  };
  const inspected = inspectProjectExperiment(project, [experimentTask, task], [watcher], {
    experiment_id: "exp-1",
  });
  assert.equal(inspected.experiment.id, "exp-1");
  assert.equal(inspected.experiment.objective, undefined);
  assert.equal(inspected.control.can_start, true);
  assert.deepEqual(inspected.control.reasons, []);
  assert.equal(inspected.start_available, true);
  assert.deepEqual(
    inspected.tasks.map((item) => item.task_id),
    ["experiment-task-1"],
  );
  assert.deepEqual(inspected.watchers, [
    {
      watcher_id: "watcher-1",
      episode_id: "episode-1",
      status: "active",
      kind: "external",
      next_check_at: null,
      stop_reason: null,
      last_error: null,
    },
  ]);
  assert.ok(JSON.stringify(inspected).length <= 12_000);

  assert.equal(
    inspectProjectExperiment(project, [experimentTask], [], { experiment_id: "exp-1" }, true)
      .page_start_refusal,
    "Another task start is already being submitted.",
  );
});

test("Experiment inspection stays available with several bounded tasks and watchers", async () => {
  const project = projectFixture();
  const { task } = conversationFixtures();
  const tasks = Array.from({ length: 3 }, (_, index) => ({
    ...task,
    operation_id: `experiment-task-${index}`,
    created_at: `2026-08-31T10:0${index}:00Z`,
    status_message: "s".repeat(600),
    request: {
      control_node_id: "exp-1",
      control_episode_id: `episode-${index}`,
      control_invocation: index + 1,
      patch_kind: "experiment_loop",
    },
    episode_id: `episode-${index}`,
  }));
  const watchers = Array.from({ length: 4 }, (_, index) => ({
    graph_target: { kind: "main" },
    watcher_id: `watcher-${index}`,
    continuation: { control_node_id: "exp-1" },
    episode_id: `episode-${index}`,
    status: "active",
    created_at: `2026-08-31T11:0${index}:00Z`,
    completed_at: null,
    stop_reason: "r".repeat(600),
    check_command: "true",
    last_error: "e".repeat(600),
  }));
  project.graph.nodes["exp-1"] = {
    ...project.graph.nodes["exp-1"],
    current_summary: "c".repeat(800),
    next_action: "n".repeat(800),
    completion_criteria: Array.from({ length: 8 }, () => "criterion".repeat(80)),
  };
  project.experiment_control["exp-1"] = {
    ...project.experiment_control["exp-1"],
    reasons: Array.from({ length: 8 }, () => "reason".repeat(80)),
    graph_reasons: Array.from({ length: 8 }, () => "graph reason".repeat(60)),
  };
  const inspectTool = projectExperimentToolDefinitions(
    project,
    tasks,
    watchers,
    false,
    false,
    false,
    false,
    async () => ({ operation_id: "task-unused" }),
  )[0];
  const result = await inspectTool.execute({ experiment_id: "exp-1" });
  const text = result.content[0].text;
  assert.ok(text.length > 4_000);
  assert.ok(text.length <= 12_000);
  assert.equal(JSON.parse(text).tasks.length, 3);
  assert.equal(JSON.parse(text).watchers.length, 4);
});

test("Experiment Start revalidates the exact node and returns durable task identity", async () => {
  const project = projectFixture();
  const calls = [];
  const overlaps = {
    rows: [
      { episode_id: "other-loop", graph_target: { kind: "branch", branch_id: "other-branch" } },
    ],
    omitted: 2,
  };
  const receipt = await startProjectExperiment(
    project,
    { experiment_id: "exp-1" },
    async (node, _ceiling, requestId) => {
      assert.equal(requestId, "request-one");
      calls.push(node.id);
      return {
        operation_id: "experiment-task-1",
        episode_id: "episode-1",
        request: {},
        live_elsewhere: overlaps,
        status_label: "Queued",
        active: true,
        queued: true,
      };
    },
    "request-one",
  );
  assert.deepEqual(calls, ["exp-1"]);
  assert.deepEqual(receipt, {
    project_id: "project-1",
    experiment_id: "exp-1",
    task_id: "experiment-task-1",
    episode_id: "episode-1",
    live_elsewhere: overlaps,
    accepted: true,
    status: "Queued",
    active: true,
    queued: true,
  });
  await assert.rejects(
    startProjectExperiment(project, { experiment_id: "hyp-1" }, async () => {
      throw new Error("must not dispatch");
    }),
    /Experiment hyp-1 is not present/,
  );
});

test("Experiment tools expose one exact read and one exact Start schema", () => {
  const project = projectFixture();
  const tools = projectExperimentToolDefinitions(
    project,
    [],
    [],
    false,
    false,
    false,
    false,
    async () => ({ operation_id: "task-1" }),
  );
  assert.deepEqual(
    tools.map((tool) => [
      tool.name,
      tool.annotations?.readOnlyHint,
      tool.annotations?.untrustedContentHint,
    ]),
    [
      ["rcp_inspect_experiment", true, true],
      ["rcp_start_experiment", false, undefined],
    ],
  );
  assert.deepEqual(tools[0].inputSchema, tools[1].inputSchema);
  assert.deepEqual(tools[0].inputSchema.required, ["experiment_id"]);
});

test("Experiment Start is discoverable only while an exact Start can succeed or is returning", () => {
  const project = projectFixture();
  project.experiment_control["exp-1"].can_start = false;
  const definitions = (
    taskStartPending,
    startReturning = false,
    mutationsDisabled = false,
    startRequiresSync = false,
  ) =>
    projectExperimentToolDefinitions(
      project,
      [],
      [],
      taskStartPending,
      startReturning,
      mutationsDisabled,
      startRequiresSync,
      async () => ({ operation_id: "task-1" }),
    ).map((tool) => tool.name);
  assert.deepEqual(definitions(false), ["rcp_inspect_experiment"]);
  assert.deepEqual(definitions(true), ["rcp_inspect_experiment"]);
  assert.deepEqual(definitions(true, true), ["rcp_inspect_experiment", "rcp_start_experiment"]);
  project.experiment_control["exp-1"].can_start = true;
  assert.deepEqual(definitions(false), ["rcp_inspect_experiment", "rcp_start_experiment"]);
  assert.deepEqual(definitions(false, false, true), ["rcp_inspect_experiment"]);
  assert.deepEqual(definitions(false, false, false, true), ["rcp_inspect_experiment"]);
});

test("Experiment Stop validates the exact live episode and requests only the graceful fence", async () => {
  const project = projectFixture();
  project.experiment_control["exp-1"] = {
    episode_id: "episode-1",
    can_stop: true,
    reasons: [],
  };
  const calls = [];
  const receipt = await stopProjectExperimentEpisode(
    project,
    { experiment_id: "exp-1", episode_id: "episode-1" },
    async (experimentId, episodeId) => calls.push([experimentId, episodeId]),
  );
  assert.deepEqual(calls, [["exp-1", "episode-1"]]);
  assert.deepEqual(receipt, {
    project_id: "project-1",
    experiment_id: "exp-1",
    episode_id: "episode-1",
    stop_requested: true,
    graceful: true,
  });
  await assert.rejects(
    stopProjectExperimentEpisode(
      project,
      { experiment_id: "exp-1", episode_id: "episode-stale" },
      async () => {
        throw new Error("must not dispatch");
      },
    ),
    /is not the live episode/,
  );
});

test("Experiment Stop refuses backend can_stop false and hides until available", async () => {
  const project = projectFixture();
  project.experiment_control["exp-1"] = {
    episode_id: "episode-1",
    can_stop: false,
    reasons: ["The episode is already stopping."],
  };
  await assert.rejects(
    stopProjectExperimentEpisode(
      project,
      { experiment_id: "exp-1", episode_id: "episode-1" },
      async () => {
        throw new Error("must not dispatch");
      },
    ),
    /already stopping/,
  );
  const stop = async () => undefined;
  assert.deepEqual(projectEpisodeStopToolDefinitions(project, [], stop, stop), []);
  const tools = projectEpisodeStopToolDefinitions(project, [], stop, stop, true);
  assert.deepEqual(
    tools.map((tool) => [tool.name, tool.annotations?.readOnlyHint]),
    [["rcp_stop_episode", false]],
  );
});

test("Stop also accepts an exact stoppable Auto-research episode", async () => {
  const project = projectFixture();
  project.experiment_control["exp-1"] = { episode_id: null, can_stop: false, reasons: [] };
  const live = { episode_id: "auto-1", mode: "auto_research", can_stop: true };
  const stopped = [];
  const stopAutoResearch = async (episodeId) => stopped.push(episodeId);
  const stopExperiment = async () => stopped.push("experiment");
  const [tool] = projectEpisodeStopToolDefinitions(
    project,
    [live],
    stopExperiment,
    stopAutoResearch,
  );
  assert.deepEqual(tool.inputSchema.required, ["episode_id"]);
  const receipt = JSON.parse((await tool.execute({ episode_id: "auto-1" })).content[0].text);
  assert.equal(receipt.stop_requested, true);
  assert.deepEqual(stopped, ["auto-1"]);
  for (const episode of [
    { ...live, can_stop: false },
    { ...live, mode: "experiment_loop" },
  ]) {
    await assert.rejects(
      stopProjectAutoResearchEpisode(
        project,
        [episode],
        { episode_id: "auto-1" },
        stopAutoResearch,
      ),
    );
  }
  assert.deepEqual(stopped, ["auto-1"]);
});

function evalToolDefinitions(state) {
  if (state === "landing") {
    return projectIndexToolDefinitions(
      () => projectCardFixtures(),
      () => true,
    );
  }
  const project = projectFixture();
  project.experiment_control["exp-1"] = {
    can_start: state === "project_ready",
    can_stop: state === "project_live",
  };
  const { task, transcript } = conversationFixtures();
  const { tasks, episodes } = artifactFixtures();
  return [
    ...playbookToolDefinitions(),
    ...projectReadToolDefinitions(project),
    ...projectBroadReadToolDefinitions(project, () => new AbortController().signal),
    ...providerLoginToolDefinitions(async () => []),
    ...projectArtifactToolDefinitions(project, tasks, episodes, () => true, {
      loadEpisode: async () => null,
      loadTask: async () => null,
      loadSavedArtifacts: noSavedArtifacts,
    }),
    ...projectConversationToolDefinitions(
      project,
      conversationSummaryFixtures(),
      3,
      [task],
      conversationSource(transcript),
    ),
    ...projectConversationSendToolDefinitions(
      project,
      [task],
      conversationSource(transcript),
      false,
      () => "chat-1",
      async () => ({ operation_id: "task-next" }),
    ),
    ...projectExperimentToolDefinitions(project, [], [], false, false, false, false, async () => ({
      operation_id: "experiment-task",
    })),
    ...projectAutoResearchToolDefinitions(project, null, async () => ({ episode_id: "auto-1" })),
    ...projectEpisodeStopToolDefinitions(
      project,
      [],
      async () => undefined,
      async () => undefined,
    ),
    ...projectViewToolDefinitions(project, tasks, episodes, {}, {}),
    ...voiceTerminalToolDefinitions(project.id, terminalDoubles().deps),
  ];
}

function terminalDoubles(output = "", openSessions = [], repository = {}) {
  const requests = [];
  const sockets = [];
  const bytes = (text) => new TextEncoder().encode(text).buffer;
  const fetchJson = async (path, init) => {
    requests.push([init?.method ?? "GET", path, init?.body]);
    if (path.endsWith("/repositories")) {
      return [
        {
          repository_id: "code",
          machine_id: "local",
          backend_name: null,
          eligible: true,
          ...repository,
        },
      ];
    }
    return init?.method === "POST" ? { session_id: "s1", repository_id: "code" } : openSessions;
  };
  const openSocket = (path) => {
    const socket = {
      path,
      sent: [],
      closed: false,
      send(data) {
        this.sent.push(JSON.parse(data));
        setTimeout(() => this.onmessage?.({ data: bytes(output) }));
      },
      close() {
        this.closed = true;
      },
    };
    sockets.push(socket);
    setTimeout(() => {
      socket.onopen();
      socket.onmessage({ data: bytes("earlier replay\r\n$ ") });
    });
    return socket;
  };
  const timing = { quietMs: 5, windowMs: 2_000, settleMs: 5, settleMaxMs: 500 };
  return { requests, sockets, deps: { fetchJson, openSocket, timing } };
}

test("all WebMCP metadata stays descriptive and within model-facing budgets", () => {
  const definitions = ["landing", "project_ready", "project_live", "project_completed"].flatMap(
    evalToolDefinitions,
  );
  for (const tool of definitions) {
    assert.ok(tool.name.length <= 30, `${tool.name}: tool name exceeds 30 characters`);
    assert.ok(tool.description.length > 0 && tool.description.length <= 500, tool.name);
    for (const [name, schema] of Object.entries(tool.inputSchema.properties ?? {})) {
      assert.ok(name.length <= 30, `${tool.name}.${name}: parameter name exceeds 30 characters`);
      assert.equal(
        typeof schema.description,
        "string",
        `${tool.name}.${name}: missing description`,
      );
      assert.ok(
        schema.description.length > 0 && schema.description.length <= 150,
        `${tool.name}.${name}: description exceeds 150 characters`,
      );
    }
  }
});

test("the catalog lists every tool any page state can publish, independent of state", () => {
  const states = ["landing", "project_ready", "project_live", "project_completed"];
  const names = catalog().map((tool) => tool.name);
  assert.equal(new Set(names).size, names.length);
  // The bound thread's tools come from the voice session, not from page state.
  assert.deepEqual(
    new Set(names),
    new Set([
      ...states.flatMap(evalToolDefinitions).map((tool) => tool.name),
      ...VOICE_THREAD_TOOLS.map((tool) => tool.name),
    ]),
  );
  publishToolSurface("project", evalToolDefinitions("project_completed"));
  assert.deepEqual(
    catalog().map((tool) => tool.name),
    names,
  );
  publishToolSurface(null, []);
});

test("resolve returns the published definition or the reason a tool cannot run", () => {
  assert.equal(resolve("rcp_get_project_overview").ok, false);
  const definitions = evalToolDefinitions("project_completed");
  publishToolSurface("project", definitions, { rcp_start_experiment: "start-refusal" });
  const overview = resolve("rcp_get_project_overview");
  assert.equal(overview.ok, true);
  assert.equal(
    overview.definition,
    definitions.find((tool) => tool.name === "rcp_get_project_overview"),
  );
  assert.deepEqual(resolve("rcp_start_experiment"), { ok: false, refusal: "start-refusal" });
  for (const name of ["rcp_stop_episode", "rcp_open_project", "rcp_delete_project"]) {
    assert.equal(resolve(name).ok, false, name);
    assert.equal(typeof resolve(name).refusal, "string", name);
  }
  publishToolSurface(null, []);
});

test("only Send, Experiment Start, Auto-research, and terminal runs ask for confirmation", () => {
  const send = catalog().find((tool) => tool.name === "rcp_send_conversation_message");
  assert.equal(send.confirm({ message: "Check" }), true);
  assert.deepEqual(
    catalog()
      .filter((tool) => tool.confirm({}))
      .map((tool) => tool.name)
      .sort(),
    [
      "rcp_authorize_auto_research",
      "rcp_run_terminal_command",
      "rcp_send_conversation_message",
      "rcp_start_experiment",
      "rcp_thread_send",
    ],
  );
});

test("voice offers the bound thread's tools, and no tool catalog resolves an approval card", async () => {
  const thread = {
    thread_id: "thread-1",
    kind: "project",
    project_id: "project-1",
    project_name: "Project",
    agent_name: "Pip",
  };
  const requests = [];
  const definitions = threadToolDefinitions(thread, async (path, init) => {
    requests.push([init?.method ?? "GET", path]);
    return { truncated: false };
  });
  const voiceNames = catalog().map((tool) => tool.name);
  for (const name of ["rcp_thread_send", "rcp_thread_memory"]) {
    assert.ok(voiceNames.includes(name), name);
    assert.ok(
      definitions.some((tool) => tool.name === name),
      name,
    );
  }
  // Thread tools act as the member, so WebMCP host agents never receive them.
  assert.deepEqual(webMcpHostDefinitions(definitions), []);
  // Card resolution is the member's tap: neither catalog names it or reaches its route.
  const webMcp = ["landing", "project_ready", "project_live", "project_completed"].flatMap(
    evalToolDefinitions,
  );
  for (const tool of [...catalog(), ...webMcp]) {
    assert.doesNotMatch(tool.name, /card|approv/i, tool.name);
  }
  await definitions.find((tool) => tool.name === "rcp_thread_memory").execute({});
  assert.deepEqual(requests, [["GET", "/api/agent-threads/thread-1/memory"]]);
});

test("voice steers the thread's live task at its attempt and reports the steer receipt", async () => {
  const thread = { thread_id: "thread-1", kind: "space", project_id: null, agent_name: "Pip" };
  const receipt = { attempt: 2, turn_id: "turn-9", status: "refused", label: "Not delivered" };
  const requests = [];
  const [send] = threadToolDefinitions(thread, async (path, init) => {
    requests.push([init?.method ?? "GET", path, init?.body && JSON.parse(init.body)]);
    if (path === "/api/agent-threads")
      // The member's prompt of a running turn is not in the transcript yet.
      return { threads: [{ ...thread, latest_operation_id: "live" }] };
    if (path.endsWith("/tasks/live"))
      return {
        operation_id: "live",
        active: true,
        attempt: 2,
        can_steer: true,
        steer_turn_id: "turn-9",
      };
    if (path.endsWith("/tasks/live/steer")) return { steering: receipt };
    throw new Error(`unexpected ${path}`);
  });
  const result = JSON.parse(
    (await send.execute({ text: "also check B" }, "req-1")).content[0].text,
  );
  const steer = requests.find(([, path]) => path.endsWith("/steer"));
  assert.equal(steer[2].attempt, 2);
  assert.equal(steer[2].expected_turn_id, "turn-9");
  assert.deepEqual(result.steering, receipt);
  assert.equal(result.steered, undefined);
});

test("voice-only terminal tools resolve for voice but never register with WebMCP", () => {
  const definitions = evalToolDefinitions("project_completed");
  publishToolSurface("project", definitions);
  const host = webMcpHostDefinitions(definitions).map((tool) => tool.name);
  for (const name of ["rcp_list_terminals", "rcp_run_terminal_command"]) {
    assert.equal(resolve(name).ok, true, name);
    assert.ok(!host.includes(name), name);
  }
  assert.equal(host.length, definitions.length - 2);
  publishToolSurface(null, []);
});

test("a terminal run types one line into a fresh shell and closes it at the prompt", async () => {
  const output = `\u001b[32mok\u001b[0m\r\n${"x".repeat(5_000)}\r\n\u001b]0;title\u0007$ `;
  const { requests, sockets, deps } = terminalDoubles(output, [
    { session_id: "chat-shell", repository_id: "code", worktree_chat: "chat", state: "live" },
  ]);
  const run = voiceTerminalToolDefinitions("project-1", deps)[1];
  const result = JSON.parse(
    (await run.execute({ repository_id: "code", command: "git status" })).content[0].text,
  );
  const opened = requests.find(([method]) => method === "POST");
  assert.equal(JSON.parse(opened[2]).require_new, true);
  assert.equal(sockets.length, 1);
  assert.deepEqual(sockets[0].sent, [{ type: "input", data: "git status\r" }]);
  assert.ok(sockets[0].closed);
  assert.equal(result.output.length, TERMINAL_OUTPUT_MAX_CHARS);
  assert.equal(result.truncated, true);
  assert.equal(result.finished, true);
  assert.ok(requests.some(([method, path]) => method === "DELETE" && path.endsWith("/s1")));
  assert.ok(result.output.endsWith("x\n$ "));
  assert.ok(!/[\u001b\u0007]|earlier replay/.test(result.output));
  await assert.rejects(run.execute({ repository_id: "unlisted", command: "ls" }));
  assert.equal(sockets.length, 1);
});

test("a command still running when the window ends leaves its shell open", async () => {
  const { requests, deps } = terminalDoubles("compiling\r\n");
  deps.timing.windowMs = 50;
  const run = voiceTerminalToolDefinitions("project-1", deps)[1];
  const result = JSON.parse(
    (await run.execute({ repository_id: "code", command: "make" })).content[0].text,
  );
  assert.equal(result.finished, false);
  assert.equal(result.still_running, true);
  assert.equal(
    requests.some(([method]) => method === "DELETE"),
    false,
  );
});

test("an open or unavailable terminal is refused before anything is typed", async () => {
  const doubles = [
    terminalDoubles("", [{ session_id: "member-shell", repository_id: "code", state: "live" }]),
    terminalDoubles("", [], { eligible: false, unavailable_reason: "No terminal backend." }),
  ];
  for (const { requests, sockets, deps } of doubles) {
    const run = voiceTerminalToolDefinitions("project-1", deps)[1];
    await assert.rejects(run.execute({ repository_id: "code", command: "ls" }));
    assert.equal(
      requests.some(([method]) => method === "POST"),
      false,
    );
    assert.deepEqual(sockets, []);
  }
});

test("a multi-line or control-character command is refused before anything opens", async () => {
  const { requests, sockets, deps } = terminalDoubles();
  const run = voiceTerminalToolDefinitions("project-1", deps)[1];
  for (const command of ["ls\nrm -rf x", "ls\u007f", "", "x".repeat(1_001)]) {
    await assert.rejects(run.execute({ repository_id: "code", command }));
  }
  assert.deepEqual(requests, []);
  assert.deepEqual(sockets, []);
});

test("the function-tool form carries only the Responses fields", () => {
  const tools = catalogAsFunctionTools();
  assert.deepEqual(JSON.parse(JSON.stringify(tools)), tools);
  for (const [index, tool] of tools.entries()) {
    assert.deepEqual(Object.keys(tool).sort(), ["description", "name", "parameters", "type"]);
    assert.equal(tool.type, "function");
    assert.equal(tool.name, catalog()[index].name);
    assert.deepEqual(tool.parameters, catalog()[index].inputSchema);
  }
});

test("Auto-research authorization takes the form's inputs and is offered only unrefused", async () => {
  const project = projectFixture();
  const starts = [];
  const start = async (...args) => {
    starts.push(args);
    return { episode_id: "auto-1", status: "running", live: true };
  };
  assert.deepEqual(projectAutoResearchToolDefinitions(project, "refused", start), []);
  const [tool] = projectAutoResearchToolDefinitions(project, null, start);
  const receipt = JSON.parse(
    (
      await tool.execute(
        { invocation_ceiling: 500, starting_instruction: " Probe " },
        "request-one",
      )
    ).content[0].text,
  );
  assert.equal(receipt.episode_id, "auto-1");
  await tool.execute({ invocation_ceiling: 1, code_worktree: false });
  assert.deepEqual(starts, [
    [500, "Probe", true, "request-one"],
    [1, null, false, undefined],
  ]);
  for (const invocation_ceiling of [0, 1.5, "3", undefined]) {
    await assert.rejects(authorizeProjectAutoResearch(project, { invocation_ceiling }, start));
  }
  assert.equal(starts.length, 2);
});

test("rcp_open_view uses in-page owners and never addresses another project or graph target", async () => {
  const graphTarget = { kind: "branch", branch_id: "branch-1" };
  const project = { ...projectFixture(), graph_target: graphTarget };
  const { transcript } = conversationFixtures();
  const { tasks, episodes } = artifactFixtures();
  episodes.push({ episode_id: "auto-1", project_id: "project-1", mode: "auto_research" });
  const entry = {
    project_id: "project-1",
    node: { id: "exp-1" },
    control: { episode_id: "episode-1" },
    episode: { episode_id: "episode-1" },
    graph_target: graphTarget,
    parent_episode_id: null,
  };
  const calls = [];
  let current = true;
  const owners = {
    openNode: (id) => calls.push(["node", id]),
    openConversation: (opened) => calls.push(["conversation", opened.chat_id]),
    openRunningConversation: (chatId) => calls.push(["running", chatId]),
    openRunRoute: (hash) => calls.push(["run", hash]),
    openTab: (view) => calls.push(["tab", view]),
    openTerminals: () => calls.push(["terminals"]),
    openArtifact: (record) => {
      calls.push(["artifact", record.viewer_id]);
      return true;
    },
    isCurrent: (id, target) => current && id === "project-1" && target === graphTarget,
  };
  const source = {
    ...noArtifactFetch,
    loadTranscript: async () => transcript,
    loadExperimentEntries: async () => [entry],
  };
  const inputs = [
    { kind: "node", id: "hyp-1" },
    { kind: "conversation", id: "chat-1" },
    { kind: "run", id: "auto-1" },
    { kind: "run", id: "episode-1" },
    { kind: "artifact", id: "task:task-1:artifact-1" },
    { kind: "tab", id: "terminals" },
    { kind: "tab", id: "settings" },
  ];
  const open = (input) => openProjectView(project, tasks, episodes, input, owners, source);
  for (const input of inputs) await open(input);
  assert.deepEqual(
    calls.map(([kind]) => kind),
    ["node", "conversation", "run", "run", "artifact", "terminals", "tab"],
  );
  assert.deepEqual(calls.at(-1), ["tab", "settings"]);
  await assert.rejects(open({ kind: "tab", id: "constructor" }));
  // A chat whose first turn still runs has no saved transcript; its task opens it.
  source.loadTranscript = async () => {
    throw Object.assign(new Error("Chat not found"), { status: 404 });
  };
  const runningChat = tasks.find((task) => task.request?.chat_id)?.request.chat_id;
  assert.ok(runningChat);
  await open({ kind: "conversation", id: runningChat });
  assert.deepEqual(calls.at(-1), ["running", runningChat]);
  await assert.rejects(open({ kind: "conversation", id: "no-such-chat" }));
  source.loadTranscript = async () => transcript;
  const [autoRoute, experimentRoute] = calls
    .filter(([kind]) => kind === "run")
    .map(([, hash]) => {
      assert.deepEqual(graphTargetFromHash(hash), graphTarget);
      return parseProjectHash(hash);
    });
  assert.equal(autoRoute.projectId, "project-1");
  assert.equal(autoRoute.autoResearchEpisodeId, "auto-1");
  assert.equal(experimentRoute.projectId, "project-1");
  assert.equal(experimentRoute.experimentRoute.episode_id, "episode-1");
  calls.length = 0;
  entry.graph_target = { kind: "main" };
  await assert.rejects(open({ kind: "run", id: "episode-1" }));
  episodes.push({ episode_id: "old-run", project_id: "project-1", mode: "experiment_loop" });
  await assert.rejects(open({ kind: "run", id: "old-run" }));
  current = false;
  for (const input of inputs) await assert.rejects(open(input));
  assert.deepEqual(calls, []);
});

test("the WebMCP surface opens only behind the page's backend-session gate", () => {
  const project = { id: "project" };
  const ready = { backendSessionReady: true, setupOpen: false, loading: false };

  assert.deepEqual(webMcpSurface({ ...ready, projectId: "project", project }), {
    project,
    indexAvailable: false,
    key: "project:project",
  });
  assert.deepEqual(webMcpSurface({ ...ready, projectId: null, project: null }), {
    project: null,
    indexAvailable: true,
    key: "project-index",
  });
  // A route that has moved to another project must not keep the old project's tools.
  assert.equal(webMcpSurface({ ...ready, projectId: "other", project }).key, null);
  for (const closed of [{ backendSessionReady: false }, { setupOpen: true }, { loading: true }]) {
    assert.equal(webMcpSurface({ ...ready, ...closed, projectId: "project", project }).key, null);
    assert.equal(webMcpSurface({ ...ready, ...closed, projectId: null, project: null }).key, null);
  }
});

test("ordinary branch conversations can send from their matching graph view", async () => {
  const graphTarget = { kind: "branch", branch_id: "branch-1" };
  const project = { ...projectFixture(), graph_target: graphTarget };
  const { task, transcript } = conversationFixtures();
  const branchTask = { ...task, graph_target: graphTarget };
  const source = conversationSource({ ...transcript, graph_target: graphTarget });
  const inspected = await inspectProjectConversation(
    project,
    [branchTask],
    { chat_id: "chat-1" },
    source,
  );
  assert.equal(inspected.send_options.can_send, true);
  const started = [];
  await sendProjectConversationMessage(
    project,
    [branchTask],
    { message: "Review this branch", chat_id: "chat-1" },
    source,
    false,
    () => {
      throw new Error("Existing conversation must be reused");
    },
    async (submission) => {
      started.push(submission);
      return { operation_id: "task-next", request: { chat_id: submission.chatId } };
    },
  );
  assert.equal(started.length, 1);
});

test("download-only files are never opened; a PDF goes to the opener, which picks the PDF path", async () => {
  const project = projectFixture();
  const { tasks } = artifactFixtures();
  for (const view of ["file", "pdf"]) {
    tasks[0].result.artifacts[0] = {
      ...tasks[0].result.artifacts[0],
      view,
      can_open: false,
      can_download: true,
    };
    const listed = await listProjectArtifacts(project, [tasks[0]], [], {}, noArtifactFetch);
    assert.equal(listed.artifacts.length, 1);
    assert.equal(listed.artifacts[0].view, view);
    assert.equal(listed.artifacts[0].can_open, false);
    assert.equal(listed.artifacts[0].can_download, true);
    let opened = false;
    const opening = openProjectArtifact(
      project,
      [tasks[0]],
      [],
      { viewer_id: listed.artifacts[0].viewer_id },
      () => {
        opened = true;
        return true;
      },
      noArtifactFetch,
    );
    if (view === "pdf") await opening;
    else await assert.rejects(opening);
    assert.equal(opened, view === "pdf");
  }
});

test("Experiment inspection filters same-node tasks and watchers by the open graph target", () => {
  const project = projectFixture();
  const targets = [
    { kind: "main" },
    { kind: "branch", branch_id: "one" },
    { kind: "branch", branch_id: "two" },
  ];
  const watchers = targets.map((target, index) => ({
    watcher_id: `watch-${index}`,
    graph_target: target,
    continuation: { control_node_id: "exp-1" },
    created_at: "2026-10-06T10:00:00Z",
  }));
  const tasks = targets.flatMap((target, index) => [
    {
      status_message: "",
      operation_id: `control-${index}`,
      graph_target: target,
      request: { control_node_id: "exp-1" },
      created_at: "2026-10-06T10:00:00Z",
    },
    {
      status_message: "",
      operation_id: `chat-${index}`,
      graph_target: target,
      kind: "node_chat",
      request: { node_id: "exp-1", patch_kind: "experiment_loop" },
      created_at: "2026-10-06T10:00:00Z",
    },
  ]);
  targets.forEach((target, index) => {
    const result = inspectProjectExperiment({ ...project, graph_target: target }, tasks, watchers, {
      experiment_id: "exp-1",
    });
    assert.deepEqual(
      result.tasks.map((row) => row.task_id),
      [`control-${index}`, `chat-${index}`],
    );
    assert.deepEqual(
      result.watchers.map((row) => row.watcher_id),
      [`watch-${index}`],
    );
  });
});

test("artifact search covers the Artifacts panel without repeating what turns already show", async () => {
  const project = projectFixture();
  const { tasks } = artifactFixtures();
  const saved = (id, artifactId, node) => ({
    id,
    name: `${id}.html`,
    kind: "artifact",
    created_at: "2026-08-31T10:00:00Z",
    path: null,
    operation_id: null,
    artifact_id: artifactId,
    episode_id: null,
    episode_mode: null,
    source_chat_href: null,
    source_node_id: node,
    viewer_url: null,
    view: "html",
    available: true,
    can_download: true,
    download_url: null,
    can_open: true,
    unavailable_reason: null,
  });
  const source = {
    ...noArtifactFetch,
    loadSavedArtifacts: async () => [
      saved("artifact:task-1:artifact-1", "artifact-1", "hyp-1"),
      saved("artifact:old", "old", "hyp-1"),
    ],
  };
  const listed = await listProjectArtifacts(project, [tasks[0]], [], {}, source);
  // The panel's copy of the turn's artifact marks it; only the panel-only entry is added.
  const names = listed.artifacts.map((record) => record.name);
  assert.deepEqual(names.sort(), ["artifact:old.html", "calibration.html"]);
  assert.ok(listed.artifacts.every((record) => record.in_artifacts_panel));
  const old = listed.artifacts.find((record) => record.name === "artifact:old.html");
  assert.equal(
    (await listProjectArtifacts(project, [tasks[0]], [], { node_id: "hyp-1" }, source)).total,
    2,
  );
  const opened = [];
  await openProjectArtifact(
    project,
    [tasks[0]],
    [],
    { viewer_id: old.viewer_id },
    (record) => opened.push(record.artifact_id) > 0,
    source,
  );
  assert.deepEqual(opened, ["old"]);
  // Listed while its task was old, opened after the task entered the recent window.
  const turnSaved = { ...saved("artifact:task-1:artifact-1", "artifact-1", "hyp-1") };
  turnSaved.source_chat_href = "#/projects/project-1?view=chats&chat=chat-old";
  const panelOnly = { ...source, loadSavedArtifacts: async () => [turnSaved] };
  const before = await listProjectArtifacts(project, [], [], { chat_id: "chat-old" }, panelOnly);
  assert.equal(before.total, 1);
  opened.length = 0;
  await openProjectArtifact(
    project,
    [tasks[0]],
    [],
    { viewer_id: before.artifacts[0].viewer_id },
    (record) => opened.push(record.artifact_id) > 0,
    panelOnly,
  );
  assert.deepEqual(opened, ["artifact-1"]);
});

test("voice and WebMCP hosts read one playbook, within the backend's size limit", async () => {
  const [tool] = playbookToolDefinitions();
  const result = JSON.parse((await tool.execute({})).content[0].text);
  assert.equal(result.playbook, RCP_PLAYBOOK);
  // src/rcp/limits.py VOICE_PLAYBOOK_MAX_CHARS refuses a longer voice session request.
  assert.ok(RCP_PLAYBOOK.length <= 8 * 1024);
});
