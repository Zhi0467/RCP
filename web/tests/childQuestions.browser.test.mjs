import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

function question(fields) {
  return {
    question_id: "q",
    owner_kind: "episode",
    owner_id: "run",
    operation_id: "task",
    capability: "work_auto",
    question: "Which loader?",
    choices: ["fast", "safe"],
    multiple: false,
    state: "pending",
    agent_waiting: true,
    answer: null,
    chosen_choices: [],
    resolved_by: null,
    resolved_at: null,
    withdrawn_readonly: false,
    can_answer: true,
    answer_continues: null,
    created_at: "2026-12-01T10:00:00Z",
    details: null,
    asked_question: null,
    asked_details: null,
    held_by: "human",
    held_at: "2026-12-01T10:05:00Z",
    handed_by: "parent",
    answered_by: null,
    can_send_back: false,
    ...fields,
  };
}

test("an escalated child question shows the parent's wording, folds the rest, and goes back", async () => {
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
    const original = "The child's own long question about shard sizes and loader retries";
    const questions = [
      question({
        question_id: "escalated",
        question: "Use the fast loader?",
        details: "Parent context with **emphasis**",
        asked_question: original,
        asked_details: "Child background",
        can_send_back: true,
      }),
      question({ question_id: "bound", handed_by: "rcp", can_send_back: true }),
      question({ question_id: "refused", can_send_back: true, created_at: "2026-12-01T09:00:00Z" }),
      question({
        question_id: "agent-answered",
        state: "answered",
        answered_by: "parent",
        chosen_choices: ["safe"],
        can_answer: false,
        created_at: "2026-12-01T08:00:00Z",
      }),
    ];
    const mutations = [];
    await page.route("**/api/projects/project/episodes/run/questions", (route) =>
      route.fulfill({ json: questions }),
    );
    await page.route("**/api/projects/project/questions/*/*", (route) => {
      const [, id, action] = route
        .request()
        .url()
        .match(/questions\/([^/]+)\/([a-z-]+)$/);
      mutations.push({ id, action, body: route.request().postDataJSON() });
      if (id === "refused")
        return route.fulfill({ status: 409, json: { detail: "question_with_agent" } });
      const item = questions.find((entry) => entry.question_id === id);
      Object.assign(
        item,
        action === "send-back"
          ? { held_by: "parent", can_send_back: false, can_answer: false }
          : { state: "answered", chosen_choices: route.request().postDataJSON().choices },
      );
      return route.fulfill({ json: item });
    });
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/childQuestions.html`,
    );
    const escalated = page.locator('[data-question-id="escalated"]');
    await escalated.waitFor();
    assert.equal(await escalated.locator(".question-text").innerText(), "Use the fast loader?");
    const fold = escalated.locator("details.question-more");
    assert.equal(await fold.evaluate((node) => node.open), false);
    assert.equal(await escalated.getByText(original).isVisible(), false);
    await fold.locator("summary").click();
    await escalated.getByText(original).waitFor();
    assert.equal(await escalated.locator(".question-more strong").count(), 1);

    const bound = page.locator('[data-question-id="bound"]');
    const marker = bound.locator(".question-unreviewed");
    assert.ok(await marker.getAttribute("title"));
    assert.equal(await escalated.locator(".question-unreviewed").count(), 0);
    assert.equal(await bound.locator("details.question-more").count(), 0);

    assert.equal(
      await page
        .locator('[data-question-id="agent-answered"]')
        .getByRole("button", { name: "Send back", exact: true })
        .count(),
      0,
    );

    await escalated.getByRole("button", { name: "Send back", exact: true }).click();
    await page
      .locator('[data-question-id="escalated"][data-question-state="with-agent"]')
      .waitFor();
    assert.equal(await escalated.locator("textarea").count(), 0);
    assert.equal(
      await escalated.getByRole("button", { name: "Send back", exact: true }).count(),
      0,
    );

    const refused = page.locator('[data-question-id="refused"]');
    await refused.getByRole("button", { name: "Send back", exact: true }).click();
    await refused.getByRole("alert").waitFor();
    assert.equal(await refused.locator("textarea").count(), 1);

    await bound.getByRole("button", { name: "safe", exact: true }).click();
    await page.locator('[data-question-id="bound"][data-question-state="answered"]').waitFor();
    assert.deepEqual(mutations, [
      { id: "escalated", action: "send-back", body: {} },
      { id: "refused", action: "send-back", body: {} },
      { id: "bound", action: "answer", body: { answer: "", choices: ["safe"] } },
    ]);
    assert.equal(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      true,
    );
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});
