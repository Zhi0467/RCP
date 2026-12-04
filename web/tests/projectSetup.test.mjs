import assert from "node:assert/strict";
import { after, test } from "node:test";
import { readFile } from "node:fs/promises";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { prerenderToNodeStream } from "react-dom/static";
import { createServer } from "vite";

import {
  assertSupportedProjectCreationIntent,
  buildTeamProvisioningRequest,
  defaultRepositoryName,
  formatCommandArgv,
  githubRepositoryName,
  invalidProjectProvisioningHash,
  machineCardName,
  parseProjectSetupRoute,
  projectMoveSetupHash,
  projectProvisioningHash,
  projectProvisioningRequestId,
  repositoryFolderName,
  repositoryPickerPresentation,
  provedRoute,
  selectedProjectCreationIntent,
  stateRepositoryAfterRemoval,
  stateRepositoryAfterRename,
  withDefaultRepositoryName,
  agentCliFoldTone,
  agentCliRows,
  agentCliStopTitle,
} from "../src/projects/projectSetupModel.ts";
import { appStylesheet, withResolvedTypeScale } from "./appStylesheet.mjs";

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
/** Markup once every lazy part has loaded. */
const renderLoadedMarkup = async (element) => {
  const { prelude } = await prerenderToNodeStream(
    React.createElement(ResourceRuntime, null, element),
  );
  let html = "";
  for await (const chunk of prelude) html += chunk;
  return html;
};
const { ProjectSetup, RepositoryEditor } = await server.ssrLoadModule(
  "/src/projects/ProjectSetup.tsx",
);
const { ProjectSettings } = await server.ssrLoadModule("/src/projects/ProjectSettings.tsx");
const {
  TransferProjectSetup,
  TransferRepositoryPolicy,
  transferActiveWorkSummary,
  transferFinished,
  transferRelayFailure,
  transferTargetIsReady,
} = await server.ssrLoadModule("/src/projects/TransferProjectSetup.tsx");
const { projectProvisioningCreateModeAvailable, TeamProjectSetup } = await server.ssrLoadModule(
  "/src/projects/TeamProjectSetup.tsx",
);
const { ProvisioningStatus, gitWriteFact } = await server.ssrLoadModule(
  "/src/projects/ProvisioningStatus.tsx",
);

after(() => server.close());

const repositories = [
  { id: 1, alias: "research" },
  { id: 2, alias: "analysis" },
  { id: 3, alias: "paper" },
];

test("removing the canonical repository selects the first remaining alias", () => {
  assert.equal(stateRepositoryAfterRemoval(repositories, 1, "research"), "analysis");
});

test("repository removal preserves another selection and handles an empty remainder", () => {
  assert.equal(stateRepositoryAfterRemoval(repositories, 2, "research"), "research");
  assert.equal(stateRepositoryAfterRemoval([repositories[0]], 1, "research"), "");
});

test("a repository's default name comes from its folder or GitHub repository", () => {
  assert.equal(repositoryFolderName("/Users/me/Plasticity Code/"), "Plasticity Code");
  assert.equal(githubRepositoryName("git@github.com:lab/RL_Agent.git"), "RL_Agent");
  assert.equal(githubRepositoryName("https://github.com/lab/state"), "state");
  assert.equal(githubRepositoryName("https://github.com/lab"), "");
  assert.equal(defaultRepositoryName(["Plasticity Code"], []), "plasticity-code");
  assert.equal(defaultRepositoryName(["2024_runs"], []), "runs");
  assert.equal(defaultRepositoryName(["", "Continual RL"], []), "continual-rl");
  assert.equal(defaultRepositoryName(["", ""], []), "research");
  assert.equal(defaultRepositoryName(["state"], ["state", "state-2"]), "state-3");
  const long = defaultRepositoryName(["x".repeat(80)], ["x".repeat(48)]);
  assert.match(long, /^[a-z][a-z0-9-]{0,47}$/);
  assert.notEqual(long, "x".repeat(48));
});

test("only an untyped draft name follows its source, and the canonical choice follows it", () => {
  const drafts = [
    { id: 1, alias: "research", nameEdited: false },
    { id: 2, alias: "code", nameEdited: true },
  ];
  const renamed = withDefaultRepositoryName(drafts, 1, ["Code"]);
  assert.deepEqual(
    renamed.map((draft) => draft.alias),
    ["code-2", "code"],
  );
  assert.deepEqual(withDefaultRepositoryName(drafts, 2, ["other"]), drafts);
  assert.equal(stateRepositoryAfterRename(drafts, renamed, "research"), "code-2");
  assert.equal(stateRepositoryAfterRename(drafts, renamed, "code"), "code");
});

