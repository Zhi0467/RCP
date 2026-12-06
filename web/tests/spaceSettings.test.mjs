import assert from "node:assert/strict";
import { after, test } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

import { listMachineDirectory, updateSpaceMachine } from "../src/core/api.ts";
import {
  EMPTY_PATH_PICKER,
  applyDirectoryPage,
  canPickFolder,
  directoryRequest,
  filterMoveIsCurrent,
  pathBreadcrumbs,
} from "../src/projects/pathPickerModel.ts";
import {
  createPathEditor,
  createMachineWriteQueue,
  machineEditRequest,
  setupMachineSelection,
  spaceMachineById,
  writablePathsRequest,
} from "../src/projects/spaceMachines.ts";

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
const { SpaceSettings } = await server.ssrLoadModule("/src/projects/SpaceSettings.tsx");
const { ProjectSettings } = await server.ssrLoadModule("/src/projects/ProjectSettings.tsx");
const { MachineCard } = await server.ssrLoadModule("/src/projects/MachineCard.tsx");
const { LandingIdentityMenu } = await server.ssrLoadModule("/src/projects/LandingIdentityMenu.tsx");

after(() => server.close());

const projectId = "11111111-1111-4111-8111-111111111111";
const gpu = {
  machine_id: "m-gpu",
  name: "GPU",
  host: "alice@gpu.example",
  os_account: "alice",
  writable_paths: ["/data/cache", "/scratch"],
  hidden_folders: ["/private"],
  provider_autocompact: { claude: "auto" },
  provider_shell_timeout: { claude: "30" },
  shell_timeout_providers: [
    { provider: "claude", label: "Claude", default_minutes: 2 },
    { provider: "codex", label: "Codex", default_minutes: 2 },
  ],
  autocompact_providers: [{ provider: "claude", label: "Claude", hint: "auto or tokens" }],
  projects: [{ project_id: projectId, project_name: "Project" }],
  in_use: true,
  deletable: true,
  job_manager: "slurm",
  jobs_root: "",
  access_hint: "",
  provider_paths: { codex: "/opt/codex" },
  providers: [
    { provider: "codex", label: "Codex" },
    { provider: "claude", label: "Claude" },
  ],
  provider_readiness: {},
  compute_probes: { scheduler: null, helper: null },
  agents_run_here: false,
  reach: [{ from: "laptop", probe: null }],
};

function page(entries, nextOffset, path = "/data", parent = "/") {
  return { path, parent, entries, total: 3, next_offset: nextOffset };
}
const folder = (name, path = `/data/${name}`) => ({ name, path, protected: false });

