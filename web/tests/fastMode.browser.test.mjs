import assert from "node:assert/strict";
import test from "node:test";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright";
import { createServer } from "vite";

test("fast mode is selectable only on supported models and clears on a model change at 390px", async () => {
  const cacheDir = await mkdtemp(join(tmpdir(), "rcp-fast-mode-"));
  const server = await createServer({
    configLoader: "runner",
    cacheDir,
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/fastMode.html`,
    );
    const fast = page.getByRole("checkbox", { name: "Fast" });
    await fast.check({ timeout: 3000 });
    assert.equal(JSON.parse(await page.locator("output").textContent()).fast, true);
    await page.getByLabel("Model", { exact: true }).selectOption("standard");
    assert.equal(await fast.count(), 0);
    assert.equal(JSON.parse(await page.locator("output").textContent()).fast, false);
    await page.getByLabel("Model", { exact: true }).selectOption("supported");
    assert.equal(await fast.isChecked(), false);
    await page.screenshot({ path: join(cacheDir, "picker-390.png") });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
    await rm(cacheDir, { recursive: true, force: true });
  }
});
