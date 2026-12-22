import assert from "node:assert/strict";
import test from "node:test";

import { chromium } from "playwright";
import { createServer } from "vite";

test("a pointer selection on a reply offers Comment, keeps the selection copyable, and opens the shared composer only on request", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0, strictPort: false },
  });
  let browser;
  try {
    await server.listen();
    const address = server.httpServer?.address();
    assert.ok(address && typeof address === "object");
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 844, height: 520 } });
    await page.route("**/api/projects/*/chats/*/questions", (route) => route.fulfill({ json: [] }));
    await page.route("**/api/projects/*/comment-threads?*", (route) =>
      route.fulfill({ json: { threads: [] } }),
    );
    await page.route("**/api/projects/*/members", (route) => route.fulfill({ json: [] }));
    await page.route("**/api/projects/*/chats/*/cards", (route) =>
      route.fulfill({ json: { next_expiry_at: null, proposal_cards: [], asked_cards: [] } }),
    );
    await page.goto(`http://127.0.0.1:${address.port}/tests/fixtures/chatAnnotationViewport.html`);
    const answer = page.locator(".chat-annotatable-answer");
    await answer.waitFor({ state: "visible" });
    const box = await answer.boundingBox();
    assert.ok(box);

    // Drag from inside the answer text and release well below the answer element,
    // as a reader does when sweeping a selection downward.
    await page.mouse.move(box.x + 12, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + 160, box.y + box.height / 2, { steps: 4 });
    await page.mouse.move(box.x + 160, box.y + box.height + 60, { steps: 4 });
    await page.mouse.up();

    // Releasing offers Comment without opening the composer or moving focus, so
    // the platform's Copy still acts on the reader's selection.
    const offer = page.locator(".chat-selection-comment");
    await offer.waitFor({ state: "visible", timeout: 2000 });
    const composer = page.getByRole("dialog", { name: "Comment" });
    assert.equal(await composer.count(), 0);
    assert.equal(await page.evaluate(() => document.activeElement === document.body), true);
    const offerBox = await offer.boundingBox();
    const selectionTop = await page.evaluate(
      () => window.getSelection().getRangeAt(0).getClientRects()[0].top,
    );
    assert.ok(
      offerBox && offerBox.y + offerBox.height <= selectionTop,
      "Comment sits on top of the selection without covering it",
    );

    await offer.click();
    await composer.waitFor({ state: "visible", timeout: 2000 });
    assert.equal(await offer.count(), 0, "The offer gives way to the composer");
    // The sweep overshot past the answer; the quote stops at the answer's end.
    assert.equal(
      (await composer.locator("blockquote").innerText()).trim(),
      "he reported improvement needs a stronger comparison and a variance estimate.",
    );

    // Dismissing the composer does not bring the offer straight back.
    await page.getByRole("textbox", { name: "Comment", exact: true }).waitFor();
    await page.waitForFunction(
      () => document.activeElement?.closest(".rcp-comment-composer") != null,
      null,
      { timeout: 2000 },
    );
    await page.keyboard.press("Escape");
    await composer.waitFor({ state: "detached" });
    assert.equal(await offer.count(), 0);

    // Collapsing the selection withdraws the offer.
    await page.mouse.move(box.x + 12, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.up();
    await page.mouse.move(box.x + 12, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + 120, box.y + box.height / 2, { steps: 3 });
    await page.mouse.up();
    await offer.waitFor();
    await page.evaluate(() => window.getSelection()?.removeAllRanges());
    await offer.waitFor({ state: "detached" });

    // A selection that survives a resize keeps its offer beside it, on screen.
    await page.evaluate(() => {
      const text = document.querySelector(".chat-annotatable-answer p").firstChild;
      const range = document.createRange();
      range.setStart(text, text.length - 20);
      range.setEnd(text, text.length - 1);
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
    });
    await offer.waitFor();
    await page.setViewportSize({ width: 360, height: 520 });
    await page.waitForFunction(() => {
      const button = document.querySelector(".chat-selection-comment");
      const first = window.getSelection().getRangeAt(0).getClientRects()[0];
      if (!button || !first) return false;
      const box = button.getBoundingClientRect();
      return box.right <= window.innerWidth && Math.abs(box.bottom + 6 - first.top) < 2;
    });
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("a reply thread pins at its quote, opens from the pin and the header count, and sends through the composer", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0, strictPort: false },
  });
  let browser;
  try {
    await server.listen();
    const address = server.httpServer?.address();
    assert.ok(address && typeof address === "object");
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 390, height: 760 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const thread = {
      thread_id: "c1",
      project_id: "project",
      target_kind: "reply",
      target_id: "answer-task",
      graph_target: "main",
      drawn_version: null,
      anchor: {
        kind: "text",
        text: "stronger comparison",
        surrounding_text: "needs a stronger comparison and",
        comment: "",
      },
      state: "open",
      created_by: "u1",
      created_at: "2026-11-13T10:00:00Z",
      closed_by: null,
      closed_at: null,
      sent_operation_id: null,
      can_send: true,
      posts: [
        {
          post_id: "p1",
          thread_id: "c1",
          author: { user_id: "u1", display_name: "Ada" },
          text: "Which baseline?",
          created_at: "2026-11-13T10:00:00Z",
        },
      ],
    };
    await page.route("**/api/projects/*/chats/*/questions", (route) => route.fulfill({ json: [] }));
    const listed = [];
    await page.route("**/api/agent-threads/viewport-regression/comment-threads?*", (route) => {
      listed.push(new URL(route.request().url()).search);
      return route.fulfill({ json: { threads: [thread] } });
    });
    let replies = 0;
    let refuseReply;
    const replyRefused = new Promise((resolve) => (refuseReply = resolve));
    await page.route(
      "**/api/agent-threads/viewport-regression/comment-threads/c1/posts",
      async (route) => {
        replies += 1;
        if (replies > 1) return route.fulfill({ json: { thread } });
        await replyRefused;
        return route.fulfill({ status: 409, json: { detail: "Thread changed" } });
      },
    );
    await page.route("**/api/projects/*/members", (route) => route.fulfill({ json: [] }));
    await page.route("**/api/projects/*/chats/*/cards", (route) =>
      route.fulfill({ json: { next_expiry_at: null, proposal_cards: [], asked_cards: [] } }),
    );
    await page.goto(`http://127.0.0.1:${address.port}/tests/fixtures/chatAnnotationViewport.html`);
    const pin = page.getByRole("button", { name: "Comment 1" });
    await pin.waitFor();
    await page.getByRole("button", { name: "Chat menu" }).click();
    assert.equal(await page.getByRole("menuitem").first().textContent(), "Rename");
    await page.keyboard.press("Escape");
    const layout = await page.evaluate(() => {
      const answer = document.querySelector(".chat-annotatable-answer");
      const text = answer.textContent;
      const start = text.indexOf("stronger comparison");
      const end = start + "stronger comparison".length;
      const walker = document.createTreeWalker(answer, NodeFilter.SHOW_TEXT);
      const quote = document.createRange();
      const lines = [];
      let offset = 0;
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        if (start >= offset && start < offset + node.length) quote.setStart(node, start - offset);
        if (end > offset && end <= offset + node.length) quote.setEnd(node, end - offset);
        const whole = document.createRange();
        whole.selectNodeContents(node);
        lines.push(...[...whole.getClientRects()].map((rect) => rect.toJSON()));
        offset += node.length;
      }
      const last = [...quote.getClientRects()].at(-1);
      return {
        line: last.top + last.height / 2,
        textRight: Math.max(...lines.map((rect) => rect.right)),
        lines,
        highlighted: CSS.highlights.has("rcp-comment"),
      };
    });
    const pinBox = await pin.boundingBox();
    assert.ok(Math.abs(pinBox.y + pinBox.height / 2 - layout.line) < 2, "Level with the quote");
    assert.ok(pinBox.x >= layout.textRight - 1, "In the margin right of the answer text");
    assert.ok(pinBox.x + pinBox.width <= 390, "On screen");
    const overlaps = layout.lines.filter(
      (rect) =>
        rect.width &&
        rect.left < pinBox.x + pinBox.width &&
        pinBox.x < rect.right &&
        rect.top < pinBox.y + pinBox.height &&
        pinBox.y < rect.bottom,
    );
    assert.deepEqual(overlaps, [], "The pin covers no text");
    assert.equal(layout.highlighted, true);
    assert.deepEqual(listed, ["?target_kind=reply&chat_id=viewport-regression"]);
    await pin.click();
    const popover = page.getByRole("dialog", { name: "Comment" });
    await popover.getByText("Which baseline?").waitFor();
    await popover.getByRole("textbox", { name: "Reply" }).click();
    await page.mouse.click(5, 300);
    await popover.waitFor({ state: "detached" });
    await page.getByRole("button", { name: "1 open comment" }).click();
    const list = page.getByRole("dialog", { name: "Comments" });
    const listBox = await list.boundingBox();
    assert.ok(listBox.x >= 0 && listBox.x + listBox.width <= 390, JSON.stringify(listBox));
    await list.getByRole("textbox", { name: "Reply" }).fill("Use the tuned one.");
    await list.getByRole("button", { name: "Reply", exact: true }).click();
    const sentReply = list.locator(".rcp-comment-post", { hasText: "Use the tuned one." });
    await sentReply.waitFor();
    refuseReply();
    await page.getByText("Thread changed").waitFor();
    assert.equal(await sentReply.count(), 0);
    await list.getByRole("button", { name: "Reply", exact: true }).click();
    await page.getByRole("button", { name: "1 comment" }).waitFor();
    await page.keyboard.press("Escape");
    const field = page.locator(".chat-composer textarea").first();
    await field.fill("Please address this.");
    await field.press("Enter");
    await page.waitForFunction(() => window.started?.length === 1);
    const [started] = await page.evaluate(() => window.started);
    assert.equal(started.kind, "project_chat");
    assert.deepEqual(started.request.comment_thread_ids, ["c1"]);
    assert.equal(started.request.chat_id, "viewport-regression");
    assert.match(started.requestId, /^[0-9a-f-]{36}$/);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

