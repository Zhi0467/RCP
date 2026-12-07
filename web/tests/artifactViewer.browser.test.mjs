import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

test("served viewer observes watermark changes and Undo, deletes, retries errors and aborts on close", async () => {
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
    await page.clock.install();
    await page.addInitScript(() => {
      const original = window.fetch;
      window.stateAborts = 0;
      window.fetch = async (url, init) => {
        if (!String(url).endsWith("/state")) return original(url, init);
        const aborted = () => window.stateAborts++;
        init?.signal?.addEventListener("abort", aborted);
        try {
          return await original(url, init);
        } finally {
          init?.signal?.removeEventListener("abort", aborted);
        }
      };
    });
    let threadHref = "#/projects/project?view=chats&chat=chat&branch_id=branch";
    let version = 1;
    let status = 200;
    let requests = 0;
    let token = 0;
    const validate = () =>
      page.evaluate(
        async (version) =>
          (await import("/tests/fixtures/resourceRuntime.ts")).store.observe("project", [
            { name: "artifacts", version },
          ]),
        String(++token),
      );
    let release;
    await page.route("**/api/projects/project/artifacts", (route) => route.fulfill({ json: [] }));
    await page.route("**/api/projects/project/artifacts/a/state", async (route) => {
      requests++;
      if (status === 0) {
        await new Promise((resolve) => {
          release = resolve;
        });
        await route.abort().catch(() => {});
        return;
      }
      await route.fulfill({
        status,
        json:
          status !== 200
            ? { detail: "Unavailable" }
            : {
                artifact_id: "a",
                pinned_branch_ids: [],
                name: "Test artifact",
                view: "html",
                media_type: "text/html",
                supplier: "turn",
                current_version: `v${version}`,
                version_number: version,
                versions: Array.from({ length: version }, (_, index) => ({
                  version_id: `v${index + 1}`,
                  created_at: "2026-12-01T00:00:00Z",
                })),
                can_undo: version > 1,
                can_delete: true,
                live: null,
                editing_operation_id: null,
                viewer_url: `/api/projects/project/artifacts/a/viewer?v=${version}`,
                download_url: "/api/projects/project/artifacts/a/download",
                thread_href: threadHref,
              },
      });
    });
    await page.route("**/api/projects/project/artifacts/a", (route) =>
      route.fulfill({ status: 204 }),
    );
    await page.route("**/api/projects/project/artifacts/a/viewer?*", (route) =>
      route.fulfill({ contentType: "text/html", body: "<p>Preview</p>" }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/artifacts.html`,
    );
    const openViewer = () =>
      page.evaluate(async () =>
        (await import("/src/artifacts/artifactViewerModel.ts")).openArtifact({
          projectId: "project",
          artifactId: "a",
        }),
      );
    await openViewer();
    await page.locator('iframe[src$="v=1"]').waitFor();
    const source = page.locator('.artifact-viewer-header a[href^="#/projects/"]');
    assert.equal(await source.getAttribute("href"), threadHref);
    assert.equal(await source.locator("svg").count(), 1);
    await page.evaluate(() => {
      Object.defineProperty(navigator, "clipboard", {
        value: {
          writeText: async (text) => {
            window.copiedReference = text;
          },
        },
      });
    });
    await page.locator(".artifact-viewer-header button").first().click();
    assert.equal(
      new URL(await page.evaluate(() => window.copiedReference)).hash,
      "#/projects/project/targets/branch/artifact/a",
    );
    threadHref = null;
    version = 2;
    await validate();
    await page.locator('iframe[src$="v=2"]').waitFor();
    assert.equal(await source.count(), 0);
    version = 1; // Another member's Undo.
    await validate();
    await page.locator('iframe[src$="v=1"]').waitFor();

    const title = page.getByLabel("Artifact title bar", { exact: true });
    const panel = page.locator(".artifact-viewer");
    const before = await panel.boundingBox();
    await title.focus();
    await page.keyboard.press("Enter");
    assert.equal((await panel.boundingBox()).width, page.viewportSize().width);
    await page.keyboard.press("Space");
    assert.equal((await panel.boundingBox()).width, before.width);
    const separator = page.getByRole("separator", { name: "Viewer width" });
    const width = Number(await separator.getAttribute("aria-valuenow"));
    await separator.focus();
    await page.keyboard.press("ArrowLeft");
    assert.ok(Number(await separator.getAttribute("aria-valuenow")) > width);
    await page.getByRole("button", { name: "Dock viewer", exact: true }).click();
    // Docked, the project's dock restores it; this harness has no project shell.
    await panel.waitFor({ state: "detached" });
    assert.equal(
      await page.evaluate(async () => {
        const model = await import("/src/artifacts/artifactViewerModel.ts");
        const docked = model.currentDockedArtifact();
        docked?.restore();
        return docked?.title ?? null;
      }),
      "Test artifact",
    );
    await page.locator('iframe[src$="v=1"]').waitFor();
    // A Delete that finishes after the viewer moved on leaves that viewer open.
    await page.evaluate(async () =>
      (await import("/src/artifacts/artifactViewerModel.ts")).closeArtifactIfOpen("b"),
    );
    await page.getByRole("button", { name: "Delete artifact", exact: true }).click();
    await page.getByRole("button", { name: "Confirm delete", exact: true }).click();
    await panel.waitFor({ state: "detached" });
    await openViewer();
    await page.locator('iframe[src$="v=1"]').waitFor();

    status = 404;
    await validate();
    await page.getByRole("button", { name: "Retry artifact", exact: true }).waitFor();
    const stoppedAt = requests;
    status = 200;
    version = 3;
    await page.getByRole("button", { name: "Retry artifact", exact: true }).click();
    await page.locator('iframe[src$="v=3"]').waitFor();
    assert.equal(requests, stoppedAt + 1);

    status = 0;
    const requestStarted = page.waitForRequest("**/api/projects/project/artifacts/a/state");
    await validate();
    await requestStarted;
    const aborts = await page.evaluate(() => window.stateAborts);
    await page.getByRole("button", { name: "Close viewer", exact: true }).click();
    assert.equal(await page.evaluate(() => window.stateAborts), aborts + 1);
    release?.();
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});
