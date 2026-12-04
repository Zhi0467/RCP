import assert from "node:assert/strict";
import test from "node:test";
import { createServer } from "vite";
import { chromium } from "playwright";

for (const [width, height] of [
  [1440, 900],
  [390, 844],
])
  test(`the Settings gear carries a dot while a CLI update is offered (${width}px)`, async (t) => {
    const server = await createServer({
      root: new URL("..", import.meta.url).pathname,
      logLevel: "error",
      server: { host: "127.0.0.1", port: 0, hmr: false },
    });
    await server.listen();
    const browser = await chromium.launch({ headless: true });
    t.after(async () => {
      await browser.close();
      await server.close();
    });
    const page = await browser.newPage({ viewport: { width, height } });
    await page.route("**/api/**", (route) =>
      route.fulfill({ status: 404, json: { detail: "not in this fixture" } }),
    );
    const base = `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/appearance.html`;
    await page.goto(`${base}?cli-update`);
    const gear = page.getByRole("button", { name: "Space settings" });
    const dot = await gear.evaluate((element) => {
      const after = getComputedStyle(element, "::after");
      return { width: after.width, content: after.content };
    });
    assert.deepEqual(dot, { width: "8px", content: '""' });
    await gear.click();
    assert.equal(await page.evaluate(() => window.openedSection), "machines");

    await page.goto(base);
    await gear.waitFor();
    assert.equal(await page.locator(".landing-space-settings.has-update").count(), 0);
    await gear.click();
    assert.equal(await page.evaluate(() => window.openedSection), null);
  });
