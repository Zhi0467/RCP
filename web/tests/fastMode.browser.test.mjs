import assert from "node:assert/strict";
import test from "node:test";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright";
import { createServer } from "vite";

test("the menu offers Fast only on supported models, the chip shows it, and a model change clears it at 390px", async () => {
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
    const menu = page.getByRole("button", { name: "Chat menu" });
    const fast = page.locator("[data-fast-mode]").and(page.getByRole("menuitemcheckbox"));
    const bolt = page.locator('.agent-config-chip [data-fast-mode="on"]');
    const config = async () => JSON.parse(await page.locator("output").textContent());
    await menu.click();
    assert.equal(await fast.getAttribute("data-fast-mode"), "off");
    await fast.click();
    assert.equal((await config()).fast, true);
    await bolt.waitFor();
    await menu.click();
    assert.equal(await fast.getAttribute("aria-checked"), "true");
    await page.keyboard.press("Escape");
    await page.getByRole("combobox", { name: "Model", exact: true }).selectOption("standard");
    assert.equal((await config()).fast, false);
    assert.equal(await bolt.count(), 0);
    assert.equal(await fast.count(), 0);
    await page.getByRole("combobox", { name: "Model", exact: true }).selectOption("supported");
    await menu.click();
    assert.equal(await fast.getAttribute("data-fast-mode"), "off");
    await page.screenshot({ path: join(cacheDir, "picker-390.png") });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
    await rm(cacheDir, { recursive: true, force: true });
  }
});
