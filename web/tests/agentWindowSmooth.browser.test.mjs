import assert from "node:assert/strict";
import test from "node:test";
import { message, mockApi, settled, transcript, withFixture } from "./fixtures/agentThreadsApi.mjs";

const DELAYS_MS = [300, 900, 2500, 400, 6000, 600, 1200, 300, 1800, 500];

const commands = (operationId) =>
  ["a", "b"].flatMap((id, index) => [
    {
      event_id: index * 2,
      operation_id: operationId,
      created_at: new Date(Date.UTC(2026, 10, 1, 8, 0, index * 3)).toISOString(),
      level: "info",
      message: `step ${id}`,
      event_kind: "command",
      command_id: id,
      command_phase: "start",
    },
    {
      event_id: index * 2 + 1,
      operation_id: operationId,
      created_at: new Date(Date.UTC(2026, 10, 1, 8, 0, index * 3 + 2)).toISOString(),
      level: "info",
      message: `step ${id}`,
      event_kind: "command",
      command_id: id,
      command_phase: "exit",
    },
  ]);

/** A slow, loaded team backend: every thread read waits, one of them for seconds. */
async function slowThread(page) {
  const history = Array.from({ length: 16 }, (_, index) => [
    message(`h${index}u`, "user", `Question ${index}`, `op-h${index}`),
    message(
      `h${index}a`,
      "assistant",
      Array.from({ length: 3 }, () => `Answer ${index}: the loss fell and the run held.`).join(
        "\n\n",
      ),
      `op-h${index}`,
    ),
  ]).flat();
  const state = { done: false, reads: 0 };
  const live = message("live-u", "user", "Run the sweep", "op-live");
  const answer = message("live-a", "assistant", "Final answer: the sweep finished.", "op-live");
  await mockApi(page, []);
  await page.route("**/api/agent-threads/space/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    await new Promise((resolve) =>
      setTimeout(resolve, DELAYS_MS[state.reads++ % DELAYS_MS.length]),
    );
    if (path.endsWith("/transcript"))
      return route.fulfill({
        json: transcript("space", [...history, live, ...(state.done ? [answer] : [])]),
      });
    if (path.endsWith("/tasks/op-live"))
      return route.fulfill({
        json: state.done
          ? { ...settled("op-live", commands("op-live")), result: { messages: [answer.text] } }
          : { ...settled("op-live", commands("op-live")), active: true, settled: false },
      });
    const task = /\/tasks\/(op-h\d+)$/.exec(path);
    if (task) return route.fulfill({ json: settled(task[1], commands(task[1])) });
    return route.fallback();
  });
  return state;
}

/** Each frame: rows present, the reader's row and where it sits, the bottom gap. */
function probe() {
  const root = document.querySelector('[aria-label="Pip"] .agent-chat-view-lines');
  if (!root) return null;
  const edge = root.getBoundingClientRect().top;
  const rows = [...root.querySelectorAll("[data-row-key]")];
  const anchor = rows.find((row) => row.getBoundingClientRect().bottom > edge + 40);
  return {
    rows: rows.map((row) => row.dataset.rowKey),
    folded: rows
      .filter((row) => row.querySelector(".chat-progress"))
      .map((row) => row.dataset.rowKey),
    live: Boolean(root.querySelector(".agent-turn-live")),
    anchor: anchor?.dataset.rowKey ?? null,
    anchorTop: anchor ? anchor.getBoundingClientRect().top - edge : null,
    gap: root.scrollHeight - root.clientHeight - root.scrollTop,
  };
}

async function sample(page) {
  await page.evaluate((source) => {
    const read = new Function(`return (${source});`)();
    window.frameSamples = [];
    const tick = () => {
      window.frameSamples.push(read());
      window.frameLoop = requestAnimationFrame(tick);
    };
    window.frameLoop = requestAnimationFrame(tick);
  }, probe.toString());
}

async function samples(page) {
  return page.evaluate(() => {
    cancelAnimationFrame(window.frameLoop);
    return window.frameSamples.filter(Boolean);
  });
}

/** Refreshes, a multi-second stall and the turn's end, read frame by frame. */
async function finishTurn(page, state) {
  await page.evaluate(() => (window.agentThreadsVersion = "2"));
  await page.waitForTimeout(3000);
  state.done = true;
  await page.evaluate(() => (window.agentThreadsVersion = "3"));
  await page
    .getByText("Final answer: the sweep finished.")
    .waitFor({ state: "visible", timeout: 30_000 });
  await page.waitForTimeout(2500);
}

function assertNoRowPopsBack(frames) {
  const seen = new Set();
  frames.forEach((frame, index) => {
    for (const key of seen)
      assert.ok(frame.rows.includes(key), `frame ${index}: row ${key} left the transcript`);
    for (const key of frame.rows) seen.add(key);
    const folded = new Set(frame.folded);
    for (const key of frames[index - 1]?.folded ?? [])
      assert.ok(folded.has(key), `frame ${index}: row ${key} lost its steps`);
  });
}

for (const viewport of [
  { width: 1280, height: 844 },
  { width: 390, height: 844 },
]) {
  test(`a slow backend's refreshes and a turn's end move no row at ${viewport.width}px`, async () => {
    await withFixture(async (browser, base) => {
      const page = await browser.newPage({ viewport });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      const state = await slowThread(page);
      await page.goto(`${base}#/agent/space`);
      const pip = page.getByRole("region", { name: "Pip" });
      await pip.locator(".agent-turn-live").waitFor({ timeout: 20_000 });
      await pip.getByText("Answer 15: the loss fell", { exact: false }).first().waitFor();
      await page.waitForTimeout(1500);

      await sample(page);
      await finishTurn(page, state);
      const frames = await samples(page);
      assert.ok(frames.length > 30, `${frames.length} frames`);
      assertNoRowPopsBack(frames);
      const ended = frames.findIndex((frame) => frame.rows.includes("turn:op-live:agent:0"));
      assert.ok(ended > 0);
      assert.ok(
        frames.slice(0, ended).every((frame) => frame.live),
        "the live row left before the answer came",
      );
      const drift = Math.max(...frames.map((frame) => Math.abs(frame.gap)));
      assert.ok(drift < 2, `a following chat left the bottom by ${drift}px`);
      assert.deepEqual(errors, []);
      await page.close();
    });
  });
}

test("a reader scrolled up keeps their row in place through refreshes and the turn's end", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const state = await slowThread(page);
    await page.goto(`${base}#/agent/space`);
    const pip = page.getByRole("region", { name: "Pip" });
    await pip.locator(".agent-turn-live").waitFor({ timeout: 20_000 });
    await page.waitForTimeout(1500);
    const lines = pip.locator(".agent-chat-view-lines");
    await lines.hover();
    await page.mouse.wheel(0, -2400);
    await page.waitForTimeout(3000);

    await sample(page);
    await finishTurn(page, state);
    const frames = await samples(page);
    assertNoRowPopsBack(frames);
    const reader = frames[0].anchor;
    assert.ok(reader);
    const tops = frames.filter((frame) => frame.anchor === reader).map((frame) => frame.anchorTop);
    assert.equal(tops.length, frames.length, "the reader's row left the top of the view");
    const drift = Math.max(...tops) - Math.min(...tops);
    assert.ok(drift < 2, `the reader's row moved ${drift}px`);
    await page.close();
  });
});
