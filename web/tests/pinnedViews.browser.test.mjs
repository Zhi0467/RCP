import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

test("pins share refresh, mount only the active version, open native nodes, and unpin at phone width", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 8433, strictPort: true },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    let pins = [
      { artifact_id: "a", title: "A long artifact title ".repeat(5), position: 0 },
      { artifact_id: "b", title: "B", position: 1 },
    ];
    let version = "v1";
    let pinFields = {
      pin_branch_id: null,
      pin_branch_name: "main",
      pinned_branch_ids: [],
    };
    await page.route("**/api/projects/project/research-views**", async (route) => {
      if (route.request().method() === "DELETE") pins = pins.filter((p) => p.artifact_id !== "a");
      if (route.request().method() === "POST") {
        assert.deepEqual(route.request().postDataJSON(), { artifact_id: "a", branch_id: "b1" });
        pinFields = { ...pinFields, pinned_branch_ids: ["b1"] };
      }
      await route.fulfill({ json: { pins } });
    });
    await page.route("**/api/projects/project/artifacts/*/state", (route) =>
      route.fulfill({
        json: {
          artifact_id: "a",
          current_version: version,
          versions: [{ version_id: version, created_at: "2026-12-01T00:00:00Z" }],
          ...pinFields,
          can_pin: true,
          name: "A",
          viewer_url: "/api/projects/project/artifacts/a/viewer",
        },
      }),
    );
    await page.route("**/api/projects/project/artifacts/*/viewer", (route) => {
      return route.fulfill({
        contentType: "text/html",
        body: '<button onclick=\'parent.postMessage({type:"rcp-open-node",version:1,artifact_id:"a",node_id:"n"},location.origin)\'>Open</button><button onclick=\'parent.postMessage({type:"rcp-artifact-open-chat",version:1,href:"#/projects/project?view=chats&chat=c"},location.origin)\'>Agent</button>',
      });
    });
    await page.goto("http://127.0.0.1:8433/tests/fixtures/pinnedViews.html");
    const tabs = page.locator(".pinned-view-tab > button:first-child");
    await tabs.first().waitFor();
    assert.equal(await page.locator("iframe").count(), 0);
    await tabs.first().click();
    await page.frameLocator(".pinned-view iframe").getByText("Open").click();
    await page.waitForFunction(() => document.body.dataset.node === "n");
    await page.frameLocator(".pinned-view iframe").getByText("Agent").click();
    await page.waitForFunction(() => location.hash === "#/projects/project?view=chats&chat=c");
    assert.equal(await page.locator("iframe").count(), 1);
    for (const next of ["v2", "v1"]) {
      await page.evaluate(
        () => (window.previousFrame = document.querySelector(".pinned-view iframe")),
      );
      version = next;
      await page.evaluate(
        async (version) =>
          (await import("/tests/fixtures/resourceRuntime.ts")).store.observe("project", [
            { name: "artifacts", version },
          ]),
        next,
      );
      await page.waitForFunction(
        () => document.querySelector(".pinned-view iframe") !== window.previousFrame,
      );
      await page.frameLocator(".pinned-view iframe").getByText("Open").waitFor();
    }
    const layout = await page.evaluate(() => {
      const strip = document.querySelector(".artifacts-subnav");
      return {
        page: document.documentElement.scrollWidth,
        width: innerWidth,
        scroll: strip.scrollWidth > strip.clientWidth,
        targets: [...strip.querySelectorAll("button")].every(
          (b) => b.getBoundingClientRect().height >= 44,
        ),
        nested: strip.querySelectorAll("button button").length,
      };
    });
    assert.deepEqual(layout, { page: 390, width: 390, scroll: true, targets: true, nested: 0 });
    await page.locator(".pinned-view-unpin").first().click();
    await page.waitForFunction(() => !document.querySelector(".pinned-view"));
    assert.equal(await page.locator('.artifacts-subnav button[aria-pressed="true"]').count(), 1);
    // A page bound to a branch names that branch while another target is in view.
    pinFields = { ...pinFields, pin_branch_id: "b1", pin_branch_name: "running-the-main-matrix" };
    await page.evaluate(async () =>
      (await import("/src/artifacts/artifactViewerModel.ts")).openArtifact({
        projectId: "project",
        artifactId: "a",
      }),
    );
    await Promise.all([
      page.waitForResponse(
        (response) =>
          response.request().method() === "POST" && response.url().endsWith("/research-views"),
      ),
      page.locator(".pin-view-action").click(),
    ]);
    // Pinned stays usable: it goes to the pin on its own branch.
    const pinned = page.locator('.pin-view-action[aria-pressed="true"]');
    await pinned.waitFor();
    assert.equal(await page.locator(".artifact-viewer .branch-picker-compact").count(), 1);
    const box = await pinned.boundingBox();
    assert.ok(box.x + box.width <= 390);
    await pinned.click();
    await page.waitForFunction(() => location.hash.includes("pin="));
    const [path, query] = (await page.evaluate(() => location.hash)).split("?");
    assert.equal(path, "#/projects/project");
    assert.deepEqual(Object.fromEntries(new URLSearchParams(query)), {
      view: "artifacts",
      branch_id: "b1",
      pin: "a",
    });
    // The viewer gets out of the way of the pin it opened.
    await page.locator(".artifact-viewer").waitFor({ state: "detached" });
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});
