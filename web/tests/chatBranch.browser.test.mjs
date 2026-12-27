import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright";
import { createServer } from "vite";

let cacheDir;
let server;
let browser;
before(async () => {
  cacheDir = await mkdtemp(join(tmpdir(), "rcp-chat-branch-"));
  server = await createServer({
    configLoader: "runner",
    cacheDir,
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  await server.listen();
  browser = await chromium.launch({ headless: true });
});
after(async () => {
  await browser?.close();
  await server?.close();
  await rm(cacheDir, { recursive: true, force: true });
});

/** A fresh context on the fixture; `handle` answers every API request. */
async function openFixture(t, viewport, handle) {
  const context = await browser.newContext({ viewport });
  t.after(() => context.close());
  const page = await context.newPage();
  await page.route("**/api/**", handle);
  await page.route("**/api/projects/*/comment-threads?*", (route) =>
    route.fulfill({ json: { threads: [] } }),
  );
  await page.route("**/api/projects/*/terminals{,/repositories}", (route) =>
    route.fulfill({ json: [] }),
  );
  await page.route("**/api/projects/*/members", (route) => route.fulfill({ json: [] }));
  await page.goto(
    `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/chatBranch.html`,
  );
  return page;
}

/** Answers questions with none and anything else with `{}`. */
const answerEmpty = (route) => {
  const path = new URL(route.request().url()).pathname;
  return route.fulfill({
    contentType: "application/json",
    body: JSON.stringify(path.endsWith("/questions") || path.endsWith("/artifact-list") ? [] : {}),
  });
};

const isFocused = (locator) => locator.evaluate((node) => node === document.activeElement);

const inside = (box, width) => box.x >= 0 && box.x + box.width <= width;

for (const width of [1000, 390]) {
  test(`Branch from here opens a one-item card and then the new chat at ${width}px`, async (t) => {
    const errors = [];
    const requests = [];
    let result;
    const page = await openFixture(t, { width, height: 850 }, async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      const body = request.method() === "POST" ? request.postDataJSON() : null;
      requests.push({ method: request.method(), path, body });
      let data = path.endsWith("/questions") || path.endsWith("/artifact-list") ? [] : {};
      if (path === "/api/agent-threads/source/branch") {
        if (requests.filter((item) => item.path === path).length === 1) {
          await route.fulfill(
            width === 390
              ? { status: 503, body: JSON.stringify({ detail: "lost" }) }
              : {
                  status: 422,
                  contentType: "application/json",
                  body: JSON.stringify({
                    detail: { code: "chat_turn_not_branchable", message: "refused" },
                  }),
                },
          );
          return;
        }
        result = {
          chat_id: "forked",
          title: "Source chat",
          graph_title: "main",
          graph_target: { kind: "main" },
          messages: [],
          origin: {
            source_chat_id: "source",
            source_operation_id: body.operation_id,
            source_graph_target: { kind: "main" },
            source_title: "Source chat",
            provider: "codex",
            model: "source-model",
            reasoning: "high",
            run_on: "local",
            pending: true,
          },
        };
        data = result;
      }
      if (path === "/api/agent-threads/forked/transcript") data = result;
      if (path.endsWith("/browser")) data = { enabled: false };
      await route.fulfill({ contentType: "application/json", body: JSON.stringify(data) });
    });
    page.on("pageerror", (error) => errors.push(error.message));
    const icons = page.getByRole("button", { name: "Branch from here", exact: true });
    await icons.first().waitFor({ state: "attached" });
    assert.equal(await icons.count(), 2);
    const first = icons.first();
    const firstLine = page.locator('.agent-chat-view-line[data-task-id="turn-1"].agent');
    if (width === 390) {
      assert.equal(await first.evaluate((node) => getComputedStyle(node).opacity), "1");
    } else {
      await firstLine.hover();
    }
    assert.ok(inside(await first.boundingBox(), width));
    await first.click();
    const card = page.getByRole("menu");
    const item = card.getByRole("menuitem");
    await item.waitFor();
    assert.equal(await item.count(), 1);
    assert.equal(await isFocused(item), true);
    assert.equal(await first.getAttribute("aria-expanded"), "true");
    assert.ok(inside(await card.boundingBox(), width));
    await page.keyboard.press("Escape");
    await card.waitFor({ state: "detached" });
    assert.equal(await isFocused(first), true);
    await first.click();
    await card.waitFor();
    await page.mouse.click(5, 5);
    await card.waitFor({ state: "detached" });
    if (width !== 390) await firstLine.hover();
    await first.click();
    await item.click();
    await card.getByRole("alert").waitFor();
    await item.click();
    const originLink = page.locator(".chat-origin-link");
    await originLink.waitFor();
    assert.match(await page.evaluate(() => window.location.hash), /chat=forked/);
    const branched = requests.filter((request) => request.path.endsWith("/source/branch"));
    assert.equal(branched.length, 2);
    assert.deepEqual(
      branched.map((request) => request.body.operation_id),
      ["turn-1", "turn-1"],
    );
    assert.equal(new Set(branched.map((request) => request.body.request_id)).size, 1);
    assert.equal(requests.filter((request) => request.path === "/api/start").length, 0);
    assert.equal(await page.getByRole("button", { name: "Branch from here" }).count(), 0);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    assert.match(await originLink.getAttribute("href"), /turn=turn-1/);
    await originLink.click();
    await page.getByText("A retained answer", { exact: true }).waitFor();
    assert.deepEqual(errors, []);
  });
}

test("The agent picker and Add menu close like popovers", async (t) => {
  const page = await openFixture(t, { width: 1000, height: 850 }, answerEmpty);
  const menu = page.locator(".chat-header-menu > .icon-button");
  const chip = page.locator(".chat-header-menu-list .agent-config-chip");
  const panel = page.locator(".agent-config");
  await menu.click();
  await chip.click();
  await panel.locator("select").first().focus();
  await page.keyboard.press("Escape");
  await panel.waitFor({ state: "detached" });
  assert.equal(await menu.getAttribute("aria-expanded"), "true");
  assert.equal(await isFocused(chip), true);
  await page.keyboard.press("Escape");
  assert.equal(await menu.getAttribute("aria-expanded"), "false");
  assert.equal(await isFocused(menu), true);
  await menu.click();
  await chip.click();
  await panel.waitFor();
  await page.mouse.click(5, 400);
  await panel.waitFor({ state: "detached" });
  await menu.click();
  await chip.click();
  await panel.waitFor();
  await chip.click();
  await panel.waitFor({ state: "detached" });
  await page.keyboard.press("Escape");

  const add = page.getByRole("button", { name: "Add", exact: true });
  const addMenu = page.locator(".chat-add-menu");
  await add.click();
  await page.keyboard.press("Escape");
  await addMenu.waitFor({ state: "hidden" });
  assert.equal(await isFocused(add), true);
  await add.click();
  await page.mouse.click(5, 400);
  await addMenu.waitFor({ state: "hidden" });
  await add.click();
  await page.getByRole("textbox", { name: "Message", exact: true }).fill("Send closes it");
  await page.keyboard.press("Enter");
  await addMenu.waitFor({ state: "hidden" });
});

test("The chat menu works by keyboard", async (t) => {
  const page = await openFixture(t, { width: 1000, height: 850 }, answerEmpty);
  const menu = page.locator(".chat-header-menu > .icon-button");
  await menu.focus();
  await page.keyboard.press("Enter");
  const first = page.getByRole("menuitem").first();
  await first.waitFor();
  assert.equal(await isFocused(first), true);
  await page.keyboard.press("End");
  const agentPick = page.locator(".chat-header-menu-list .agent-config-chip");
  assert.equal(await isFocused(agentPick), true);
  await page.keyboard.press("ArrowDown");
  assert.equal(await isFocused(first), true);
  await page.keyboard.press("ArrowUp");
  assert.equal(await isFocused(agentPick), true);
  await page.keyboard.press("Escape");
  assert.equal(await menu.getAttribute("aria-expanded"), "false");
  assert.equal(await isFocused(menu), true);
});
