import assert from "node:assert/strict";
import test from "node:test";
import { message, mockApi, transcript, withFixture } from "./fixtures/agentThreadsApi.mjs";

const shots = process.env.RCP_SCREENSHOT_DIR;

test("every message copies its own text", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
      await mockApi(page, []);
      await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
        route.fulfill({
          json: transcript("moss", [
            message("q", "user", "How did the sweep end?", "op-1"),
            message("a", "assistant", "It **finished** at step 300.\n\n- loss 0.41", "op-1"),
          ]),
        }),
      );
      await page.goto(`${base}#/agent/moss`);
      const lines = page.getByRole("region", { name: "Moss" }).locator(".agent-chat-view-lines");
      await lines.getByText("How did the sweep end?").waitFor();
      for (const [shown, source] of [
        ["How did the sweep end?", "How did the sweep end?"],
        ["step 300", "It **finished** at step 300.\n\n- loss 0.41"],
      ]) {
        const line = lines.locator(".agent-chat-view-line", { hasText: shown });
        if (width > 560) await line.hover();
        else await line.getByText(shown).first().click();
        await line.getByRole("button", { name: "Copy message" }).click();
        assert.equal(await page.evaluate(() => navigator.clipboard.readText()), source);
        if (shots)
          await page.screenshot({ path: `${shots}/message-copy-${width}-${shown.length}.png` });
      }
      await page.close();
    }
  });
});
