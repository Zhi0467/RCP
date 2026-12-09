import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

import { routeSpaceSettingsApi } from "./fixtures/spaceSettingsApi.mjs";

let server;
let browser;
let origin;
before(async () => {
  server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "error",
    server: { host: "127.0.0.1", port: 0 },
  });
  await server.listen();
  origin = `http://127.0.0.1:${server.httpServer.address().port}`;
  browser = await chromium.launch({ headless: true });
});
after(async () => {
  await browser?.close();
  await server?.close();
});

const project = (id, group_id = null) => ({
  id,
  home_space_id: "personal-space",
  name: `Project ${id}`,
  locator: `/projects/${id}`,
  state_location: `/projects/${id}`,
  remote: false,
  revision: 1,
  attention_count: 0,
  digest_count: 0,
  can_delete: false,
  delete_unavailable_reason: null,
  delete_confirmation: "",
  group_id,
});

/** Serves a shelf whose group writes wait until the test accepts or refuses each one. */
async function openShelf(t) {
  const context = await browser.newContext({ reducedMotion: "reduce" });
  t.after(() => context.close());
  const page = await context.newPage();
  const shelf = {
    projects: [project("one"), project("two")],
    groups: [{ id: "papers", name: "Papers", created_at: "2026-01-01T00:00:00Z" }],
  };
  const writes = [];
  await routeSpaceSettingsApi(page);
  await page.route("**/api/test-shelf", (route) => route.fulfill({ json: shelf }));
  await page.route(
    (url) => /^\/api\/(projects\/[^/]+\/group|project-groups)/.test(url.pathname),
    async (route) => {
      const answer = Promise.withResolvers();
      writes.push(answer.resolve);
      const accepted = await answer.promise;
      if (!accepted)
        return route.fulfill({ status: 500, json: { detail: "Refused by the fixture" } });
      const request = route.request();
      const body = request.postDataJSON();
      const match = /\/projects\/([^/]+)\/group$/.exec(new URL(request.url()).pathname);
      if (match) {
        shelf.projects = shelf.projects.map((item) =>
          item.id === match[1] ? { ...item, group_id: body.group_id } : item,
        );
        return route.fulfill({ json: {} });
      }
      shelf.groups = shelf.groups.map((group) => ({ ...group, name: body.name }));
      return route.fulfill({ json: shelf.groups[0] });
    },
  );
  await page.goto(`${origin}/tests/fixtures/projectGroups.html`);
  const answer = async (accepted) => {
    while (writes.length === 0) await page.waitForTimeout(20);
    writes.shift()(accepted);
  };
  return { page, answer };
}

const card = (page, id) => page.locator(".project-cover-shell", { hasText: `Project ${id}` });

test("moving a project into a group shows at once, rolls back when refused, and settles when accepted", async (t) => {
  const { page, answer } = await openShelf(t);
  const box = page.locator(".box-set", { hasText: "Papers" });
  const move = async () => {
    await page.getByRole("button", { name: "Project actions for Project one" }).click();
    await page.getByRole("menuitem", { name: "Papers" }).click();
  };
  await move();
  await card(page, "one").waitFor({ state: "detached" });
  await box.getByText("1 project").waitFor();
  await answer(false);
  await card(page, "one").getByRole("button", { name: "Retry group change" }).waitFor();
  await box.getByText("0 projects").waitFor();

  await move();
  await card(page, "one").waitFor({ state: "detached" });
  await answer(true);
  await page.waitForFunction(() => !document.querySelector(".group-retry"));
  await box.getByText("1 project").waitFor();
  assert.equal(await card(page, "two").count(), 1);
});

test("renaming a group closes the dialog with the new name and restores it when refused", async (t) => {
  const { page, answer } = await openShelf(t);
  await page.evaluate(() => (location.hash = "#/project-groups/papers"));
  await page.getByRole("button", { name: "Group actions" }).click();
  await page.getByRole("menuitem", { name: "Rename" }).click();
  await page.getByRole("textbox", { name: "Name" }).fill("Drafts");
  await page.getByRole("button", { name: "Save" }).click();
  await page.locator(".space-group-title", { hasText: "Drafts" }).waitFor();
  assert.equal(await page.getByRole("dialog").count(), 0);
  await answer(false);
  await page.locator(".space-group-title", { hasText: "Papers" }).waitFor();
  await page.getByRole("button", { name: "Retry group change" }).waitFor();
});
