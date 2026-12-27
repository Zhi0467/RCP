import assert from "node:assert/strict";
import test from "node:test";
import { mockApi, withFixture } from "./fixtures/agentThreadsApi.mjs";

test("a keystroke that fits its line resizes nothing, and lines still grow and shrink", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    await mockApi(page, []);
    await page.goto(`${base}#/agent/moss`);
    const field = page
      .getByRole("region", { name: "Moss" })
      .getByRole("textbox", { name: "Message" });
    const height = async () => {
      await page.waitForTimeout(400);
      return field.evaluate((element) => element.getBoundingClientRect().height);
    };
    await field.click();
    await page.keyboard.type("a");
    const line = await height();
    await field.evaluate((element) => {
      window.resizes = 0;
      new MutationObserver((records) => (window.resizes += records.length)).observe(element, {
        attributes: true,
        attributeFilter: ["style"],
      });
    });
    await page.keyboard.type("bc def");
    assert.equal(await page.evaluate(() => window.resizes), 0);

    await page.keyboard.type(" and enough more words to wrap this message past its first line");
    const wrapped = await height();
    assert.ok(wrapped > line, `${wrapped}px wrapped, ${line}px on one line`);
    await page.keyboard.press("Shift+Enter");
    assert.ok((await height()) > wrapped);
    await field.fill("short");
    assert.equal(await height(), line);
    await page.close();
  });
});
