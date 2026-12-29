import assert from "node:assert/strict";
import test from "node:test";
import { message, mockApi, settled, transcript, withFixture } from "./fixtures/agentThreadsApi.mjs";

const EMBEDS = 24;

const report = (index) => ({
  artifact_id: `a${index}`,
  name: `m${index}.html`,
  media_type: "text/html",
  view: "html",
  size_bytes: 2_300_000,
  available: true,
  unavailable_reason: null,
  can_open: true,
  can_download: true,
  can_keep: true,
  can_discuss: true,
});

async function chatOfEmbeds(page) {
  await mockApi(page, []);
  const history = Array.from({ length: EMBEDS }, (_, index) => [
    message(`h${index}u`, "user", `Question ${index}`, `op-${index}`),
    message(
      `h${index}a`,
      "assistant",
      `Result ${index}.\n\n![Chart ${index}](/workspace/.research/turns/op-${index}/artifacts/m${index}.html)`,
      `op-${index}`,
    ),
  ]).flat();
  await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
    route.fulfill({ json: transcript("moss", history) }),
  );
  await page.route(/\/tasks\/op-\d+$/, (route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-1);
    return route.fulfill({
      json: { ...settled(id), result: { artifacts: [report(Number(id.slice(3)))] } },
    });
  });
  await page.route(/\/artifacts\/a\d+\/state$/, (route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-2);
    return route.fulfill({
      json: {
        artifact_id: id,
        current_version: "one",
        version_number: 1,
        versions: [{ version_id: "one", created_at: "2026-12-01T00:00:00Z" }],
        can_comment: true,
        can_keep: true,
        viewer_url: `/api/projects/p1/artifacts/${id}/viewer`,
      },
    });
  });
  await page.route(/\/viewer(\?.*)?$/, (route) =>
    route.fulfill({ contentType: "text/html", body: "<p>Chart page</p>" }),
  );
}

test("reading through a chat of artifacts keeps a bounded number of pages loaded", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1280, height: 844 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await chatOfEmbeds(page);
    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    const last = moss.locator(`[data-artifact-id=a${EMBEDS - 1}]`);
    await last.locator("iframe").waitFor();
    const frames = moss.locator(".chat-inline-artifact-frame");
    const lines = moss.locator(".agent-chat-view-lines");

    await last.getByRole("button", { name: "Comment on a part" }).click();
    await lines.hover();
    let most = 0;
    while (await lines.evaluate((element) => element.scrollTop > 0)) {
      await page.mouse.wheel(0, -600);
      await page.waitForTimeout(80);
      most = Math.max(most, await frames.count());
    }
    await moss.locator("[data-artifact-id=a0] iframe").waitFor();
    assert.ok(most <= 9, `${most} artifact pages were loaded at once`);
    assert.equal(await moss.locator("[data-artifact-id=a12] iframe").count(), 0);
    assert.equal(await last.locator("iframe").count(), 1, "a page being commented on unloaded");

    const heights = await moss
      .locator(".chat-inline-artifact")
      .evaluateAll((embeds) => embeds.map((embed) => embed.getBoundingClientRect().height));
    assert.equal(new Set(heights.map(Math.round)).size, 1, "an unloaded embed changed height");

    const shimmering = await lines.evaluate(
      (element) =>
        element
          .getAnimations({ subtree: true })
          .filter((animation) => animation.animationName === "chat-inline-artifact-loading").length,
    );
    assert.equal(shimmering, 0, "embeds away from the reader keep the page drawing");

    await moss.locator("[data-artifact-id=a12]").scrollIntoViewIfNeeded();
    await moss.locator("[data-artifact-id=a12] iframe").waitFor();
    assert.deepEqual(errors, []);
    await page.close();
  });
});
