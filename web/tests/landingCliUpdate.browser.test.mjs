import assert from "node:assert/strict";
import test from "node:test";
import { createServer } from "vite";
import { chromium } from "playwright";

const machine = (update_available) => ({
  machine_id: "backend",
  name: "This Mac",
  provider_readiness: { codex: { provider: "codex", update_available } },
});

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
    let offered = "0.132.0";
    await page.route("**/api/**", (route) =>
      route.fulfill({ status: 404, json: { detail: "no" } }),
    );
    await page.route("**/api/space/machines", (route) =>
      route.fulfill({ json: { machines: [machine(offered)] } }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/appearance.html`,
    );
    const gear = page.getByRole("button", { name: "Space settings" });
    await page.locator(".landing-space-settings.has-update").waitFor();
    const dot = await gear.evaluate((element) => {
      const after = getComputedStyle(element, "::after");
      return { width: after.width, content: after.content };
    });
    assert.deepEqual(dot, { width: "8px", content: '""' });

    offered = null;
    await page.getByRole("button", { name: "Refresh" }).click();
    await page.waitForFunction(() => !document.querySelector(".landing-space-settings.has-update"));
  });