async function openSlowComments(run) {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0, strictPort: false },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 390, height: 760 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const saves = [];
    const threads = [];
    let reads = 0;
    const base = "**/api/agent-threads/viewport-regression/comment-threads";
    await page.route(`${base}?*`, (route) => {
      reads += 1;
      return route.fulfill({ json: { threads } });
    });
    await page.route(base, (route) => {
      const body = route.request().postDataJSON();
      const thread = {
        thread_id: `saved-${saves.length + 1}`,
        project_id: "project",
        target_kind: "reply",
        target_id: body.target.id,
        graph_target: "main",
        drawn_version: null,
        anchor: body.anchor,
        state: "open",
        created_by: "u1",
        created_at: "2026-11-13T10:00:00Z",
        closed_by: null,
        closed_at: null,
        sent_operation_id: null,
        can_send: true,
        posts: [
          {
            post_id: `post-${saves.length + 1}`,
            author: { user_id: "u1", display_name: "Ada" },
            text: body.text,
            created_at: "2026-11-13T10:00:00Z",
          },
        ],
      };
      saves.push({
        body,
        list: () => threads.push(thread),
        save: () => route.fulfill({ json: { thread } }),
        refuse: () => route.fulfill({ status: 409, json: { detail: "The project is paused" } }),
      });
    });
    await page.route("**/api/projects/*/chats/*/questions", (route) => route.fulfill({ json: [] }));
    await page.route("**/api/projects/*/members", (route) => route.fulfill({ json: [] }));
    await page.route("**/api/projects/*/chats/*/cards", (route) =>
      route.fulfill({ json: { next_expiry_at: null, proposal_cards: [], asked_cards: [] } }),
    );
    const { port } = server.httpServer.address();
    await page.goto(`http://127.0.0.1:${port}/tests/fixtures/chatAnnotationViewport.html`);
    await page.locator(".chat-annotatable-answer").waitFor();
    await page.waitForLoadState("networkidle");
    const dialog = page.getByRole("dialog", { name: "Comment" });
    const field = dialog.getByRole("textbox", { name: "Comment", exact: true });
    const select = async (start, end) => {
      await page.evaluate(
        ([from, to]) => {
          const text = document.querySelector(".chat-annotatable-answer p").firstChild;
          const range = document.createRange();
          range.setStart(text, from);
          range.setEnd(text, to);
          getSelection().removeAllRanges();
          getSelection().addRange(range);
        },
        [start, end],
      );
      await page.locator(".chat-selection-comment").click();
      await field.waitFor();
    };
    const message = page.locator(".chat-composer textarea").first();
    const started = () => page.evaluate(() => window.started ?? []);
    await run({ page, saves, select, dialog, field, message, started, reads: () => reads });
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
}