test("only desktop local repositories offer the native folder picker", () => {
  assert.deepEqual(repositoryPickerPresentation("local", true), {
    showPicker: true,
    showSshBrowser: false,
    hint: null,
  });
  assert.deepEqual(repositoryPickerPresentation("local", false), {
    showPicker: false,
    showSshBrowser: false,
    hint: "Paste an absolute path. Finder selection is available in the desktop app.",
  });
  assert.deepEqual(repositoryPickerPresentation("ssh", true), {
    showPicker: false,
    showSshBrowser: true,
    hint: null,
  });
  assert.deepEqual(repositoryPickerPresentation("ssh", false), {
    showPicker: false,
    showSshBrowser: true,
    hint: null,
  });
});

test("SSH repositories retain manual paths and offer the bounded remote browser", () => {
  const html = renderMarkup(
    React.createElement(RepositoryEditor, {
      repository: {
        id: 8,
        alias: "gpu",
        location: "ssh",
        path: "/home/alice/paper",
        host: "alice@gpu.example",
      },
      canonical: false,
      only: true,
      onCanonical() {},
      onChange() {},
    }),
  );

  assert.match(html, /value="\/home\/alice\/paper"/);
});

test("a lone repository has no name field; a second repository shows one", () => {
  const editor = (only) =>
    renderMarkup(
      React.createElement(RepositoryEditor, {
        repository: {
          id: 9,
          alias: "plasticity",
          nameEdited: false,
          location: "local",
          path: "/Users/example/plasticity",
          host: "",
        },
        canonical: true,
        only,
        onCanonical() {},
        onChange() {},
      }),
    );
  assert.doesNotMatch(editor(true), /<input[^>]*value="plasticity"/);
  assert.match(editor(false), /<input[^>]*value="plasticity"/);
});

test("the folder picker does not introduce sub-10px primary or status text", async () => {
  const styles = withResolvedTypeScale(appStylesheet());
  const start = styles.indexOf(".path-picker {");
  const end = styles.indexOf(".machine-writable-paths {", start);

  assert.ok(start >= 0 && end > start);
  assert.doesNotMatch(styles.slice(start, end), /font-size:\s*[0-9](?:\.[0-9]+)?px/);
});

test("the repository path label targets only its input while the picker stays a sibling", () => {
  const originalWindow = globalThis.window;
  globalThis.window = { __TAURI_INTERNALS__: {} };
  try {
    const html = renderMarkup(
      React.createElement(RepositoryEditor, {
        repository: {
          id: 7,
          alias: "research",
          location: "local",
          path: "/Users/example/research",
          host: "",
        },
        canonical: true,
        only: true,
        onCanonical() {},
        onChange() {},
      }),
    );
    const labelStart = html.indexOf('<label for="repository-path-7">');
    const labelEnd = html.indexOf("</label>", labelStart);
    const inputStart = html.indexOf('id="repository-path-7"', labelEnd);

    assert.ok(labelStart >= 0);
    assert.ok(labelEnd > labelStart);
    assert.ok(inputStart > labelEnd);
  } finally {
    if (originalWindow === undefined) delete globalThis.window;
    else globalThis.window = originalWindow;
  }
});

const personalCreation = {
  requires_authenticated_member: false,
  intents: [
    {
      intent: "use_existing_checkout_personally",
      eligible: true,
      preselected: true,
      primary_action_label: "Use existing checkout",
      required_fields: ["name", "repositories", "state_repository", "execution", "confirmed"],
      pinned_source_project_id: null,
      unavailable_reason: null,
    },
    {
      intent: "create_shared_team_project",
      eligible: false,
      preselected: false,
      primary_action_label: "Create shared team project",
      required_fields: ["machines", "repositories", "provider_checks"],
      pinned_source_project_id: null,
      unavailable_reason: "Connect to a team space.",
    },
    {
      intent: "move_personal_project_to_team",
      eligible: false,
      preselected: false,
      primary_action_label: "Move to team space",
      required_fields: [],
      pinned_source_project_id: null,
      unavailable_reason: "Not available yet.",
    },
  ],
};

