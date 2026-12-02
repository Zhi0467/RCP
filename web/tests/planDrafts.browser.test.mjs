import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

test("edits on two plan cards in one chat stay apart and are sent by question id", async () => {
  const server = await createServer({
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
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/planDrafts.html`,
    );
    const study = page.locator('[data-task-card="q0"]');
    const explore = page.locator('[data-task-card="q1"]');
    await study.getByRole("button", { name: "Edit handoff", exact: true }).click();
    await study.getByRole("textbox", { name: "Handoff", exact: true }).fill("Edited study goal");
    await study.getByRole("spinbutton", { name: "Turn limit", exact: true }).fill("12");
    await study.getByRole("button", { name: /^Experiment agent:/ }).click();
    await study.locator(".agent-config-fields select").first().selectOption("claude");
    await explore.getByRole("button", { name: "Edit instruction", exact: true }).click();
    await explore
      .getByRole("textbox", { name: "Starting instruction", exact: true })
      .fill("Edited exploration");
    await explore.getByRole("spinbutton", { name: "Turn limit", exact: true }).fill("9");
    await explore.getByRole("button", { name: /^Orchestrator agent:/ }).click();
    await explore.locator(".agent-config-fields select").first().selectOption("claude");
    await study.getByRole("button", { name: "Start", exact: true }).click();
    await page.waitForFunction(() => window.planDecisions.length === 1);
    await explore.getByRole("button", { name: "Start", exact: true }).click();
    await page.waitForFunction(() => window.planDecisions.length === 2);
    const sent = await page.evaluate(() => window.planDecisions);
    assert.equal(sent[0].id, "q0");
    assert.equal(sent[0].decision.start.goal, "Edited study goal");
    assert.equal(sent[0].decision.start.invocation_ceiling, 12);
    assert.equal(sent[0].decision.start.provider, "claude");
    assert.equal(sent[1].id, "q1");
    assert.equal(sent[1].decision.start.starting_instruction, "Edited exploration");
    assert.equal(sent[1].decision.start.invocation_ceiling, 9);
    assert.equal(sent[1].decision.start.provider, "claude");
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});
