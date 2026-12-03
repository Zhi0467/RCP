import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

async function openFixture(viewport, run) {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/api/projects/*/graph-refs", (route) =>
      route.fulfill({
        json: [{ kind: "branch", branch_id: "chain-branch", name: "auto/steering-directions" }],
      }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/runChip.html`,
    );
    await page.locator("#experiment-chat .run-chip").waitFor();
    await run(page);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
}

test("an Experiment chat's run chip opens its node, and its popover reaches the plan", async () => {
  await openFixture({ width: 1100, height: 900 }, async (page) => {
    const chat = page.locator("#experiment-chat");
    const label = chat.locator(".run-chip-label");
    assert.equal(await label.getAttribute("title"), "Steering direction comparison");
    await label.click();
    assert.deepEqual(await page.evaluate(() => globalThis.openedNodes), ["exp/steering"]);

    await chat.locator(".run-chip-more").click();
    const popover = chat.getByRole("dialog");
    const handoff = popover.locator(".plan-handoff");
    const clamped = (await handoff.boundingBox()).height;
    await popover.locator(".plan-more").click();
    assert.ok((await handoff.boundingBox()).height > clamped);
    await popover.locator(".run-chip-actions button").last().click();
    const hash = new URLSearchParams((await page.evaluate(() => location.hash)).split("?")[1]);
    assert.equal(hash.get("chat"), "work-chat");
    assert.equal(hash.get("turn"), "work-turn");
    assert.equal(await popover.count(), 0);

    const chain = page.locator("#chain-chat");
    await page.waitForFunction(() =>
      document
        .querySelector("#chain-chat .run-chip-label")
        ?.textContent?.includes("auto/steering-directions"),
    );
    await chain.locator(".run-chip-more").click();
    assert.equal(await chain.locator(".run-chip-actions").count(), 0);
  });
});

test("on a phone the run chip is its glyph and opens a bottom sheet", async () => {
  await openFixture({ width: 390, height: 844 }, async (page) => {
    const chat = page.locator("#experiment-chat");
    assert.equal(await chat.locator(".run-chip-label > span").isVisible(), false);
    assert.equal(await chat.locator(".run-chip-more").isVisible(), false);
    await chat.locator(".run-chip-label").click();
    assert.deepEqual(await page.evaluate(() => globalThis.openedNodes), []);
    const dialog = chat.getByRole("dialog");
    await dialog.evaluate((element) =>
      Promise.all(element.getAnimations().map((animation) => animation.finished)),
    );
    const sheet = (await dialog.boundingBox()) ?? {};
    assert.equal(Math.round(sheet.x), 0);
    assert.equal(Math.round(sheet.y + sheet.height), 844);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
  });
});