test("Enter closes the comment at once, and a message sent before it saves carries its saved id", () =>
  openSlowComments(async ({ page, saves, select, dialog, field, message, started, reads }) => {
    const pin = page.getByRole("button", { name: /^Comment \d$/ });
    await select(4, 12);
    await field.fill("Which run?");
    await page.keyboard.press("Enter");
    assert.equal(await dialog.count(), 0, "Closed before the server answered");
    await page.keyboard.press("Enter");
    await pin.waitFor();
    await page.getByRole("button", { name: "1 comment", exact: true }).waitFor();

    await select(13, 24);
    await field.fill("By how much?");
    await page.keyboard.press("Enter");
    assert.equal(await dialog.count(), 0, "A second comment does not wait for the first");
    await page.getByRole("button", { name: "2 comments", exact: true }).waitFor();
    assert.deepEqual(
      saves.map((save) => save.body.text),
      ["Which run?", "By how much?"],
    );

    const before = reads();
    saves[1].list();
    await saves[1].save();
    while (reads() === before) await page.waitForTimeout(20);
    await page.waitForTimeout(100);
    assert.equal(await pin.count(), 2, "A read without the unsaved comment keeps its pin");

    await message.fill("Please address these.");
    await message.press("Enter");
    await message.press("Enter");
    await page.waitForTimeout(100);
    assert.deepEqual(await started(), []);
    await saves[0].save();
    await page.waitForFunction(() => window.started?.length === 1);
    const [turn] = await started();
    assert.deepEqual(turn.request.comment_thread_ids, ["saved-1", "saved-2"]);
    assert.equal(turn.request.message.trim(), "Please address these.");
    assert.equal(saves.length, 2);
  }));

test("a refused comment comes back with its text and never over a comment being typed", () =>
  openSlowComments(async ({ page, saves, select, dialog, field, message, started }) => {
    await select(4, 12);
    await field.fill("Which run?");
    await page.keyboard.press("Enter");
    await message.fill("Please address this.");
    await message.press("Enter");
    await select(13, 24);
    await field.fill("By how much?");
    await saves[0].refuse();
    await page.getByText("the message was not sent").waitFor();
    assert.equal(await field.inputValue(), "By how much?");
    assert.deepEqual(await started(), []);
    assert.equal(await message.inputValue(), "Please address this.");

    await field.press("Enter");
    await dialog.getByText("The project is paused").waitFor();
    assert.equal(await field.inputValue(), "Which run?");
    assert.equal(await field.evaluate((element) => element === document.activeElement), false);
    await message.click();
    assert.equal(await field.inputValue(), "Which run?", "A press elsewhere keeps it");
    await field.press("Enter");
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(
      saves.map((save) => save.body.text),
      ["Which run?", "By how much?", "Which run?"],
    );
    assert.deepEqual(saves[2].body, saves[0].body);
    await page.getByRole("button", { name: "2 comments", exact: true }).waitFor();
  }));
