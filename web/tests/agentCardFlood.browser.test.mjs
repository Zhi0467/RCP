import assert from "node:assert/strict";
import test from "node:test";
import { mockApi, withFixture } from "./fixtures/agentThreadsApi.mjs";

test("a slow connection holds one card read while the card version keeps moving", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1280, height: 844 } });
    await mockApi(page, []);
    let waiting = 0;
    let most = 0;
    let answered = 0;
    await page.route("**/api/agent-threads/cards*", async (route) => {
      waiting += 1;
      most = Math.max(most, waiting);
      await new Promise((resolve) => setTimeout(resolve, 2500));
      waiting -= 1;
      answered += 1;
      await route.fulfill({ json: { proposal_cards: [], asked_cards: [], questions: [] } });
    });
    await page.goto(`${base}#/agent/moss`);
    await page.getByRole("region", { name: "Moss" }).waitFor();
    await page.evaluate(() => {
      window.moves = 0;
      setInterval(() => (window.agentCardsVersion = `moved-${++window.moves}`), 400);
    });
    await page.waitForTimeout(8000);
    assert.ok((await page.evaluate(() => window.moves)) >= 5);
    assert.ok(answered >= 2, "later moves are still read");
    assert.equal(most, 1, `${most} card reads waited at once`);
    await page.close();
  });
});
