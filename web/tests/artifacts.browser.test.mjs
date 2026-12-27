import assert from "node:assert/strict";
import test from "node:test";
import { chromium, webkit } from "playwright";
import { createServer } from "vite";

// The server moves the artifacts token when the list changes.
const artifactsChanged = (page, version) =>
  page.evaluate(
    async (next) =>
      (await import("/tests/fixtures/resourceRuntime.ts")).store.observe("project", [
        { name: "artifacts", version: next },
      ]),
    version,
  );

test("Artifacts lists durable entries, refreshes and retries failures", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 626, height: 850 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    let entries = [];
    let failure = false;
    await page.route("**/api/projects/project/artifacts", (route) =>
      failure
        ? route.fulfill({ status: 503, json: { detail: "Storage unavailable" } })
        : route.fulfill({ json: entries }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/artifacts.html`,
    );
    await page.locator(".artifacts-view").waitFor();
    const entry = (artifact_id, name, fields) => ({
      id: artifact_id,
      artifact_id,
      name,
      kind: "artifact",
      view: "html",
      created_at: "2026-09-10T12:00:00Z",
      path: null,
      operation_id: null,
      episode_id: null,
      episode_mode: null,
      source_chat_href: null,
      can_open: true,
      available: true,
      can_download: false,
      download_url: null,
      unavailable_reason: null,
      graph_branch_name: "main",
      viewer_url: `/viewer-shell/${artifact_id}`,
      ...fields,
    });
    entries = [
      entry("report-old", "Validation report", {
        kind: "report",
        episode_id: "old-episode",
        episode_mode: "experiment_loop",
        source_chat_href:
          "#/projects/project?view=runs&experiment=experiment%2Ftransfer&episode=old-episode&target=branch&branch=branch-one&parent=parent-episode",
        graph_branch_id: "branch-one",
        graph_branch_name: "transfer-sweep",
      }),
      entry("plot", "Saved plot", {
        operation_id: "task",
        episode_mode: "experiment_loop",
        path: "artifacts/plot.html",
        source_chat_href: "#/projects/project?view=chats&branch_id=branch-one&chat=plot-chat",
        graph_branch_id: "branch-one",
        graph_branch_name: "transfer-sweep",
        source_node_id: "exp/transfer",
        can_download: true,
        download_url: "/api/projects/project/tasks/task/artifacts/plot/download",
      }),
      entry("unavailable", "Unavailable plot", {
        source_node_id: "exp/not-in-this-graph",
        can_open: false,
        available: false,
        viewer_url: null,
        unavailable_reason: "Preview unavailable.",
      }),
      // An archived branch waits in the one Archived fold, after every live branch.
      entry("old-plot", "Old plot", {
        graph_branch_id: "branch-old",
        graph_branch_name: "old-sweep",
        graph_branch_archived: true,
      }),
      entry("report-no-chat", "Report", {
        kind: "report",
        episode_id: "no-chat",
        episode_mode: "auto_research",
        // A branch report with no source link still sits under its branch.
        graph_branch_id: "branch-night",
        graph_branch_name: "night-run",
      }),
    ];
    entries.push(
      ...["file", "pdf"].map((view) => ({
        id: `artifact:${view}`,
        name: `${view}.dat`,
        kind: "artifact",
        view,
        operation_id: "task",
        artifact_id: view,
        available: true,
        can_open: view === "pdf",
        can_download: true,
        viewer_url: view === "pdf" ? "/api/projects/project/artifacts/pdf/viewer" : null,
        download_url: `/api/projects/project/tasks/task/artifacts/${view}/download`,
        graph_branch_name: "main",
      })),
    );
    await artifactsChanged(page, "listed");
    await page.getByRole("link", { name: "Open Validation report" }).waitFor();
    await page.getByRole("link", { name: "Open originating chat for Validation report" }).waitFor();
    await page.evaluate(() => {
      Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: { writeText: async (text) => void (window.copiedReference = text) },
      });
    });
    await page
      .locator(".artifact-entry", { hasText: "Validation report" })
      .getByRole("button", { name: "Copy reference", exact: true })
      .click();
    await page.waitForFunction(() => window.copiedReference);
    assert.equal(
      new URL(await page.evaluate(() => window.copiedReference)).hash,
      "#/projects/project/targets/branch-one/artifact/report-old",
    );

    assert.equal(await page.locator(".artifacts-list time").count(), 0);
    assert.equal(
      await page
        .getByRole("link", { name: "Open originating chat for Report", exact: true })
        .count(),
      0,
    );
    await page.getByRole("link", { name: "Open Report", exact: true }).waitFor();
    // Rows sit under their branch, each branch where its newest output first appears.
    const headers = page.locator(".artifacts-branch > summary .branch-tag");
    assert.deepEqual(await headers.evaluateAll((tags) => tags.map((tag) => tag.title)), [
      "transfer-sweep",
      "main",
      "night-run",
      "old-sweep",
    ]);
    assert.equal(await page.locator(".artifact-entry .branch-tag").count(), 0);
    const branchOf = (name) =>
      page
        .locator(".artifacts-branch")
        .filter({ has: page.getByRole("heading", { name, exact: true }) })
        .locator("summary .branch-tag")
        .getAttribute("title");
    assert.equal(await branchOf("Saved plot"), "transfer-sweep");
    assert.equal(await branchOf("Report"), "night-run");
    // A folded branch hides its rows and stays folded on this device.
    await page.locator(".artifacts-branch > summary").nth(2).click();
    await page.getByRole("heading", { name: "Report", exact: true }).waitFor({ state: "hidden" });
    // The details element closes before its toggle event saves the fold.
    await page.waitForFunction(
      () => localStorage.getItem("rcp:artifacts-folded-branches:project") === '["branch-night"]',
    );
    await page.locator(".artifacts-branch > summary").nth(2).click();
    await page.waitForFunction(
      () => localStorage.getItem("rcp:artifacts-folded-branches:project") === "[]",
    );
    await page.getByRole("heading", { name: "Report", exact: true }).waitFor();
    const archived = page.locator(".artifacts-archived");
    assert.equal(await archived.evaluate((fold) => fold.open), false);
    await archived.locator("> summary").click();
    await page.getByRole("heading", { name: "Old plot", exact: true }).waitFor();
    await page.waitForFunction(() =>
      localStorage.getItem("rcp:artifacts-folded-branches:project").includes("archived-open"),
    );
    const layout = await page.evaluate(() => {
      const panel = document.querySelector(".artifacts-view");
      const heading = panel.querySelector("h2");
      const row = panel.querySelector("h3");
      return {
        paddingLeft: parseFloat(getComputedStyle(panel).paddingLeft),
        paddingRight: parseFloat(getComputedStyle(panel).paddingRight),
        headingSize: parseFloat(getComputedStyle(heading).fontSize),
        rowSize: parseFloat(getComputedStyle(row).fontSize),
        overflow: document.documentElement.scrollWidth > window.innerWidth,
      };
    });
    assert.ok(layout.paddingLeft > 0 && layout.paddingRight > 0);
    assert.ok(layout.headingSize > layout.rowSize);
    assert.equal(layout.overflow, false);

    assert.equal(
      await page.getByRole("link", { name: "Open Saved plot" }).getAttribute("href"),
      entries[1].viewer_url,
    );
    assert.equal(
      await page.getByRole("link", { name: "Open Validation report" }).getAttribute("target"),
      "_blank",
    );
    // In Aqua the branch is the raised box; its rows sit flat inside it.
    const report = page.locator(".artifact-entry").filter({ hasText: "Validation report" });
    const unavailable = page.locator(".artifact-entry").filter({ hasText: "Unavailable plot" });
    assert.equal(await unavailable.getByRole("link").count(), 0);
    for (const mode of ["light", "dark"]) {
      await page.evaluate((mode) => {
        document.documentElement.dataset.theme = "aqua";
        document.documentElement.dataset.colorMode = mode;
      }, mode);
      assert.equal(await report.evaluate((row) => getComputedStyle(row).boxShadow), "none");
      assert.notEqual(
        await report.evaluate(
          (row) => getComputedStyle(row.closest(".artifacts-branch")).boxShadow,
        ),
        "none",
      );
      await page.setViewportSize({ width: 360, height: 780 });
      assert.equal(
        await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),
        false,
      );
      await page.setViewportSize({ width: 626, height: 850 });
    }
    await page.evaluate(() => {
      document.documentElement.dataset.theme = "classic";
      document.documentElement.dataset.colorMode = "light";
    });
    // With every branch folded the page keeps its width instead of shrinking to the tags.
    const fullWidth = await page.locator(".artifacts-view").evaluate((panel) => panel.offsetWidth);
    for (const summary of await page.locator(".artifacts-view > .artifacts-branch > summary").all())
      await summary.click();
    await page
      .getByRole("heading", { name: "Saved plot", exact: true })
      .waitFor({ state: "hidden" });
    assert.equal(
      await page.locator(".artifacts-view").evaluate((panel) => panel.offsetWidth),
      fullWidth,
    );
    for (const summary of await page.locator(".artifacts-view > .artifacts-branch > summary").all())
      await summary.click();
    failure = true;
    await page.getByRole("button", { name: "Refresh artifacts", exact: true }).click();
    await page
      .getByRole("button", { name: "Refresh artifacts" })
      .filter({ has: page.locator("svg") })
      .waitFor();
    await page.waitForFunction(() =>
      document.querySelector(".artifacts-view button")?.title.includes("Storage unavailable"),
    );
    failure = false;
    await page.getByRole("button", { name: "Refresh artifacts", exact: true }).click();
    await page.waitForFunction(
      () => document.querySelector(".artifacts-view button")?.title === "Refresh artifacts",
    );
    await page.getByRole("link", { name: "Open Saved plot" }).waitFor();
    for (const view of ["file", "pdf"]) {
      const row = page
        .locator(".artifact-entry")
        .filter({ has: page.locator(`a[download="${view}.dat"]`) });
      assert.equal(await row.locator("p").count(), 0);
      assert.equal(await row.locator("a[download]").count(), 1);
    }
    await page.evaluate(() => {
      window.previewCalls = [];
      window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener() {} };
      window.__TAURI_INTERNALS__ = {
        transformCallback: () => 1,
        unregisterCallback() {},
        invoke: async (command, args) => {
          if (command === "plugin:event|listen") return 1;
          if (command === "plugin:event|unlisten") return;
          window.previewCalls.push({ command, args });
          return { opened: true };
        },
      };
    });
    await page.route("**/api/projects/project/artifacts/*/state", (route) => {
      const artifactId = route.request().url().split("/").at(-2);
      return route.fulfill({
        json:
          artifactId === "pdf"
            ? {
                ...viewerState(artifactId),
                media_type: "application/pdf",
                viewer_url: "/api/projects/project/artifacts/pdf/viewer",
              }
            : viewerState(artifactId),
      });
    });
    await page.route("**/api/projects/project/artifacts/pdf/viewer", (route) =>
      route.fulfill({ contentType: "text/html", body: "<p>PDF viewer</p>" }),
    );
    await page.route("**/viewer-shell/*", (route) =>
      route.fulfill({ contentType: "text/html", body: "<p>Artifact content</p>" }),
    );
    for (const name of ["Validation report", "Saved plot"]) {
      await page.getByRole("link", { name: `Open ${name}`, exact: true }).click();
      await page.locator(".artifact-viewer iframe").waitFor();
      assert.equal(await page.locator(".artifact-viewer").count(), 1);
      assert.equal(page.context().pages().length, 1);
      await page.getByRole("button", { name: "Close viewer", exact: true }).click();
    }
    assert.deepEqual(await page.evaluate(() => window.previewCalls), []);
    // The source link stays above the stretched preview hit target and follows
    // the same app window, even in the native shell.
    for (const theme of ["classic", "aqua"]) {
      await page.evaluate((theme) => {
        document.documentElement.dataset.theme = theme;
      }, theme);
      for (const entry of entries.slice(0, 2)) {
        const source = page.getByRole("link", {
          name: `Open originating chat for ${entry.name}`,
          exact: true,
        });
        await source.click();
        assert.equal(new URL(page.url()).hash, entry.source_chat_href);
        assert.equal(
          await page.evaluate(() => window.previewCalls.length),
          0,
          "Source chat never opens an artifact preview",
        );
      }
      const source = page.getByRole("link", {
        name: "Open originating chat for Saved plot",
        exact: true,
      });
      await source.focus();
      await page.keyboard.press("Enter");
      assert.equal(new URL(page.url()).hash, entries[1].source_chat_href);
    }
    // A refresh reprojects the existing rows after entering the desktop runtime.
    await artifactsChanged(page, "desktop");
    await page.getByRole("link", { name: "Open pdf.dat", exact: true }).click();
    await page
      .locator('.artifact-viewer iframe[src="/api/projects/project/artifacts/pdf/viewer"]')
      .waitFor();
    assert.deepEqual(await page.evaluate(() => window.previewCalls), []);
    await page.getByRole("button", { name: "Close viewer", exact: true }).click();
    // Every action sits at the row's right end, whatever the title length.
    const plot = page.locator(".artifact-entry").filter({ hasText: "Saved plot" });
    const [download, openBox, rowBox] = await Promise.all([
      plot.getByLabel("Download Saved plot", { exact: true }).boundingBox(),
      plot.getByRole("link", { name: "Open Saved plot", exact: true }).boundingBox(),
      plot.boundingBox(),
    ]);
    assert.ok(rowBox.x + rowBox.width - (download.x + download.width) < 24);
    // The preview link covers the whole row.
    assert.deepEqual([openBox.x, openBox.width], [rowBox.x, rowBox.width]);
    // The source node opens in place, above the stretched preview target.
    const previews = await page.evaluate(() => window.previewCalls.length);
    await page.getByRole("button", { name: "Open source node for Saved plot" }).click();
    assert.deepEqual(await page.evaluate(() => window.openedNodes), ["exp/transfer"]);
    assert.equal(await page.evaluate(() => window.previewCalls.length), previews);
    assert.equal(
      await page.getByRole("button", { name: "Open source node for Unavailable plot" }).count(),
      0,
    );
    // A changed return entry withholds cached rows until its current read lands.
    await Promise.all([
      page.waitForResponse("**/api/projects/project/artifacts"),
      artifactsChanged(page, "before-return"),
    ]);
    const refreshStarted = Promise.withResolvers();
    const refreshResponse = Promise.withResolvers();
    await page.route("**/api/projects/project/artifacts", async (route) => {
      refreshStarted.resolve();
      await refreshResponse.promise;
      await route.fulfill({ json: entries });
    });
    await page.evaluate(async () => {
      const { remountArtifacts } = await import("/tests/fixtures/artifacts.tsx");
      remountArtifacts();
    });
    await refreshStarted.promise;
    assert.equal(await page.getByRole("link", { name: "Open Saved plot" }).count(), 0);
    assert.equal(await page.locator('.artifacts-view[aria-busy="true"]').count(), 1);
    assert.equal(await page.getByRole("status").count(), 0);
    refreshResponse.resolve();
    await page.getByRole("link", { name: "Open Saved plot" }).waitFor();
    assert.equal(await page.locator('.artifacts-view[aria-busy="true"]').count(), 0);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("universal cards preserve actions, refresh Keep, and resolve file citations", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch();
    const page = await browser.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/api/**", (route) => route.fulfill({ json: [] }));
    await page.route("**/chats/*/code", (route) => route.fulfill({ json: { repositories: [] } }));
    await page.route("**/artifacts/image/content?*", (route) => route.fulfill({ status: 410 }));
    await page.route("**/artifacts/pdf/state", (route) =>
      route.fulfill({
        json: {
          artifact_id: "pdf",
          name: "pdf.dat",
          media_type: "application/pdf",
          viewer_url: "/api/projects/project/artifacts/pdf/viewer",
          pinned_branch_ids: [],
          current_version: "v1",
          version_number: 1,
          versions: [{ version_id: "v1", created_at: "2026-12-01T00:00:00Z" }],
          can_comment: true,
          can_keep: false,
          can_download: true,
          download_url: "/api/projects/project/artifacts/pdf/download",
        },
      }),
    );
    await page.route("**/artifacts/pdf/viewer", (route) =>
      route.fulfill({ contentType: "text/html", body: "<main>PDF viewer</main>" }),
    );
    const mutations = [];
    await page.route("**/artifacts/file/keep", (route) => {
      mutations.push({
        method: route.request().method(),
        body: route.request().postDataJSON(),
        contentType: route.request().headers()["content-type"],
      });
      return route.fulfill({ json: { kept: true } });
    });
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/artifacts.html`,
    );
    await page.evaluate(async () => {
      const { default: React } = await import("/node_modules/.vite/deps/react.js");
      const {
        default: { createRoot },
      } = await import("/node_modules/.vite/deps/react-dom_client.js");
      const { AgentChatView } = await import("/src/chat/AgentChatView.tsx");
      const { ArtifactViewer } = await import("/src/artifacts/ArtifactViewer.tsx");
      const { RefreshRuntimeContext } = await import("/src/core/useResource.ts");
      const { runtime } = await import("/tests/fixtures/resourceRuntime.ts");
      const profile = {
        provider: "codex",
        model: null,
        reasoning: null,
        run_on: "local",
        permissions: {},
      };
      const artifacts = ["file", "pdf", "text", "image", "html"].map((view) => ({
        artifact_id: view,
        name: `${view}.dat`,
        view,
        media_type: {
          file: "application/octet-stream",
          pdf: "application/pdf",
          text: "text/plain",
          image: "image/png",
          html: "text/html",
        }[view],
        size_bytes: 64,
        available: true,
        unavailable_reason: null,
        can_open: !["file", "pdf"].includes(view),
        can_download: true,
        can_keep: true,
        can_discuss: ["html", "image"].includes(view),
      }));
      const task = {
        operation_id: "turn",
        kind: "project_chat",
        status: "completed",
        settled: true,
        created_at: "2026-09-27T10:00:00Z",
        updated_at: "2026-09-27T10:00:00Z",
        request: { chat_id: "chat", mode: "discuss" },
        result: {
          messages: ["[file](/scratch/turns/turn/artifacts/file.dat) [health](/api/health)"],
          artifacts,
          artifact_omissions: { empty: 2, count_limit: 3, discovery_failed: false },
        },
      };
      const omitted = {
        ...task,
        operation_id: "omitted",
        result: { artifact_omissions: { discovery_failed: true } },
      };
      const element = document.createElement("div");
      document.body.replaceChildren(element);
      window.cardRoot = createRoot(element);
      window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener() {} };
      window.renderCards = (desktop = false) => {
        if (desktop)
          window.__TAURI_INTERNALS__ = {
            transformCallback: () => 1,
            invoke: async (command, args) => {
              if (command === "plugin:event|listen") return 1;
              if (command === "plugin:event|unlisten") return;
              if (command === "open_artifact_pdf") window.pdfCall = { command, args };
              return { opened: true };
            },
          };
        window.cardRoot.render(
          React.createElement(
            RefreshRuntimeContext.Provider,
            { value: runtime },
            React.createElement(AgentChatView, {
              key: String(desktop),
              project: {
                id: "project",
                name: "Project",
                repositories: [],
                project_truth_scope: [],
                machines: [{ alias: "local" }],
                agent_profiles: { project_chat: profile },
                provider_readiness: {},
              },
              node: null,
              graphTarget: { kind: "main" },
              tasks: [task, omitted],
              activeTask: null,
              historyMessages: [],
              chatId: "chat",
              onRefreshTask: async () => {
                window.refreshCount = (window.refreshCount ?? 0) + 1;
                task.result.artifacts = task.result.artifacts.map((artifact) =>
                  artifact.artifact_id === "file"
                    ? { ...artifact, can_keep: false, kept_filename: "file.dat" }
                    : artifact,
                );
                window.renderCards();
                return task;
              },
              onClose() {},
              onStartTask() {},
              onInspectTask() {},
              onOpenInbox() {},
              onRepairGraphUpdate() {},
            }),
            React.createElement(ArtifactViewer),
          ),
        );
      };
      window.renderCards();
    });
    const file = page.locator("#artifact-turn-file");
    await file.waitFor();
    assert.equal(await page.locator(".chat-artifact").count(), 5);
    assert.equal(await file.getByRole("button").count(), 1);
    assert.equal(await file.locator("a[download]").count(), 1);
    assert.equal(await page.locator("#artifact-turn-pdf button").count(), 2);
    await page.waitForFunction(() => !document.querySelector("#artifact-turn-image img"));
    assert.equal(await page.locator("#artifact-turn-image a[download]").count(), 1);
    assert.equal(await page.locator("#artifact-turn-image [data-artifact-action=keep]").count(), 1);
    assert.equal(await page.locator(".chat-artifact-omissions[role=status]").count(), 2);
    await page.locator('a[href="/scratch/turns/turn/artifacts/file.dat"]').click();
    await page.waitForFunction(() => document.activeElement.id === "artifact-turn-file");
    // A path no repository or turn owns is an inert link, never a caption.
    await page.locator('a[href="/api/health"]').click();
    await page.waitForTimeout(100);
    assert.equal(await page.locator(".chat-repository-file-error").count(), 0);
    await file.locator("[data-artifact-action=keep]").click();
    await file.locator("[data-artifact-action=keep]").waitFor({ state: "detached" });
    assert.deepEqual(mutations, [{ method: "POST", body: {}, contentType: "application/json" }]);
    await page.locator("#artifact-turn-pdf .chat-artifact-actions button").first().click();
    await page.locator(".artifact-viewer iframe").waitFor();
    assert.match(
      await page.locator(".artifact-viewer iframe").getAttribute("src"),
      /artifacts\/pdf\/viewer/,
    );
    assert.equal(await page.locator("#artifact-turn-pdf a[download]").count(), 1);
    await page.getByRole("button", { name: "Close viewer", exact: true }).click();
    await page.evaluate(() => window.renderCards(true));
    await page.locator("#artifact-turn-pdf .chat-artifact-actions button").first().click();
    await page.locator(".artifact-viewer iframe").waitFor();
    assert.match(
      await page.locator(".artifact-viewer iframe").getAttribute("src"),
      /artifacts\/pdf\/viewer/,
    );
    assert.equal(await page.evaluate(() => window.pdfCall), undefined);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

function viewerState(artifactId, version = 1) {
  return {
    artifact_id: artifactId,
    pinned_branch_ids: [],
    name: "Saved plot",
    media_type: "text/html",
    view: "html",
    supplier: "turn",
    current_version: `version-${version}`,
    version_number: version,
    versions: Array.from({ length: version }, (_, index) => ({
      version_id: `version-${index + 1}`,
      created_at: "2026-12-01T00:00:00Z",
    })),
    can_undo: version > 1,
    live: null,
    editing_operation_id: null,
    can_comment: true,
    comment_unavailable_reason: null,
    fresh_session_required: false,
    thread_href: "#/projects/project?view=chats&chat=plot-chat",
    viewer_url: `/viewer-shell/${artifactId}?version=${version}`,
    download_url: `/api/projects/project/artifacts/${artifactId}/download`,
    can_keep: true,
    expires_at: null,
  };
}

test("viewer persists placement, follows an edit through publication, and shows an older version", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 1200, height: 850 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    let state = viewerState("plot");
    await page.route("**/api/projects/project/artifacts", (route) => route.fulfill({ json: [] }));
    await page.route("**/api/projects/project/artifacts/plot/state", (route) =>
      route.fulfill({ json: state }),
    );
    await page.route("**/viewer-shell/plot?*", (route) =>
      route.fulfill({
        contentType: "text/html",
        body: `<button id="send" onclick="parent.postMessage({type:'rcp-artifact-edit-started', version:1, artifact_id:'plot', operation_id:'edit'}, location.origin)">Send</button><button onclick="parent.postMessage({type:'rcp-artifact-open-chat', version:1, href:'#/projects/project?view=chats&amp;chat=plot-chat'}, location.origin)">Open chat</button><p>${new URL(route.request().url()).searchParams.get("version")}</p>`,
      }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/artifacts.html`,
    );
    const open = () =>
      page.evaluate(async () => {
        const { openArtifact } = await import("/src/artifacts/artifactViewerModel.ts");
        openArtifact({ projectId: "project", artifactId: "plot" });
      });
    await open();
    const panel = page.locator(".artifact-viewer");
    await panel.locator("iframe").waitFor();
    assert.equal(
      await panel.getByRole("link", { name: "Download Saved plot" }).getAttribute("href"),
      "/api/projects/project/artifacts/plot/download",
    );
    const docked = await panel.boundingBox();
    assert.equal(docked.y, 0);
    assert.equal(docked.height, 850);
    assert.equal(docked.x + docked.width, 1200);
    const separator = page.getByRole("separator", { name: "Viewer width" });
    const edge = await separator.boundingBox();
    await page.mouse.move(edge.x + edge.width / 2, edge.y + 200);
    await page.mouse.down();
    await page.mouse.move(edge.x - 80, edge.y + 200, { steps: 6 });
    await page.mouse.up();
    assert.ok((await panel.boundingBox()).width > docked.width);
    await page.getByRole("button", { name: "Dock viewer" }).click();
    // Docked, the viewer leaves the page; the project's dock renders its item.
    await panel.waitFor({ state: "detached" });
    assert.equal(
      await page.evaluate(async () => {
        const model = await import("/src/artifacts/artifactViewerModel.ts");
        const docked = model.currentDockedArtifact();
        docked?.restore();
        return docked?.title ?? null;
      }),
      "Saved plot",
    );
    const title = panel.locator("header strong");
    await title.waitFor();
    const titleRect = await title.boundingBox();
    await page.mouse.move(titleRect.x + 20, titleRect.y + 10);
    await page.mouse.down();
    await page.mouse.move(titleRect.x - 60, titleRect.y + 80, { steps: 6 });
    await page.mouse.up();
    const floating = await panel.boundingBox();
    const placement = await page.evaluate(() =>
      JSON.parse(localStorage.getItem("rcp:artifact-viewer-placement")),
    );
    assert.equal(placement.mode, "floating");
    await title.dblclick();
    assert.deepEqual(await panel.boundingBox(), { x: 0, y: 0, width: 1200, height: 850 });
    await title.dblclick();
    assert.deepEqual(await panel.boundingBox(), floating);
    await page.getByRole("button", { name: "Close viewer" }).click();
    await open();
    await panel.locator("iframe").waitFor();
    assert.deepEqual(await panel.boundingBox(), floating);

    state = { ...state, editing_operation_id: "edit" };
    await page
      .frameLocator(".artifact-viewer iframe")
      .getByRole("button", { name: "Send" })
      .click();
    await panel.getByRole("status").waitFor();
    state = viewerState("plot", 2);
    await artifactsChanged(page, "published");
    await page.frameLocator(".artifact-viewer iframe").getByText("2", { exact: true }).waitFor();
    await panel.getByRole("status").waitFor({ state: "detached" });
    await panel.getByRole("combobox", { name: "Version" }).selectOption("version-1");
    assert.equal(
      new URL(await panel.locator("iframe").getAttribute("src"), "http://x").searchParams.get(
        "version_id",
      ),
      "version-1",
    );
    await page
      .frameLocator(".artifact-viewer iframe")
      .getByRole("button", { name: "Open chat" })
      .click();
    await page.waitForFunction(
      () => location.hash === "#/projects/project?view=chats&chat=plot-chat",
    );
    // A phone shows the viewer full screen, whatever its desktop placement.
    await page.setViewportSize({ width: 390, height: 844 });
    assert.deepEqual(await panel.boundingBox(), { x: 0, y: 0, width: 390, height: 844 });
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("desktop reports download and run PDFs open by stored identity without a producing task", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch();
    const page = await browser.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.addInitScript(() => {
      window.nativeCalls = [];
      window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener() {} };
      window.__TAURI_INTERNALS__ = {
        transformCallback: () => 1,
        unregisterCallback() {},
        invoke: async (command, args) => {
          window.nativeCalls.push({ command, args });
          return { saved: true, path: "/tmp/report.html", opened: true };
        },
      };
    });
    await page.route("**/api/projects/project/artifacts", (route) =>
      route.fulfill({
        json: [
          {
            id: "report",
            artifact_id: "report",
            operation_id: null,
            name: "Report.html",
            view: "html",
            can_open: false,
            can_download: true,
            download_url: "/api/projects/project/artifacts/report/download",
          },
        ],
      }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/artifacts.html`,
    );
    await page.getByRole("button", { name: "Download Report.html" }).click();
    await page.waitForFunction(() =>
      window.nativeCalls.some((call) => call.command === "download_artifact"),
    );
    assert.deepEqual(
      await page.evaluate(() =>
        window.nativeCalls.find((call) => call.command === "download_artifact"),
      ),
      {
        command: "download_artifact",
        args: { projectId: "project", artifactId: "report", suggestedName: "Report.html" },
      },
    );
    await page.evaluate(async () => {
      const { renderRunArtifacts } = await import("/tests/fixtures/artifacts.tsx");
      renderRunArtifacts([
        {
          artifact_id: "pdf",
          name: "Results.pdf",
          view: "pdf",
          supplier: "turn",
          origin_operation_id: null,
          created_at: new Date().toISOString(),
        },
      ]);
    });
    await page.getByRole("button", { name: "Results.pdf" }).click();
    await page.waitForTimeout(200);
    assert.ok(
      !(await page.evaluate(() =>
        window.nativeCalls.some((call) => call.command === "open_artifact_pdf"),
      )),
    );
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("inline comments save shared threads, page errors expand the viewer, and both clear with its version", async () => {
  const { execFileSync } = await import("node:child_process");
  const rendered = JSON.parse(
    execFileSync(
      "uv",
      [
        "run",
        "python",
        "-c",
        `import json
from rcp.artifacts import AgentArtifactDescriptor
from rcp.artifact_views import artifact_content, artifact_viewer_document
from rcp.artifact_comments import selection_frame_addon
artifact = AgentArtifactDescriptor(artifact_id="a"*24, name="page.html", media_type="text/html", size_bytes=1)
shell, _ = artifact_viewer_document(artifact, content_url="/error-content", state="temporary", presentation="inline", selectable=True)
broken, _, _ = artifact_content("page.html", "text/html", b'<p id="drawn">1</p><script>throw new Error("inline-failure")</script>')
fixed, _, _ = artifact_content("page.html", "text/html", b'<p id="drawn">2</p>', frame_addon=selection_frame_addon())
print(json.dumps(dict(shell=shell, broken=broken, fixed=fixed)))`,
      ],
      { cwd: new URL("../..", import.meta.url), encoding: "utf8" },
    )
      .trim()
      .split("\n")
      .pop(),
  );
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 1200, height: 900 } });
    let state = viewerState("plot");
    const errors = [],
      requests = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("request", (request) => {
      if (request.method() === "POST") requests.push(request.url());
    });
    await page.route("**/api/projects/project/artifacts", (route) => route.fulfill({ json: [] }));
    await page.route("**/api/projects/project/artifacts/plot/state", (route) =>
      route.fulfill({ json: state }),
    );
    await page.route("**/viewer-shell/plot?*", (route) =>
      route.fulfill({ contentType: "text/html", body: rendered.shell }),
    );
    await page.route("**/error-content*", (route) =>
      route.fulfill({
        contentType: "text/html",
        body: state.version_number === 1 ? rendered.broken : rendered.fixed,
      }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/artifacts.html`,
    );
    await page.evaluate(async () => {
      const { default: React } = await import("/node_modules/.vite/deps/react.js");
      const {
        default: { createRoot },
      } = await import("/node_modules/.vite/deps/react-dom_client.js");
      const { AgentChatView } = await import("/src/chat/AgentChatView.tsx");
      const { RefreshRuntimeContext } = await import("/src/core/useResource.ts");
      const { runtime } = await import("/tests/fixtures/resourceRuntime.ts");
      const profile = {
        provider: "codex",
        model: "",
        reasoning: "medium",
        run_on: "local",
        permissions: {},
      };
      const artifact = {
        artifact_id: "plot",
        name: "page.html",
        media_type: "text/html",
        view: "html",
        available: true,
        unavailable_reason: null,
        can_open: true,
        can_download: true,
        can_keep: true,
        can_discuss: true,
      };
      const container = document.createElement("main");
      document.body.prepend(container);
      createRoot(container).render(
        React.createElement(
          RefreshRuntimeContext.Provider,
          { value: runtime },
          React.createElement(AgentChatView, {
            project: {
              id: "project",
              name: "Project",
              agent_profiles: { node_chat: profile, project_chat: profile },
              repositories: [{ alias: "repo", machine: "local", path: "/repo" }],
              project_truth_scope: ["repo"],
              state_repository: "repo",
              machines: [{ alias: "local", host: null }],
              provider_readiness: {
                local: {
                  codex: { provider: "codex", installed: true, authenticated: true, models: [] },
                },
              },
            },
            graphTarget: { kind: "main" },
            node: null,
            tasks: [],
            chatId: "error-chat",
            presentation: "workspace",
            historyMessages: [
              {
                message_id: "reply",
                operation_id: "answer-task",
                role: "assistant",
                text: "![Page](turns/answer-task/artifacts/page.html)",
                timestamp: "2026-09-02T12:00:00Z",
                mode: "discuss",
                provider: "codex",
                trigger: "human",
              },
              {
                message_id: "foreign-reply",
                operation_id: "foreign-citing-task",
                role: "assistant",
                text: "![Foreign](/stage/chats/c/turns/other-chat-task/artifacts/secret.html)",
                timestamp: "2026-09-02T12:01:00Z",
                mode: "discuss",
                provider: "codex",
                trigger: "human",
              },
            ],
            // An artifact belongs to its origin chat: another chat's turn never embeds here.
            onRefreshTask: async (id) =>
              id === "other-chat-task"
                ? {
                    request: { chat_id: "other-chat" },
                    result: {
                      artifacts: [{ ...artifact, artifact_id: "secret", name: "secret.html" }],
                    },
                  }
                : { result: { artifacts: id === "answer-task" ? [artifact] : [] } },
            onStartTask: async (kind, request) => {
              window.errorTestSent = { kind, request };
              return { operation_id: "comment-turn" };
            },
            onInspectTask() {},
            onOpenInbox() {},
            onRepairGraphUpdate: async () => {},
            onNewSession() {},
            onClose() {},
            onResumeTask() {},
            onRetryTask() {},
          }),
        ),
      );
    });
    const embed = page.locator('.chat-inline-artifact[data-artifact-id="plot"]');
    await page.locator(".chat-inline-artifact.missing").waitFor();
    assert.equal(await page.locator('[data-artifact-id="secret"]').count(), 0);
    const notice = embed.locator("[data-error-count]");
    await notice.waitFor();
    assert.equal(await notice.getAttribute("data-error-count"), "1");
    assert.ok((await notice.getAttribute("title")).includes("inline-failure"));
    assert.equal(await embed.locator("[data-artifact-action=keep]").count(), 1);
    assert.ok(await embed.locator("[download]").count());
    assert.doesNotMatch(await embed.getAttribute("class"), /\bcommenting\b/);
    await embed.getByRole("button", { name: "Comment on a part" }).click();
    assert.match(await embed.getAttribute("class"), /\bcommenting\b/);
    await embed.locator("[data-artifact-action=fix]").click();
    await page.locator(".artifact-viewer iframe").waitFor();
    assert.equal(await page.locator(".chat-annotation-composer").count(), 0);
    await page.getByRole("button", { name: "Close viewer", exact: true }).click();
    assert.equal(await page.evaluate(() => Boolean(window.errorTestSent)), false);
    assert.deepEqual(requests, []);
    state = viewerState("plot", 2);
    await page.evaluate(async () =>
      (await import("/tests/fixtures/resourceRuntime.ts")).store.invalidate(
        (await import("/src/core/resourceStore.ts")).resourceKeyId(
          (await import("/src/artifacts/artifactResources.ts")).artifactStateProfile(
            "project",
            "plot",
          ).key,
        ),
      ),
    );
    await notice.waitFor({ state: "detached" });
    await embed.getByRole("button", { name: "Expand", exact: true }).click();
    await page.locator(".artifact-viewer iframe").waitFor();
    await page.getByRole("button", { name: "Close viewer", exact: true }).click();
    const created = [];
    let saved = null;
    await page.route("**/api/agent-threads/error-chat/comment-threads*", (route) => {
      if (route.request().method() === "GET")
        return route.fulfill({ json: { threads: saved ? [saved] : [] } });
      const body = route.request().postDataJSON();
      created.push(body);
      saved = {
        thread_id: "inline-thread",
        project_id: "project",
        target_kind: "artifact",
        target_id: "plot",
        graph_target: "main",
        drawn_version: body.drawn_version,
        anchor: body.anchor,
        state: "open",
        created_by: "member",
        created_at: "2026-09-02T12:02:00Z",
        closed_by: null,
        closed_at: null,
        sent_operation_id: null,
        can_send: true,
        posts: [
          {
            post_id: "post",
            thread_id: "inline-thread",
            author: { user_id: "member", display_name: "Member" },
            text: body.text,
            created_at: "2026-09-02T12:02:00Z",
          },
        ],
      };
      return route.fulfill({ json: { thread: saved } });
    });
    const live = () =>
      page.frames().find((frame) => !frame.isDetached() && frame.url().includes("error-content"));
    while (!live()?.childFrames().length) await page.waitForTimeout(50);
    const author = live().childFrames()[0];
    await author.locator("#drawn").dblclick();
    const composer = page.getByRole("dialog", { name: "Comment" });
    await composer.getByRole("textbox", { name: "Comment" }).fill("Make it bigger");
    await composer.getByRole("button", { name: "Comment", exact: true }).click();
    await composer.waitFor({ state: "detached" });
    const pin = page.getByRole("button", { name: "Comment 1", exact: true });
    await pin.waitFor();
    const [pinBox, drawnBox, frameBox] = await Promise.all([
      pin.boundingBox(),
      author.locator("#drawn").boundingBox(),
      embed.locator("iframe").boundingBox(),
    ]);
    assert.ok(pinBox.x > drawnBox.x && pinBox.x < drawnBox.x + 30);
    assert.ok(pinBox.y < drawnBox.y + drawnBox.height && pinBox.y + pinBox.height > drawnBox.y);
    assert.ok(pinBox.y + pinBox.height / 2 < frameBox.y + frameBox.height);
    await pin.click();
    const shown = page.getByRole("dialog", { name: "Comment" });
    await shown.getByText("Make it bigger").waitFor();
    await page.keyboard.press("Escape");
    await shown.waitFor({ state: "detached" });
    await page.locator(".chat-annotation-count").waitFor();
    const field = page.locator(".chat-composer textarea").first();
    await field.fill("Please address this.");
    await field.press("Enter");
    await page.waitForFunction(() => window.errorTestSent);
    assert.deepEqual(created, [
      {
        target: { kind: "artifact", id: "plot" },
        anchor: { kind: "text", text: "2", surrounding_text: "2", comment: "" },
        drawn_version: state.current_version,
        text: "Make it bigger",
      },
    ]);
    const sent = await page.evaluate(() => window.errorTestSent);
    assert.equal(sent.kind, "project_chat");
    assert.deepEqual(sent.request.comment_thread_ids, ["inline-thread"]);
    assert.equal(sent.request.chat_id, "error-chat");
    assert.equal(sent.request.artifact_context, undefined);
    assert.ok(
      errors.every((error) => error === "inline-failure"),
      JSON.stringify(errors),
    );
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("A branch with many artifacts lists its newest few until asked for the rest", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 1000, height: 850 } });
    const entry = (index, branch) => ({
      id: `a${index}`,
      artifact_id: `a${index}`,
      name: `Output ${index}`,
      kind: "artifact",
      view: "html",
      created_at: "2026-10-20T12:00:00Z",
      path: null,
      operation_id: null,
      episode_id: null,
      episode_mode: null,
      source_chat_href: null,
      can_open: true,
      available: true,
      can_download: false,
      download_url: null,
      unavailable_reason: null,
      graph_branch_id: branch,
      graph_branch_name: branch ?? "main",
      graph_branch_archived: false,
      viewer_url: `/viewer-shell/a${index}`,
    });
    const busy = Array.from({ length: 70 }, (_, index) => entry(index, "busy"));
    await page.route("**/api/projects/project/artifacts", (route) =>
      route.fulfill({ json: [...busy, entry(70, null)] }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/artifacts.html`,
    );
    const branch = page.locator(".artifacts-branch").filter({ hasText: "Output 0" });
    await branch.getByRole("heading", { name: "Output 0", exact: true }).waitFor();
    assert.equal(await branch.locator(".artifact-entry").count(), 5);
    await branch.locator(".artifacts-more button").click();
    assert.equal(await branch.locator(".artifact-entry").count(), 70);
    await branch.locator(".artifacts-more button").click();
    assert.equal(await branch.locator(".artifact-entry").count(), 5);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("a chat opens where the reader left it and embeds loading never move it", async () => {
  const { execFileSync } = await import("node:child_process");
  const rendered = JSON.parse(
    execFileSync(
      "uv",
      [
        "run",
        "python",
        "-c",
        `import json
from rcp.artifacts import AgentArtifactDescriptor
from rcp.artifact_views import InlineAppearance, artifact_content, artifact_viewer_document
def shell(name, media_type, content):
    d = AgentArtifactDescriptor(artifact_id="a"*24, name=name, media_type=media_type, size_bytes=1)
    return artifact_viewer_document(d, content_url=content, state="temporary", presentation="inline")[0]
tall, _, _ = artifact_content("tall.html", "text/html", b"<!doctype html><div style='height:900px'>tall</div>", inline=InlineAppearance("aqua", "light"))
print(json.dumps(dict(page=shell("tall.html", "text/html", "/tall-content"), image=shell("wide.svg", "image/svg+xml", "/wide-content"), tall=tall)))`,
      ],
      { cwd: new URL("../..", import.meta.url), encoding: "utf8" },
    )
      .trim()
      .split("\n")
      .pop(),
  );
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    // RCP_PREVIEW_BROWSER=webkit runs it in the desktop app's engine.
    browser = await (process.env.RCP_PREVIEW_BROWSER === "webkit" ? webkit : chromium).launch();
    const page = await browser.newPage({ viewport: { width: 900, height: 700 } });
    await page.route("**/api/projects/project/artifacts", (route) => route.fulfill({ json: [] }));
    await page.route("**/api/projects/project/chats/embed-chat/questions", (route) =>
      route.fulfill({ json: [] }),
    );
    for (const id of ["tall", "wide"])
      await page.route(`**/api/projects/project/artifacts/${id}/state`, (route) =>
        route.fulfill({ json: { ...viewerState(id), can_comment: false } }),
      );
    await page.route("**/viewer-shell/tall?*", (route) =>
      route.fulfill({ contentType: "text/html", body: rendered.page }),
    );
    await page.route("**/viewer-shell/wide?*", (route) =>
      route.fulfill({ contentType: "text/html", body: rendered.image }),
    );
    await page.route("**/tall-content*", (route) =>
      route.fulfill({ contentType: "text/html", body: rendered.tall }),
    );
    await page.route("**/wide-content*", (route) =>
      route.fulfill({
        contentType: "image/svg+xml",
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="200"/>',
      }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/artifacts.html`,
    );
    // WebKit, the desktop app's engine, has no scroll anchoring to hide a jump.
    await page.addStyleTag({ content: "* { overflow-anchor: none !important; }" });
    await page.evaluate(async () => {
      const { default: React } = await import("/node_modules/.vite/deps/react.js");
      const {
        default: { createRoot },
      } = await import("/node_modules/.vite/deps/react-dom_client.js");
      const { AgentChatView } = await import("/src/chat/AgentChatView.tsx");
      const { RefreshRuntimeContext } = await import("/src/core/useResource.ts");
      const { runtime } = await import("/tests/fixtures/resourceRuntime.ts");
      const profile = { provider: "codex", model: "", reasoning: "medium", run_on: "local" };
      const artifact = (artifact_id, name, media_type, view) => ({
        artifact_id,
        name,
        media_type,
        view,
        available: true,
        unavailable_reason: null,
        can_open: true,
        can_download: false,
        can_keep: false,
        can_discuss: false,
      });
      const filler = Array.from({ length: 8 }, (_, i) => `Paragraph ${i}.`).join("\n\n");
      const container = document.createElement("main");
      container.style.cssText = "height:700px;display:flex;flex-direction:column";
      document.body.prepend(container);
      let root = null;
      // Opening the chat mounts it afresh, as switching back to its tab does.
      window.openChat = () => {
        root?.unmount();
        root = createRoot(container);
        root.render(
          React.createElement(
            RefreshRuntimeContext.Provider,
            { value: runtime },
            React.createElement(AgentChatView, {
              project: {
                id: "project",
                name: "Project",
                agent_profiles: { node_chat: profile, project_chat: profile },
                repositories: [{ alias: "repo", machine: "local", path: "/repo" }],
                project_truth_scope: ["repo"],
                state_repository: "repo",
                machines: [{ alias: "local", host: null }],
                provider_readiness: {},
              },
              graphTarget: { kind: "main" },
              node: null,
              tasks: [],
              chatId: "embed-chat",
              presentation: "workspace",
              historyMessages: [
                {
                  message_id: "reply",
                  operation_id: "answer-task",
                  role: "assistant",
                  text: `${filler}\n\n![Tall](/stage/turns/answer-task/artifacts/tall.html)\n\n![Wide](/stage/turns/answer-task/artifacts/wide.svg)\n\nAfter the embeds.`,
                  timestamp: "2026-09-02T12:00:00Z",
                  mode: "discuss",
                  provider: "codex",
                  trigger: "human",
                },
              ],
              onRefreshTask: async () => ({
                result: {
                  artifacts: [
                    artifact("tall", "tall.html", "text/html", "html"),
                    artifact("wide", "wide.svg", "image/svg+xml", "image"),
                  ],
                },
              }),
              onStartTask: async () => {},
              onInspectTask() {},
              onOpenInbox() {},
              onRepairGraphUpdate: async () => {},
              onNewSession() {},
              onClose() {},
              onResumeTask() {},
              onRetryTask() {},
            }),
          ),
        );
      };
    });
    const after = page.locator("p", { hasText: "After the embeds." });
    const top = async () => (await after.boundingBox()).y;
    const lines = page.locator(".agent-chat-view-lines");
    const scroll = () =>
      lines.evaluate((element) => ({
        top: element.scrollTop,
        fromBottom: element.scrollHeight - element.scrollTop - element.clientHeight,
      }));
    const embedsDrawn = async () => {
      await page.waitForFunction(() =>
        [...document.querySelectorAll(".chat-inline-artifact-frame")].some(
          (frame) => frame.contentDocument?.getElementById("previewImage")?.naturalWidth > 0,
        ),
      );
      // Frame locators wait for the wrapper and its page to attach.
      await page
        .frameLocator(".chat-inline-artifact.html .chat-inline-artifact-frame")
        .frameLocator('#preview[src*="/tall-content"]')
        .frameLocator("iframe")
        .locator("div")
        .first()
        .waitFor();
      await page.waitForTimeout(500);
    };

    // A chat the reader has not scrolled opens at its bottom and stays there.
    await page.evaluate(() => window.openChat());
    await after.waitFor();
    const opened = await top();
    await embedsDrawn();
    assert.equal(await top(), opened);
    assert.ok((await scroll()).fromBottom <= 1);

    // Scrolled up, switched away and back: the same position, before and after loading.
    await lines.evaluate((element) => {
      element.scrollTop = 300;
    });
    await page.waitForTimeout(100);
    const left = await top();
    await page.evaluate(() => window.openChat());
    await after.waitFor();
    assert.equal((await scroll()).top, 300);
    assert.equal(await top(), left);
    await embedsDrawn();
    assert.equal((await scroll()).top, 300);
    assert.equal(await top(), left);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("clicking an artifact's name renames it in place at phone width", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    let name = "steering.html";
    const renames = [];
    await page.route("**/api/projects/project/artifacts", (route) =>
      route.fulfill({
        json: [
          {
            id: "artifact:plot",
            artifact_id: "plot",
            name,
            kind: "artifact",
            view: "html",
            created_at: "2026-09-10T12:00:00Z",
            available: true,
            can_open: true,
            can_download: true,
            download_url: "/api/projects/project/artifacts/plot/download",
            download_name: "steering.html",
            viewer_url: "/viewer-shell/plot",
            graph_branch_name: "main",
          },
        ],
      }),
    );
    await page.route("**/api/projects/project/artifacts/plot", (route) => {
      const body = route.request().postDataJSON();
      renames.push([route.request().method(), body]);
      name = body.display_title || "steering.html";
      return route.fulfill({ json: { artifact_id: "plot", name } });
    });
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/artifacts.html`,
    );
    await artifactsChanged(page, "listed");
    await page.getByRole("button", { name: "steering.html", exact: true }).click();
    const field = page.getByRole("textbox", { name: "Artifact name" });
    await field.fill("Steering fits");
    await field.press("Enter");
    await page.getByRole("button", { name: "Steering fits", exact: true }).waitFor();
    assert.deepEqual(renames, [["PATCH", { display_title: "Steering fits" }]]);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    await page.getByRole("button", { name: "Steering fits", exact: true }).click();
    await field.press("Escape");
    await page.getByRole("button", { name: "Steering fits", exact: true }).waitFor();
    assert.equal(renames.length, 1);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("clicking the viewer's title renames the artifact", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    const renames = [];
    await page.route("**/api/projects/project/artifacts", (route) =>
      route.fulfill({
        json: [
          {
            id: "artifact:plot",
            artifact_id: "plot",
            name: "Saved plot",
            kind: "artifact",
            view: "html",
            created_at: "2026-09-10T12:00:00Z",
            available: true,
            can_open: true,
            can_download: true,
            download_url: "/api/projects/project/artifacts/plot/download",
            download_name: "plot.html",
            viewer_url: "/viewer-shell/plot",
            graph_branch_name: "main",
          },
        ],
      }),
    );
    await page.route("**/api/projects/project/artifacts/plot/state", (route) =>
      route.fulfill({ json: viewerState("plot") }),
    );
    await page.route("**/viewer-shell/*", (route) =>
      route.fulfill({ contentType: "text/html", body: "<p>Artifact content</p>" }),
    );
    await page.route("**/api/projects/project/artifacts/plot", (route) => {
      renames.push(route.request().postDataJSON());
      return route.fulfill({ json: { artifact_id: "plot", name: "Plot fits" } });
    });
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/artifacts.html`,
    );
    await artifactsChanged(page, "listed");
    await page.getByRole("link", { name: "Open Saved plot", exact: true }).click();
    await page.locator(".artifact-viewer iframe").waitFor();
    await page.locator(".artifact-viewer .artifact-name").click();
    const field = page.getByRole("textbox", { name: "Artifact name" });
    await field.fill("Plot fits");
    const renamed = page.waitForResponse("**/api/projects/project/artifacts/plot");
    await field.press("Enter");
    await renamed;
    assert.deepEqual(renames, [{ display_title: "Plot fits" }]);
    const viewer = page.locator(".artifact-viewer");
    const before = await viewer.boundingBox();
    const handle = await viewer.locator("[data-drag-handle]").first().boundingBox();
    await viewer
      .locator("[data-drag-handle]")
      .first()
      .dispatchEvent("pointerdown", {
        pointerId: 7,
        clientX: handle.x + 4,
        clientY: handle.y + 4,
        bubbles: true,
      });
    await page.mouse.move(before.x + 40, before.y + 40);
    await page.mouse.move(before.x + 240, before.y + 200);
    assert.deepEqual(await viewer.boundingBox(), before);
  } finally {
    await browser?.close();
    await server.close();
  }
});
