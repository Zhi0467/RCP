import assert from "node:assert/strict";
import { after, before, test } from "node:test";

import { chromium } from "playwright";
import { createServer } from "vite";

let server;
let browser;
let origin;
before(async () => {
  server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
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

const NAMES = ["steering-report.html", "speed-audit.html", "ablation-notes.md", "run-log.txt"];

async function openPicker(t, options) {
  const context = await browser.newContext(options);
  t.after(() => context.close());
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const stateReads = [];
  await page.route("**/api/**", (route) => {
    const url = new URL(route.request().url());
    const id = url.pathname.split("/").at(-2);
    if (url.pathname.endsWith("/artifacts"))
      return route.fulfill({
        json: NAMES.map((name, index) => ({
          artifact_id: `art-${index}`,
          name,
          kind: "artifact",
          available: true,
          graph_branch_id: null,
          graph_branch_name: "main",
        })),
      });
    if (url.pathname.endsWith("/state")) {
      stateReads.push(id);
      return route.fulfill({
        json: {
          name: NAMES[Number(id.slice(4))],
          media_type: "text/html",
          view: "html",
          current_version: "v1",
          version_number: 1,
          viewer_url: `/api/projects/project/artifacts/${id}/viewer`,
          can_comment: false,
          can_keep: false,
          live: null,
          editing_operation_id: null,
        },
      });
    }
    if (url.pathname.endsWith("/paper/tree")) return route.fulfill({ json: { files: [] } });
    if (url.pathname.endsWith("/viewer"))
      return route.fulfill({ contentType: "text/html", body: `<p>Body of ${id}</p>` });
    return route.fulfill({ json: {} });
  });
  await page.goto(`${origin}/tests/fixtures/referencePicker.html`);
  const picker = page.getByRole("region", { name: "From RCP" });
  await picker.getByRole("button", { name: /^Artifacts/ }).click();
  const row = (name) => picker.getByRole("button", { name: new RegExp(`^${name}`) });
  await row(NAMES[0]).waitFor();
  return { page, picker, row, errors, stateReads };
}

test("a resting pointer previews one row, a click picks, a second click unpicks, and Escape closes", async (t) => {
  const { page, picker, row, errors, stateReads } = await openPicker(t, {
    viewport: { width: 1200, height: 800 },
  });
  const picked = page.getByRole("status", { name: "Picked" });

  const first = await row(NAMES[0]).boundingBox();
  const last = await row(NAMES.at(-1)).boundingBox();
  await page.mouse.move(first.x + 20, first.y + 5);
  await page.mouse.move(last.x + 20, last.y + 5, { steps: 12 });
  await row(NAMES[1]).hover();
  await page.frameLocator(".chat-reference-preview iframe").getByText("Body of art-1").waitFor();
  assert.deepEqual(stateReads, ["art-1"]);
  assert.equal(await picked.textContent(), "");

  await row(NAMES[1]).click();
  assert.equal(await picked.textContent(), NAMES[1]);
  assert.equal(await row(NAMES[1]).getByLabel("Added").count(), 1);
  assert.equal(await picker.count(), 1);
  await row(NAMES[1]).click();
  assert.equal(await picked.textContent(), "");

  const search = picker.getByRole("textbox", { name: "Search RCP" });
  await search.press("ArrowDown");
  await search.press("Enter");
  assert.equal(await picked.textContent(), NAMES[2]);

  await search.press("Escape");
  await search.press("Escape");
  assert.equal(await picker.count(), 0);
  assert.equal(await picked.textContent(), NAMES[2]);
  assert.deepEqual(errors, []);
});

test("on a phone a tap picks and a long press opens a preview sheet", async (t) => {
  const { page, picker, row, errors } = await openPicker(t, {
    viewport: { width: 390, height: 800 },
    hasTouch: true,
    isMobile: true,
  });
  const picked = page.getByRole("status", { name: "Picked" });
  assert.equal(await page.locator(".chat-reference-preview").count(), 0);

  await row(NAMES[0]).tap();
  assert.equal(await picked.textContent(), NAMES[0]);

  const target = row(NAMES[2]);
  await target.dispatchEvent("pointerdown", { pointerType: "touch", isPrimary: true });
  const sheet = page.getByRole("dialog", { name: NAMES[2] });
  await sheet.waitFor();
  await target.dispatchEvent("pointerup", { pointerType: "touch", isPrimary: true });
  await target.dispatchEvent("click");
  assert.equal(await picked.textContent(), NAMES[0]);
  await page.frameLocator(".chat-reference-sheet iframe").getByText("Body of art-2").waitFor();
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await sheet.getByRole("button", { name: "Pick", exact: true }).tap();
  assert.equal(await sheet.count(), 0);
  assert.equal(await picked.textContent(), `${NAMES[0]}|${NAMES[2]}`);
  assert.equal(await picker.count(), 1);
  assert.deepEqual(errors, []);
});
