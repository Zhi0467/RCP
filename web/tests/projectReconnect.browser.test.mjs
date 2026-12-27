import assert from "node:assert/strict";
import { realpathSync } from "node:fs";
import { after, before, test } from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";
import { watermarkResponse } from "./watermarks.mjs";
import { episode as baseEpisode } from "./fixtures/campaigns.mjs";
import { timelineFixture } from "./fixtures/timeline.mjs";
import { withEpisodeAnswers } from "./taskAnswers.mjs";
import {
  capabilities,
  message,
  settled,
  threads,
  transcript,
} from "./fixtures/agentThreadsApi.mjs";

let server;
let browser;
let origin;
before(async () => {
  server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    configLoader: "runner",
    server: {
      host: "127.0.0.1",
      port: 0,
      fs: {
        allow: [
          new URL("..", import.meta.url).pathname,
          realpathSync(new URL("../node_modules", import.meta.url)),
        ],
      },
    },
  });
  await server.listen();
  origin = `http://127.0.0.1:${server.httpServer.address().port}`;
  browser = await chromium.launch({ headless: true });
});
after(async () => {
  await browser?.close();
  await server?.close();
});

const HEALTH = {
  status: "ok",
  space_id: "space",
  space_kind: "personal",
  instance_id: "test",
  version: "test-version",
  data_dir_id: "test-data",
};

// Serves one demo project; `state` steers health, connection, and request counts.
async function openDemoProject(t, initialFreshness, options = {}) {
  const context = await browser.newContext(options.viewport ? { viewport: options.viewport } : {});
  t.after(() => context.close());
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  const mainTarget = { kind: "main", branch_id: null };
  const providers = {};
  const profile = { provider: "codex", model: "", reasoning: "high", run_on: "local" };
  const state = {
    connected: options.connected ?? false,
    health: options.health ?? HEALTH,
    signedIn: options.signedIn ?? true,
    member: "human",
    admitted: true,
    projectGate: null,
    indexGate: null,
    projectStatus: 200,
    projectName: null,
    identityGate: null,
    requests: [],
    branchRequested: Promise.withResolvers(),
    reconnectLoads: 0,
    reconnectObservations: 0,
    reconnectRequested: Promise.withResolvers(),
    graphVersion: 0,
    graphRefs: options.graphRefs === undefined ? [] : options.graphRefs,
    branchGate: options.branchGate ?? null,
    chats: options.chats ?? [],
    episodes: options.episodes ?? [],
    watchers: options.watchers ?? [],
    mutations: [],
    renameStatus: 200,
    branchNames: {},
    epoch: "fixture",
    archivedChats: [],
    missingBranches: new Set(),
    taskRefusal: null,
    taskStarts: 0,
    taskListStatus: 200,
    tasks: [],
    watermarkGate: null,
    resourceVersions: {},
    payloadGates: new Map(),
    transcripts: options.transcripts ?? {},
    artifacts: [],
    ownThreads: options.ownThreads ?? [],
    agentThreadsVersion: 1,
    threadTasks: options.threadTasks ?? {},
  };
  const project = (id = "demo", target = mainTarget) => ({
    id,
    name:
      state.branchNames[target.branch_id] ??
      state.projectName ??
      `Project for ${state.member} (${id})`,
    revision: 1,
    graph_target: target,
    graph_head: { target, revision: 1, transition_id: null },
    snapshot_freshness: state.connected ? "fresh" : initialFreshness,
    last_remote_sync_at: state.connected ? "2026-09-01T12:01:00Z" : "2026-09-01T12:00:00Z",
    home_space_id: "space",
    canonical_state: { remote: true, reachable: state.connected },
    graph_mutation: { available: true, reason: null },
    run_on: "local",
    repositories: [],
    machines: [{ alias: "local", host: "" }],
    project_truth_scope: [],
    default_run_truth_scope: [],
    providers,
    agent_profiles: Object.fromEntries(
      ["node_chat", "project_chat", "paper_coach", "orchestrator"].map((k) => [k, profile]),
    ),
    provider_readiness: { local: providers },
    provider_skill_inventories: {},
    skill_catalog: [],
    skill_defaults: { workflow_ids: [], skill_ids: [] },
    experiment_control: {},
    attention: {
      pending_proposal_ids: [],
      open_blocker_ids: [],
      decisions_awaiting_choice_ids: [],
      proposal_actions: {},
      stale_proposal_ids: [],
      refreshable_proposal_ids: [],
      stale_edge_ids: [],
      decision_prior_choices: {},
    },
    counts: {},
    // Old cached responses must not revive the retired agent-authored warning.
    coverage: {
      repositories_seen: [],
      repositories_never_seen: ["legacy-repository"],
      sessions_read: [],
      sessions_skipped: ["legacy-session"],
      note: "Legacy agent-authored coverage claim.",
    },
    graph: {
      revision: 1,
      nodes: {},
      edges: {},
      proposals: {},
      glossary: {},
      ambiguities: {},
      ontology: { types: [], fields: [], relations: [] },
      validation_messages: [],
      belief_transitions: [],
      replay_status: "complete",
    },
    paper: { text: "", sections: [] },
    paper_coach: {},
    validation_messages: [],
  });
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const branchId = url.searchParams.get("branch_id");
    state.requests.push(branchId ? `${path}?branch_id=${branchId}` : path);
    const projectId = path.split("/")[3];
    let json = [];
    if (path === "/api/resource-watermarks") {
      if (state.connected) state.reconnectObservations++;
      // Reachability is part of the graph token, as on the server.
      json = {
        ...watermarkResponse(route.request().postDataJSON(), {
          version: (_id, resource) =>
            resource.name === "graph"
              ? `${state.connected}:${state.graphVersion}`
              : resource.name === "chats"
                ? `chats:${state.archivedChats.join(",")}`
                : (state.resourceVersions[resource.name] ?? "v1"),
        }),
        agent_threads: { version: String(state.agentThreadsVersion) },
        epoch: state.epoch,
      };
      if (state.watermarkGate) await state.watermarkGate.promise;
    } else if (path === "/api/health" || path === "/api/health/details") {
      if (!state.health) return route.abort();
      json = state.health;
    } else if (path === "/api/team/session/exchange") {
      state.signedIn = true;
      json = {
        space_id: "space",
        space_kind: "team",
        user: { user_id: state.member, display_name: "Researcher" },
      };
    } else if (path === "/api/identity" && !state.signedIn) {
      return route.fulfill({ status: 401, json: { detail: "sign in" } });
    } else if (path === "/api/identity") {
      if (state.identityGate) await state.identityGate.promise;
      json = {
        space_id: "space",
        space_kind: state.health.space_kind,
        user: { user_id: state.member, display_name: "Researcher" },
      };
    } else if (/\/graph-refs\/[^/]+\/(name|archived)$/.test(path)) {
      const branch = state.graphRefs.find((ref) => ref.branch_id === path.split("/").at(-2));
      const body = route.request().postDataJSON();
      state.mutations.push({ path, body });
      if (path.endsWith("/name") && state.renameStatus !== 200)
        return route.fulfill({
          status: state.renameStatus,
          json: { detail: { code: "branch_name_taken" } },
        });
      Object.assign(branch, body);
      json = branch;
    } else if (path.endsWith("/graph-refs")) {
      if (state.graphRefs === null)
        return route.fulfill({ status: 503, json: { detail: "unavailable" } });
      json = state.graphRefs;
    } else if (path === "/api/projects") {
      if (state.indexGate) await state.indexGate.promise;
      json = ["demo", "second"].map((id) => ({ id, name: project(id).name, revision: 1 }));
    } else if (/^\/api\/projects\/[^/]+$/.test(path) || path.endsWith("/cached")) {
      if (state.connected) {
        state.reconnectLoads++;
        state.reconnectRequested.resolve();
      }
      if (state.projectStatus !== 200)
        return route.fulfill({ status: state.projectStatus, json: { detail: "unavailable" } });
      if (state.missingBranches.has(branchId))
        return route.fulfill({ status: 404, json: { detail: "Episode graph not found" } });
      const snapshot = project(
        projectId,
        branchId ? { kind: "branch", branch_id: branchId } : mainTarget,
      );
      if (state.projectGate) await state.projectGate.promise;
      if (branchId) state.branchRequested.resolve(branchId);
      if (branchId && state.branchGate) await state.branchGate.promise;
      if (!state.admitted) return route.fulfill({ status: 403, json: { detail: "denied" } });
      json = snapshot;
    } else if (path.endsWith("/readiness")) {
      const { providers, provider_readiness, provider_skill_inventories, agent_profiles } =
        project(projectId);
      json = { providers, provider_readiness, provider_skill_inventories, agent_profiles };
    } else if (path.endsWith("/revision")) {
      if (state.connected) state.reconnectObservations++;
      json = {
        revision: 1,
        snapshot_freshness: project().snapshot_freshness,
        last_remote_sync_at: project().last_remote_sync_at,
        graph_mutation: project().graph_mutation,
      };
    } else if (path === "/api/projects/demo/episodes") json = state.episodes;
    else if (/\/episodes\/[^/]+\/timeline$/.test(path))
      json = timelineFixture(path.split("/").at(-2));
    else if (path === "/api/projects/demo/watchers")
      json = state.watchers.filter(
        (watcher) => (watcher.graph_target.branch_id ?? null) === branchId,
      );
    else if (path.endsWith("/experiment-episodes") || path === "/api/episodes")
      json = { entries: [], unavailable: [] };
    else if (path.endsWith("/chats")) {
      const items = url.searchParams.has("inventory")
        ? state.chats
        : state.chats.filter((chat) => chat.graph_target.branch_id === branchId);
      json = { items, total: items.length, offset: 0, limit: 200 };
    } else if (path.endsWith("/chat-display"))
      json = { archived: state.archivedChats, titles: {}, pinned: [] };
    else if (path === "/api/agent-threads")
      json = {
        threads: state.ownThreads.map((thread) => ({
          ...thread,
          agent: null,
          capabilities: capabilities.project,
          archived: false,
        })),
      };
    else if (path === "/api/agent-threads/running") json = { rows: [], needs: 0, total: 0 };
    else if (/^\/api\/agent-threads\/[^/]+\/archive$/.test(path)) {
      const chatId = path.split("/").at(-2);
      state.archivedChats = route.request().postDataJSON().archived
        ? [...new Set([...state.archivedChats, chatId])]
        : state.archivedChats.filter((id) => id !== chatId);
      json = { archived: state.archivedChats, titles: {}, pinned: [] };
    } else if (/^\/api\/agent-threads\/[^/]+\/transcript$/.test(path)) {
      const id = path.split("/").at(-2);
      if (state.ownThreads.some((thread) => thread.thread_id === id)) {
        json = { ...transcript(id, state.transcripts[id] ?? []), origin: null };
        await state.payloadGates.get(path)?.promise;
        return route.fulfill({ json });
      }
      const found = state.chats.find((chat) => chat.chat_id === id);
      if (!found) return route.fulfill({ status: 404, json: { detail: "Chat not found" } });
      json = { ...found, messages: state.transcripts[found.chat_id] ?? [] };
    } else if (path.endsWith("/tasks") && state.taskListStatus !== 200) {
      return route.fulfill({
        status: state.taskListStatus,
        json: { detail: "Task list unavailable" },
      });
    } else if (path.endsWith("/tasks")) json = state.tasks;
    else if (/^\/api\/agent-threads\/[^/]+\/tasks\/[^/]+$/.test(path))
      json = state.threadTasks[path.split("/").at(-1)] ?? null;
    else if (/\/tasks\/[^/]+$/.test(path) && route.request().method() === "GET")
      json = state.tasks.find((task) => task.operation_id === path.split("/").at(-1)) ?? null;
    else if (/^\/api\/agent-threads\/[^/]+\/turns$/.test(path)) {
      state.taskStarts++;
      if (state.taskQueued) return route.fulfill({ status: 202, json: state.taskQueued });
      if (state.taskRefusal) return route.fulfill({ status: 409, json: state.taskRefusal });
      return route.fulfill({ status: 500, json: { detail: "not modelled" } });
    } else if (path.endsWith("/chat-reads"))
      json = {
        baseline: "2026-01-01T00:00:00+00:00",
        reads: {},
        latest_finished: {},
        archived: state.archivedChats,
      };
    else if (path.endsWith("/usage")) json = { tasks: [], totals: {}, by_provider: [] };
    else if (path.endsWith("/artifacts")) json = state.artifacts;
    else if (path.endsWith("/digest") && options.digest) {
      await options.digest.gate;
      json = options.digest.value;
    } else if (path.endsWith("/digest"))
      json = {
        cursor: 0,
        mark: null,
        target: "main",
        needs_you: [],
        changed: [],
        branches: [],
        reports: [],
        changed_node_ids: [],
        count: 0,
      };
    if (state.payloadGates.has(path)) await state.payloadGates.get(path).promise;
    await route.fulfill({ json });
  });
  const readinessLoaded = page.waitForResponse((response) =>
    new URL(response.url()).pathname.endsWith("/readiness"),
  );
  const authoritativeLoaded = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/api/projects/demo",
  );
  // A test that never reaches these reads must not fail when its page closes.
  readinessLoaded.catch(() => {});
  authoritativeLoaded.catch(() => {});
  if (options.desktop)
    await page.addInitScript((health) => {
      // The native shell, reduced to what the window's refresh path asks of it.
      window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener: () => {} };
      window.__TAURI_INTERNALS__ = {
        transformCallback: () => 1,
        invoke: async (command) =>
          command === "desktop_status" || command === "desktop_reconnect_backend"
            ? { ...health, base_url: location.origin }
            : null,
      };
    }, state.health);
  if (options.initScript) await page.addInitScript(options.initScript);
  await page.goto(`${origin}/#/projects/demo?view=overview`);
  return { page, errors, state, readinessLoaded, authoritativeLoaded };
}