async function captureFetch(run, response = {}) {
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (path, init) => {
    requests.push({ path, method: init?.method, body: init?.body ? JSON.parse(init.body) : null });
    return new Response(JSON.stringify(response), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    await run();
  } finally {
    globalThis.fetch = originalFetch;
  }
  return requests;
}

test("the picker pages one folder, keeps its filter across pages, and resets both on open", () => {
  const first = { kind: "open", path: null };
  assert.deepEqual(directoryRequest(EMPTY_PATH_PICKER, first), { path: null });
  let state = applyDirectoryPage(EMPTY_PATH_PICKER, first, page([folder("a"), folder("b")], 2));
  assert.equal(state.entries.length, 2);
  assert.equal(state.nextOffset, 2);

  const more = { kind: "more" };
  assert.deepEqual(directoryRequest(state, more), { path: "/data", offset: 2 });
  state = applyDirectoryPage(state, more, page([folder("c")], null));
  assert.deepEqual(
    state.entries.map((entry) => entry.name),
    ["a", "b", "c"],
  );
  assert.equal(state.nextOffset, null);

  const narrow = { kind: "filter", filter: " hug ", path: "/data" };
  assert.deepEqual(directoryRequest(state, narrow), { path: "/data", filter: "hug" });
  state = applyDirectoryPage(state, narrow, page([folder("hug")], 1));
  assert.equal(state.entries.length, 1);
  assert.deepEqual(directoryRequest(state, more), { path: "/data", filter: "hug", offset: 1 });
  state = applyDirectoryPage(state, more, page([folder("hug2")], null));
  assert.equal(state.entries.length, 2);

  const open = { kind: "open", path: "/data/hug" };
  assert.deepEqual(directoryRequest(state, open), { path: "/data/hug" });
  state = applyDirectoryPage(state, open, page([], null, "/data/hug", "/data"));
  assert.equal(state.filter, "");
  assert.equal(state.entries.length, 0);
  assert.equal(state.parent, "/data");
});

test("breadcrumbs name each ancestor from the root", () => {
  assert.deepEqual(
    pathBreadcrumbs("/data/shared/huggingface").map((crumb) => crumb.path),
    ["/", "/data", "/data/shared", "/data/shared/huggingface"],
  );
  assert.equal(pathBreadcrumbs("/").length, 1);
});

test("a writable-path edit sends the whole list to the machine record", async () => {
  assert.deepEqual(writablePathsRequest(gpu, { kind: "add", path: "/data/hf" }), {
    writable_paths: ["/data/cache", "/scratch", "/data/hf"],
  });
  assert.deepEqual(writablePathsRequest(gpu, { kind: "add", path: "/scratch" }), {
    writable_paths: ["/data/cache", "/scratch"],
  });
  assert.deepEqual(writablePathsRequest(gpu, { kind: "remove", path: "/data/cache" }), {
    writable_paths: ["/scratch"],
  });

  const requests = await captureFetch(() =>
    updateSpaceMachine(gpu.machine_id, writablePathsRequest(gpu, { kind: "remove", path: "/x" })),
  );
  assert.deepEqual(requests, [
    {
      path: "/api/space/machines/m-gpu",
      method: "PATCH",
      body: { writable_paths: ["/data/cache", "/scratch"] },
    },
  ]);
});

test("the folder listing is one POST to the machine's directories endpoint", async () => {
  const requests = await captureFetch(() =>
    listMachineDirectory("m-gpu", { path: "/data", filter: "hf", offset: 50 }),
  );
  assert.deepEqual(requests, [
    {
      path: "/api/space/machines/m-gpu/directories",
      method: "POST",
      body: { path: "/data", filter: "hf", offset: 50 },
    },
  ]);
});

test("a project machine is its space card, found by id", () => {
  assert.equal(spaceMachineById([gpu], "m-gpu"), gpu);
  assert.equal(spaceMachineById([gpu], "m-local"), null);
});

test("one machine card renders every section folded, with remove-from-project only when offered", () => {
  const render = (props = {}) =>
    renderMarkup(
      React.createElement(MachineCard, {
        title: "gpu",
        hostLabel: gpu.host,
        osAccount: gpu.os_account,
        record: gpu,
        onRecordChange() {},
        ...props,
      }),
    );
  const html = render();
  assert.equal(html.match(/data-machine-action="remove-path"/g)?.length, 2);
  assert.equal(html.match(/data-machine-action="add-path"/g)?.length, 1);
  assert.equal(html.match(/data-machine-action="edit"/g)?.length, 1);
  assert.equal(html.match(/data-provider-setting="provider_autocompact"/g)?.length, 1);
  const timeoutInputs = html.match(
    /<input[^>]*data-provider-setting="provider_shell_timeout"[^>]*>/g,
  );
  assert.equal(timeoutInputs?.length, 2);
  assert.match(timeoutInputs[0], /value="30"/);
  assert.match(timeoutInputs[1], /placeholder="2"/);
  assert.match(timeoutInputs[1], /value=""/);
  // One provider row per listed provider, each with its recorded path.
  const pathInputs = html.match(/<input[^>]*data-machine-setting="provider_path"[^>]*>/g);
  assert.equal(pathInputs?.length, 2);
  assert.match(pathInputs[0], /value="\/opt\/codex"/);
  assert.equal(html.match(/aria-label="[^"]+ actions" aria-haspopup="menu"/g)?.length, 2);
  // Slurm adds the scheduler route; each reach entry is one row.
  assert.match(
    html,
    /data-machine-setting="job_manager"[^>]*>\s*<button[^>]*aria-pressed="true"[^>]*>On</,
  );
  assert.match(html, /data-compute-route="scheduler"/);
  assert.match(html, /data-compute-reach="laptop"/);
  // The helper and its job folder appear only where agents run.
  assert.doesNotMatch(html, /data-compute-row="helper"/);
  const agentMachine = render({ record: { ...gpu, agents_run_here: true } });
  assert.match(agentMachine, /data-compute-route="helper"/);
  assert.match(agentMachine, /data-machine-setting="jobs_root"/);
  // Agent CLIs stay open; browser, dependencies, compute, agent CLI limits,
  // writable paths and hidden folders all start folded.
  assert.doesNotMatch(html, /<details[^>]*data-machine-fold="provider-executables"/);
  const folds = html.match(/<details[^>]*class="fold[ "][^>]*>/g);
  assert.equal(folds?.length, 6);
  assert.ok(folds.every((tag) => !/\sopen/.test(tag)));
  assert.doesNotMatch(html, /data-machine-action="remove-from-project"/);
  assert.match(
    render({ onRemoveFromProject: async () => {} }),
    /data-machine-action="remove-from-project"/,
  );
  // Without a space record only the header renders.
  assert.doesNotMatch(render({ record: null }), /<details/);
});

function settingsProject() {
  const profile = { provider: "codex", model: "", reasoning: "medium" };
  const metric = {
    bytes: 0,
    count: 0,
    limits: { max_bytes: 1, max_count: 1, ttl_seconds: 1 },
    reclaimable_bytes: 0,
    reclaimable_count: 0,
  };
  return {
    id: projectId,
    name: "Project",
    state_repository: "research",
    run_on: "m-local",
    default_run_truth_scope: ["research"],
    default_auto_research_invocation_ceiling: 10,
    repositories: [{ alias: "research", machine: "m-local", path: "/repo" }],
    machines: [
      {
        machine_id: "m-local",
        compute: null,
        compute_probes: { scheduler: null, helper: null },
        removable: false,
      },
    ],
    agent_profiles: Object.fromEntries(
      ["node_chat", "project_chat", "paper_coach", "orchestrator"].map((id) => [id, profile]),
    ),
    providers: {},
    provider_readiness: {},
    cache_metrics: { remote_sources: metric, session_slices: metric },
  };
}

// Each rail pane in order, and the one pane a fresh page shows.
const panes = (html) => {
  const found = [...html.matchAll(/data-settings-pane="([^"]+)"( hidden="")?/g)];
  return {
    ids: found.map((match) => match[1]),
    shown: found.filter((match) => !match[2]).map((match) => match[1]),
  };
};

const appearance = {
  themeChoice: "classic",
  colorModeChoice: "system",
  onThemeChoiceChange() {},
  onColorModeChoiceChange() {},
};

const spaceSettings = (spaceKind, props = {}) =>
  renderMarkup(
    React.createElement(SpaceSettings, {
      spaceKind,
      appearance,
      cacheProjectId: projectId,
      cacheClearDisabled: false,
      onAllCachesCleared() {},
      onClose() {},
      ...props,
    }),
  );

test("space-wide sections render on space Settings and project sections on project Settings", () => {
  // This Mac stays in a personal space's rail while its status loads.
  assert.deepEqual(panes(spaceSettings("team")), {
    ids: ["appearance", "members", "devices", "server", "machines", "voice"],
    shown: ["appearance"],
  });
  assert.deepEqual(panes(spaceSettings("personal")), {
    ids: ["appearance", "devices", "this-mac", "machines", "voice", "caches"],
    shown: ["appearance"],
  });
  assert.deepEqual(panes(spaceSettings("personal", { cacheProjectId: null })).ids, [
    "appearance",
    "devices",
    "this-mac",
    "machines",
    "voice",
  ]);
  assert.deepEqual(panes(spaceSettings("team", { initialSection: "voice" })).shown, ["voice"]);
  assert.deepEqual(panes(spaceSettings("team", { initialSection: "members" })).shown, ["members"]);
  assert.deepEqual(panes(spaceSettings("personal", { initialSection: "members" })).shown, [
    "appearance",
  ]);
  // A section the space lacks opens the first one.
  assert.deepEqual(panes(spaceSettings("team", { initialSection: "caches" })).shown, [
    "appearance",
  ]);

  for (const spaceKind of ["personal", "team"]) {
    const html = renderMarkup(
      React.createElement(ProjectSettings, {
        apiBase: `/api/projects/${projectId}`,
        project: settingsProject(),
        identity: null,
        onLeftProject() {},
        usage: null,
        onRefreshUsage: async () => {},
        cacheClearDisabled: false,
        onSaved() {},
        onCacheMetricsChange() {},
        onRefreshReadiness: async () => {},
        spaceKind,
      }),
    );
    assert.match(html, /data-settings-level="project"/);
    assert.deepEqual(panes(html), {
      ids: [
        "usage",
        "members",
        "repos",
        "machines",
        "notifications",
        "consolidation",
        "agent-defaults",
        "skills",
        "cache",
      ],
      shown: ["usage"],
    });
    assert.match(html, /data-machine-action="add-machine"/);
    assert.doesNotMatch(html, /app-cache-danger-row|appearance-picker/);
  }
});

test("the machine holding the state repository is the one tagged as the base", () => {
  const found = { codex: { path_state: "unconfigured", installed: true } };
  const render = (gpuCompute, readiness = { "m-local": found, "m-gpu": found }) => {
    const project = settingsProject();
    project.provider_readiness = readiness;
    project.providers = { ...project.providers, codex: { provider: "codex", label: "Codex" } };
    project.machines = [
      ...project.machines,
      {
        ...project.machines[0],
        machine_id: "m-gpu",
        compute: gpuCompute,
        removable: true,
      },
    ];
    const html = renderMarkup(
      React.createElement(ProjectSettings, {
        apiBase: `/api/projects/${projectId}`,
        project,
        identity: null,
        onLeftProject() {},
        usage: null,
        onRefreshUsage: async () => {},
        cacheClearDisabled: false,
        onSaved() {},
        onCacheMetricsChange() {},
        onRefreshReadiness: async () => {},
        spaceKind: "personal",
      }),
    );
    const tile = (name) => html.match(new RegExp(`data-machine-tile="${name}".*?</button>`))[0];
    const signals = (name) => tile(name).match(/class="machine-tile-signal /g)?.length ?? 0;
    return { tile, signals };
  };
  const { tile, signals } = render(null);
  assert.match(tile("m-local"), /machine-tile-base/);
  assert.doesNotMatch(tile("m-gpu"), /machine-tile-base/);
  // Helper jobs launch only on the base; another machine shows a jobs route only with Slurm.
  assert.equal(signals("m-local"), signals("m-gpu") + 1);
  const slurm = render({ job_manager: "slurm", jobs_root: "" });
  assert.equal(slurm.signals("m-gpu"), slurm.signals("m-local"));
  const absent = render(null, {
    "m-local": found,
    "m-gpu": { codex: { path_state: "unconfigured", installed: false } },
  });
  assert.equal(absent.signals("m-gpu"), signals("m-gpu") - 1);
  assert.equal(absent.signals("m-local"), signals("m-local"));
});

test("Space settings holds Appearance, and the identity menu no longer does", () => {
  const identity = {
    space_id: "space",
    space_kind: "personal",
    user: {
      user_id: "user",
      display_name: "Ada",
      identity_kind: "local_owner",
      created_at: "2026-09-27T00:00:00Z",
      updated_at: "2026-09-27T00:00:00Z",
    },
  };
  const html = renderMarkup(
    React.createElement(LandingIdentityMenu, {
      identity,
      identityError: null,
      onRequestName() {},
    }),
  );
  assert.doesNotMatch(html, /data-identity-action="space-settings"/);
  assert.doesNotMatch(html, /appearance-picker/);
  const settings = spaceSettings("personal", { textScale: { value: 100, onChange() {} } });
  const pane = settings.match(/data-settings-pane="appearance".*?data-settings-pane=/s)[0];
  assert.match(pane, /class="appearance-picker"/);
  assert.match(pane, /class="text-scale-controls"/);
});

test("a filter typed in one folder never runs after the picker opens another", () => {
  const inData = { ...EMPTY_PATH_PICKER, path: "/data" };
  const typed = { kind: "filter", filter: "hf", path: "/data" };
  assert.equal(filterMoveIsCurrent(inData, typed), true);
  assert.equal(filterMoveIsCurrent({ ...inData, path: "/data/child" }, typed), false);
  // The request names the folder the filter was typed in, not wherever the state is now.
  assert.deepEqual(directoryRequest({ ...inData, path: "/data/child" }, typed), {
    path: "/data",
    filter: "hf",
  });
  assert.equal(filterMoveIsCurrent(inData, { kind: "open", path: "/x" }), true);
});

test("choosing a folder waits for a pending navigation or pick", () => {
  const settled = { ...EMPTY_PATH_PICKER, path: "/data" };
  assert.equal(canPickFolder(settled, { navigating: false, picking: false }), true);
  assert.equal(canPickFolder(settled, { navigating: true, picking: false }), false);
  assert.equal(canPickFolder(settled, { navigating: false, picking: true }), false);
  assert.equal(canPickFolder(EMPTY_PATH_PICKER, { navigating: false, picking: false }), false);
  // The root can be browsed but never granted.
  const root = { ...EMPTY_PATH_PICKER, path: "/" };
  assert.equal(canPickFolder(root, { navigating: false, picking: false }), false);
});

test("path edits run one at a time and each starts from the last saved list", async () => {
  const sent = [];
  let finish;
  const editor = createPathEditor((machineId, request) => {
    sent.push({ machineId, request });
    return new Promise((resolve) => {
      finish = () => resolve({ ...gpu, writable_paths: request.writable_paths });
    });
  });
  editor.sync(gpu);
  const removal = editor.edit({ kind: "remove", path: "/data/cache" });
  assert.equal(editor.pending, true);
  await assert.rejects(editor.edit({ kind: "add", path: "/data/hf" }));
  // A stale record handed down mid-edit does not replace the edit's own answer.
  editor.sync(gpu);
  finish();
  await removal;
  assert.equal(editor.pending, false);

  const addition = editor.edit({ kind: "add", path: "/data/hf" });
  finish();
  await addition;
  assert.deepEqual(
    sent.map((item) => item.request.writable_paths),
    [["/scratch"], ["/scratch", "/data/hf"]],
  );
});

test("setup keeps the chosen card when two accounts share a host", () => {
  const bob = { ...gpu, machine_id: "m-bob", os_account: "bob", projects: [] };
  const shared = { ...gpu, host: "gpu.example" };
  const sharedBob = { ...bob, host: "gpu.example" };
  const cards = [shared, sharedBob];
  assert.equal(setupMachineSelection(cards, "m-bob", "gpu.example"), sharedBob);
  assert.equal(setupMachineSelection(cards, "m-gpu", "gpu.example"), shared);
  // A host alone cannot tell the two apart.
  assert.equal(setupMachineSelection(cards, null, "gpu.example"), null);
  // One card on a host is found by host, and a changed host drops a stale choice.
  assert.equal(setupMachineSelection([gpu, sharedBob], "m-bob", gpu.host), gpu);
});

test("a card edit sends only the trimmed fields that changed", () => {
  const draft = { name: gpu.name, host: gpu.host, os_account: gpu.os_account };
  assert.deepEqual(machineEditRequest(gpu, draft), {});
  assert.deepEqual(machineEditRequest(gpu, { ...draft, name: " GPU 2 " }), { name: "GPU 2" });
  assert.deepEqual(
    machineEditRequest(gpu, { ...draft, host: "bob@gpu2.example", os_account: "" }),
    { host: "bob@gpu2.example", os_account: "" },
  );
});

test("hidden folders serialize edits without changing defaults or writable paths", async () => {
  const calls = [];
  const editor = createPathEditor(async (id, request) => {
    calls.push({ id, request });
    return { ...gpu, ...request };
  }, "hidden_folders");
  editor.sync(gpu);
  await editor.edit({ kind: "add", path: "/credentials" });
  await editor.edit({ kind: "remove", path: "/private" });
  assert.deepEqual(calls, [
    { id: gpu.machine_id, request: { hidden_folders: ["/private", "/credentials"] } },
    { id: gpu.machine_id, request: { hidden_folders: ["/credentials"] } },
  ]);
});

for (const status of ["unhidden", "enforced", null]) {
  test(`hidden-folder defaults are read-only with readiness ${status}`, () => {
    const record = {
      ...gpu,
      hidden_read: {
        default_paths: ["~/default-secret"],
        user_folders: gpu.hidden_folders,
        readiness:
          status === null
            ? null
            : {
                status,
                reasons:
                  status === "unhidden"
                    ? [
                        "wrapper_unavailable",
                        "browser_unwrapped_macos",
                        "deploy_key_agent_unconfirmed",
                        "ssh_key_agent_unconfirmed",
                      ]
                    : [],
              },
      },
    };
    const html = renderMarkup(
      React.createElement(MachineCard, {
        title: "GPU",
        hostLabel: "GPU",
        osAccount: "worker",
        record,
        onRecordChange() {},
      }),
    );
    assert.ok(html.includes(`data-hidden-read-status="${status ?? "unchecked"}"`));
    for (const reason of record.hidden_read.readiness?.reasons ?? []) {
      assert.ok(html.includes(`data-hidden-read-reason="${reason}"`));
    }
    const defaultRow = html.match(/<li[^>]*data-hidden-default=""[^>]*>(.*?)<\/li>/)?.[1];
    assert.ok(defaultRow);
    assert.doesNotMatch(defaultRow, /<button/);
    assert.equal((html.match(/data-machine-action="remove-hidden-folder"/g) ?? []).length, 1);
  });
}

test("machine-card writes run one at a time, deletes included", async () => {
  const started = [];
  const finishes = [];
  const { save, run: remove } = createMachineWriteQueue((machineId, request) => {
    started.push(request);
    return new Promise((resolve) => finishes.push(() => resolve({ ...gpu, ...request })));
  });
  const first = save(gpu.machine_id, { provider_autocompact: { claude: "200000" } });
  const second = save(gpu.machine_id, { provider_shell_timeout: { claude: "30" } });
  await new Promise((resolve) => setTimeout(resolve, 0));
  // The second save waits, so its answer is built on top of the first one's.
  assert.equal(started.length, 1);
  finishes[0]();
  await first;
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(started.length, 2);
  let removed = false;
  const removal = remove(async () => {
    removed = true;
  });
  await new Promise((resolve) => setTimeout(resolve, 0));
  // A delete waits for the save ahead of it, so no late answer brings the card back.
  assert.equal(removed, false);
  finishes[1]();
  assert.deepEqual((await second).provider_shell_timeout, { claude: "30" });
  await removal;
  assert.equal(removed, true);
});