const teamCreation = {
  requires_authenticated_member: true,
  intents: personalCreation.intents.map((intent) => ({
    ...intent,
    eligible: intent.intent === "create_shared_team_project",
    preselected: intent.intent === "create_shared_team_project",
    unavailable_reason:
      intent.intent === "create_shared_team_project" ? null : intent.unavailable_reason,
  })),
};

test("the backend selects one setup intent and its primary label", () => {
  assert.equal(selectedProjectCreationIntent(personalCreation), "use_existing_checkout_personally");

  assert.throws(
    () => selectedProjectCreationIntent({ requires_authenticated_member: false, intents: [] }),
    /did not select/,
  );
  assert.doesNotThrow(() =>
    assertSupportedProjectCreationIntent(teamCreation, "create_shared_team_project"),
  );
  assert.throws(
    () =>
      assertSupportedProjectCreationIntent(
        {
          ...teamCreation,
          intents: teamCreation.intents.map((intent) =>
            intent.intent === "create_shared_team_project"
              ? { ...intent, required_fields: ["invented_field"] }
              : intent,
          ),
        },
        "create_shared_team_project",
      ),
    /field contract/,
  );
  assert.throws(
    () =>
      assertSupportedProjectCreationIntent(
        {
          ...teamCreation,
          intents: teamCreation.intents.map((intent) =>
            intent.intent === "create_shared_team_project"
              ? { ...intent, required_fields: ["machines", "machines", "repositories"] }
              : intent,
          ),
        },
        "create_shared_team_project",
      ),
    /field contract/,
  );
});