test("a new pending preview shows after the previous one was dismissed at 390px", async (t) => {
  const gates = [Promise.withResolvers(), Promise.withResolvers()];
  t.after(() => gates.forEach((gate) => gate.resolve()));
  const { page, errors, authoritativeLoaded } = await openDemoProject(t, "fresh", {
    connected: true,
    viewport: { width: 390, height: 844 },
  });
  const canonical = await (await authoritativeLoaded).json();
  const previewRevision = canonical.graph_head.revision + 1;
  const dismissalKey = `rcp:staged-preview-pending:demo:${canonical.graph_head.revision}`;
  const ruleset = "rcp.lifecycle.v4";
  const refused = [];
  const failed = [];
  page.on("response", (response) => {
    if (response.status() >= 400) refused.push(`${response.status()} ${response.url()}`);
  });
  page.on("requestfailed", (request) => {
    if (request.failure()?.errorText !== "net::ERR_ABORTED") failed.push(request.url());
  });
  await page.route("**/api/projects/demo/transition-manifest*", (route) =>
    route.fulfill({
      json: {
        ruleset_tag: ruleset,
        triggers: [{ operation: "create_nodes", node_types: [], node_fields: [], relations: [] }],
      },
    }),
  );
  await page.route("**/api/projects/demo/graph-edit-options", (route) =>
    route.fulfill({ json: { node_prefixes: { research_question: "rq" }, relations: [] } }),
  );
  const requests = [];
  await page.route("**/api/projects/demo/sync/preview", async (route) => {
    const request = route.request().postDataJSON();
    const index = requests.push(request) - 1;
    await gates[index].promise;
    const transitionId = String(index + 1).repeat(64);
    await route.fulfill({
      json: {
        projection: {
          head: { ...canonical.graph_head, revision: previewRevision, transition_id: transitionId },
          graph: {
            ...canonical.graph,
            revision: previewRevision,
            nodes: Object.fromEntries(
              request.custom_nodes.map((node) => [
                node.id,
                {
                  ...node,
                  standing: "asserted",
                  created_rev: previewRevision,
                  updated_rev: previewRevision,
                  source_refs: [],
                },
              ]),
            ),
          },
          attention: canonical.attention,
          primary_question: null,
          counts: canonical.counts,
          experiment_control: {},
          guidance_validity: {},
          ruleset_tag: ruleset,
          transition_id: transitionId,
          canonical: false,
          base_head: canonical.graph_head,
        },
        transition: {
          transition_id: transitionId,
          pre_head: canonical.graph_head,
          ruleset_tag: ruleset,
        },
      },
    });
  });
  await page.goto(`${origin}/#/projects/demo?view=dag`);
  await page.reload();
  const pending = page
    .getByRole("status")
    .filter({ hasText: "Preparing staged transition preview." });
  const dismissalKeys = [];
  for (const [index, title] of ["First staged question", "Second staged question"].entries()) {
    const requested = page.waitForRequest("**/api/projects/demo/sync/preview");
    await page.getByRole("button", { name: "Node", exact: true }).click();
    await page.getByLabel("Node title", { exact: true }).fill(title);
    await page.getByLabel("Node title", { exact: true }).press("Enter");
    assert.equal((await requested).postDataJSON().base_revision, canonical.graph_head.revision);
    await pending.waitFor().catch(() => assert.fail(`Pending preview ${index + 1} did not show`));
    assert.equal(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      true,
    );
    await pending.getByRole("button", { name: "Dismiss", exact: true }).click();
    await pending.waitFor({ state: "detached" });
    dismissalKeys.push(
      await page.evaluate(() =>
        Object.keys(localStorage).filter((key) => key.startsWith("rcp:staged-preview-pending:")),
      ),
    );
    gates[index].resolve();
    await page.getByText(`Staged preview · revision ${previewRevision}`, { exact: true }).waitFor();
  }
  const sync = page.getByRole("button", { name: "Sync 2 committable changes", exact: true });
  assert.equal(await sync.innerText(), "2");
  assert.equal(requests.length, 2);
  assert.deepEqual(dismissalKeys, [[dismissalKey], [dismissalKey]]);
  assert.deepEqual(refused, []);
  assert.deepEqual(failed, []);
  assert.deepEqual(errors, []);
});

test("the actual App keeps global Space artifact interest out of project watermark requests", async (t) => {
  const { page, errors, authoritativeLoaded } = await openDemoProject(t, "fresh");
  await authoritativeLoaded;
  const refused = [];
  page.on("response", (response) => {
    if (response.status() >= 400) refused.push(`${response.status()} ${response.url()}`);
  });
  const thread = { ...threads[0], capabilities: capabilities.space };
  const artifact = {
    artifact_id: "report",
    name: "report.html",
    media_type: "text/html",
    view: "html",
    size_bytes: 42,
    available: true,
    unavailable_reason: null,
    can_open: true,
    can_download: true,
    can_keep: false,
    can_discuss: true,
  };
  const base = "/api/agent-threads/space";
  const responses = new Map([
    ["/api/agent-threads", { threads: [thread] }],
    ["/api/agent-threads/cards", { proposal_cards: [], asked_cards: [], questions: [] }],
    ["/api/agent-threads/running", { rows: [], needs: 0, total: 0 }],
    [`${base}/read`, thread],
    [`${base}/queue`, { items: [] }],
    [`${base}/schedules`, { schedules: [] }],
    [`${base}/watchers`, []],
    [`${base}/comment-threads`, { threads: [] }],
    [
      `${base}/artifact-list`,
      [
        {
          artifact_id: "report",
          name: "Renamed report",
          download_name: "report.html",
          media_type: "text/html",
          view: "html",
          supplier: "turn",
          origin_operation_id: "op-space",
          worker_label: null,
          created_at: "2026-12-01T00:00:00Z",
        },
      ],
    ],
    [
      `${base}/transcript`,
      transcript("space", [
        message(
          "answer",
          "assistant",
          "![Report](/workspace/.research/turns/op-space/artifacts/report.html)",
          "op-space",
        ),
      ]),
    ],
    [`${base}/tasks/op-space`, { ...settled("op-space"), result: { artifacts: [artifact] } }],
    [
      `${base}/artifacts/report/state`,
      {
        current_version: "v1",
        version_number: 1,
        versions: [{ version_id: "v1", created_at: "2026-12-01T00:00:00Z" }],
        can_comment: true,
        can_keep: false,
        fresh_session_required: false,
        live: null,
        editing_operation_id: null,
        viewer_url: `${base}/tasks/op-space/artifacts/report/viewer?version_id=v1`,
      },
    ],
  ]);
  await page.route("**/api/agent-threads**", (route) => {
    const value = responses.get(new URL(route.request().url()).pathname);
    return route.fulfill({ status: value ? 200 : 404, json: value ?? {} });
  });
  await page.route("**/artifacts/report/viewer?*", (route) =>
    route.fulfill({ contentType: "text/html", body: "<p>Saved report</p>" }),
  );
  const beats = [];
  const rejected = Promise.withResolvers();
  await page.route("**/api/resource-watermarks", (route) => {
    const body = route.request().postDataJSON();
    beats.push(body);
    if (body.open.some((project) => project.project_id === "")) {
      rejected.resolve(body);
      return route.fulfill({ status: 422, json: { detail: "Invalid project resource" } });
    }
    return route.fulfill({
      json: {
        ...watermarkResponse(body),
        agent_threads: body.agent_threads ? { version: "1" } : null,
        agent_cards: body.agent_cards ? { version: "1" } : null,
      },
    });
  });
  await page.evaluate(() => (location.hash = "#/agent/space"));
  const frame = page.locator('.chat-inline-artifact[data-artifact-id="report"] iframe');
  const result = await Promise.race([frame.waitFor().then(() => "ready"), rejected.promise]);
  assert.equal(result, "ready", JSON.stringify(result));
  assert.ok(beats.some((beat) => beat.agent_threads));
  assert.ok(beats.some((beat) => beat.open.some((project) => project.project_id === "demo")));
  assert.ok(beats.every((beat) => beat.open.every((project) => project.project_id !== "")));
  assert.match(await frame.getAttribute("src"), /version_id=v1&presentation=inline/);
  await page
    .locator('.chat-inline-artifact[data-artifact-id="report"]')
    .getByText("Renamed report")
    .first()
    .waitFor();
  assert.deepEqual(errors, [], refused.join("\n"));
});

for (const initialFreshness of ["stale", "fresh"]) {
  test(
    `Overview ignores legacy coverage and reconnect clears the offline banner from ${initialFreshness} cache`,
    { timeout: 15000 },
    async (t) => {
      const { page, errors, state, readinessLoaded } = await openDemoProject(t, initialFreshness);
      const banner = page.locator(".state-offline");
      await banner.waitFor();
      await (await readinessLoaded).finished();
      await page.evaluate(() => new Promise(requestAnimationFrame));
      assert.equal(await page.getByText("Legacy agent-authored coverage claim.").count(), 0);
      state.connected = true;
      await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
      await state.reconnectRequested.promise;
      await banner.waitFor({ state: "detached" });
      assert.ok(
        state.reconnectObservations > 0,
        "heartbeat must observe the reconnection metadata",
      );
      assert.ok(
        state.reconnectLoads > 0,
        "heartbeat must fetch a project snapshot at the unchanged revision",
      );
      await (await panelTab(page, "Runs")).click();
      await (await panelTab(page, "Overview")).click();
      assert.equal(await page.getByText("Legacy agent-authored coverage claim.").count(), 0);
      assert.deepEqual(errors, []);
    },
  );
}