test("personal and team setup use one visible wizard route with plainly named intents", () => {
  const personal = renderMarkup(
    React.createElement(ProjectSetup, {
      projectCreation: personalCreation,
      onCancel() {},
      onCreated() {},
    }),
  );
  const team = renderMarkup(
    React.createElement(ProjectSetup, {
      projectCreation: teamCreation,
      onCancel() {},
      onCreated() {},
    }),
  );

  for (const html of [personal, team]) {
    assert.equal((html.match(/class="setup-shell/g) ?? []).length, 1);
    assert.match(html, /role="group"/);
    assert.match(html, /aria-pressed="true"/);
    assert.match(html, /aria-current="step"/);
  }
});

test("a provisioning request deep link accepts only one canonical UUID4", () => {
  const requestId = "11111111-1111-4111-8111-111111111111";
  assert.equal(projectProvisioningHash(requestId), `#/projects/new?request=${requestId}`);
  assert.equal(projectProvisioningRequestId(projectProvisioningHash(requestId)), requestId);
  assert.equal(projectProvisioningRequestId("#/projects/new?request=../other"), null);
  assert.equal(invalidProjectProvisioningHash("#/projects/new?request=../other"), true);
  assert.equal(invalidProjectProvisioningHash("#/projects/new"), false);
  assert.equal(projectProvisioningRequestId("#/projects/other"), null);
});

test("move setup links pin the source and round-trip the linked request identities", () => {
  const sourceProjectId = "11111111-1111-4111-8111-111111111111";
  const sourceRequestId = "33333333-3333-4333-8333-333333333333";
  const targetRequestId = "44444444-4444-4444-8444-444444444444";
  const hash = projectMoveSetupHash({
    sourceProjectId,
    sourceRequestId,
    targetRequestId,
  });

  assert.equal(
    hash,
    `#/projects/new?intent=move_personal_project_to_team&source_project_id=${sourceProjectId}&source_request_id=${sourceRequestId}&target_request_id=${targetRequestId}`,
  );
  assert.deepEqual(parseProjectSetupRoute(hash), {
    kind: "move",
    intent: "move_personal_project_to_team",
    sourceProjectId,
    sourceRequestId,
    targetRequestId,
  });
  assert.deepEqual(parseProjectSetupRoute(projectMoveSetupHash({ sourceProjectId })), {
    kind: "move",
    intent: "move_personal_project_to_team",
    sourceProjectId,
    sourceRequestId: null,
    targetRequestId: null,
  });
  assert.throws(
    () => projectMoveSetupHash({ sourceProjectId: "../other" }),
    /Source project identity must be a canonical UUID4/,
  );
});

test("move setup links fail closed for missing, forged, or duplicate identities", () => {
  assert.deepEqual(parseProjectSetupRoute("#/projects/new?intent=move_personal_project_to_team"), {
    kind: "invalid",
    reason: "invalid_move_route",
  });
  assert.deepEqual(
    parseProjectSetupRoute(
      "#/projects/new?intent=move_personal_project_to_team&source_project_id=../other",
    ),
    { kind: "invalid", reason: "invalid_move_route" },
  );
  assert.deepEqual(
    parseProjectSetupRoute(
      "#/projects/new?intent=move_personal_project_to_team&source_project_id=11111111-1111-4111-8111-111111111111&source_project_id=22222222-2222-4222-8222-222222222222",
    ),
    { kind: "invalid", reason: "invalid_move_route" },
  );
  assert.deepEqual(
    parseProjectSetupRoute(
      "#/projects/new?intent=move_personal_project_to_team&source_project_id=11111111-1111-4111-8111-111111111111&transfer_request_id=22222222-2222-4222-8222-222222222222",
    ),
    { kind: "invalid", reason: "invalid_move_route" },
  );
  assert.deepEqual(
    parseProjectSetupRoute(
      "#/projects/new?intent=move_personal_project_to_team&source_project_id=11111111-1111-4111-8111-111111111111&source_request_id=33333333-3333-4333-8333-333333333333",
    ),
    { kind: "invalid", reason: "invalid_move_route" },
  );
  assert.equal(
    invalidProjectProvisioningHash(
      "#/projects/new?intent=move_personal_project_to_team&source_project_id=11111111-1111-4111-8111-111111111111",
    ),
    false,
  );
  assert.throws(
    () =>
      projectMoveSetupHash({
        sourceProjectId: "11111111-1111-4111-8111-111111111111",
        sourceRequestId: "33333333-3333-4333-8333-333333333333",
      }),
    /created as one pair/,
  );
});

const moveCreation = {
  ...personalCreation,
  intents: personalCreation.intents.map((intent) =>
    intent.intent === "move_personal_project_to_team"
      ? {
          ...intent,
          eligible: true,
          preselected: false,
          required_fields: ["source_project", "team_connection"],
          unavailable_reason: null,
        }
      : { ...intent, eligible: false, preselected: false },
  ),
};

test("the move route is consumed by the one wizard and locks its intent", async () => {
  const originalWindow = globalThis.window;
  globalThis.window = { __TAURI_INTERNALS__: {} };
  try {
    const html = await renderLoadedMarkup(
      React.createElement(ProjectSetup, {
        projectCreation: moveCreation,
        setupRoute: parseProjectSetupRoute(
          "#/projects/new?intent=move_personal_project_to_team&source_project_id=11111111-1111-4111-8111-111111111111",
        ),
        onCancel() {},
        onCreated() {},
      }),
    );

    assert.match(html, /11111111-1111-4111-8111-111111111111/);
    assert.match(html, /aria-pressed="true"/);
    assert.match(html, /disabled=""/);
  } finally {
    if (originalWindow === undefined) delete globalThis.window;
    else globalThis.window = originalWindow;
  }
});

test("invalid setup routes fail visibly without mounting a setup form", () => {
  const html = renderMarkup(
    React.createElement(ProjectSetup, {
      projectCreation: personalCreation,
      setupRoute: { kind: "invalid", reason: "invalid_move_route" },
      onCancel() {},
      onCreated() {},
    }),
  );
  assert.match(html, /role="alert"/);

  assert.doesNotMatch(html, /<form|<input/);
});

test("move active-work counts use backend active and live booleans", () => {
  assert.deepEqual(
    transferActiveWorkSummary(
      [
        { active: true, status: "succeeded" },
        { active: false, status: "running" },
      ],
      [
        { live: true, status: "completed" },
        { live: false, status: "active" },
      ],
    ),
    { activeTaskCount: 1, liveEpisodeCount: 1, totalCount: 2 },
  );
});

test("move target readiness requires a saved origin, not a saved operator route", () => {
  const ready = {
    connection_id: "team-1",
    expected_space_id: "space-team-1",
    local_origin: "https://rcp-team-1.localhost:9001",
    operator_route: null,
  };
  assert.equal(transferTargetIsReady(ready), true);
  assert.equal(transferTargetIsReady({ ...ready, local_origin: null }), false);
  assert.equal(transferTargetIsReady(null), false);
});

test("move completion renders the native cross-space decision", () => {
  assert.equal(
    transferFinished({
      source: { finished: false },
      target: { finished: false },
      finished: true,
    }),
    true,
  );
  assert.equal(
    transferFinished({
      source: { finished: true },
      target: { finished: true },
      finished: false,
    }),
    false,
  );
  assert.equal(transferFinished(null), false);
});

test("move relay failures stay loud and point to the explicit manual path", () => {
  const failed = transferRelayFailure({
    exit_code: 17,
    proof_verified: false,
    cleanup_acknowledged: false,
  });

  assert.match(failed, /code 17/);

  assert.equal(
    transferRelayFailure({
      exit_code: 0,
      proof_verified: true,
      cleanup_acknowledged: true,
    }),
    null,
  );
  assert.equal(transferRelayFailure(null), null);
});

function settingsProject() {
  const permissions = {
    read_graph: true,
    read_research_md: true,
    read_repositories: "run_scope",
    read_conversations: "none",
    write_graph_patch: false,
    write_project_files: false,
  };
  const profile = {
    provider: "codex",
    model: "",
    reasoning: "medium",
    run_on: "local",
    permissions,
  };
  const metric = {
    bytes: 0,
    count: 0,
    limits: { max_bytes: 1, max_count: 1, ttl_seconds: 1 },
    reclaimable_bytes: 0,
    reclaimable_count: 0,
  };
  return {
    id: "11111111-1111-4111-8111-111111111111",
    name: "Personal project",
    state_repository: "research",
    run_on: "local",
    default_run_truth_scope: ["research"],
    default_auto_research_invocation_ceiling: 10,
    repositories: [{ alias: "research", machine: "local", path: "/repo" }],
    machines: [
      {
        machine_id: "local",
        compute: null,
        compute_probes: { scheduler: null, helper: null },
        removable: false,
      },
    ],
    agent_profiles: {
      node_chat: profile,
      project_chat: profile,
      paper_coach: profile,
      orchestrator: profile,
    },
    providers: {},
    provider_readiness: {},
    cache_metrics: { remote_sources: metric, session_slices: metric },
  };
}

test("copyable server argv preserves exact token boundaries", () => {
  assert.equal(
    formatCommandArgv(["/usr/local/bin/rcp", "server", "path with spaces", "a'b"]),
    "/usr/local/bin/rcp server 'path with spaces' 'a'\\''b'",
  );
});

test("agent CLIs fold every role onto one row per CLI and machine, most basic need first", () => {
  const check = (overrides) => ({
    provider: "codex",
    provider_label: "Codex",
    machine_id: "m1",
    ready: false,
    needs: null,
    version: null,
    diagnostic: null,
    ...overrides,
  });
  const name = (id) => ({ m1: "Server", m2: "GPU" })[id];

  const ready = agentCliRows(
    [check({ ready: true, version: "1.2.3" }), check({ ready: true, version: "1.2.3" })],
    name,
    false,
  );
  assert.deepEqual(
    ready.map((row) => [row.label, row.version, row.tone]),
    [["Codex", "1.2.3", "ready"]],
  );

  const mixed = agentCliRows(
    [
      check({ ready: true }),
      check({ needs: "sign_in", diagnostic: "not signed in" }),
      check({ needs: "install" }),
      check({ provider: "claude", provider_label: "Claude", machine_id: "m2" }),
    ],
    name,
    true,
  );
  assert.deepEqual(
    mixed.map((row) => [row.label, row.tone]),
    [
      ["Codex · Server", "needs"],
      ["Claude · GPU", "checking"],
    ],
  );
  assert.equal(mixed[0].detail, null);
  const signIn = agentCliRows(
    [
      check({ needs: "settings", diagnostic: "model" }),
      check({ needs: "sign_in", diagnostic: "login" }),
    ],
    name,
    false,
  );
  assert.equal(signIn[0].detail, "login");
  assert.deepEqual(
    [signIn[0].need, signIn[0].provider, signIn[0].machineId],
    ["sign_in", "codex", "m1"],
  );
  assert.notEqual(agentCliStopTitle(mixed), null);
  assert.equal(agentCliStopTitle(ready), null);
  assert.equal(agentCliFoldTone([{ tone: "checking" }, { tone: "needs" }]), "needs");
  assert.equal(agentCliFoldTone([{ tone: "ready" }, { tone: "ready" }]), "ready");
  assert.equal(agentCliRows([check({ diagnostic: "old record" })], name, false)[0].tone, "failed");
  assert.equal(agentCliRows([check({})], name, false)[0].tone, "waiting");
});

test("a deep-linked request blocks the blank create form before its durable read", () => {
  const originalWindow = globalThis.window;
  globalThis.window = {
    location: {
      hash: "#/projects/new?request=11111111-1111-4111-8111-111111111111",
      origin: "http://127.0.0.1:8421",
    },
  };
  try {
    const html = renderMarkup(
      React.createElement(TeamProjectSetup, {
        intentChooser: React.createElement("div", null, "intent chooser"),
        onCancel() {},
        onCreated() {},
      }),
    );

    assert.doesNotMatch(html, /<form/);
  } finally {
    if (originalWindow === undefined) delete globalThis.window;
    else globalThis.window = originalWindow;
  }
  assert.equal(projectProvisioningCreateModeAvailable(true, true, false), false);
  assert.equal(projectProvisioningCreateModeAvailable(false, true, false), false);
  assert.equal(projectProvisioningCreateModeAvailable(false, false, false), true);
});

test("the team request derives truth scopes while preserving machine and provider intent", () => {
  const request = buildTeamProvisioningRequest({
    name: " Shared project ",
    stateRepository: "paper",
    defaultAutoResearchInvocationCeiling: 10,
    machines: [
      { machine_id: "card-server", central_root: null },
      { machine_id: "card-gpu", central_root: "/srv/rcp" },
    ],
    repositories: [
      {
        alias: "paper",
        source: "https://github.com/OpenAI/RCP.git",
        machine_id: "card-server",
      },
      {
        alias: "private-notes",
        source: "git@github.com:OpenAI/private-notes.git",
        machine_id: "card-gpu",
      },
    ],
    providerChecks: [
      {
        profile: "node_chat",
        provider: "codex",
        runtime_id: "codex:exec",
        model: "gpt-5.6-luna",
        reasoning: "medium",
        machine_id: "card-server",
      },
    ],
  });

  assert.equal(request.name, "Shared project");
  assert.deepEqual(request.project_truth_scope, ["paper", "private-notes"]);
  // Agents read every repository, so the create API's default is the whole scope.
  assert.deepEqual(request.default_run_truth_scope, ["paper", "private-notes"]);
  assert.equal(request.repositories[0].source, "https://github.com/OpenAI/RCP.git");
  assert.deepEqual(request.machines, [
    { machine_id: "card-server", central_root: null },
    { machine_id: "card-gpu", central_root: "/srv/rcp" },
  ]);
  assert.deepEqual(
    request.repositories.map(({ alias, machine_id }) => [alias, machine_id]),
    [
      ["paper", "card-server"],
      ["private-notes", "card-gpu"],
    ],
  );
  assert.equal(request.provider_checks[0].machine_id, "card-server");
});

test("a machine shows by its card name and by its id only when the card is unknown", () => {
  const cards = [{ machine_id: "card-gpu", name: "GPU box" }];
  assert.equal(machineCardName(cards, "card-gpu"), "GPU box");
  assert.equal(machineCardName(cards, "card-gone"), "card-gone");
});

test("the provisioning view renders backend answers and offers Set up only to its authorizer", async () => {
  const request = {
    request_id: "11111111-1111-4111-8111-111111111111",
    kind: "create_team_project",
    status: "operator_action_needed",
    status_label: "Operator action needed",
    next_action: "Grant repository write access, then resume setup.",
    can_run_setup: true,
    can_start_setup: false,
    setup_running: false,
    can_review: false,
    can_cancel: false,
    target_space_id: "space-1",
    proposed_project_id: "project-1",
    name: "Shared project",
    state_repository: "paper",
    project_truth_scope: ["paper"],
    default_run_truth_scope: ["paper"],
    default_auto_research_invocation_ceiling: 10,
    authorized_by: { space_id: "space-1", user_id: "alice", display_name: "Alice" },
    machines: [
      {
        machine_id: "card-server",
        intended_central_root: "/var/lib/rcp/projects/project-1",
        resolved_central_root: "/var/lib/rcp/projects/project-1",
        ready: true,
        status_label: "Ready",
      },
    ],
    repositories: [
      {
        alias: "paper",
        repository: { identity: "openai/rcp" },
        https_clone_url: "https://github.com/openai/rcp.git",
        ssh_clone_url: "git@github.com:openai/rcp.git",
        settings_url: "https://github.com/openai/rcp/settings/keys",
        machine_id: "card-server",
        intended_path: "/var/lib/rcp/projects/project-1/paper",
        resolved_path: "/var/lib/rcp/projects/project-1/paper",
        checkout_disposition: "request_created",
        status: "operator_action_needed",
        status_label: "Operator action needed",
        ready: false,
        commit: "a".repeat(40),
        write_verified: false,
        deploy_key_label: "rcp:space-1:project-1:paper",
        public_key_fingerprint: "SHA256:key",
        checked_at: "2026-08-30T00:00:00Z",
        diagnostic: null,
      },
    ],
    provider_checks: [
      {
        profile: "node_chat",
        provider: "codex",
        runtime_id: "codex:exec",
        model: "gpt-5.6-luna",
        reasoning: "medium",
        machine_id: "card-server",
        status: "ready",
        status_label: "Provider ready",
        ready: true,
        binary_path: "/usr/local/bin/codex",
        version: "1.0",
        resolved_runtime_id: "codex:exec",
        execution_account: "rcp",
        checked_at: "2026-08-30T00:00:00Z",
        diagnostic: null,
      },
    ],
    readiness: {
      machines_ready: 1,
      machines_total: 1,
      repositories_ready: 0,
      repositories_total: 1,
      providers_ready: 1,
      providers_total: 1,
      all_ready: false,
    },
    diagnostic: "Exact backend diagnostic",
    operator_action: {
      number: 4,
      title: "Grant repository write access",
      message: "Add this public deploy key with Allow write access.",
      performed_by: "human",
      target: {
        kind: "external_service",
        service: "github.com",
        resource: "openai/rcp",
        destination_url: "https://github.com/openai/rcp/settings/keys",
        required_authority_role: "repository administrator",
      },
      purpose: "Authorize the central checkout.",
      phase: "deploy_key",
      state: "operator_action_needed",
      expected_success: "The write check succeeds.",
      actions: [{ kind: "external", instruction: "Enable Allow write access." }],
      fields: [{ name: "public_key", value: "ssh-ed25519 public" }],
      resume_argv: ["rcp", "server", "project", "provision", "request with space"],
    },
    operator_argv: ["rcp", "server", "project", "provision", "request with space"],
    final_review: null,
    cancellation_disposition: null,
    revision: 3,
    created_at: "2026-08-30T00:00:00Z",
    updated_at: "2026-08-30T00:00:00Z",
    setup_started_at: "2026-08-30T00:00:00Z",
    completed_at: null,
    cancelled_at: null,
  };
  const noop = () => {};
  const operatorHtml = renderMarkup(
    React.createElement(ProvisioningStatus, {
      request,
      busy: null,
      onSetup: noop,
      onCancel: noop,
      onComplete: noop,
    }),
  );

  assert.match(operatorHtml, /Exact backend diagnostic/);
  assert.match(operatorHtml, /openai\/rcp/);
  assert.match(operatorHtml, /\/var\/lib\/rcp\/projects\/project-1\/paper/);

  assert.doesNotMatch(operatorHtml, /deploy_key|operator_action_needed/);
  assert.match(operatorHtml, /card-server/);
  assert.doesNotMatch(operatorHtml, /provisioning-setup-button|operator-route-card/);
  assert.match(operatorHtml, /provisioning-operator-action/);
  assert.doesNotMatch(operatorHtml, /request with space/);
  assert.doesNotMatch(operatorHtml, /provisioning-grant/);

  const grant = {
    add_url: "https://github.com/openai/rcp/settings/keys",
    title: "rcp:space-1:project-1:paper",
    key: "ssh-ed25519 public",
    fingerprint: "SHA256:key",
  };
  const grantHtml = renderMarkup(
    React.createElement(ProvisioningStatus, {
      request: {
        ...request,
        repositories: request.repositories.map((repository) => ({
          ...repository,
          deploy_key_grant: grant,
        })),
      },
      busy: null,
      onSetup: noop,
      onCancel: noop,
      onComplete: noop,
    }),
  );
  assert.equal(grantHtml.match(/class="provisioning-grant"/g)?.length, 1);
  assert.match(grantHtml, /href="https:\/\/github.com\/openai\/rcp\/settings\/keys"/);
  assert.match(grantHtml, /rcp:space-1:project-1:paper/);
  assert.doesNotMatch(grantHtml, /provisioning-operator-action/);

  const authorizerHtml = renderMarkup(
    React.createElement(ProvisioningStatus, {
      request: { ...request, can_start_setup: true, setup_running: true },
      busy: null,
      onSetup: noop,
      onCancel: noop,
      onComplete: noop,
    }),
  );
  assert.equal(authorizerHtml.match(/provisioning-setup-button/g)?.length, 1);
  assert.match(authorizerHtml, /provisioning-setup-button"[^>]*disabled/);

  const namedHtml = renderMarkup(
    React.createElement(ProvisioningStatus, {
      request,
      spaceMachines: [
        { machine_id: "card-server", name: "Lab server", host: "", os_account: "rcp" },
      ],
      busy: null,
      onSetup: noop,
      onCancel: noop,
      onComplete: noop,
    }),
  );
  const namedLedger = namedHtml.slice(namedHtml.indexOf('class="provisioning-checklist"'));
  assert.match(namedLedger, /Lab server/);
  assert.doesNotMatch(namedLedger, /card-server/);

  const readyRequest = {
    ...request,
    status: "ready_for_review",
    status_label: "Ready for review",
    next_action: "Review the prepared project.",
    can_run_setup: false,
    can_review: true,
    diagnostic: null,
    operator_action: null,
    repositories: request.repositories.map((repository) => ({
      ...repository,
      status: "ready",
      status_label: "Git write ready",
      ready: true,
      write_verified: true,
    })),
    readiness: {
      ...request.readiness,
      repositories_ready: 1,
      all_ready: true,
    },
    final_review: {
      digest: "b".repeat(64),
      proposed_project_id: "project-1",
      authorized_by: { space_id: "space-1", user_id: "alice", display_name: "Alice" },
      ready_at: "2026-08-30T00:00:00Z",
    },
  };
  const readyHtml = renderMarkup(
    React.createElement(ProvisioningStatus, {
      request: readyRequest,
      busy: null,
      onSetup: noop,
      onCancel: noop,
      onComplete: noop,
    }),
  );

  const finalReviewHtml = readyHtml.slice(readyHtml.indexOf('class="provisioning-final-review"'));
  // The ledger above the review keeps the resolved paths; the review itself
  // does not repeat them.
  assert.match(readyHtml, /\/var\/lib\/rcp\/projects\/project-1\/paper/);
  assert.doesNotMatch(finalReviewHtml, /\/var\/lib\/rcp\/projects\/project-1\/paper/);

  assert.match(finalReviewHtml, /Alice/);

  for (const file of ["TeamProjectSetup.tsx", "ProvisioningStatus.tsx"]) {
    const source = await readFile(new URL(`../src/projects/${file}`, import.meta.url), "utf8");
    assert.doesNotMatch(source, /request\.status\b/);
  }

  assert.doesNotMatch(operatorHtml, /provisioning-final-review/);
  assert.match(readyHtml, /class="provisioning-final-review"/);
});

test("route proof belongs to the probed connection and only a successful probe", () => {
  const route = { ssh_target: "operator@server.example", mode: "sudo_rcp" };
  const proved = { connection_id: "c1", available: true, route, diagnostic: null };

  assert.deepEqual(provedRoute(proved, "c1"), route);
  assert.equal(provedRoute(proved, "c2"), null);
  assert.equal(provedRoute({ ...proved, available: false }, "c1"), null);
  assert.equal(provedRoute(null, "c1"), null);
});

test("an invalid deep link fails visibly without exposing the create form", () => {
  const originalWindow = globalThis.window;
  globalThis.window = {
    location: {
      hash: "#/projects/new?request=../other",
      origin: "http://127.0.0.1:8422",
    },
  };
  try {
    const html = renderMarkup(
      React.createElement(TeamProjectSetup, {
        intentChooser: React.createElement("div", null, "intent chooser"),
        onCancel() {},
        onCreated() {},
      }),
    );
    assert.match(html, /invalid provisioning request identity/);
    assert.doesNotMatch(html, /<form/);
  } finally {
    if (originalWindow === undefined) delete globalThis.window;
    else globalThis.window = originalWindow;
  }
});

test("Project Settings opens the move route only for a personal project", () => {
  const project = settingsProject();
  const renderSettings = (spaceKind, onMove) =>
    renderMarkup(
      React.createElement(ProjectSettings, {
        apiBase: "/api/projects/project",
        project,
        identity: null,
        onLeftProject() {},
        usage: null,
        onRefreshUsage: async () => {},
        cacheClearDisabled: false,
        onSaved() {},
        onCacheMetricsChange() {},
        onRefreshReadiness: async () => {},
        spaceKind,
        onMovePersonalProjectToTeam: onMove,
      }),
    );

  const personal = renderSettings("personal", () => {});
  const team = renderSettings("team", () => {});

  assert.match(personal, /project-move-to-team/);
  assert.doesNotMatch(team, /project-move-to-team/);
});