test("Overview rows first show where they stay when the digest arrives late", async (t) => {
  const digest = Promise.withResolvers();
  const { page, errors } = await openDemoProject(t, "fresh", {
    digest: {
      gate: digest.promise,
      value: {
        cursor: 2,
        mark: null,
        target: "main",
        needs_you: [],
        changed: [{ source_key: "k", label: "Changed node", edits: 1, node_ids: [] }],
        reports: [],
        changed_node_ids: [],
        count: 1,
      },
    },
    initScript: () => {
      // Every distinct top at which the rows were visible, frame by frame.
      window.__rowTops = [];
      const tick = () => {
        const rows = document.querySelector(".overview-questions");
        if (rows?.checkVisibility({ visibilityProperty: true })) {
          const top = Math.round(rows.getBoundingClientRect().top);
          if (window.__rowTops.at(-1) !== top) window.__rowTops.push(top);
        }
        requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    },
  });
  await page.locator(".overview-questions").waitFor({ state: "attached" });
  await page.evaluate(() => new Promise(requestAnimationFrame));
  digest.resolve();
  await page.locator(".digest-card").waitFor();
  await page.evaluate(() => new Promise(requestAnimationFrame));
  assert.equal((await page.evaluate(() => window.__rowTops)).length, 1);
  assert.deepEqual(errors, []);
});

// Drives the page's own identity module, as a failed request or poll would.
const reverify = (page) =>
  page.evaluate(async () => {
    const runtime = await import("/src/core/desktopRuntime.ts");
    await runtime.reverifyBackendIdentity("test");
  });

async function openedShell(t, options) {
  const opened = await openDemoProject(t, "fresh", options);
  await opened.page.locator(".app-shell").waitFor();
  await opened.readinessLoaded;
  await (await opened.authoritativeLoaded).finished();
  await opened.page.evaluate(() => new Promise(requestAnimationFrame));
  const overview = await opened.page
    .locator(".panel-picker-trigger, .phone-tab-bar")
    .elementHandle();
  await opened.page.evaluate((button) => {
    // React reuses a same-type root element, so mark a node deep in the project.
    window.__projectNode = button;
    window.__sawLoadingScreen = false;
    new MutationObserver(() => {
      if (document.querySelector(".app-loading")) window.__sawLoadingScreen = true;
    }).observe(document.body, { childList: true, subtree: true });
  }, overview);
  return opened;
}

/** Opens the panel picker and returns the named panel's entry. */
async function panelTab(page, name) {
  await page.locator(".panel-picker-trigger").hover();
  return page.locator(".panel-picker-menu").getByRole("button", { name, exact: true });
}

const shellStillMounted = (page) => page.evaluate(() => window.__projectNode.isConnected);

test(
  "a same-backend reverification keeps the project mounted under an overlay",
  {
    timeout: 20000,
  },
  async (t) => {
    const { page, errors, state } = await openedShell(t);
    // Healthy view navigation must never restart project opening.
    state.requests = [];
    await (await panelTab(page, "Agents")).click();
    await (await panelTab(page, "Overview")).click();
    assert.equal(await shellStillMounted(page), true);
    assert.equal(state.requests.filter((path) => path.endsWith("/cached")).length, 0);
    state.health = null;
    await reverify(page);
    await page.getByRole("alertdialog").waitFor();
    assert.equal(await shellStillMounted(page), true);
    state.health = HEALTH;
    state.requests = [];
    state.identityGate = Promise.withResolvers();
    await reverify(page);
    assert.equal(await shellStillMounted(page), true);
    assert.equal(await page.getByRole("alertdialog").isVisible(), true);
    state.identityGate.resolve();
    await page.getByRole("alertdialog").waitFor({ state: "detached" });
    // The same backend's unchanged watermarks need no project reread.
    await page.waitForResponse(
      (response) => new URL(response.url()).pathname === "/api/resource-watermarks",
    );
    assert.equal(state.requests.filter((path) => path === "/api/projects/demo").length, 0);
    assert.equal(await shellStillMounted(page), true);
    assert.equal(await page.evaluate(() => window.__sawLoadingScreen), false);
    assert.equal(state.requests.filter((path) => path.endsWith("/cached")).length, 0);
    assert.deepEqual(
      errors.filter((message) => !message.includes("Failed to load resource")),
      [],
    );
  },
);

for (const field of ["instance_id", "version", "data_dir_id"]) {
  test(
    `a changed backend ${field} keeps the held project during reconciliation`,
    { timeout: 20000 },
    async (t) => {
      const { page, state } = await openedShell(t);
      state.health = { ...HEALTH, [field]: "replacement" };
      state.admitted = false;
      state.identityGate = Promise.withResolvers();
      await reverify(page);
      await page.getByRole("alertdialog").waitFor();
      assert.equal(await shellStillMounted(page), true);
      const refused = page.waitForResponse(
        (response) => new URL(response.url()).pathname === "/api/projects/demo",
      );
      await page
        .getByRole("alertdialog")
        .getByRole("button", { name: "Reconnect", exact: true })
        .click();
      state.identityGate.resolve();
      await refused;
      await page.locator(".app-loading").waitFor({ state: "detached" });
      assert.equal(await shellStillMounted(page), true);
      assert.equal(await page.evaluate(() => window.__sawLoadingScreen), false);
    },
  );
}

test("a team sign-in keeps the pending project route", { timeout: 20000 }, async (t) => {
  const { page, errors } = await openDemoProject(t, "fresh", {
    health: { ...HEALTH, space_kind: "team" },
    signedIn: false,
  });
  await page.locator(".team-login-switch").click();
  await page.locator("#team-login-token").fill("member-token");
  await page.locator("#team-login-token").press("Enter");
  await page.locator(".panel-picker-trigger").waitFor();
  assert.match(await page.evaluate(() => window.location.hash), /^#\/projects\/demo/);
  assert.deepEqual(
    errors.filter((message) => !message.includes("Failed to load resource")),
    [],
  );
});

async function signIn(page) {
  await page.locator(".team-login-switch").click();
  await page.locator("#team-login-token").fill("member-token");
  await page.locator("#team-login-token").press("Enter");
}

test(
  "reconnect blocks keyboard and pointer access until recovery",
  { timeout: 20000 },
  async (t) => {
    const { page, state } = await openedShell(t);
    const panels = page.locator(".panel-picker-trigger");
    await panels.focus();
    state.health = null;
    await reverify(page);
    const overlay = page.getByRole("alertdialog");
    await overlay.waitFor();
    assert.equal(
      await panels.evaluate((button) => {
        button.focus();
        return document.activeElement === button;
      }),
      false,
    );
    await page.keyboard.press("Escape");
    assert.equal(await overlay.isVisible(), true);
    assert.equal(
      await panels.click({ trial: true, timeout: 300 }).then(
        () => true,
        () => false,
      ),
      false,
    );
    state.health = HEALTH;
    await reverify(page);
    await overlay.waitFor({ state: "detached" });
    await panels.click();
    assert.equal(await shellStillMounted(page), true);
  },
);

for (const signInAgain of [true, false]) {
  test(
    `a different member clears all retained projects (${signInAgain ? "sign-in" : "identity read"})`,
    { timeout: 25000 },
    async (t) => {
      const { page, state } = await openedShell(t, { health: { ...HEALTH, space_kind: "team" } });
      // Both projects have cached snapshots and dock entries before identity changes.
      await page.evaluate(() => {
        window.location.hash = "/projects/second?view=overview";
      });
      await page
        .locator(".project-dock-tab.active .project-dock-select")
        .filter({ hasText: "Project for human (second)" })
        .waitFor();
      await page.evaluate(() => {
        window.location.hash = "/projects/demo?view=overview";
      });
      await page
        .locator(".project-dock-tab.active .project-dock-select")
        .filter({ hasText: "Project for human (demo)" })
        .waitFor();
      state.health = null;
      await reverify(page);
      await page.getByRole("alertdialog").waitFor();
      state.member = "other";
      state.admitted = false;
      state.projectGate = Promise.withResolvers();
      state.health = { ...HEALTH, space_kind: "team" };
      state.signedIn = !signInAgain;
      if (signInAgain) {
        await reverify(page);
        await page.locator(".team-login-switch").waitFor();
      }
      await page.evaluate(() => {
        window.__previousMemberPainted = false;
        new MutationObserver(() => {
          if (
            !document.querySelector(".reconnect-dialog") &&
            document.querySelector(".app-shell")?.textContent.includes("Project for human")
          ) {
            window.__previousMemberPainted = true;
          }
        }).observe(document.body, { childList: true, subtree: true, characterData: true });
      });
      const requested = page.waitForRequest(
        (request) => new URL(request.url()).pathname === "/api/projects/demo",
      );
      if (signInAgain) await signIn(page);
      else await reverify(page);
      await requested;
      assert.equal(await page.locator(".app-shell").count(), 0);
      state.projectGate.resolve();
      await page.locator(".app-loading").waitFor({ state: "detached" });
      assert.equal(await page.locator(".app-shell").count(), 0);
      assert.equal(await page.evaluate(() => window.__previousMemberPainted), false);
      assert.match(await page.evaluate(() => window.location.hash), /^#\/projects\/demo/);
      // Grant this member the second project; no old tab may paint while its
      // admitted snapshot is still pending, nor remain in the restored dock.
      state.admitted = true;
      state.projectGate = Promise.withResolvers();
      const secondRequested = page.waitForRequest(
        (request) => new URL(request.url()).pathname === "/api/projects/second",
      );
      await page.evaluate(() => {
        window.location.hash = "/projects/second?view=overview";
      });
      await secondRequested;
      assert.equal(await page.locator(".app-shell").count(), 0);
      state.projectGate.resolve();
      await page
        .locator(".project-dock-tab.active .project-dock-select")
        .filter({ hasText: "Project for other (second)" })
        .waitFor();
      assert.equal(await page.locator(".project-dock-tab").count(), 1);
      assert.equal(await page.evaluate(() => window.__previousMemberPainted), false);
    },
  );
}

test(
  "a refused reconciliation withholds retained content and its visible retry recovers",
  { timeout: 20000 },
  async (t) => {
    const { page, state } = await openedShell(t);
    state.health = null;
    await reverify(page);
    await page.getByRole("alertdialog").waitFor();
    state.projectStatus = 503;
    state.health = HEALTH;
    // The project changed while the backend was out of reach.
    state.graphVersion += 1;
    const refused = page.waitForResponse(
      (response) => new URL(response.url()).pathname === "/api/projects/demo",
    );
    await reverify(page);
    await refused;
    await page.getByRole("alertdialog").waitFor({ state: "detached" });
    assert.equal(await shellStillMounted(page), true);
    assert.equal(await page.locator(".project-panel[inert]").count(), 0);
    const retry = page.getByRole("button", { name: "Retry loading project", exact: true });
    await retry.waitFor();
    assert.equal(await page.locator('.project-panel[aria-busy="true"]').count(), 1);
    assert.equal(await page.locator(".project-panel .overview-questions").count(), 0);
    state.projectStatus = 200;
    const recovered = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/projects/demo" && response.status() === 200,
    );
    await retry.click();
    await recovered;
    await retry.waitFor({ state: "detached" });
    await page.locator('.project-panel[aria-busy="false"]').waitFor();
    assert.equal(await shellStillMounted(page), true);
  },
);

for (const width of [390, 1280]) {
  test(`project Refresh reloads the current graph without launching an agent at ${width}px`, async (t) => {
    const { page, state, errors } = await openedShell(t, { viewport: { width, height: 844 } });
    const menu = page.getByRole("button", { name: "Project menu", exact: true });
    if (await menu.isVisible()) await menu.click();
    const refresh = page.getByRole("button", { name: "Refresh", exact: true });
    state.projectGate = Promise.withResolvers();
    state.projectName = "Reloaded project";
    const nextRead = page.waitForRequest(
      (request) => new URL(request.url()).pathname === "/api/projects/demo",
    );
    await refresh.click();
    await nextRead;
    if (await menu.isVisible()) await menu.click();
    assert.equal(await refresh.isDisabled(), true);
    state.projectGate.resolve();
    await page.locator('.refresh-control[aria-busy="false"]').waitFor();
    assert.equal(await refresh.isEnabled(), true);
    await page.getByText(state.projectName, { exact: true }).first().waitFor();
    assert.equal(state.taskStarts, 0);
    assert.deepEqual(errors, []);
  });
}

test("a desktop refresh revalidates the shown project without holding it inert", async (t) => {
  const { page, state } = await openedShell(t, {
    desktop: true,
    health: { ...HEALTH, project_creation: { intents: [] } },
  });
  await page.evaluate(() => {
    window.__sawInert = false;
    new MutationObserver(() => {
      if (document.querySelector(".project-panel[inert]")) window.__sawInert = true;
    }).observe(document.body, { attributes: true, subtree: true, attributeFilter: ["inert"] });
  });
  const projectReads = () => state.requests.filter((path) => path === "/api/projects/demo").length;
  const readsBefore = projectReads();
  const revalidated = page.waitForRequest(
    (request) =>
      new URL(request.url()).pathname === "/api/resource-watermarks" &&
      request.postDataJSON().activated === "demo",
  );
  // A recovered team tunnel revalidates the window's project, as a Dock reopen does.
  await page.evaluate(
    (health) =>
      window.dispatchEvent(
        new CustomEvent("rcp:backend-identity", {
          detail: { ok: true, health, message: null, reason: "team-transport-recovered" },
        }),
      ),
    HEALTH,
  );
  await revalidated;
  await page.evaluate(() => new Promise(requestAnimationFrame));
  assert.equal(await page.evaluate(() => window.__sawInert), false);
  // Nothing changed, so nothing is downloaded again.
  assert.equal(projectReads(), readsBefore);
});

test("a loaded index stays on screen while a quick return refreshes it", async (t) => {
  const useCheckout = {
    intent: "use_existing_checkout_personally",
    eligible: true,
    preselected: true,
    primary_action_label: "Use existing checkout",
    required_fields: [],
    pinned_source_project_id: null,
    unavailable_reason: null,
  };
  const { page, state, authoritativeLoaded } = await openDemoProject(t, "fresh", {
    health: { ...HEALTH, project_creation: { intents: [useCheckout] } },
  });
  await authoritativeLoaded;
  await page.evaluate(() => {
    location.hash = "#/cards";
  });
  await page.locator(".project-shelf").waitFor();
  // Leave for a project whose snapshot is still loading, then come straight back.
  state.projectGate = Promise.withResolvers();
  await page.evaluate(() => {
    location.hash = "#/projects/second";
  });
  await page.locator(".app-loading").waitFor();
  state.indexGate = Promise.withResolvers();
  await page.evaluate(() => {
    location.hash = "#/cards";
  });
  await page.evaluate(() => new Promise(requestAnimationFrame));
  assert.equal(await page.locator(".project-shelf").count(), 1);
  assert.equal(await page.locator(".app-loading").count(), 0);
  state.indexGate.resolve();
  state.projectGate.resolve();
});

for (const width of [561, 600, 700, 768, 900, 1280]) {
  test(`the desktop header stays one row with many projects open at ${width}px`, async (t) => {
    const longBranch = "a-very-long-experiment-branch-name";
    const { page, errors } = await openedShell(t, {
      viewport: { width, height: 700 },
      graphRefs: [mainRef(), branchRef(longBranch)],
    });
    for (const id of ["second", "third", "fourth", "fifth", "sixth"]) {
      await page.evaluate((next) => (window.location.hash = `/projects/${next}`), id);
      await page
        .locator(".project-dock-tab.active .project-dock-select")
        .filter({ hasText: `(${id})` })
        .waitFor();
    }
    await page.evaluate(
      (branch) => (window.location.hash = `/projects/sixth?branch_id=${branch}`),
      longBranch,
    );
    await page.getByRole("button", { name: `Branch: ${longBranch}` }).waitFor();
    const layout = await page.locator(".project-header").evaluate((header) => {
      const box = (selector) => header.querySelector(selector).getBoundingClientRect();
      const active = box(".project-dock-tab.active");
      const strip = box(".project-dock-scroll");
      return {
        oneRow: header.getBoundingClientRect().height <= 56,
        navigationClear:
          box(".project-header-navigation").right <= box(".project-header-actions").left,
        actionsInside: box(".project-header-actions").right <= window.innerWidth,
        activeShown: active.left >= strip.left - 1 && active.right <= strip.right + 1,
        newTab: box(".project-dock-new").right <= box(".project-header-navigation").right,
      };
    });
    assert.deepEqual(layout, {
      oneRow: true,
      navigationClear: true,
      actionsInside: true,
      activeShown: true,
      newTab: true,
    });
    const menu = page.getByRole("button", { name: "Project menu", exact: true });
    assert.equal(await menu.count(), width <= 920 ? 1 : 0);
    if (width <= 920) {
      await menu.click();
      await page.locator("#project-menu").getByRole("button", { name: "Auto-research" }).waitFor();
    } else {
      const size = (name) =>
        page
          .locator(".project-header-actions")
          .getByRole("button", { name, exact: true })
          .evaluate((button) => {
            const { width, height } = button.getBoundingClientRect();
            return { width, height, text: button.textContent };
          });
      const iconOnly = await size("Space settings");
      assert.deepEqual(await size("Auto-research"), iconOnly);
      assert.deepEqual(await size("Sync"), iconOnly);
    }
    assert.deepEqual(
      errors.filter((message) => !message.includes("Failed to load resource")),
      [],
    );
  });
}

test("switching project tabs returns to the panel each project was left on", async (t) => {
  const { page, errors } = await openedShell(t);
  const current = async (name) => (await panelTab(page, name)).getAttribute("aria-current");
  const activeTab = (id) =>
    page
      .locator(".project-dock-tab.active .project-dock-select")
      .filter({ hasText: `(${id})` })
      .waitFor();
  await (await panelTab(page, "Agents")).click();
  // A project opened without a remembered panel starts on Overview.
  await page.evaluate(() => {
    window.location.hash = "/projects/second";
  });
  await activeTab("second");
  assert.equal(await current("Overview"), "page");
  await page.locator(".project-dock-select").filter({ hasText: "(demo)" }).click();
  await activeTab("demo");
  assert.equal(await current("Agents"), "page");
  await page.locator(".project-dock-select").filter({ hasText: "(second)" }).click();
  await activeTab("second");
  assert.equal(await current("Overview"), "page");
  assert.deepEqual(
    errors.filter((message) => !message.includes("Failed to load resource")),
    [],
  );
});

test(
  "a tab keeps its page after a backend restart drops the retained tab data",
  { timeout: 20000 },
  async (t) => {
    const { page, state } = await openedShell(t);
    const current = async (name) => (await panelTab(page, name)).getAttribute("aria-current");
    const activeTab = (id) =>
      page
        .locator(".project-dock-tab.active .project-dock-select")
        .filter({ hasText: `(${id})` })
        .waitFor();
    await (await panelTab(page, "Agents")).click();
    await page.evaluate(() => {
      window.location.hash = "/projects/second";
    });
    await activeTab("second");
    state.health = { ...HEALTH, instance_id: "restarted" };
    await reverify(page);
    await page
      .getByRole("alertdialog")
      .getByRole("button", { name: "Reconnect", exact: true })
      .click();
    await page.getByRole("alertdialog").waitFor({ state: "detached" });
    await page.locator(".project-dock-select").filter({ hasText: "(demo)" }).click();
    await activeTab("demo");
    assert.equal(await current("Agents"), "page");
  },
);

test("browser reload restores the route through fresh admission", { timeout: 20000 }, async (t) => {
  const { page, state } = await openedShell(t);
  state.requests = [];
  state.admitted = false;
  const refused = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/api/projects/demo",
  );
  await page.reload();
  await refused;
  await page.locator(".app-loading").waitFor({ state: "detached" });
  assert.equal(await page.locator(".app-shell").count(), 0);
  assert.match(await page.evaluate(() => window.location.hash), /^#\/projects\/demo/);
  assert.ok(state.requests.includes("/api/identity"));
  assert.ok(state.requests.includes("/api/projects/demo"));
});

test(
  "a read interrupted by a backend change drops its late snapshot",
  { timeout: 20000 },
  async (t) => {
    const { page, state } = await openedShell(t);
    state.projectName = "Interrupted response";
    state.projectGate = Promise.withResolvers();
    const started = page.waitForRequest(
      (request) => new URL(request.url()).pathname === "/api/projects/demo",
    );
    state.graphVersion += 1;
    const request = await started;
    state.health = { ...HEALTH, instance_id: "replacement" };
    await reverify(page);
    await page.getByRole("alertdialog").waitFor();
    state.projectGate.resolve();
    // The late read either lands or was aborted with its backend.
    await request.response();
    await page.evaluate(() => new Promise(requestAnimationFrame));
    assert.equal(
      await page
        .locator(".project-dock-select")
        .filter({ hasText: "Interrupted response" })
        .count(),
      0,
    );
    assert.equal(await shellStillMounted(page), true);
    state.projectName = "Current response";
    await page
      .getByRole("alertdialog")
      .getByRole("button", { name: "Reconnect", exact: true })
      .click();
    await page.locator(".project-dock-select").filter({ hasText: "Current response" }).waitFor();
    assert.equal(await shellStillMounted(page), true);
  },
);

const branchRef = (branchId) => ({
  kind: "branch",
  branch_id: branchId,
  episode_id: branchId,
  current_episode_id: branchId,
  base_head: { target: { kind: "main" }, revision: 1, transition_id: null },
  head: { target: { kind: "branch", branch_id: branchId }, revision: 1, transition_id: null },
  merge_eligible: false,
  merge_blocked_reason: null,
  merge_state: "unmerged",
  latest_successful_merge: null,
  active_merge_task_id: null,
  merge_diagnostic: null,
  archived: false,
  mode: "auto_research",
  name: branchId,
  running: false,
  needs_you: false,
  created_at: "2026-10-10T12:00:00Z",
});

const mainRef = () => ({
  ...branchRef("main"),
  kind: "main",
  branch_id: null,
  episode_id: null,
  current_episode_id: null,
  base_head: null,
  head: { target: { kind: "main" }, revision: 1, transition_id: null },
  merge_state: null,
});
const picker = (page) => page.locator(".branch-picker-trigger:visible");
const row = (page, id) => page.locator(`.branch-picker-row[data-branch-id="${id}"]`);
// The picker names the active ref once the hash route has applied.
const branchShown = (page, name) =>
  page.locator(`.branch-picker-trigger:visible[aria-label="Branch: ${name}"]`).waitFor();
async function switchBranch(page, name) {
  await picker(page).click();
  await page
    .getByRole("dialog", { name: "Branches", exact: true })
    .getByRole("button", { name, exact: true })
    .click();
}

const chat = {
  conversation_kind: "chat",
  graph_title: "main",
  orchestrator_episode_id: null,
  chat_id: "held-chat",
  graph_target: { kind: "main", branch_id: null },
  kind: "project_chat",
  node_id: null,
  title: "Loaded conversation",
  updated_at: "2026-10-10T12:00:00Z",
  message_count: 0,
  last_message_preview: "",
};

test("the Agents tab reopens the chat it was left on", async (t) => {
  const { page, errors } = await openedShell(t, { chats: [chat] });
  const agents = async () => (await panelTab(page, "Agents")).click();
  const chatMenu = page.getByRole("button", { name: "Chat menu", exact: true });
  const routeChat = () =>
    page.evaluate(() => new URLSearchParams(location.hash.split("?")[1]).get("chat"));
  await page.evaluate(() => (location.hash = "#/projects/demo?view=chats&chat=held-chat"));
  await chatMenu.waitFor();
  await (await panelTab(page, "Overview")).click();
  await chatMenu.waitFor({ state: "detached" });
  await agents();
  await chatMenu.waitFor();
  assert.equal(await routeChat(), "held-chat");
  // Inside Agents the tab still opens the board.
  await agents();
  await page.locator("[data-board-column]").first().waitFor();
  assert.equal(await routeChat(), null);
  assert.deepEqual(
    errors.filter((message) => !message.includes("Failed to load resource")),
    [],
  );
});

test(
  "following an origin link loads the source chat a bounded number of times and archive stays on its graph",
  { timeout: 25000 },
  async (t) => {
    const source = { ...chat, chat_id: "source", title: "Source chat", message_count: 2 };
    const fork = {
      ...source,
      chat_id: "fork",
      graph_target: { kind: "branch", branch_id: "b1" },
      // Newest first, so a selection leaving main's list would land on the fork.
      updated_at: "2026-10-11T12:00:00Z",
      origin: {
        source_chat_id: "source",
        source_operation_id: "turn",
        source_graph_target: { kind: "main", branch_id: null },
        source_title: "Source chat",
        provider: "codex",
        model: "",
        reasoning: "high",
        run_on: "local",
        pending: true,
      },
    };
    const { page, errors, state } = await openedShell(t, {
      graphRefs: [mainRef(), branchRef("b1")],
      chats: [fork, source],
    });
    const menu = page.getByRole("button", { name: "Chat menu", exact: true });
    await page.evaluate(() => (location.hash = "#/projects/demo?view=chats&chat=source"));
    await menu.waitFor();
    await page.evaluate(
      () => (location.hash = "#/projects/demo?view=chats&chat=fork&branch_id=b1"),
    );
    await branchShown(page, "b1");
    const before = state.requests.length;
    await page.locator(".chat-origin-link").click();
    await branchShown(page, "main");
    await menu.waitFor();
    // A refetch loop reissues the read as soon as its answer renders.
    await page.evaluate(
      () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
    );
    const sourceReads = state.requests
      .slice(before)
      .filter((path) => path === "/api/agent-threads/source/transcript").length;
    // A fresh matching watermark may admit the retained transcript without a read.
    assert.ok(sourceReads <= 2, `source chat read ${sourceReads} times`);

    await menu.click();
    const archived = page.waitForResponse((response) =>
      new URL(response.url()).pathname.endsWith("/agent-threads/source/archive"),
    );
    await page.getByRole("menuitem", { name: "Archive", exact: true }).click();
    await archived;
    await page.evaluate(() => new Promise(requestAnimationFrame));
    assert.equal(
      await page.evaluate(() => new URLSearchParams(location.hash.split("?")[1]).has("branch_id")),
      false,
    );
    await branchShown(page, "main");
    assert.deepEqual(
      errors.filter((message) => !message.includes("Failed to load resource")),
      [],
    );
  },
);

test(
  "a switch with chats loaded survives identity re-check and fences late branch responses",
  { timeout: 30000 },
  async (t) => {
    const gate = Promise.withResolvers();
    const { page, errors, state } = await openedShell(t, {
      graphRefs: [mainRef(), branchRef("b1"), branchRef("b2")],
      branchGate: gate,
      chats: [chat],
    });
    await (await panelTab(page, "Agents")).click();
    await page.getByRole("button", { name: "Open Loaded conversation", exact: true }).waitFor();
    await switchBranch(page, "b1");
    await page.locator('.project-panel[aria-busy="true"]').waitFor();
    await page.getByRole("progressbar", { name: "Loading branch" }).waitFor();
    assert.equal(
      await page.evaluate(() => new URLSearchParams(location.hash.split("?")[1]).get("view")),
      "chats",
    );
    assert.equal(
      await page.evaluate(() => new URLSearchParams(location.hash.split("?")[1]).get("branch_id")),
      "b1",
    );
    assert.equal(await shellStillMounted(page), true);
    assert.equal(await (await panelTab(page, "Agents")).getAttribute("aria-current"), "page");
    state.health = null;
    await reverify(page);
    await page.getByRole("alertdialog").waitFor();
    state.health = HEALTH;
    await reverify(page);
    await page.getByRole("alertdialog").waitFor({ state: "detached" });
    assert.equal(await shellStillMounted(page), true);
    assert.equal(await page.locator(".app-loading").count(), 0);
    state.branchGate = null;
    gate.resolve();
    await page.locator('.project-panel[aria-busy="false"]').waitFor();
    await branchShown(page, "b1");

    // Add an uncached branch after prefetch, then leave while its read is pending.
    state.graphRefs.push(branchRef("late"));
    state.branchGate = Promise.withResolvers();
    state.branchNames.late = "Late branch response";
    state.health = null;
    await reverify(page);
    state.health = HEALTH;
    await reverify(page);
    await page.getByRole("alertdialog").waitFor({ state: "detached" });
    const requested = page.waitForRequest(
      (request) => new URL(request.url()).searchParams.get("branch_id") === "late",
    );
    await switchBranch(page, "late");
    const lateRequest = await requested;
    await switchBranch(page, "main");
    await page.locator('.project-panel[aria-busy="false"]').waitFor();
    state.branchGate.resolve();
    // Leaving the target may cancel the read entirely. If it survives, its
    // response is still fenced from the currently presented graph.
    const lateResponse = await lateRequest.response();
    if (lateResponse) await lateResponse.finished();
    await page.evaluate(() => new Promise(requestAnimationFrame));
    assert.equal(
      await page
        .locator(".project-dock-select")
        .filter({ hasText: "Late branch response" })
        .count(),
      0,
    );
    assert.equal(
      await page.evaluate(() => new URLSearchParams(location.hash.split("?")[1]).has("branch_id")),
      false,
    );
    assert.equal(await shellStillMounted(page), true);
    assert.equal(await page.evaluate(() => window.__sawLoadingScreen), false);
    assert.deepEqual(
      errors.filter((message) => !message.includes("Failed to load resource")),
      [],
    );
  },
);

test(
  "picker orders live branches and exposes running, attention, and current markers",
  { timeout: 20000 },
  async (t) => {
    const { page, errors } = await openedShell(t, {
      graphRefs: [
        branchRef("older"),
        { ...branchRef("newer"), created_at: "2026-10-11T12:00:00Z", needs_you: true },
        { ...branchRef("running"), running: true },
        { ...branchRef("archived"), archived: true },
        mainRef(),
      ],
    });
    assert.equal(await page.locator(".branch-graph-banner").count(), 0);
    assert.equal(await picker(page).locator(".branch-picker-spinner").count(), 0);
    assert.equal(await picker(page).getByLabel("Another branch needs you").count(), 1);
    // Opening rereads the list, so markers follow task and question changes.
    const reread = page.waitForRequest((request) => request.url().endsWith("/graph-refs"));
    await picker(page).click();
    await reread;
    assert.deepEqual(
      await page
        .locator(".branch-picker-list .branch-picker-row")
        .evaluateAll((rows) => rows.map((row) => row.dataset.branchId)),
      ["main", "running", "newer", "older"],
    );
    assert.equal(await row(page, "main").getByLabel("Current branch").count(), 1);
    assert.equal(await row(page, "running").getByLabel("Running", { exact: true }).count(), 1);
    assert.equal(await row(page, "newer").getByLabel("Needs you", { exact: true }).count(), 1);
    assert.equal(await row(page, "main").getByRole("button").count(), 1);
    assert.equal(
      await row(page, "older").getByRole("button", { name: "Rename older" }).isVisible(),
      true,
    );
    await page.keyboard.press("Escape");
    assert.equal(await page.locator(".branch-picker-popover").count(), 0);
    await picker(page).click();
    await page.locator(".project-header").click({ position: { x: 1, y: 1 } });
    assert.equal(await page.locator(".branch-picker-popover").count(), 0);
    assert.deepEqual(errors, []);
  },
);

test(
  "rename validates inline and archive confirms only unmerged branches",
  { timeout: 25000 },
  async (t) => {
    const { page, state, errors } = await openedShell(t, {
      graphRefs: [mainRef(), branchRef("draft"), { ...branchRef("merged"), merge_state: "merged" }],
    });
    await picker(page).click();
    const originalHeight = (await row(page, "draft").boundingBox()).height;
    await page.getByRole("button", { name: "Rename draft", exact: true }).click();
    const input = page.getByRole("textbox", { name: "Branch name", exact: true });
    assert.equal((await row(page, "draft").boundingBox()).height, originalHeight);
    await input.fill("invalid_name");
    await input.press("Enter");
    await page.locator(".branch-picker-warning").waitFor();
    assert.equal(state.mutations.length, 0);
    state.renameStatus = 409;
    await input.fill("taken-name");
    await input.press("Enter");
    await page.locator(".branch-picker-warning").waitFor();
    assert.equal(state.mutations.length, 1);
    state.renameStatus = 200;
    await input.fill("renamed");
    // A saved rename rereads the list, so an older in-flight read cannot restore the old name.
    const reread = page.waitForRequest((request) => request.url().endsWith("/graph-refs"));
    await page.getByRole("button", { name: "Save branch name", exact: true }).click();
    await reread;
    await row(page, "draft").getByRole("button", { name: "renamed", exact: true }).waitFor();
    assert.deepEqual(state.mutations.at(-1).body, { name: "renamed" });
    await page.getByRole("button", { name: "Rename renamed", exact: true }).click();
    await input.fill("cancelled");
    await input.press("Escape");
    assert.equal(
      await row(page, "draft").getByRole("button", { name: "renamed", exact: true }).count(),
      1,
    );
    await page.getByRole("button", { name: "Archive renamed", exact: true }).click();
    const confirmation = page.locator(".branch-picker-confirm");
    await confirmation.waitFor();
    await confirmation.getByRole("button", { name: "Cancel", exact: true }).click();
    assert.equal(state.mutations.length, 2);
    await page.getByRole("button", { name: "Archive renamed", exact: true }).click();
    await confirmation.getByRole("button", { name: "Archive", exact: true }).click();
    await row(page, "draft").waitFor({ state: "detached" });
    assert.deepEqual(state.mutations.at(-1).body, { archived: true });
    await page.getByRole("button", { name: "merged", exact: true }).click();
    await page.locator('.project-panel[aria-busy="false"]').waitFor();
    await picker(page).click();
    await page.getByRole("button", { name: "Archive merged", exact: true }).click();
    await page.getByRole("button", { name: "Unarchive merged", exact: true }).waitFor();
    assert.equal(await confirmation.count(), 0);
    await page.getByRole("button", { name: "Unarchive merged", exact: true }).click();
    await page.getByRole("button", { name: "Archive merged", exact: true }).waitFor();
    assert.deepEqual(state.mutations.at(-1).body, { archived: false });
    assert.deepEqual(
      errors.filter((message) => !message.includes("Failed to load resource")),
      [],
    );
  },
);

test("a failed branch list keeps a disabled picker naming main", { timeout: 20000 }, async (t) => {
  const { page } = await openedShell(t, { graphRefs: null });
  await branchShown(page, "main");
  assert.equal(await picker(page).isDisabled(), true);
});

test(
  "a failed refresh keeps the branch name and disables the picker",
  { timeout: 20000 },
  async (t) => {
    const { page, state } = await openedShell(t, {
      graphRefs: [mainRef(), branchRef("kept")],
    });
    await switchBranch(page, "kept");
    await branchShown(page, "kept");
    state.graphRefs = null;
    // Opening rereads the list; the failed read closes it and keeps the name.
    await picker(page).click();
    await page.locator(".branch-picker-trigger:visible[disabled]").waitFor();
    await branchShown(page, "kept");
    assert.equal(await page.locator(".branch-picker-popover").count(), 0);
  },
);

test(
  "phone chip opens the shared picker and stays within the viewport",
  { timeout: 20000 },
  async (t) => {
    const { page } = await openedShell(t, {
      viewport: { width: 390, height: 844 },
      graphRefs: [mainRef(), { ...branchRef("phone"), needs_you: true }],
    });
    assert.equal(
      await page.locator(".branch-picker-compact .branch-picker-trigger").isVisible(),
      true,
    );
    await picker(page).click();
    const bounds = await page.locator(".branch-picker-popover").boundingBox();
    assert.ok(bounds.x >= 0 && bounds.x + bounds.width <= 390);
    await page
      .getByRole("dialog", { name: "Branches", exact: true })
      .getByRole("button", { name: "phone", exact: true })
      .click();
    await page.locator('.project-panel[aria-busy="false"]').waitFor();
    await branchShown(page, "phone");
    assert.equal(await picker(page).getByLabel("Another branch needs you").count(), 0);
  },
);

test(
  "unvisited branches stay cold and a revisited branch reuses cache after a fresh observation",
  { timeout: 25000 },
  async (t) => {
    const { page, state } = await openedShell(t, {
      graphRefs: [
        mainRef(),
        branchRef("first"),
        branchRef("second"),
        { ...branchRef("archived"), archived: true },
      ],
    });
    // Let a few beats pass; none may read an unvisited branch.
    for (let beat = 0; beat < 2; beat++)
      await page.waitForResponse(
        (response) => new URL(response.url()).pathname === "/api/resource-watermarks",
      );
    assert.equal(
      state.requests.some((path) => path.includes("branch_id=")),
      false,
    );
    await switchBranch(page, "second");
    await page.locator('.project-panel[aria-busy="false"]').waitFor();
    await branchShown(page, "second");
    await switchBranch(page, "main");
    await branchShown(page, "main");
    await page.locator('.project-panel[aria-busy="false"]').waitFor();
    state.watermarkGate = Promise.withResolvers();
    const before = state.requests.filter(
      (path) => path === "/api/projects/demo?branch_id=second",
    ).length;
    await switchBranch(page, "second");
    await branchShown(page, "second");
    assert.equal(await page.locator('.project-panel[aria-busy="false"]').count(), 1);
    state.watermarkGate.resolve();
    state.watermarkGate = null;
    await page.locator('.project-panel[aria-busy="false"]').waitFor();
    assert.equal(
      state.requests.filter((path) => path === "/api/projects/demo?branch_id=second").length,
      before,
    );
    assert.equal(await page.evaluate(() => window.__sawLoadingScreen), false);
    assert.equal(
      state.requests.some((path) => /branch_id=(first|archived)/.test(path)),
      false,
    );
  },
);

const hashParams = (page) =>
  page.evaluate(() => Object.fromEntries(new URLSearchParams(location.hash.split("?")[1])));
const composer = (page) => page.getByRole("textbox", { name: "Message", exact: true });

test(
  "a send refused by a replaced backend keeps its text and Reconnect keeps the open chat",
  { timeout: 25000 },
  async (t) => {
    const { page, state } = await openedShell(t, { chats: [chat] });
    await page.evaluate(() => (location.hash = "#/projects/demo?view=chats&chat=held-chat"));
    await composer(page).fill("keep this text");
    state.health = { ...HEALTH, instance_id: "replacement" };
    state.taskRefusal = {
      detail: { code: "backend_instance_replaced", message: "replaced" },
      instance_id: "replacement",
    };
    await composer(page).press("Enter");
    await page.getByRole("alertdialog").waitFor();
    assert.equal(state.taskStarts, 1);
    await page
      .getByRole("alertdialog")
      .getByRole("button", { name: "Reconnect", exact: true })
      .click();
    await page.getByRole("alertdialog").waitFor({ state: "detached" });
    await composer(page).waitFor();
    assert.equal(await composer(page).inputValue(), "keep this text");
    assert.equal((await hashParams(page)).chat, "held-chat");
    // The refused send left no failed turn to resend.
    assert.equal(await page.locator(".agent-chat-view-line.unsent").count(), 0);
  },
);

test("a send the backend queued stays one sent line in a project chat", async (t) => {
  const { page, state, errors } = await openedShell(t, { chats: [chat] });
  await page.evaluate(() => (location.hash = "#/projects/demo?view=chats&chat=held-chat"));
  await composer(page).fill("is anything running");
  state.taskQueued = { operation_id: null, queue_id: "q-next", turn_id: "op-next" };
  await composer(page).press("Enter");
  const line = page.locator(".agent-chat-view-line", { hasText: "is anything running" });
  await line.waitFor();
  await page.waitForFunction(
    () => document.querySelector('textarea[aria-label="Message"]').value === "",
  );
  await page.waitForTimeout(500);
  assert.equal(state.taskStarts, 1);
  assert.equal(await line.count(), 1);
  assert.equal(await page.locator(".agent-chat-view-line.unsent").count(), 0);
  assert.equal(await composer(page).inputValue(), "");
  assert.deepEqual(errors, []);
});

test("a restarted backend is offered Reconnect at the next watermark beat", async (t) => {
  const { page, state } = await openedShell(t);
  state.health = { ...HEALTH, instance_id: "replacement" };
  state.epoch = "restarted";
  await page.getByRole("alertdialog").waitFor();
  assert.equal(await shellStillMounted(page), true);
});

test(
  "an archive from another tab closes this tab's composer at its next chats refresh",
  { timeout: 20000 },
  async (t) => {
    const { page, state } = await openedShell(t, { chats: [chat] });
    await page.evaluate(() => (location.hash = "#/projects/demo?view=chats&chat=held-chat"));
    await composer(page).waitFor();
    state.archivedChats = ["held-chat"];
    const restore = page
      .locator(".chat-dock")
      .getByRole("button", { name: "Restore", exact: true });
    await restore.waitFor();
    assert.equal(await composer(page).count(), 0);
    await restore.click();
    await composer(page).waitFor();
    assert.deepEqual(state.archivedChats, []);
  },
);

test(
  "a chat link opens the chat on its own graph whatever branch_id it names",
  { timeout: 25000 },
  async (t) => {
    const branchChat = {
      ...chat,
      chat_id: "branch-chat",
      title: "Branch conversation",
      graph_target: { kind: "branch", branch_id: "b1" },
    };
    const { page } = await openedShell(t, {
      graphRefs: [mainRef(), branchRef("b1"), branchRef("b2")],
      chats: [chat, branchChat],
    });
    for (const link of [
      "#/projects/demo?view=chats&chat=branch-chat&branch_id=b2",
      "#/projects/demo?view=chats&chat=held-chat",
      "#/projects/demo?view=chats&chat=branch-chat",
    ]) {
      await page.evaluate((hash) => (location.hash = hash), link);
      const chatId = new URLSearchParams(link.split("?")[1]).get("chat");
      await branchShown(page, chatId === "branch-chat" ? "b1" : "main");
      await composer(page).waitFor();
      assert.equal((await hashParams(page)).chat, chatId);
    }
    // A chat no graph lists selects nothing, not the chat open before.
    await page.evaluate(
      () => (location.hash = "#/projects/demo?view=chats&chat=ghost&branch_id=b1"),
    );
    await page.locator(".toast.error").waitFor();
    assert.equal(await composer(page).count(), 0);
    assert.equal((await hashParams(page)).chat, undefined);
  },
);

test(
  "a main link to a branch orchestrator opens it on main with its watchers",
  { timeout: 25000 },
  async (t) => {
    const orchestrator = {
      ...chat,
      chat_id: "b1",
      title: "Branch orchestrator",
      conversation_kind: "auto_research",
      orchestrator_episode_id: "b1",
      graph_target: { kind: "branch", branch_id: "b1" },
    };
    const episode = {
      episode_id: "b1",
      mode: "auto_research",
      status: "running",
      graph_target: orchestrator.graph_target,
      graph_branch: branchRef("b1"),
      presentation: { phase: "running", title: "Branch orchestrator" },
      tasks: [],
      chain: [],
      started_by: { kind: "human", human: null, auto_research_episode_id: null },
    };
    const watcher = {
      watcher_id: "branch-watcher",
      chat_id: "b1",
      status: "active",
      graph_target: orchestrator.graph_target,
      continuation: { patch_kind: "project_chat" },
    };
    const { page } = await openedShell(t, {
      graphRefs: [mainRef(), branchRef("b1")],
      chats: [orchestrator],
      episodes: [episode],
      watchers: [watcher],
    });
    await page.evaluate(() => (location.hash = "#/projects/demo?view=chats&chat=b1"));
    await branchShown(page, "main");
    await page.locator(".chat-dock").getByText("Branch orchestrator").first().waitFor();
    assert.equal((await hashParams(page)).chat, "b1");
    // Its branch's watchers show although main's watcher list has none.
    await page.locator(".chat-watcher-count").waitFor();
    assert.equal(await page.locator(".toast.error").count(), 0);
  },
);

test("an empty or unknown branch_id opens main instead of a blank target", async (t) => {
  const { page, state } = await openedShell(t, { graphRefs: [mainRef(), branchRef("b1")] });
  state.missingBranches.add("gone");
  for (const branch of ["gone", ""]) {
    await page.evaluate(
      (id) => (location.hash = `#/projects/demo?view=overview&branch_id=${id}`),
      branch,
    );
    await page.waitForFunction(() => !location.hash.includes("branch_id"));
    await branchShown(page, "main");
    await page.locator(".toast.error").waitFor();
  }
});

const transcriptMessage = (text) => ({
  message_id: text,
  operation_id: "completed-turn",
  role: "assistant",
  text,
  timestamp: "2026-10-10T12:00:00Z",
  native_session_id: null,
  provider: "codex",
  model: null,
  reasoning: null,
  execution_machine: "local",
  applied_revision: null,
  mode: "discuss",
  graph_update: null,
  trigger: "human",
  attachments: [],
});

// Capture DOM mutations as well as frames: a layout-effect correction cannot
// conceal an old entry that React already committed in the returning panel.
async function recordReturningContent(page, selector, text) {
  await page.evaluate(
    ({ selector, text }) => {
      window.__staleEntryFrames = [];
      const sample = () => {
        const panel = document.querySelector(selector);
        if (panel?.textContent.includes(text)) window.__staleEntryFrames.push(panel.textContent);
      };
      window.__entryObserver?.disconnect();
      window.__entryObserver = new MutationObserver(sample);
      window.__entryObserver.observe(document.body, {
        childList: true,
        subtree: true,
        characterData: true,
      });
      window.__sampleEntryFrame = sample;
    },
    { selector, text },
  );
}

const sampleEntryFrames = (page) =>
  page.evaluate(async () => {
    await new Promise(requestAnimationFrame);
    window.__sampleEntryFrame();
    await new Promise(requestAnimationFrame);
    window.__sampleEntryFrame();
    return window.__staleEntryFrames;
  });

for (const viewport of [undefined, { width: 390, height: 844 }]) {
  test(`a project tab returns to its agent chat at once at the same line${viewport ? " at 390px" : ""}`, async (t) => {
    const lines = Array.from({ length: 60 }, (_, index) => [
      { ...transcriptMessage(`Question ${index}`), role: "user", operation_id: `turn-${index}` },
      {
        ...transcriptMessage(
          [
            `Line ${index}`,
            "| seed | loss |\n|---|---|\n| 1 | 0.1 |\n| 2 | 0.2 |",
            `\`\`\`py\n${"train(seed)\n".repeat(8)}\`\`\``,
            "1. A step that wraps over more than one line of the transcript column\n".repeat(6),
          ].join("\n\n"),
        ),
        operation_id: `turn-${index}`,
      },
    ]).flat();
    const { page, errors, state } = await openedShell(t, {
      viewport,
      chats: [{ ...chat, message_count: lines.length }],
      transcripts: { "held-chat": lines },
    });
    await page.evaluate(() => (location.hash = "#/projects/demo?view=chats&chat=held-chat"));
    await page.getByText("Line 59", { exact: true }).waitFor();
    const transcript = page.locator(".agent-chat-view-lines");
    const reading = () =>
      transcript.evaluate((root) => {
        const edge = root.getBoundingClientRect().top;
        const line = [...root.querySelectorAll("[data-line-id]")].find(
          (candidate) => candidate.getBoundingClientRect().bottom > edge,
        );
        return [line.dataset.lineId, Math.round(line.getBoundingClientRect().top - edge)];
      });
    await transcript.evaluate((root) => {
      root.dispatchEvent(new WheelEvent("wheel", { bubbles: true }));
      root.scrollTop = Math.floor((root.scrollHeight - root.clientHeight) / 2);
    });
    await page.waitForTimeout(1500);
    const scrolledTo = await reading();
    await page.evaluate(() => (location.hash = "#/projects/second"));
    await transcript.waitFor({ state: "hidden" });
    await page.locator('.project-panel[aria-busy="false"]').waitFor();
    state.watermarkGate = Promise.withResolvers();
    const payload = Promise.withResolvers();
    state.payloadGates.set("/api/agent-threads/held-chat/transcript", payload);
    state.resourceVersions.chat = "updated-chat";
    state.transcripts["held-chat"] = [...lines, transcriptMessage("Line 60")];
    await page.evaluate(() => {
      window.__returnFrames = [];
      new MutationObserver(() => {
        const panel = document.querySelector(".project-panel");
        if (panel?.querySelector(".project-view-loading")) window.__returnFrames.push("loading");
      }).observe(document.body, { childList: true, subtree: true });
    });
    if (viewport) await page.locator(".phone-bar-name").click();
    await page.locator(".project-dock-select").filter({ hasText: "(demo)" }).click();
    await page.evaluate(() => new Promise(requestAnimationFrame));
    assert.equal(await page.getByText("Line 30", { exact: true }).count(), 1);
    const returned = await reading();
    assert.equal(returned[0], scrolledTo[0]);
    assert.ok(Math.abs(returned[1] - scrolledTo[1]) <= 1);
    state.watermarkGate.resolve();
    state.watermarkGate = null;
    payload.resolve();
    state.payloadGates.clear();
    await page.getByText("Line 60", { exact: true }).waitFor({ state: "attached" });
    await page.waitForTimeout(1500);
    const settled = await reading();
    assert.equal(settled[0], returned[0]);
    assert.ok(Math.abs(settled[1] - returned[1]) <= 1);
    assert.deepEqual(await page.evaluate(() => window.__returnFrames), []);
    assert.equal(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      true,
    );
    assert.deepEqual(
      errors.filter((message) => !message.includes("Failed to load resource")),
      [],
    );
  });
}

test("switching agents shows the cached transcript at once and refreshes it in place", async (t) => {
  const held = { ...chat, message_count: 1 };
  const other = { ...chat, chat_id: "other-chat", title: "Other conversation", message_count: 1 };
  const { page, errors, state } = await openedShell(t, {
    chats: [held, other],
    transcripts: {
      "held-chat": [transcriptMessage("Held first")],
      "other-chat": [transcriptMessage("Other first")],
    },
  });
  const open = (chatId) =>
    page.evaluate((id) => (location.hash = `#/projects/demo?view=chats&chat=${id}`), chatId);
  await open("held-chat");
  await page.getByText("Held first", { exact: true }).waitFor();
  await open("other-chat");
  await page.getByText("Other first", { exact: true }).waitFor();
  const payload = Promise.withResolvers();
  state.payloadGates.set("/api/agent-threads/held-chat/transcript", payload);
  state.resourceVersions.chat = "updated-chat";
  state.transcripts["held-chat"] = [transcriptMessage("Held reply")];
  await open("held-chat");
  await page.getByText("Held first", { exact: true }).waitFor();
  payload.resolve();
  state.payloadGates.clear();
  await page.getByText("Held reply", { exact: true }).waitFor();
  assert.equal(await page.getByText("Held first", { exact: true }).count(), 0);
  assert.deepEqual(
    errors.filter((message) => !message.includes("Failed to load resource")),
    [],
  );
});

test("returning Agents shows the retained transcript at once and replaces it with the current one at 390px", async (t) => {
  const summary = { ...chat, message_count: 1 };
  const { page, errors, state } = await openedShell(t, {
    viewport: { width: 390, height: 844 },
    chats: [summary],
    transcripts: { "held-chat": [transcriptMessage("Retained transcript")] },
  });
  await page.evaluate(() => (location.hash = "#/projects/demo?view=chats&chat=held-chat"));
  await page.getByText("Retained transcript", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Overview", exact: true }).click();
  await page.locator(".agent-chat-view-lines").waitFor({ state: "hidden" });
  await page.locator('.project-panel[aria-busy="false"]').waitFor();
  const gate = Promise.withResolvers();
  state.watermarkGate = gate;
  // This request started while Agents was still dormant. Its late reply must
  // not validate the new entry, even though its version matches retained data.
  const oldWatermark = page.waitForRequest(
    (request) => new URL(request.url()).pathname === "/api/resource-watermarks",
  );
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await oldWatermark;
  state.resourceVersions.chat = "updated-chat";
  state.transcripts["held-chat"] = [transcriptMessage("Current transcript")];
  const payload = Promise.withResolvers();
  state.payloadGates.set("/api/agent-threads/held-chat/transcript", payload);
  await recordReturningContent(page, ".agent-chat-view-lines", "Retained transcript");
  await page.locator(".phone-tab-bar").getByRole("button", { name: /^More/ }).click();
  await page.getByRole("button", { name: "Agents", exact: true }).click();
  await page.getByText("Retained transcript", { exact: true }).waitFor({ timeout: 2000 });
  const transcriptRequested = page.waitForRequest(
    (request) => new URL(request.url()).pathname === "/api/agent-threads/held-chat/transcript",
  );
  gate.resolve();
  state.watermarkGate = null;
  await transcriptRequested;
  payload.resolve();
  state.payloadGates.clear();
  await page.getByText("Current transcript", { exact: true }).waitFor();
  assert.equal(await page.getByText("Retained transcript", { exact: true }).count(), 0);
  const editor = page.getByRole("textbox", { name: "Message", exact: true });
  await editor.fill("Unsent draft");
  await editor.focus();
  const editorElement = await editor.elementHandle();
  const pollingPayload = Promise.withResolvers();
  state.payloadGates.set("/api/agent-threads/held-chat/transcript", pollingPayload);
  state.resourceVersions.chat = "next-chat";
  state.transcripts["held-chat"] = [transcriptMessage("Polled transcript")];
  const pollRequested = page.waitForRequest(
    (request) => new URL(request.url()).pathname === "/api/agent-threads/held-chat/transcript",
  );
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await pollRequested;
  assert.equal(await page.getByText("Current transcript", { exact: true }).isVisible(), true);
  assert.equal(await editor.inputValue(), "Unsent draft");
  assert.equal(await editorElement.evaluate((element) => document.activeElement === element), true);
  pollingPayload.resolve();
  state.payloadGates.clear();
  await page.getByText("Polled transcript", { exact: true }).waitFor();
  assert.equal(await editor.inputValue(), "Unsent draft");
  assert.equal(await editorElement.evaluate((element) => document.activeElement === element), true);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  assert.deepEqual(
    errors.filter((message) => !message.includes("Failed to load resource")),
    [],
  );
});

test("returning Files withholds its retained rows until current admission at 390px", async (t) => {
  const { page, errors, state } = await openedShell(t, { viewport: { width: 390, height: 844 } });
  const artifact = (name) => ({
    id: name,
    artifact_id: name,
    name,
    available: true,
    can_open: false,
    can_download: false,
    view: "image",
  });
  state.artifacts = [artifact("Retained artifact")];
  await page.locator(".phone-tab-bar").getByRole("button", { name: /^More/ }).click();
  await page
    .locator(".phone-tab-bar")
    .getByRole("button", { name: /^Files/ })
    .click();
  await page.getByRole("heading", { name: "Retained artifact" }).waitFor();
  await page.getByRole("button", { name: "Overview", exact: true }).click();
  state.watermarkGate = Promise.withResolvers();
  state.resourceVersions.artifacts = "updated-artifacts";
  state.artifacts = [artifact("Current artifact")];
  const payload = Promise.withResolvers();
  state.payloadGates.set("/api/projects/demo/artifacts", payload);
  await recordReturningContent(page, ".artifacts-view", "Retained artifact");
  await page.locator(".phone-tab-bar").getByRole("button", { name: /^More/ }).click();
  await page
    .locator(".phone-tab-bar")
    .getByRole("button", { name: /^Files/ })
    .click();
  assert.deepEqual(await sampleEntryFrames(page), []);
  const artifactsRequested = page.waitForRequest(
    (request) => new URL(request.url()).pathname === "/api/projects/demo/artifacts",
  );
  state.watermarkGate.resolve();
  state.watermarkGate = null;
  await artifactsRequested;
  assert.deepEqual(await sampleEntryFrames(page), []);
  payload.resolve();
  state.payloadGates.clear();
  await page.getByRole("heading", { name: "Current artifact" }).waitFor();
  assert.deepEqual(await sampleEntryFrames(page), []);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  assert.deepEqual(
    errors.filter((message) => !message.includes("Failed to load resource")),
    [],
  );
});

test("a persistent task-list failure becomes visible and its retry recovers", async (t) => {
  const { page, state } = await openedShell(t);
  state.taskListStatus = 503;
  state.resourceVersions["tasks.status"] = "tasks-changed";
  const failed = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/projects/demo/tasks" && response.status() === 503,
  );
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await failed;
  const retry = page.getByRole("button", { name: "Retry", exact: true });
  await retry.waitFor({ timeout: 30_000 });
  state.taskListStatus = 200;
  const recovered = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/projects/demo/tasks" && response.status() === 200,
  );
  await retry.click();
  await recovered;
  await retry.waitFor({ state: "detached" });
});

function mergeTask(operationId, branchId = "episode-branch") {
  return {
    operation_id: operationId,
    project_id: "demo",
    kind: "branch_merge",
    status: "running",
    request: { provider: "codex" },
    graph_target: { kind: "branch", branch_id: branchId },
    created_at: "2026-10-10T12:00:00Z",
    updated_at: "2026-10-10T12:00:01Z",
    status_message: "Merging branch",
    status_label: "Running",
    phase: "running",
    runtime_id: "codex",
    runtime_label: "Codex",
    provider_label: "Codex",
    attempt: 1,
    history_only: false,
    elapsed_seconds: 1,
    progress: 0,
    estimate_seconds: 10,
    estimate_samples: 1,
    active: true,
    queued: false,
    pausing: false,
    awaiting_human: false,
    paused: false,
    failed: false,
    settled: false,
    finished: false,
    can_pause: false,
    can_resume: false,
    can_retry: false,
    steer_visible: false,
    can_steer: false,
    steer_unavailable_reason: null,
    steer_turn_id: null,
    steer_action_label: "",
    events: [],
  };
}

function mergeFixture(episodeOwned = true) {
  const ref = {
    ...branchRef(episodeOwned ? "episode-branch" : "member-fork"),
    parent_head: mainRef().head,
    episode_id: episodeOwned ? "chain-root" : null,
    current_episode_id: episodeOwned ? "chain-current" : null,
    mode: episodeOwned ? "auto_research" : null,
    merge_eligible: true,
  };
  const episode = withEpisodeAnswers({
    ...baseEpisode,
    project_id: "demo",
    episode_id: "chain-current",
    tasks: [],
    chain: [],
    status: "completed",
    health: "needs_action",
    run_section: "actionable",
    recommendation: "review",
    live: false,
    can_stop: false,
    can_merge: true,
    can_message: false,
    task_control: null,
    root_operation_id: null,
    current_operation_id: null,
    current_orchestrator_task_id: null,
    current_control_task_id: null,
    graph_target: ref.head.target,
    graph_base_head: ref.base_head,
    graph_branch: ref,
    graph_isolation: true,
    code_worktree: false,
    isolation_owner_episode_id: "chain-root",
    isolation_state: null,
  });
  return { ref, episode };
}

async function submitPickerMerge(page, ref) {
  await picker(page).click();
  await page.getByRole("button", { name: `Merge ${ref.name}`, exact: true }).click();
  await page.locator("dialog").getByRole("button", { name: "Merge", exact: true }).click();
}

for (const owned of [true, false]) {
  test(`App dispatches ${owned ? "episode" : "member fork"} picker merge and keeps 390px navigation usable`, async (t) => {
    const { ref, episode } = mergeFixture(owned);
    const { page, state, errors } = await openedShell(t, {
      connected: true,
      viewport: { width: 390, height: 844 },
      graphRefs: [mainRef(), ref],
      episodes: owned ? [episode] : [],
    });
    const submitted = Promise.withResolvers();
    const response = Promise.withResolvers();
    const requests = [];
    const task = mergeTask(`merge-${ref.branch_id}`, ref.branch_id);
    await page.route(
      /\/api\/projects\/demo\/(episodes|graph-refs)\/[^/]+\/merge$/,
      async (route) => {
        const request = {
          path: new URL(route.request().url()).pathname,
          body: route.request().postDataJSON(),
        };
        requests.push(request);
        if (owned && !request.body.confirm_unfinished_jobs)
          return route.fulfill({
            status: 409,
            json: {
              detail: {
                code: "unfinished_jobs_confirmation_required",
                jobs: [
                  {
                    kind: "watcher",
                    id: "training-job",
                    command: "python train.py",
                    status: "unobservable",
                  },
                ],
              },
            },
          });
        submitted.resolve(request);
        await response.promise;
        state.tasks = [task];
        await route.fulfill({
          json: owned
            ? { ...episode, accepted_merge_task: task }
            : { operation_id: task.operation_id, status: "running" },
        });
      },
    );
    await submitPickerMerge(page, ref);
    if (owned) {
      await page.getByRole("list", { name: "Unfinished jobs", exact: true }).waitFor();
      await page.getByRole("button", { name: "Merge anyway", exact: true }).click();
    }
    const request = await submitted.promise;
    assert.equal(
      request.path,
      owned
        ? "/api/projects/demo/episodes/chain-current/merge"
        : "/api/projects/demo/graph-refs/member-fork/merge",
    );
    assert.match(request.body.request_id, /^[0-9a-f-]{36}$/);
    if (owned)
      assert.deepEqual(request.body, {
        request_id: request.body.request_id,
        history_mode: "merge",
        keep_branch_open: true,
        archive_graph_branch: false,
        remove_worktree: false,
        delete_code_branch: false,
        confirm_unfinished_jobs: true,
      });
    else assert.deepEqual(request.body, { request_id: request.body.request_id });
    assert.equal(await page.locator("dialog").count(), 0);
    await page.getByRole("button", { name: "Inbox", exact: true }).click();
    assert.equal(
      await page.getByRole("button", { name: "Inbox", exact: true }).getAttribute("aria-current"),
      "page",
    );
    await page.locator('.project-panel[aria-busy="false"]').waitFor();
    response.resolve();
    await page.locator(".toast").filter({ hasText: "Merge is running" }).waitFor();
    await page.getByRole("button", { name: "Project menu", exact: true }).click();
    await page
      .getByRole("button", { name: "Project history, task in progress", exact: true })
      .waitFor();
    assert.equal(await page.locator(".activity-pulse:visible").count(), 1);
    assert.equal(requests.length, owned ? 2 : 1);
    if (owned) assert.equal(requests[0].body.confirm_unfinished_jobs, undefined);
    assert.equal(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      true,
    );
    assert.deepEqual(
      errors.filter((message) => !message.includes("409 (Conflict)")),
      [],
    );
  });
}

for (const owned of [true, false]) {
  test(`artifact pin picker dispatches ${owned ? "episode" : "fork"} merge for its own project from landing`, async (t) => {
    const { ref, episode: sourceEpisode } = mergeFixture(owned);
    const { page, state, errors } = await openedShell(t, {
      connected: true,
      viewport: { width: 390, height: 844 },
      health: {
        ...HEALTH,
        project_creation: {
          intents: [
            {
              intent: "use_existing_checkout_personally",
              eligible: true,
              preselected: true,
              primary_action_label: "Use existing checkout",
              required_fields: [],
            },
          ],
        },
      },
    });
    const projectId = "second";
    const episode = { ...sourceEpisode, project_id: projectId };
    const task = { ...mergeTask(`artifact-${owned}`, ref.branch_id), project_id: projectId };
    const submitted = Promise.withResolvers();
    const response = Promise.withResolvers();
    const requests = [];
    await page.route("**/api/projects/second/graph-refs", (route) =>
      route.fulfill({ json: [mainRef(), ref] }),
    );
    await page.route("**/api/projects/second/artifacts/preview/state", (route) =>
      route.fulfill({
        json: {
          artifact_id: "preview",
          name: "Merge preview artifact",
          pinned_branch_ids: [],
          pin_branch_id: null,
          can_pin: true,
          version_number: 1,
          versions: [{ version_id: "v1", created_at: "2026-12-01T00:00:00Z" }],
          viewer_url: "/api/projects/second/artifacts/preview/viewer",
        },
      }),
    );
    await page.route("**/api/projects/second/artifacts/preview/viewer", (route) =>
      route.fulfill({ contentType: "text/html", body: "<p>Preview</p>" }),
    );
    await page.route(
      /\/api\/projects\/second\/(episodes|graph-refs)\/[^/]+\/merge$/,
      async (route) => {
        const request = {
          path: new URL(route.request().url()).pathname,
          body: route.request().postDataJSON(),
        };
        requests.push(request);
        submitted.resolve(request);
        await response.promise;
        state.tasks = [task];
        await route.fulfill({
          json: owned
            ? { ...episode, accepted_merge_task: task }
            : { operation_id: task.operation_id, status: "running" },
        });
      },
    );
    await page.evaluate(() => {
      window.location.hash = "#/cards";
    });
    await page.locator(".project-shelf").waitFor();
    await page.evaluate(() => new Promise(requestAnimationFrame));
    await page.evaluate(async () =>
      (await import("/src/artifacts/artifactViewerModel.ts")).openArtifact({
        projectId: "second",
        artifactId: "preview",
      }),
    );
    const viewer = page.locator(".artifact-viewer");
    await viewer.getByRole("button", { name: "Branch: main", exact: true }).click();
    const merge = page.getByRole("button", { name: `Merge ${ref.name}`, exact: true });
    assert.equal(await merge.isEnabled(), true);
    assert.equal(await merge.getAttribute("title"), "Merge");
    await merge.click();
    await page.locator("dialog").getByRole("button", { name: "Merge", exact: true }).click();
    const request = await submitted.promise;
    assert.equal(
      request.path,
      owned
        ? "/api/projects/second/episodes/chain-current/merge"
        : "/api/projects/second/graph-refs/member-fork/merge",
    );
    if (owned)
      assert.deepEqual(request.body, {
        request_id: request.body.request_id,
        history_mode: "merge",
        keep_branch_open: true,
        archive_graph_branch: false,
        remove_worktree: false,
        delete_code_branch: false,
      });
    else assert.deepEqual(request.body, { request_id: request.body.request_id });
    assert.match(request.body.request_id, /^[0-9a-f-]{36}$/);
    assert.equal(await page.locator("dialog").count(), 0);
    await viewer.getByRole("button", { name: "Close viewer", exact: true }).click();
    response.resolve();
    await page.locator(".toast").filter({ hasText: "Merge is running" }).waitFor();
    if (!owned)
      assert.ok(state.requests.includes(`/api/projects/second/tasks/${task.operation_id}`));
    assert.equal(
      state.requests.some((path) => path === `/api/projects/demo/tasks/${task.operation_id}`),
      false,
    );
    assert.equal(requests.length, 1);
    await page.evaluate(() => {
      window.location.hash = "/projects/second?view=overview";
    });
    await page.getByRole("button", { name: "Project menu", exact: true }).click();
    await page
      .getByRole("button", { name: "Project history, task in progress", exact: true })
      .waitFor();
    assert.equal(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      true,
    );
    assert.deepEqual(errors, []);
  });
}

test("App picker retries an ambiguous episode admission with the original request UUID", async (t) => {
  const { ref, episode } = mergeFixture();
  const { page, state } = await openedShell(t, {
    connected: true,
    graphRefs: [mainRef(), ref],
    episodes: [episode],
  });
  const requests = [];
  const admitted = new Map();
  const task = mergeTask("merge-retry");
  await page.route(/\/api\/projects\/demo\/(episodes|graph-refs)\/[^/]+\/merge$/, async (route) => {
    const body = route.request().postDataJSON();
    requests.push({ path: new URL(route.request().url()).pathname, body });
    if (!admitted.has(body.request_id)) admitted.set(body.request_id, task);
    if (requests.length === 1)
      return route.fulfill({
        status: 503,
        json: { detail: "Merge admission response unavailable" },
      });
    state.tasks = [admitted.get(body.request_id)];
    await route.fulfill({
      json: { ...episode, accepted_merge_task: admitted.get(body.request_id) },
    });
  });
  await submitPickerMerge(page, ref);
  await page
    .locator(".toast.error")
    .filter({ hasText: "Merge admission response unavailable" })
    .waitFor();
  await submitPickerMerge(page, ref);
  await page.locator(".toast").filter({ hasText: "Merge is running" }).waitFor();
  assert.equal(requests.length, 2);
  assert.equal(requests[0].path, "/api/projects/demo/episodes/chain-current/merge");
  assert.deepEqual(requests[1], requests[0]);
  assert.equal(admitted.size, 1);
});

test("App run-card merge uses the episode dispatcher and preserves explicit cleanup choices", async (t) => {
  const { ref, episode } = mergeFixture();
  const { page, state, errors } = await openedShell(t, {
    connected: true,
    graphRefs: [mainRef(), ref],
    episodes: [episode],
  });
  const task = mergeTask("merge-run-card");
  const submitted = Promise.withResolvers();
  await page.route("**/episodes/chain-current/merge-preview", (route) =>
    route.fulfill({
      json: {
        delivered_baseline: null,
        graph: { direct: 1, conflicts: 0, reviews: 0, paths: [] },
        code: {
          repo_alias: "code",
          source_branch: "work",
          target_branch: "main",
          commits_ahead: 1,
          leftover_files: [],
          status: "clean",
          conflict_files: [],
        },
        needs_agent: false,
      },
    }),
  );
  await page.route(/\/api\/projects\/demo\/(episodes|graph-refs)\/[^/]+\/merge$/, async (route) => {
    submitted.resolve({
      path: new URL(route.request().url()).pathname,
      body: route.request().postDataJSON(),
    });
    state.tasks = [task];
    await route.fulfill({ json: { ...episode, accepted_merge_task: task } });
  });
  await (await panelTab(page, "Runs")).click();
  const card = page.locator('.campaign-run[data-episode-id="chain-current"]');
  await card.waitFor();
  await card.locator(".campaign-run-toggle").click();
  const merge = card.locator(".episode-merge-panel");
  await merge.getByRole("button", { name: "Merge", exact: true }).click();
  const choices = merge.getByRole("group", { name: "Merge options", exact: true });
  await choices.waitFor();
  await choices
    .getByRole("checkbox", { name: "Keep the graph branch for more runs", exact: true })
    .check();
  await choices.getByRole("button", { name: "Merge", exact: true }).click();
  const request = await submitted.promise;
  assert.equal(request.path, "/api/projects/demo/episodes/chain-current/merge");
  assert.deepEqual(request.body, {
    request_id: request.body.request_id,
    target_branch: "main",
    history_mode: "merge",
    keep_branch_open: true,
    archive_graph_branch: false,
    remove_worktree: true,
    delete_code_branch: true,
  });
  assert.match(request.body.request_id, /^[0-9a-f-]{36}$/);
  await page.locator(".toast").filter({ hasText: "Merge is running" }).waitFor();
  assert.deepEqual(errors, []);
});

test("App preserves an accepted fork merge UUID when its task-detail GET refuses", async (t) => {
  const { ref } = mergeFixture(false);
  const { page, state } = await openedShell(t, {
    connected: true,
    graphRefs: [mainRef(), ref],
  });
  const requests = [];
  const task = mergeTask("accepted-fork-task", ref.branch_id);
  let detailAvailable = false;
  await page.route("**/graph-refs/member-fork/merge", async (route) => {
    requests.push(route.request().postDataJSON());
    state.tasks = [task];
    await route.fulfill({ json: { operation_id: task.operation_id, status: "running" } });
  });
  await page.route("**/tasks/accepted-fork-task", (route) =>
    detailAvailable
      ? route.fulfill({ json: task })
      : route.fulfill({ status: 404, json: { detail: "Task details temporarily unavailable" } }),
  );
  await submitPickerMerge(page, ref);
  await page
    .locator(".toast.error")
    .filter({ hasText: "Merge was accepted, but task details could not be loaded" })
    .waitFor();
  detailAvailable = true;
  await submitPickerMerge(page, ref);
  await page.locator(".toast").filter({ hasText: "Merge is running" }).waitFor();
  assert.equal(requests.length, 2);
  assert.match(requests[0].request_id, /^[0-9a-f-]{36}$/);
  assert.deepEqual(requests[1], requests[0]);
  assert.equal(state.tasks.length, 1);
  await page
    .getByRole("button", { name: "Project history, task in progress", exact: true })
    .waitFor();
});

const ownThread = (threadId, isDefault) => ({
  thread_id: threadId,
  kind: "project",
  is_default: isDefault,
  project_id: "demo",
  project_name: "Demo",
  agent_name: isDefault ? "Moss" : "LR ablation",
  unread: false,
  last_activity_at: "2026-10-10T12:00:00Z",
  live_state: "idle",
  chat_state: "done",
  browser_requested: true,
});

const ownThreadsOptions = () => ({
  ownThreads: [ownThread("demo-own", true), ownThread("demo-branch", false)],
});
const routedChat = (page) =>
  page.evaluate(() => new URLSearchParams(location.hash.split("?")[1]).get("chat"));
const paneButton = (page) => page.getByRole("button", { name: "Tasks and artifacts", exact: true });
async function activateDockTab(page, id) {
  await page
    .locator(".project-dock-select")
    .filter({ hasText: `(${id})` })
    .click();
  await page
    .locator(".project-dock-tab.active .project-dock-select")
    .filter({ hasText: `(${id})` })
    .waitFor();
}

test("a project tab returns at once to its thread with the list and pane as left", async (t) => {
  const { page, errors } = await openedShell(t, ownThreadsOptions());
  const list = page.getByRole("complementary", { name: "Project conversations" });
  await page.evaluate(() => (location.hash = "#/projects/demo?view=chats&chat=demo-branch"));
  await paneButton(page).waitFor();
  await page.getByRole("button", { name: "Expand conversation list" }).first().click();
  await paneButton(page).click();
  await page.evaluate(() => (location.hash = "#/projects/second"));
  await page
    .locator(".project-dock-tab.active .project-dock-select")
    .filter({ hasText: "(second)" })
    .waitFor();
  await page.evaluate(() => {
    window.__panelLoading = false;
    new MutationObserver(() => {
      if (document.querySelector(".project-view-loading")) window.__panelLoading = true;
    }).observe(document.body, { childList: true, subtree: true });
  });
  await activateDockTab(page, "demo");
  await paneButton(page).waitFor();
  assert.equal(await routedChat(page), "demo-branch");
  assert.equal(await paneButton(page).getAttribute("aria-expanded"), "true");
  assert.equal(await list.isVisible(), true);
  assert.equal(await page.evaluate(() => window.__panelLoading), false);
  assert.deepEqual(
    errors.filter((message) => !message.includes("Failed to load resource")),
    [],
  );
});

const stepEvent = (operationId, second, phase) => ({
  event_id: second,
  operation_id: operationId,
  created_at: new Date(Date.UTC(2026, 9, 10, 12, 0, second)).toISOString(),
  level: "info",
  message: "make check",
  event_kind: "command",
  command_id: "check",
  command_phase: phase,
});

async function openKeptThread(t, viewport) {
  const lines = Array.from({ length: 30 }, (_, index) => [
    message(`q${index}`, "user", `Question ${index}`, `turn-${index}`),
    message(
      `a${index}`,
      "assistant",
      [
        `Line ${index}`,
        "1. A step that wraps over more than one line of the column\n".repeat(6),
      ].join("\n\n"),
      `turn-${index}`,
    ),
  ]).flat();
  const opened = await openedShell(t, {
    viewport,
    ...ownThreadsOptions(),
    transcripts: { "demo-own": lines },
    threadTasks: {
      "turn-29": settled("turn-29", [
        stepEvent("turn-29", 0, "start"),
        stepEvent("turn-29", 3, "exit"),
      ]),
    },
  });
  await opened.page.evaluate(() => (location.hash = "#/projects/demo?view=chats&chat=demo-own"));
  await opened.page.getByText("Line 29", { exact: true }).waitFor();
  return opened;
}

const shownTranscript = (page) => page.locator(".agent-chat-view-lines:visible");

const topReadingLine = (page) =>
  shownTranscript(page).evaluate((root) => {
    const edge = root.getBoundingClientRect().top;
    const line = [...root.querySelectorAll("[data-line-id]")].find(
      (candidate) => candidate.getBoundingClientRect().bottom > edge,
    );
    return [line.dataset.lineId, Math.round(line.getBoundingClientRect().top - edge)];
  });

const transcriptReads = (state) =>
  state.requests.filter((path) => path.startsWith("/api/agent-threads/demo-own/")).length;

for (const viewport of [undefined, { width: 390, height: 844 }]) {
  test(`a project tab return shows the Agents view it left, unchanged${viewport ? " at 390px" : ""}`, async (t) => {
    const { page, errors, state } = await openKeptThread(t, viewport);
    const steps = page.locator(".chat-progress").last();
    await steps.locator("summary").click();
    assert.equal(await steps.evaluate((details) => details.open), true);
    if (!viewport) {
      await page.getByRole("button", { name: "Expand conversation list" }).first().click();
      await page.getByRole("searchbox", { name: "Search agents" }).fill("Moss");
    }
    await shownTranscript(page).evaluate((root) => {
      root.dispatchEvent(new WheelEvent("wheel", { bubbles: true }));
      root.scrollTop = Math.floor((root.scrollHeight - root.clientHeight) / 2);
      window.__keptTranscript = root;
    });
    await page.waitForTimeout(1000);
    const left = await topReadingLine(page);
    await page.evaluate(() => (location.hash = "#/projects/second"));
    await page.getByText("Project for human (second)").first().waitFor();
    await page.locator('.project-panel[aria-busy="false"]').waitFor();
    assert.equal(await page.evaluate(() => window.__keptTranscript.isConnected), true);
    assert.equal(await shownTranscript(page).count(), 0);
    const readsBefore = transcriptReads(state);
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await page.waitForTimeout(1000);
    assert.equal(transcriptReads(state), readsBefore);
    await page.evaluate(() => {
      window.__returnFrames = [];
      window.__leftPanel = document.querySelector(".project-panel");
      new MutationObserver(() => {
        if (document.querySelector(".project-panel .project-view-loading"))
          window.__returnFrames.push("loading");
      }).observe(document.body, { childList: true, subtree: true });
    });
    if (viewport) await page.locator(".phone-bar-name").click();
    await page.locator(".project-dock-select").filter({ hasText: "(demo)" }).click();
    await page.evaluate(() => new Promise(requestAnimationFrame));
    assert.equal(
      await shownTranscript(page).evaluate((root) => root === window.__keptTranscript),
      true,
    );
    assert.equal(
      await page.evaluate(() => document.querySelector(".project-panel") === window.__leftPanel),
      true,
    );
    const returned = await topReadingLine(page);
    assert.equal(returned[0], left[0]);
    assert.ok(Math.abs(returned[1] - left[1]) <= 1);
    assert.equal(await steps.evaluate((details) => details.open), true);
    if (!viewport)
      assert.equal(
        await page.getByRole("searchbox", { name: "Search agents" }).inputValue(),
        "Moss",
      );
    assert.deepEqual(await page.evaluate(() => window.__returnFrames), []);
    assert.equal(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      true,
    );
    assert.deepEqual(
      errors.filter((message) => !message.includes("Failed to load resource")),
      [],
    );
  });
}

test("a project tab return shows the turn that ended meanwhile, before any new read answers", async (t) => {
  const { page, errors, state } = await openKeptThread(t);
  const moveThread = (change) => {
    state.ownThreads = state.ownThreads.map((thread) =>
      thread.thread_id === "demo-own" ? { ...thread, ...change } : thread,
    );
    state.agentThreadsVersion += 1;
  };
  state.threadTasks["turn-30"] = {
    ...settled("turn-30"),
    status: "queued",
    active: true,
    settled: false,
  };
  state.transcripts["demo-own"].push(message("q30", "user", "Question 30", "turn-30"));
  moveThread({ latest_operation_id: "turn-30", live_state: "queued" });
  await page.getByText("Question 30", { exact: true }).waitFor();
  await page.evaluate(() => (location.hash = "#/projects/second"));
  await page.getByText("Project for human (second)").first().waitFor();

  state.threadTasks["turn-30"] = settled("turn-30");
  state.transcripts["demo-own"].push(message("a30", "assistant", "Answered while away", "turn-30"));
  const readAhead = page.waitForResponse((response) =>
    response.url().includes("/demo-own/transcript"),
  );
  moveThread({ live_state: "idle", last_finished_at: "2026-10-10T12:05:00Z" });
  await readAhead;
  await page.waitForTimeout(500);

  const held = Promise.withResolvers();
  t.after(() => held.resolve());
  state.payloadGates.set("/api/agent-threads/demo-own/transcript", held);
  await page.locator(".project-dock-select").filter({ hasText: "(demo)" }).click();
  await page.evaluate(() => new Promise(requestAnimationFrame));
  assert.equal(await page.getByText("Answered while away", { exact: true }).isVisible(), true);
  assert.equal(await page.locator(".catching-up-pill > span:visible").count(), 0);

  await page.evaluate(() => (location.hash = "#/projects/second"));
  await page.getByText("Project for human (second)").first().waitFor();
  moveThread({ last_finished_at: "2026-10-10T12:06:00Z" });
  await page.waitForTimeout(2500);
  await page.locator(".project-dock-select").filter({ hasText: "(demo)" }).click();
  await page.locator(".catching-up-pill > span:visible").waitFor();
  held.resolve();
  await page.locator(".catching-up-pill > span:visible").waitFor({ state: "detached" });
  assert.deepEqual(
    errors.filter((text) => !text.includes("Failed to load resource")),
    [],
  );
});

const keptViewCount = (page) =>
  page.evaluate(() => document.querySelectorAll(".kept-agent-views > *").length);

async function openAgentsOf(page, id) {
  await page.evaluate((next) => (location.hash = `#/projects/${next}?view=chats`), id);
  await page.getByText(`Project for human (${id})`).first().waitFor();
  await page.locator(".agents-board-view:visible, .chats-workspace:visible").waitFor();
  await page.evaluate(
    (next) =>
      ((window.__keptViews ??= {})[next] = document.querySelector(
        ".kept-agent-views > :not([style*='display: none'])",
      )),
    id,
  );
}

test("a fifth project's Agents view drops the least recently shown one", async (t) => {
  const { page, errors } = await openedShell(t);
  for (const id of ["demo", "second", "third", "fourth"]) await openAgentsOf(page, id);
  await openAgentsOf(page, "demo");
  assert.equal(await keptViewCount(page), 4);
  await openAgentsOf(page, "fifth");
  assert.equal(await keptViewCount(page), 4);
  const kept = await page.evaluate(() =>
    Object.fromEntries(
      Object.entries(window.__keptViews).map(([id, view]) => [id, view.isConnected]),
    ),
  );
  assert.deepEqual(kept, { demo: true, second: false, third: true, fourth: true, fifth: true });
  assert.deepEqual(
    errors.filter((message) => !message.includes("Failed to load resource")),
    [],
  );
});

test("a hidden Agents view cannot change the shown project", async (t) => {
  const { page, errors } = await openedShell(t, { chats: [chat] });
  await openAgentsOf(page, "demo");
  await page.getByRole("button", { name: "Open Loaded conversation" }).waitFor();
  await openAgentsOf(page, "second");
  const shown = await page.evaluate(() => location.hash);
  await page.evaluate(() =>
    window.__keptViews.demo.querySelector('[aria-label="Open Loaded conversation"]').click(),
  );
  await page.evaluate(() => new Promise(requestAnimationFrame));
  assert.equal(await page.evaluate(() => location.hash), shown);
  assert.equal(
    await page.evaluate(() => window.__keptViews.second.matches(":not([style*='display: none'])")),
    true,
  );
  assert.deepEqual(
    errors.filter((message) => !message.includes("Failed to load resource")),
    [],
  );
});

test("the Agents tab reopens a branch thread, and Back steps between chats", async (t) => {
  const { page, errors } = await openedShell(t, ownThreadsOptions());
  await page.evaluate(() => (location.hash = "#/projects/demo?view=chats&chat=demo-branch"));
  await paneButton(page).waitFor();
  await (await panelTab(page, "Overview")).click();
  await paneButton(page).waitFor({ state: "detached" });
  await (await panelTab(page, "Agents")).click();
  await paneButton(page).waitFor();
  assert.equal(await routedChat(page), "demo-branch");
  await page.getByRole("button", { name: "Expand conversation list" }).first().click();
  await page.getByRole("option", { name: "Moss, your agent" }).click();
  await page.waitForFunction(() => location.hash.includes("chat=demo-own"));
  await page.goBack();
  await page.waitForFunction(() => location.hash.includes("chat=demo-branch"));
  await page.locator('.your-thread-row.is-branch [aria-selected="true"]').waitFor();
  assert.deepEqual(
    errors.filter((message) => !message.includes("Failed to load resource")),
    [],
  );
});

/** Holds the matching mutation until the test refuses it. */
async function holdRequest(page, suffix) {
  const held = Promise.withResolvers();
  await page.route(
    (url) => url.pathname.endsWith(suffix),
    async (route) => {
      if (route.request().method() === "GET") return route.fallback();
      held.resolve(() =>
        route.fulfill({ status: 500, json: { detail: "Refused by the fixture" } }),
      );
    },
  );
  return held.promise;
}

test("Caught up clears the digest at once and brings it back when refused", async (t) => {
  const { page } = await openedShell(t, {
    digest: {
      gate: Promise.resolve(),
      value: {
        cursor: 2,
        mark: null,
        target: "main",
        needs_you: [],
        changed: [{ source_key: "k", label: "Changed node", edits: 1, node_ids: [] }],
        reports: [],
        changed_node_ids: [],
        count: 1,
      },
    },
  });
  const card = page.locator(".digest-card");
  await card.waitFor();
  const refused = holdRequest(page, "/digest/caught-up");
  await card.getByRole("button", { name: "Caught up" }).click();
  await card.waitFor({ state: "detached" });
  (await refused)();
  await card.getByRole("alert").waitFor();
  await card.getByText("Changed node").waitFor();
});

test("Stop watching drops the watcher at once and restores it when refused", async (t) => {
  const watcher = {
    watcher_id: "held-watcher",
    chat_id: "held-chat",
    node_id: null,
    episode_id: null,
    status: "active",
    graph_target: { kind: "main", branch_id: null },
    continuation: { patch_kind: "project_chat" },
    condition: { node_id: "n1", status_in: ["supported"] },
    last_evaluated_at: null,
    can_stop_watching: true,
  };
  const { page } = await openedShell(t, { chats: [chat], watchers: [watcher] });
  await page.evaluate(() => (location.hash = "#/projects/demo?view=chats&chat=held-chat"));
  await page.locator(".chat-watcher-count").click();
  const refused = holdRequest(page, "/watchers/held-watcher/stop");
  await page.getByRole("button", { name: "Stop watching" }).click();
  await page.locator(".chat-watcher-count").waitFor({ state: "detached" });
  (await refused)();
  await page.locator(".chat-watcher-count").waitFor();
  await page.locator(".toast.error, [role=alert]").first().waitFor();
});
