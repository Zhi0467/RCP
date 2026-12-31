import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import test from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";
import {
  now,
  ago,
  threads,
  capabilities,
  message,
  transcript,
  settled,
  mossTranscript,
  card,
  proposalCard,
  readiness,
  schedules,
  mockApi,
  withFixture,
} from "./fixtures/agentThreadsApi.mjs";
import { assertPaintedAtTap, sampleFrames } from "./fixtures/frames.mjs";
import { planQuestion } from "./fixtures/taskCardsApi.mjs";

const shots = process.env.RCP_AGENT_SHOTS;

test("personal home remembers each member's tab at phone width and honors links", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "error",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    await mockApi(page, []);
    const base = `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/agentThreads.html?personal`;
    const agent = page.getByRole("button", { name: "Agent", exact: true });
    const cards = page.getByRole("button", { name: "Projects", exact: true });
    await page.goto(base);
    await page.getByRole("listbox", { name: "Threads" }).waitFor();
    assert.equal(await agent.getAttribute("aria-pressed"), "true");
    await cards.click();
    await page.goto(base);
    assert.equal(await cards.getAttribute("aria-pressed"), "true");
    if (shots) await page.screenshot({ path: `${shots}/home-390.png` });
    await page.goto(`${base}&member=other`);
    assert.equal(await agent.getAttribute("aria-pressed"), "true");
    await page.goto(base);
    assert.equal(await cards.getAttribute("aria-pressed"), "true");
    await page.goto(`${base}#/agent/moss`);
    await page.getByRole("region", { name: "Moss" }).waitFor();
    await page.goto(base);
    assert.equal(await agent.getAttribute("aria-pressed"), "true");
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    // Storage denial still permits both tabs, with no persisted preference.
    await page.addInitScript(() => {
      Storage.prototype.getItem = Storage.prototype.setItem = () => {
        throw new Error("Storage unavailable");
      };
    });
    await page.goto(base);
    await cards.click();
    assert.equal(await cards.getAttribute("aria-pressed"), "true");
    await agent.click();
    assert.equal(await agent.getAttribute("aria-pressed"), "true");
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("an Add team space request on the Agent tab opens the dialog over Projects", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "error",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    await mockApi(page, []);
    await page.addInitScript(() => {
      window.__TAURI_INTERNALS__ = { invoke: async () => [] };
    });
    const base = `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/agentThreads.html?personal`;
    await page.goto(base);
    await page.getByRole("listbox", { name: "Threads" }).waitFor();
    await page.evaluate(() => window.requestAddTeamSpace());
    await page.getByRole("dialog", { name: "Add team space" }).waitFor();
    const cards = page.getByRole("button", { name: "Projects", exact: true });
    assert.equal(await cards.getAttribute("aria-pressed"), "true");
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("the space Agent view lists threads, opens one, and resolves a card by tap", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "error",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const base = `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/agentThreads.html`;
    if (shots) mkdirSync(shots, { recursive: true });

    // Desktop: rail and thread side by side.
    const writes = [];
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, writes);
    await page.goto(`${base}#/agent`);
    const rail = page.getByRole("listbox", { name: "Threads" });
    await rail.getByRole("option").first().waitFor();
    assert.equal(
      await page.getByRole("button", { name: "Agent", exact: true }).getAttribute("aria-pressed"),
      "true",
    );
    // The Space thread leads, a closed thread is gone, and the open one is the Space thread.
    const options = rail.getByRole("option");
    assert.equal(await options.count(), 4);
    assert.match(await options.first().getAttribute("aria-label"), /^Pip,/);
    assert.equal(await options.first().getAttribute("aria-selected"), "true");
    // Only Moss carries a mark: it needs the member, which outranks its unread reply.
    assert.equal(await rail.locator(".agent-mark-badge").count(), 1);
    const thread = page.getByRole("region", { name: "Pip" });
    await thread.locator(".chat-progress").waitFor();
    assert.equal(await thread.locator(".chat-progress li").count(), 4);
    assert.equal(await thread.locator('.chat-markdown a[href^="#/projects/"]').count(), 1);
    assert.ok((await thread.locator(".chat-time-divider").count()) >= 1);
    const firstLine = thread.locator(".agent-chat-view-line:has(> .chat-line-time)").first();
    const lineBox = await firstLine.boundingBox();
    await firstLine.hover();
    await page.waitForFunction(
      () => getComputedStyle(document.querySelector(".chat-line-time")).opacity === "1",
    );
    assert.deepEqual(await firstLine.boundingBox(), lineBox, "Showing the time moves nothing");
    assert.equal(
      await thread
        .locator(".agent-chat-view-line.human .agent-chat-view-text")
        .first()
        .evaluate((text) => getComputedStyle(text).whiteSpace),
      "pre-wrap",
    );
    await page.waitForTimeout(150);
    if (shots) await page.screenshot({ path: `${shots}/agent-space-1440.png` });

    // Wakes lists both schedules; Cancel deletes one.
    const upcoming = thread.getByRole("button", { name: "2 wakes" });
    await upcoming.click();
    const popover = page.getByRole("dialog", { name: "Wakes" });
    assert.equal(await popover.locator(".upcoming-row").count(), 2);
    if (shots) await page.screenshot({ path: `${shots}/agent-upcoming-1440.png` });
    await popover
      .locator(".upcoming-row")
      .first()
      .getByRole("button", { name: /^Cancel/ })
      .click();
    await page.keyboard.press("Escape");
    assert.ok(writes.some((write) => write.method === "DELETE" && write.path.endsWith("/s-a")));

    // A send is one Work turn with the browser's timezone.
    await thread.getByRole("textbox", { name: "Message" }).fill("Plan the 64k sweep");
    await answered(page, "agent-threads/space/turns", () =>
      thread.getByRole("button", { name: "Send", exact: true }).click(),
    );
    await page.waitForFunction(
      () => document.querySelector('textarea[aria-label="Message"]').value === "",
    );
    const turn = writes.find((write) => write.path === "/api/agent-threads/space/turns");
    assert.equal(turn.body.message, "Plan the 64k sweep");
    assert.equal(typeof turn.body.timezone, "string");

    // The mic binds voice to the open thread.
    await thread.getByRole("button", { name: "Talk" }).click();
    assert.deepEqual(await page.evaluate(() => window.voiceOpened), ["space"]);

    // The rail folds with the Agents list's control and opens again.
    await page.getByRole("button", { name: "Collapse agent list" }).click();
    assert.equal(await rail.isHidden(), true);
    await page.getByRole("button", { name: "Expand agent list" }).click();
    assert.equal(await rail.isVisible(), true);

    // A project thread shows its card; Approve sends the pinned hash it showed.
    const read = page.waitForRequest(
      (request) => new URL(request.url()).pathname === "/api/agent-threads/moss/read",
    );
    await options.nth(1).click();
    const mossThread = page.getByRole("region", { name: "Moss" });
    const approve = mossThread.getByRole("button", { name: "Approve" });
    await approve.waitFor();
    await read;
    await mossThread.getByRole("button", { name: "See details" }).click();
    assert.equal(await mossThread.locator(".approval-details dd").count(), 2);
    await mossThread.getByRole("button", { name: "See details" }).click();
    await page.waitForTimeout(150);
    if (shots) await page.screenshot({ path: `${shots}/agent-project-thread-1440.png` });
    await answered(page, "approval-cards/q1", () => approve.click());
    await page.waitForFunction(() => !document.querySelector(".approval-actions .spin"));
    const decision = writes.find((write) => write.path === "/api/approval-cards/q1");
    assert.deepEqual(decision.body, { decision: "approve", pinned_sha256: "sha-1" });
    assert.deepEqual(errors, []);
    await page.close();

    // Phone: the list, then one thread under a back control; the header stays one line.
    const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true });
    await mockApi(phone, []);
    await phone.goto(`${base}#/agent`);
    const phoneRail = phone.getByRole("listbox", { name: "Threads" });
    await phoneRail.getByRole("option").first().waitFor();
    assert.equal(await phone.evaluate(() => document.documentElement.scrollWidth), 390);
    const header = phone.locator(".space-header");
    assert.ok((await header.boundingBox()).height <= 64, "The header is one line");
    assert.equal(await phone.locator(".landing-identity-trigger-copy").isVisible(), false);
    assert.equal(await phone.getByRole("region", { name: "Pip" }).count(), 0);
    await phone.waitForTimeout(150);
    if (shots) await phone.screenshot({ path: `${shots}/agent-threads-390.png` });
    await phoneRail.getByRole("option").nth(1).click();
    const phoneThread = phone.getByRole("region", { name: "Moss" });
    await phoneThread.getByRole("button", { name: "Approve" }).waitFor();
    assert.equal(await header.isVisible(), false);
    assert.equal(await phone.evaluate(() => document.documentElement.scrollWidth), 390);
    await phone.waitForTimeout(150);
    if (shots) await phone.screenshot({ path: `${shots}/agent-thread-390.png` });
    const phoneLine = phoneThread.locator(".agent-chat-view-line", {
      hasText: "Mark H2 supported",
    });
    await phoneLine.locator(".agent-chat-view-text").tap();
    assert.equal(await phoneLine.getAttribute("data-time-shown"), "");
    await phone.waitForTimeout(200);
    if (shots) await phone.screenshot({ path: `${shots}/agent-thread-time-390.png` });
    assert.equal(await phone.evaluate(() => document.documentElement.scrollWidth), 390);
    const composer = await phoneThread.locator(".chat-composer").boundingBox();
    assert.ok(composer.x >= 0 && composer.x + composer.width <= 390);
    await phoneThread.getByRole("button", { name: "Threads" }).click();
    await phoneRail.waitFor();
    await phone.close();
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("inside a project, Agents opens the member's thread with the team list one press away", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "error",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, []);
    await page.route("**/api/projects/*/chat-display", (route) =>
      route.fulfill({
        contentType: "application/json",
        body: JSON.stringify({
          archived: ["Kernel profile for block size 64"],
          titles: {},
          pinned: [],
        }),
      }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/agentThreads.html?view=project`,
    );
    const thread = page.getByRole("region", { name: "Moss" });
    await thread.getByRole("button", { name: "Approve" }).waitFor();
    const list = page.getByRole("complementary", { name: "Project conversations" });
    assert.equal(await list.isHidden(), true);
    await page.waitForTimeout(150);
    if (shots) await page.screenshot({ path: `${shots}/project-agents-1440.png` });
    const expand = page.getByRole("button", { name: "Expand conversation list" });
    const folded = Number(await expand.locator(".team-count").textContent());
    await expand.click();
    const options = list.getByRole("option");
    assert.match(await options.first().getAttribute("aria-label"), /^Moss,/);
    assert.equal(await options.count(), 2);
    // The member's own row counts like every other listed row, folded or not.
    const all = list.locator('.agent-list-filters [data-filter="all"] span');
    assert.equal(Number(await all.textContent()), 2);
    assert.equal(folded, 2);
    await page.waitForTimeout(150);
    if (shots) await page.screenshot({ path: `${shots}/project-agents-team-list-1440.png` });
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("a failed thread-list read retries at the same watermark", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "error",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    await mockApi(page, []);
    let failed = false;
    // The watermark never moves; only the first list read fails.
    await page.route("**/api/agent-threads", (route) => {
      if (failed) return route.fallback();
      failed = true;
      return route.fulfill({ status: 503, contentType: "application/json", body: "{}" });
    });
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/agentThreads.html#/agent`,
    );
    await page.getByRole("listbox", { name: "Threads" }).getByRole("option").first().waitFor();
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("a send, a read mark and history reads stay with the thread they belong to", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "error",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const writes = [];
    await mockApi(page, writes);
    // Routes added later answer first: a held Space send, a slow Moss transcript,
    // and a history turn whose read always fails.
    let failSend;
    const sendHeld = new Promise((resolve) => (failSend = resolve));
    await page.route("**/api/agent-threads/space/turns", async (route) => {
      await sendHeld;
      await route.fulfill({ status: 500, contentType: "application/json", body: "{}" });
    });
    await page.route("**/api/agent-threads/moss/transcript?*", async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 400));
      await route.fallback();
    });
    let historyReads = 0;
    await page.route("**/api/agent-threads/moss/tasks/op-check", async (route) => {
      historyReads += 1;
      await route.fulfill({ status: 404, contentType: "application/json", body: "{}" });
    });
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/agentThreads.html#/agent`,
    );
    const space = page.getByRole("region", { name: "Pip" });
    await space.locator(".chat-progress").waitFor();
    await space.getByRole("textbox", { name: "Message" }).fill("Plan the sweep");
    await space.getByRole("button", { name: "Send", exact: true }).click();

    // Switch while the Space send is in flight, then let it fail.
    await page.getByRole("listbox", { name: "Threads" }).getByRole("option").nth(1).click();
    const moss = page.getByRole("region", { name: "Moss" });
    const mossRead = page.waitForRequest(
      (request) => new URL(request.url()).pathname === "/api/agent-threads/moss/read",
    );
    failSend();
    await moss.getByRole("button", { name: "Approve" }).waitFor();
    await mossRead;
    await page.waitForTimeout(300);
    assert.equal(await moss.getByRole("button", { name: "Resend" }).count(), 0);
    await moss.getByRole("textbox", { name: "Message" }).fill("Next");
    assert.equal(await moss.getByRole("button", { name: "Send", exact: true }).isEnabled(), true);
    assert.equal(
      await moss.locator(".agent-chat-view-line").getByText("Plan the sweep").count(),
      0,
    );

    // Moss is marked read through the finish of the turn its transcript shows.
    const reads = writes.filter((write) => write.path.endsWith("/read"));
    const mossFinished = threads[1].last_finished_at;
    assert.deepEqual(reads, [
      {
        method: "POST",
        path: "/api/agent-threads/moss/read",
        body: { read_through: mossFinished },
      },
    ]);

    // A failing history read is retried with the transcript, not in a tight loop.
    await page.waitForTimeout(1500);
    assert.ok(historyReads >= 1 && historyReads <= 4, `history reads: ${historyReads}`);

    // An upload that finishes after switching threads stays owned by its old route.
    let releaseUpload;
    const uploadHeld = new Promise((resolve) => (releaseUpload = resolve));
    await page.route("**/api/agent-threads/moss/attachments?*", async (route) => {
      await uploadHeld;
      await route.fulfill({
        json: {
          attachment_set_id: "old-set",
          attachment: {
            attachment_id: "old-file",
            name: "old.txt",
            media_type: "text/plain",
            size: 3,
            expires_at: new Date(now + 86400_000).toISOString(),
          },
        },
      });
    });
    await moss.locator('input[type="file"]').setInputFiles({
      name: "old.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("old"),
    });
    await moss.locator(".chat-attachment-chip.preparing").waitFor();

    // Back in the Space thread, its failed send waits there with Resend.
    await page.getByRole("listbox", { name: "Threads" }).getByRole("option").first().click();
    await space.getByRole("button", { name: "Resend" }).waitFor();
    const cleaned = page.waitForRequest(
      (request) =>
        request.method() === "DELETE" &&
        new URL(request.url()).pathname === "/api/agent-threads/moss/attachments/old-file",
    );
    releaseUpload();
    await cleaned;
    assert.equal(await space.locator(".chat-attachment-chip").count(), 0);
    // The failed line stays in its thread, and the composer keeps a copy.
    assert.equal(
      await space.locator(".agent-chat-view-line.unsent").getByText("Plan the sweep").count(),
      1,
    );
    assert.equal(
      await space.getByRole("textbox", { name: "Message" }).inputValue(),
      "Plan the sweep",
    );
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("a sent turn stays live when an older reload answers late", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "error",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, []);
    // The load's read of the previous turn is held until after the send. The
    // project transcript gains the new turn only when it settles.
    let release;
    const held = new Promise((resolve) => (release = resolve));
    await page.route("**/api/agent-threads/moss/tasks/op-moss", async (route) => {
      await held;
      await route.fallback();
    });
    const running = {
      ...settled("op-new"),
      active: true,
      settled: false,
      status_message: "Running",
    };
    await page.route("**/api/agent-threads/moss/turns", (route) =>
      route.fulfill({ status: 202, json: running }),
    );
    await page.route("**/api/agent-threads/moss/tasks/op-new", (route) =>
      route.fulfill({ json: running }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/agentThreads.html#/agent/moss`,
    );
    const moss = page.getByRole("region", { name: "Moss" });
    await moss.getByRole("textbox", { name: "Message" }).fill("Start the 128k run");
    await moss.getByRole("button", { name: "Send", exact: true }).click();
    const live = moss.locator(".agent-turn-live");
    await live.waitFor();
    release();
    await page.waitForTimeout(500);
    assert.equal(await live.count(), 1);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("a sent message stays on screen until its own turn line replaces it", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "error",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, []);
    const running = { ...settled("op-new"), active: true, settled: false, finished: false };
    await page.route("**/api/agent-threads/moss/turns", (route) =>
      route.fulfill({ status: 202, json: { operation_id: "op-new" } }),
    );
    await page.route("**/api/agent-threads/moss/tasks/op-new", (route) =>
      route.fulfill({ json: running }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/agentThreads.html#/agent/moss`,
    );
    const moss = page.getByRole("region", { name: "Moss" });
    await moss.getByRole("textbox", { name: "Message" }).fill("Start the 128k run");
    await page.evaluate(() => {
      window.bubbleFrames = [];
      const started = performance.now();
      const sample = () => {
        window.bubbleFrames.push(
          [...document.querySelectorAll(".agent-chat-view-line.human")].some((line) =>
            line.textContent.includes("Start the 128k run"),
          ),
        );
        if (performance.now() - started < 2500) requestAnimationFrame(sample);
      };
      requestAnimationFrame(sample);
    });
    await moss.getByRole("button", { name: "Send", exact: true }).click();
    await page.waitForTimeout(2700);
    const frames = await page.evaluate(() => window.bubbleFrames);
    const first = frames.indexOf(true);
    assert.ok(first >= 0);
    assert.deepEqual(
      frames.slice(first).filter((shown) => !shown),
      [],
    );
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("thread windows share artifact rendering, comments, uploads, and in-place card outcomes", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "error",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const writes = [];
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, writes);
    const artifact = {
      artifact_id: "report",
      name: "report.html",
      media_type: "text/html",
      view: "html",
      size_bytes: 42,
      available: true,
      unavailable_reason: null,
      can_open: true,
      can_download: true,
      can_keep: true,
      can_discuss: true,
    };
    let approved = false;
    const windowTranscript = (space) => {
      const op = space ? "op-space" : "op-moss";
      const messages = [
        message("request", "user", "Inspect the report", op, {
          timestamp: ago(10),
          source: space ? "handoff" : "voice",
        }),
        message(
          "answer",
          "assistant",
          `The result is ready.\n\n![Report](/workspace/.research/turns/${op}/artifacts/report.html)`,
          op,
          { timestamp: ago(1) },
        ),
      ];
      if (!space && approved)
        messages.push(
          message("card-delivery", "user", "Approved the proposed action", "op-followup", {
            timestamp: ago(0),
            question_id: "q1",
          }),
        );
      return transcript(space ? "space" : "moss", messages);
    };
    await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
      route.fulfill({ json: windowTranscript(false) }),
    );
    await page.route("**/api/agent-threads/space/transcript?*", (route) =>
      route.fulfill({ json: windowTranscript(true) }),
    );
    await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
      route.fulfill({
        json: [
          {
            ...card,
            ...(approved
              ? { state: "answered", answer: "approved", card: { ...card.card, state: "approved" } }
              : {}),
          },
        ],
      }),
    );
    await page.route("**/api/approval-cards/q1", (route) => {
      approved = true;
      writes.push({ path: "/api/approval-cards/q1", body: route.request().postDataJSON() });
      return route.fulfill({ json: { outcome: "approved" } });
    });
    await page.route(/\/api\/agent-threads\/(?:moss|space)\/tasks\/op-(?:moss|space)$/, (route) => {
      const op = new URL(route.request().url()).pathname.split("/").at(-1);
      return route.fulfill({ json: { ...settled(op), result: { artifacts: [artifact] } } });
    });
    await page.route("**/api/projects/p1/artifacts/report/state", (route) =>
      route.fulfill({
        json: {
          artifact_id: "report",
          current_version: "one",
          version_number: 1,
          versions: [{ version_id: "one", created_at: "2026-12-01T00:00:00Z" }],
          can_comment: true,
          can_keep: true,
          viewer_url: "/api/projects/p1/tasks/op-moss/artifacts/report/viewer",
        },
      }),
    );
    await page.route("**/api/agent-threads/space/artifacts/report/state", (route) =>
      route.fulfill({
        json: {
          current_version: "one",
          version_number: 1,
          can_comment: true,
          can_keep: false,
          fresh_session_required: false,
          live: null,
          editing_operation_id: null,
          viewer_url:
            "/api/agent-threads/space/tasks/op-space/artifacts/report/viewer?version_id=one",
        },
      }),
    );
    await page.route(/\/artifacts\/report\/viewer(?:\?.*)?$/, (route) =>
      route.fulfill({ contentType: "text/html", body: "<p>Rendered report</p>" }),
    );
    await page.route(/\/attachments(?:\?.*)?$/, (route) => {
      writes.push({
        path: new URL(route.request().url()).pathname,
        body: route.request().postData(),
      });
      return route.fulfill({
        json: {
          attachment_set_id: "set-1",
          attachment: {
            attachment_id: "file-1",
            name: "notes.txt",
            media_type: "text/plain",
            size: 5,
            expires_at: new Date(now + 86400_000).toISOString(),
          },
        },
      });
    });
    let admitProjectSend;
    let sawProjectSend;
    const projectSendHeld = new Promise((resolve) => (admitProjectSend = resolve));
    const projectSendStarted = new Promise((resolve) => (sawProjectSend = resolve));
    await page.route("**/api/agent-threads/moss/turns", async (route) => {
      writes.push({
        path: "/api/agent-threads/moss/turns",
        body: route.request().postDataJSON(),
      });
      sawProjectSend();
      await projectSendHeld;
      return route.fulfill({ json: { operation_id: "op-new" } });
    });
    const base = `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/agentThreads.html`;
    await page.goto(`${base}#/agent/moss`);
    const project = page.getByRole("region", { name: "Moss" });
    const projectFrame = project.locator(".chat-inline-artifact-frame");
    await projectFrame.waitFor();
    assert.equal(
      await project.locator('.chat-human-message [aria-label="Said by voice"]').count(),
      1,
    );
    assert.match(
      await projectFrame.getAttribute("src"),
      /\/api\/projects\/p1\/tasks\/op-moss\/artifacts\/report\/viewer/,
    );
    assert.equal(await project.locator(".agent-chat-view-lines .approval-card").count(), 1);
    await project.getByRole("button", { name: "Approve", exact: true }).click();
    await project.locator(".approval-card[data-state='approved']").waitFor();
    assert.equal(await project.locator(".agent-chat-view-line.human").count(), 1);
    assert.equal(
      await project.getByText("Approved the proposed action", { exact: true }).count(),
      0,
    );
    const commentOn = async (region, text) => {
      await region.locator(".chat-annotatable-answer").first().waitFor();
      await region.evaluate((element) => {
        const answer = element.querySelector(".chat-annotatable-answer");
        const walker = document.createTreeWalker(answer, NodeFilter.SHOW_TEXT);
        const node = walker.nextNode();
        const range = document.createRange();
        range.setStart(node, 0);
        range.setEnd(node, Math.min(node.length, 12));
        getSelection().removeAllRanges();
        getSelection().addRange(range);
      });
      await page.locator(".chat-selection-comment").click();
      const field = page.getByRole("textbox", { name: "Comment", exact: true });
      await field.fill(text);
      await page
        .getByRole("dialog", { name: "Comment" })
        .getByRole("button", { name: "Comment", exact: true })
        .click();
      await region.locator(".chat-annotation-count").waitFor();
    };
    await commentOn(project, "Show the comparison");
    await project
      .locator('input[type="file"]')
      .setInputFiles({ name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("notes") });
    await project.locator(".chat-attachment-chip.ready").waitFor();
    await project.getByRole("textbox", { name: "Message" }).fill("Continue");
    await project.getByRole("button", { name: "Send", exact: true }).click();
    await projectSendStarted;
    await page.evaluate(() => {
      location.hash = "#/agent/space";
    });
    const space = page.getByRole("region", { name: "Pip" });
    await commentOn(space, "Keep the Space comparison");
    admitProjectSend();
    await page.waitForFunction(
      () => !localStorage.getItem("rcp:member-draft:alex:agent-window:p1:moss"),
    );
    assert.equal(await space.getByRole("button", { name: "1 comment" }).count(), 1);
    const sent = writes.find((write) => write.path === "/api/agent-threads/moss/turns");
    assert.deepEqual(sent.body.comment_thread_ids, ["comment-1"]);
    assert.equal(sent.body.attachment_set_id, "set-1");
    assert.equal(typeof sent.body.attachment_client_id, "string");
    assert.ok(writes.some((write) => write.path === "/api/agent-threads/moss/attachments"));
    const spaceFrame = space.locator(".chat-inline-artifact-frame");
    await spaceFrame.waitFor();
    assert.equal(
      await space
        .locator('.chat-human-message [aria-label="Handed over from your Space thread"]')
        .count(),
      1,
    );
    assert.match(
      await spaceFrame.getAttribute("src"),
      /\/api\/agent-threads\/space\/tasks\/op-space\/artifacts\/report\/viewer/,
    );
    await space.locator(".chat-inline-artifact").getByRole("button", { name: "Expand" }).click();
    const viewer = page.locator(".artifact-viewer iframe");
    await viewer.waitFor();
    assert.match(
      await viewer.getAttribute("src"),
      /\/api\/agent-threads\/space\/tasks\/op-space\/artifacts\/report\/viewer/,
    );
    assert.equal(page.context().pages().length, 1);
    await page.getByRole("button", { name: "Close viewer", exact: true }).click();

    assert.equal(await space.locator('[data-artifact-action="keep"]').count(), 0);
    await space
      .locator('input[type="file"]')
      .setInputFiles({ name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("notes") });
    await space.locator(".chat-attachment-chip.ready").waitFor();
    assert.ok(writes.some((write) => write.path === "/api/agent-threads/space/attachments"));
    await space.getByRole("textbox", { name: "Message" }).fill("Read this file");
    await answered(page, "agent-threads/space/turns", () =>
      space.getByRole("button", { name: "Send", exact: true }).click(),
    );
    await page.waitForFunction(
      () => document.querySelector('textarea[aria-label="Message"]').value === "",
    );
    const spaceSent = writes.find((write) => write.path === "/api/agent-threads/space/turns");
    assert.deepEqual(spaceSent.body.comment_thread_ids, ["comment-2"]);
    assert.equal(spaceSent.body.attachment_set_id, "set-1");
    assert.equal(typeof spaceSent.body.attachment_client_id, "string");
    assert.equal("artifact_context" in spaceSent.body, false);
    assert.equal("references" in spaceSent.body, false);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("a sentence comment beside a table anchors in its own paragraph and the sent bubble shows only the member's words", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "error",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const writes = [];
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, writes);
    const sentence = "not yet ready";
    const reply = [
      "Yes. This is CI for experiments, not a release process.",
      "| Experiments | Verified | Still outstanding |\n| --- | --- | --- |\n| M01–M02 | PEAR/base | Both LIBERO not yet ready |",
      `The full matrix is ${sentence}, so two rows wait on the cluster.`,
    ].join("\n\n");
    const sentComments = {
      message: "Please check",
      quotes: [{ kind: "text", quote: sentence, comment: "Which rows?" }],
    };
    let sent = false;
    let admit;
    const admitted = new Promise((resolve) => (admit = resolve));
    await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
      route.fulfill({
        json: transcript("moss", [
          message("request", "user", "Is this CI?", "op-moss", { timestamp: ago(10) }),
          message("answer", "assistant", reply, "op-moss", { timestamp: ago(9) }),
          ...(sent
            ? [
                message(
                  "sent",
                  "user",
                  `Please check\n\nQuote: ${sentence}\nBefore: The full matrix is\nAlex: Which rows?`,
                  "op-new",
                  { timestamp: ago(0), sent_comments: sentComments },
                ),
              ]
            : []),
        ]),
      }),
    );
    await page.route("**/api/agent-threads/moss/turns", async (route) => {
      await admitted;
      sent = true;
      return route.fulfill({ status: 202, json: { operation_id: "op-new" } });
    });
    await page.route("**/api/agent-threads/moss/tasks/op-new", (route) =>
      route.fulfill({ json: settled("op-new") }),
    );
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/agentThreads.html#/agent/moss`,
    );
    const moss = page.getByRole("region", { name: "Moss" });
    await moss.locator(".chat-annotatable-answer table").waitFor();
    await moss.evaluate((element, quote) => {
      const answer = element.querySelector(".chat-annotatable-answer");
      const walker = document.createTreeWalker(answer, NodeFilter.SHOW_TEXT);
      let last = null;
      for (let node = walker.nextNode(); node; node = walker.nextNode())
        if (node.data.includes(quote)) last = node;
      const at = last.data.indexOf(quote);
      const range = document.createRange();
      range.setStart(last, at);
      range.setEnd(last, at + quote.length);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
    }, sentence);
    await page.locator(".chat-selection-comment").click();
    await page.getByRole("textbox", { name: "Comment", exact: true }).fill("Which rows?");
    await page
      .getByRole("dialog", { name: "Comment" })
      .getByRole("button", { name: "Comment", exact: true })
      .click();
    const created = writes.find(
      (write) =>
        write.method === "POST" && write.path === "/api/agent-threads/moss/comment-threads",
    );
    assert.equal(created.body.anchor.text, sentence);
    assert.ok(created.body.anchor.surrounding_text.includes("The full matrix is not yet ready"));
    for (const elsewhere of ["CI for experiments", "Verified", "PEAR/base", "Both LIBERO"])
      assert.ok(!created.body.anchor.surrounding_text.includes(elsewhere), elsewhere);

    await moss.getByRole("textbox", { name: "Message" }).fill("Please check");
    await moss.getByRole("button", { name: "Send", exact: true }).click();
    const bubble = moss.locator(".chat-human-message").filter({ hasText: "Please check" });
    await bubble.locator("blockquote").waitFor();
    const pending = await bubble.innerText();
    const reread = page.waitForResponse(
      (response) =>
        sent && new URL(response.url()).pathname === "/api/agent-threads/moss/transcript",
    );
    admit();
    await reread;
    const shown = await bubble.innerText();
    assert.equal(pending, shown);
    for (const label of ["Quote:", "Before:", "After:", "Alex:"])
      assert.ok(!shown.includes(label), label);
    assert.equal(await bubble.locator("blockquote").innerText(), sentence);
    assert.ok(shown.includes("Which rows?"));
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("Pip refreshes an inline artifact version and docks a comment drawn on its displayed version", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const writes = [];
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, writes);
    const artifact = {
      artifact_id: "report",
      name: "report.html",
      media_type: "text/html",
      view: "html",
      size_bytes: 42,
      available: true,
      unavailable_reason: null,
      can_open: true,
      can_download: true,
      can_keep: false,
      can_discuss: true,
    };
    await page.route("**/api/agent-threads/space/transcript?*", (route) =>
      route.fulfill({
        json: transcript("space", [
          message("request", "user", "Inspect the report", "op-space", { timestamp: ago(2) }),
          message(
            "answer",
            "assistant",
            "Ready.\n\n![Report](/workspace/.research/turns/op-space/artifacts/report.html)",
            "op-space",
            { timestamp: ago(1) },
          ),
        ]),
      }),
    );
    await page.route("**/api/agent-threads/space/tasks/op-space", (route) =>
      route.fulfill({ json: { ...settled("op-space"), result: { artifacts: [artifact] } } }),
    );
    let version = 1;
    let refusing = true;
    let refusals = 0;
    let releaseState;
    const stateHeld = new Promise((resolve) => (releaseState = resolve));
    page.on("close", () => releaseState());
    await page.route("**/api/agent-threads/space/artifacts/report/state", async (route) => {
      await stateHeld;
      if (refusing) {
        refusals += 1;
        return route.fulfill({ status: 503, json: { detail: "Preview unavailable" } });
      }
      return route.fulfill({
        json: {
          current_version: `v${version}`,
          version_number: version,
          can_comment: true,
          can_keep: false,
          fresh_session_required: false,
          live: null,
          editing_operation_id: null,
          viewer_url: `/api/agent-threads/space/tasks/op-space/artifacts/report/viewer?version_id=v${version}`,
        },
      });
    });
    await page.route(/\/artifacts\/report\/viewer(?:\?.*)?$/, (route) =>
      route.fulfill({ contentType: "text/html", body: "<p>Rendered report</p>" }),
    );
    const stateRequested = page.waitForRequest("**/api/agent-threads/space/artifacts/report/state");
    await page.goto(`${base}?wire#/agent/space`);
    await stateRequested;
    const space = page.getByRole("region", { name: "Pip" });
    assert.equal(await space.locator(".chat-inline-artifact-frame").count(), 0);
    releaseState();
    const retry = space.getByRole("button", { name: "Retry artifact", exact: true });
    await retry.waitFor();
    assert.equal(await space.locator(".chat-inline-artifact-frame").count(), 0);
    refusing = false;
    await retry.click();
    const embed = space.locator(".chat-inline-artifact");
    await embed.getByRole("button", { name: "Comment on a part" }).click();
    assert.equal(
      await embed.getByRole("button", { name: "Done commenting" }).getAttribute("aria-pressed"),
      "true",
    );
    const frame = embed.locator(".chat-inline-artifact-frame");
    assert.match(await frame.getAttribute("src"), /\/viewer\?version_id=v1&presentation=inline/);
    await page.waitForFunction(
      () =>
        document.querySelector(".chat-inline-artifact-frame")?.contentDocument?.body
          ?.textContent === "Rendered report",
    );
    await frame.evaluate((element) => (element.dataset.seen = "v1"));
    const originalHeight = (await frame.boundingBox()).height;
    version = 2;
    await moveWatermark(page);
    await embed.locator("em", { hasText: "v2" }).waitFor();
    assert.match(await frame.getAttribute("src"), /\/viewer\?version_id=v2&presentation=inline/);
    assert.equal(await frame.getAttribute("data-seen"), null);
    assert.equal((await frame.boundingBox()).height, originalHeight);
    await frame.evaluate((element) => (element.dataset.seen = "retained-v2"));
    const sameVersion = page.waitForResponse((response) =>
      response.url().endsWith("/space/artifacts/report/state"),
    );
    await moveWatermark(page);
    await sameVersion;
    assert.equal(await frame.getAttribute("data-seen"), "retained-v2");
    if (shots) await page.screenshot({ path: `${shots}/space-artifact-inline-v2-390.png` });
    const edge = () => embed.evaluate((element) => getComputedStyle(element).boxShadow);
    const trouble = embed.getByRole("button", {
      name: "Couldn't refresh this artifact. Retry",
      exact: true,
    });
    refusing = true;
    refusals = 0;
    const refused = page.waitForResponse((response) =>
      response.url().endsWith("/space/artifacts/report/state"),
    );
    await moveWatermark(page);
    await refused;
    await page.waitForTimeout(100);
    assert.equal(await edge(), "none");
    assert.equal(await trouble.count(), 0);
    await trouble.waitFor();
    assert.ok(refusals >= 3);
    assert.equal(await edge(), "none");
    assert.match(await trouble.getAttribute("title"), /Preview unavailable/);
    assert.equal(await frame.getAttribute("data-seen"), "retained-v2");
    if (shots) await page.screenshot({ path: `${shots}/space-artifact-refresh-trouble-390.png` });
    refusing = false;
    await trouble.click();
    await trouble.waitFor({ state: "detached" });
    assert.equal(await frame.getAttribute("data-seen"), "retained-v2");
    await page.frame({ url: /\/artifacts\/report\/viewer/ }).evaluate(() =>
      parent.postMessage(
        {
          type: "rcp-artifact-selection",
          version: 1,
          selection: { kind: "text", text: "Rendered report", surrounding_text: "" },
          description: "",
        },
        location.origin,
      ),
    );
    const comment = page.getByRole("textbox", { name: "Comment", exact: true });
    await comment.fill("Tighten this");
    await page
      .getByRole("dialog", { name: "Comment" })
      .getByRole("button", { name: "Comment", exact: true })
      .click();
    await space.locator(".chat-annotation-count").waitFor();
    await space.getByRole("textbox", { name: "Message" }).fill("Revise it");
    await answered(page, "agent-threads/space/turns", () =>
      space.getByRole("button", { name: "Send", exact: true }).click(),
    );
    await page.waitForFunction(
      () => document.querySelector('textarea[aria-label="Message"]').value === "",
    );
    const sent = writes.find((write) => write.path === "/api/agent-threads/space/turns");
    assert.deepEqual(sent.body.comment_thread_ids, ["comment-1"]);
    const saved = writes.find(
      (write) =>
        write.path === "/api/agent-threads/space/comment-threads" && write.method === "POST",
    );
    assert.deepEqual(saved.body.target, { kind: "artifact", id: "report" });
    assert.equal(saved.body.drawn_version, "v2");
    assert.equal(saved.body.text, "Tighten this");
    const beats = writes.filter((write) => write.path === "/api/resource-watermarks");
    assert.ok(beats.length > 0);
    assert.ok(beats.every((beat) => beat.body.open.every((project) => project.project_id !== "")));
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    assert.deepEqual(errors, []);
  });
});

/** One served fixture per test; `run` gets the browser and the fixture's base URL. */
const codexReadiness = {
  ...readiness,
  provider: "codex",
  label: "Codex",
  binary_path: "/bin/codex",
  models: [{ id: "gpt-6.1-sol", label: "gpt-6.1-sol", reasoning: ["low", "medium"] }],
};

test("Space and project threads pick their agent from the header's agent chip", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      const writes = [];
      await mockApi(page, writes);
      await page.route("**/api/space/machines", (route) =>
        route.fulfill({
          json: {
            machines: [
              {
                machine_id: "local",
                host: "",
                provider_readiness: { claude: readiness, codex: codexReadiness },
              },
            ],
          },
        }),
      );
      for (const [hash, name] of [
        ["space", "Pip"],
        ["moss", "Moss"],
      ]) {
        await page.goto(`${base}#/agent/${hash}`);
        const thread = page.getByRole("region", { name });
        await thread.getByRole("textbox", { name: "Message" }).waitFor();
        // The picker lives in the header menu, shut until asked for.
        assert.equal(await thread.locator(".agent-config-chip").count(), 0);
        await thread.getByRole("button", { name: "Chat menu" }).click();
        const row = thread.getByRole("button", { name: /^Chat agent:/ });
        await row.waitFor();
        assert.equal(await row.getAttribute("aria-expanded"), "false");
        await row.click();
        assert.equal(await row.getAttribute("aria-expanded"), "true");
        const menu = thread.locator(".agent-config");
        assert.equal((await menu.locator("select").count()) >= 2, true);
        await page.waitForTimeout(200);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
        if (shots) await page.screenshot({ path: `${shots}/menu-picker-${hash}-${width}.png` });
        if (hash === "space") {
          // A provider chosen here is stored on the thread, survives a reload, and
          // goes with the next turn.
          await answered(page, "agent-threads/space/agent", () =>
            menu.locator("select").first().selectOption("codex"),
          );
          await page.waitForFunction(() =>
            /Codex/.test(document.querySelector(".agent-config-chip")?.textContent ?? ""),
          );
          assert.equal(
            writes.find((write) => write.path === "/api/agent-threads/space/agent").body.provider,
            "codex",
          );
          await page.reload();
          await thread.getByRole("textbox", { name: "Message" }).waitFor();
          await thread.getByRole("button", { name: "Chat menu" }).click();
          await row.waitFor();
          assert.match(await row.textContent(), /Codex/);
          await page.keyboard.press("Escape");
          await thread.getByRole("textbox", { name: "Message" }).fill("Plan the sweep");
          await answered(page, "agent-threads/space/turns", () =>
            thread.getByRole("button", { name: "Send", exact: true }).click(),
          );
          await page.waitForFunction(
            () => document.querySelector('textarea[aria-label="Message"]').value === "",
          );
          const turn = writes.find((write) => write.path === "/api/agent-threads/space/turns");
          assert.equal(turn.body.provider, "codex");
        } else {
          // Unpicked, the next turn names exactly what the row shows: the Settings default.
          assert.match(await row.textContent(), /Claude · opus · high/);
          await row.click();
          await thread.getByRole("textbox", { name: "Message" }).fill("Next");
          await answered(page, "agent-threads/moss/turns", () =>
            thread.getByRole("button", { name: "Send", exact: true }).click(),
          );
          await page.waitForFunction(() =>
            document.querySelector(".chat-send-button:not(:has(.spin))"),
          );
          const turn = writes.find((write) => write.path === "/api/agent-threads/moss/turns");
          assert.deepEqual(
            [turn.body.provider, turn.body.model, turn.body.reasoning],
            ["claude", "opus", "high"],
          );
        }
        assert.equal(await thread.locator(".agent-config").count(), 0);
      }
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("/ in either thread window offers the official skills and sends the chosen one", async () => {
  await withFixture(async (browser, base) => {
    for (const [url, name, path] of [
      [`${base}#/agent/space`, "Pip", "/api/agent-threads/space/turns"],
      [`${base}?view=project`, "Moss", "/api/agent-threads/moss/turns"],
    ]) {
      const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      await page.goto(url);
      const box = page.getByRole("region", { name }).getByRole("textbox", { name: "Message" });
      await box.waitFor();
      await box.fill("Check it /");
      const list = page.getByRole("listbox", { name: "Select a skill or workflow" });
      await list.getByRole("option").first().waitFor();
      assert.deepEqual(await list.getByRole("option").allTextContents(), [
        "Graph auditCheck the graph",
      ]);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
      if (shots) await page.screenshot({ path: `${shots}/skills-${name}-390.png` });
      await box.press("Enter");
      assert.equal(await list.count(), 0);
      assert.match(await box.inputValue(), /^Check it \S*graph-audit\S* $/);
      const posted = page.waitForRequest(
        (request) => request.method() === "POST" && new URL(request.url()).pathname === path,
      );
      await box.press("Enter");
      const sent = JSON.parse((await posted).postData());
      assert.deepEqual(sent.invoked_skill_ids, ["graph-audit"]);
      assert.deepEqual(sent.invoked_workflow_ids, []);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("a / typed before the skills arrive opens the menu once they do", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    await mockApi(page, []);
    const skills = Promise.withResolvers();
    await page.route("**/api/skills", async (route) => {
      await skills.promise;
      return route.fallback();
    });
    await page.goto(`${base}#/agent/space`);
    const box = page.getByRole("region", { name: "Pip" }).getByRole("textbox", { name: "Message" });
    await box.waitFor();
    await box.fill("Check it /");
    skills.resolve();
    const list = page.getByRole("listbox", { name: "Select a skill or workflow" });
    await list.getByRole("option").first().waitFor();
    assert.equal(await list.getByRole("option").count(), 1);
    await page.close();
  });
});

test("a failed turn shows its error once, in the transcript column, with Retry", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      await mockApi(page, []);
      await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
        route.fulfill({
          json: transcript("moss", [message("f1", "user", "Run the 64k sweep", "op-fail")]),
        }),
      );
      await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
        route.fulfill({ json: [] }),
      );
      await page.route("**/api/agent-threads/moss/tasks/op-fail", (route) =>
        route.fulfill({
          json: {
            ...settled("op-fail"),
            created_at: ago(29),
            failed: true,
            can_retry: true,
            error: "The provider exited before answering.",
            status_message: "The provider exited before answering.",
          },
        }),
      );
      await page.goto(`${base}#/agent/moss`);
      const thread = page.getByRole("region", { name: "Moss" });
      const failure = thread.locator(".chat-task-inline.failed");
      await failure.waitFor();
      assert.equal(await thread.getByText("The provider exited before answering.").count(), 1);
      assert.equal(await thread.locator(".agent-chat-view-line.error").count(), 0);
      const retry = failure.getByRole("button", { name: "Retry" });
      assert.equal(await thread.getByRole("button", { name: "Retry" }).count(), 1);
      const column = async () => {
        const human = await thread.locator(".agent-chat-view-line.human").boundingBox();
        const error = await failure.boundingBox();
        return { human, error };
      };
      const sameColumn = ({ human, error }) =>
        Math.abs(human.x - error.x) < 1 && Math.abs(human.width - error.width) < 1;
      assert.ok(sameColumn(await column()), "the error sits in the message column");
      await page.waitForTimeout(150);
      if (shots) await page.screenshot({ path: `${shots}/failed-turn-${width}.png` });
      if (width > 560) {
        await page.getByRole("button", { name: "Collapse agent list" }).click();
        await page.waitForTimeout(250);
        assert.ok(sameColumn(await column()), "folding keeps the error in the column");
        if (shots) await page.screenshot({ path: `${shots}/failed-turn-folded-${width}.png` });
        await page.getByRole("button", { name: "Expand agent list" }).click();
      }
      const retried = page.waitForRequest(
        (request) =>
          request.method() === "POST" &&
          new URL(request.url()).pathname === "/api/agent-threads/moss/tasks/op-fail/retry",
      );
      await retry.click();
      await retried;
      await page.close();
    }
  });
});

test("Retry and Resume swap the banner for the starting turn at the click, before the server answers", async () => {
  await withFixture(async (browser, base) => {
    for (const [action, width] of [
      ["Retry", 1280],
      ["Resume", 390],
    ]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      const verb = action.toLowerCase();
      const stopped = {
        ...settled("op-stop"),
        created_at: ago(29),
        ...(action === "Retry"
          ? { failed: true, can_retry: true, error: "The model was refused." }
          : { settled: false, paused: true, can_resume: true }),
        status_message: "The model was refused.",
      };
      const next = {
        ...settled("op-next"),
        parent_operation_id: "op-stop",
        active: true,
        settled: false,
        finished: false,
        can_pause: true,
        status_message: "Preparing agent task.",
      };
      await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
        route.fulfill({
          json: transcript("moss", [message("f1", "user", "Run the 64k sweep", "op-stop")]),
        }),
      );
      await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
        route.fulfill({ json: [] }),
      );
      await page.route("**/api/agent-threads/moss/tasks/op-stop", (route) =>
        route.fulfill({ json: stopped }),
      );
      await page.route("**/api/agent-threads/moss/tasks/op-next", (route) =>
        route.fulfill({ json: next }),
      );
      const requestIds = [];
      let answer;
      await page.route(`**/api/agent-threads/moss/tasks/op-stop/${verb}`, async (route) => {
        requestIds.push(route.request().headers()["idempotency-key"]);
        const attempt = requestIds.length;
        await new Promise((resolve) => (answer = resolve));
        if (attempt === 1) await route.fulfill({ status: 503, json: { detail: "Host is away" } });
        else if (attempt === 2)
          await route.fulfill({ status: 409, json: { detail: "Pick another model" } });
        else await route.fulfill({ status: 202, json: next });
      });
      await page.goto(`${base}#/agent/moss`);
      const thread = page.getByRole("region", { name: "Moss" });
      const banner = thread.locator(".chat-task-inline.paused");
      const button = banner.getByRole("button", { name: action });
      const live = thread.locator(".agent-turn-live");
      const clickAndHold = async () => {
        await button.waitFor();
        await button.evaluate((element) => {
          element.click();
          element.click();
        });
        await live.getByText("Starting turn").waitFor({ timeout: 1000 });
        assert.equal(await banner.count(), 0);
        assert.equal(await thread.getByText("The model was refused.").count(), 0);
      };
      for (const reason of ["Host is away", "Pick another model"]) {
        await clickAndHold();
        answer();
        await thread.getByText(reason).waitFor();
        await button.waitFor();
        assert.equal(await live.count(), 0);
      }
      await clickAndHold();
      if (shots) await page.screenshot({ path: `${shots}/${verb}-pending-${width}.png` });
      answer();
      await live.getByText("Preparing agent task.").waitFor({ timeout: 1000 });
      await live.getByRole("button", { name: "Stop" }).waitFor();
      await page.waitForTimeout(500);
      assert.equal(await banner.count(), 0);
      assert.equal(await live.count(), 1);
      assert.equal(requestIds.length, 3, "a second click starts nothing");
      assert.equal(requestIds[0], requestIds[1], "an unanswered request keeps its id");
      assert.notEqual(requestIds[1], requestIds[2]);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("a retried turn shows its message once, and a stopped one sits in the column", async () => {
  await withFixture(async (browser, base) => {
    for (const [width, fold, interrupted] of [
      [1280, true, false],
      [390, false, true],
    ]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      await mockApi(page, []);
      const stopped = interrupted
        ? { ...settled("op-retry-2"), can_resume: true, can_retry: true }
        : { ...settled("op-retry-2"), settled: false, paused: true, can_resume: true };
      const latest = { thread_id: "space", latest_operation_id: "op-retry-2" };
      await page.route("**/api/agent-threads", (route) =>
        route.fulfill({
          json: {
            threads: threads.map((item) =>
              item.thread_id === "space" ? { ...item, ...latest, agent: null } : item,
            ),
          },
        }),
      );
      await page.route("**/api/agent-threads/space/transcript?*", (route) =>
        route.fulfill({
          json: transcript("space", [message("r1", "user", "Say hi in one line", "op-first")]),
        }),
      );
      const tasks = {
        "op-first": { ...settled("op-first"), failed: true },
        "op-retry-1": { ...settled("op-retry-1"), failed: true, parent_operation_id: "op-first" },
        "op-retry-2": {
          ...stopped,
          parent_operation_id: "op-retry-1",
          request: { message: "Say hi in one line", trigger: "human" },
        },
      };
      await page.route("**/api/agent-threads/space/tasks/*", (route) =>
        route.fulfill({ json: tasks[new URL(route.request().url()).pathname.split("/").at(-1)] }),
      );
      await page.goto(`${base}#/agent/space`);
      const thread = page.getByRole("region", { name: "Pip" });
      const banner = thread.locator(".agent-chat-view-lines > .chat-task-inline.paused");
      await banner.waitFor();
      assert.equal(await banner.getByRole("button").count(), 1);
      assert.equal(await banner.getByRole("button", { name: "Resume" }).count(), 1);
      // The retry's own copy of the message goes once its lineage reaches the first attempt.
      await page.waitForFunction(
        () => document.querySelectorAll(".chat-dock .agent-chat-view-line.human").length === 1,
        undefined,
        { timeout: 5_000 },
      );
      if (fold) {
        await page.getByRole("button", { name: "Collapse agent list" }).click();
        await page.waitForTimeout(300);
      }
      const human = await thread.locator(".agent-chat-view-line.human").boundingBox();
      const box = await banner.boundingBox();
      const composer = await thread.locator(".chat-composer").boundingBox();
      for (const other of [box, composer])
        assert.ok(
          Math.abs(other.x - human.x) < 1 && Math.abs(other.width - human.width) < 1,
          "the stop and the composer share the message column",
        );
      assert.equal(await thread.locator(".agent-chat-view-line.human").count(), 1);
      await thread.getByRole("textbox", { name: "Message" }).fill("Another one");
      assert.ok(await thread.getByRole("button", { name: "Send" }).isEnabled());
      if (shots) await page.screenshot({ path: `${shots}/stopped-retry-${width}.png` });
      await page.close();
    }
  });
});

test("a waking watcher turn shows only its live row until it has text", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    await mockApi(page, []);
    const latest = { thread_id: "space", latest_operation_id: "op-wake" };
    await page.route("**/api/agent-threads", (route) =>
      route.fulfill({
        json: {
          threads: threads.map((item) =>
            item.thread_id === "space" ? { ...item, ...latest, agent: null } : item,
          ),
        },
      }),
    );
    await page.route("**/api/agent-threads/space/transcript?*", (route) =>
      route.fulfill({ json: transcript("space", []) }),
    );
    await page.route("**/api/agent-threads/space/tasks/op-wake", (route) =>
      route.fulfill({
        json: {
          ...settled("op-wake"),
          active: true,
          settled: false,
          finished: false,
          status_message: "Preparing agent task.",
          request: { message: "Watcher fired", trigger: "watcher" },
        },
      }),
    );
    await page.goto(`${base}#/agent/space`);
    const thread = page.getByRole("region", { name: "Pip" });
    await thread.locator(".agent-turn-live").waitFor();
    assert.equal(await thread.locator(".chat-turn-trigger.watcher").count(), 0);
    assert.equal(await thread.locator(".agent-chat-view-line.agent").count(), 1);
    await page.close();
  });
});

test("a streaming turn's text stays inside the composer's column", async () => {
  await withFixture(async (browser, base) => {
    const prose = [
      "The sweep finished and the loss curve flattened after warmup. ".repeat(40),
      "```\n" + "step=1200 loss=2.18 lr=3e-4 ".repeat(30) + "\n```",
    ].join("\n\n");
    const longCommand = `python train.py ${"--flag=value ".repeat(60)}`;
    const at = (second) => new Date(now - 60_000 + second * 1000).toISOString();
    for (const viewport of [
      { width: 2000, height: 1100 },
      { width: 390, height: 844 },
    ]) {
      const page = await browser.newPage({ viewport });
      await mockApi(page, []);
      await page.route("**/api/agent-threads/moss/tasks/op-moss", (route) =>
        route.fulfill({
          json: {
            ...settled("op-moss"),
            active: true,
            settled: false,
            finished: false,
            status_message: "Working",
            agent_status: {
              context_tokens: null,
              context_window: null,
              autocompact_tokens: null,
              compacting: false,
              compactions: [],
              subagents: [],
              messages: [{ text: prose, at: at(1) }],
            },
            events: [
              {
                event_id: 1,
                operation_id: "op-moss",
                created_at: at(2),
                level: "info",
                message: longCommand,
                event_kind: "command",
                command_id: "a",
                command_phase: "start",
              },
            ],
          },
        }),
      );
      await page.goto(`${base}?view=project`);
      const thread = page.getByRole("region", { name: "Moss" });
      const message = thread.locator(".chat-progress.live li.turn-message");
      await message.waitFor();
      const composer = await thread.locator(".chat-composer").boundingBox();
      for (const item of [message, thread.locator(".chat-progress.live li:not(.turn-message)")]) {
        const box = await item.boundingBox();
        assert.ok(
          box.x + box.width <= composer.x + composer.width + 1,
          `${viewport.width}px: right edge ${box.x + box.width} > composer ${composer.x + composer.width}`,
        );
      }
      const lines = thread.locator(".agent-chat-view-lines");
      assert.equal(
        ...(await lines.evaluate((scroller) => [scroller.scrollWidth, scroller.clientWidth])),
      );
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), viewport.width);
      if (shots) await page.screenshot({ path: `${shots}/streaming-${viewport.width}.png` });
      await page.close();
    }
  });
});

test("thread switches keep the last view, a failed load retries, and notices clear", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1280, height: 844 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const writes = [];
    await mockApi(page, writes);
    // The Space transcript's first read fails; the next is held until released.
    let spaceReads = 0;
    let releaseSpace = () => {};
    await page.route("**/api/agent-threads/space/transcript?*", async (route) => {
      spaceReads += 1;
      if (spaceReads === 1)
        return route.fulfill({ status: 503, contentType: "application/json", body: "{}" });
      if (spaceReads === 3) await new Promise((resolve) => (releaseSpace = resolve));
      return route.fallback();
    });
    await page.goto(`${base}#/agent/space`);
    const space = page.getByRole("region", { name: "Pip" });
    const loadError = space.locator(".agent-chat-view-line.error");
    await loadError.waitFor();
    await loadError.getByRole("button", { name: "Retry" }).click();
    await space.locator(".chat-progress").waitFor();
    assert.equal(await loadError.count(), 0);

    // Back from Moss, Pip's transcript shows at once while its reload is held.
    const rail = page.getByRole("listbox", { name: "Threads" });
    await rail.getByRole("option").nth(1).click();
    await page
      .getByRole("region", { name: "Moss" })
      .getByRole("button", { name: "Approve" })
      .waitFor();
    await rail.getByRole("option").first().click();
    await space.locator(".chat-progress").waitFor({ timeout: 300 });
    assert.equal(await space.locator(".agent-chat-view-lines > [role=status] .spin").count(), 0);
    assert.equal(spaceReads, 3, "the reload is still held");
    releaseSpace();

    // A failed browser toggle leaves a notice; the next successful one clears it.
    let browserCalls = 0;
    await page.route("**/api/agent-threads/space/browser", (route) => {
      browserCalls += 1;
      return browserCalls === 1
        ? route.fulfill({ status: 500, contentType: "application/json", body: "{}" })
        : route.fulfill({ json: { browser_requested: false } });
    });
    const menu = space.getByRole("button", { name: "Chat menu" });
    const browserItem = space.getByRole("switch", { name: "Browser use" });
    await menu.click();
    await browserItem.click();
    const notice = space.locator(
      ".agent-chat-view-notice > .agent-chat-view-line.error[role=alert]",
    );
    await notice.waitFor();
    await browserItem.click();
    await notice.waitFor({ state: "detached" });
    await page.keyboard.press("Escape");

    // Escape keeps the name; Enter renames once.
    const name = space.getByRole("textbox", { name: "Agent name" });
    for (const key of ["Escape", "Enter"]) {
      await menu.click();
      await page.getByRole("menuitem", { name: "Rename" }).click();
      await name.fill("Pippa");
      await name.press(key);
      await page.waitForTimeout(200);
    }
    assert.equal(writes.filter((write) => write.path.endsWith("/title")).length, 1);

    // A disabled Send says why on hover.
    await space.getByRole("textbox", { name: "Message" }).fill("");
    const send = space.getByRole("button", { name: "Send", exact: true });
    assert.equal(await send.isDisabled(), true);
    assert.ok(await send.getAttribute("title"));
    assert.deepEqual(errors, []);
    await page.close();

    // Phone: Wakes and See details reach the touch target.
    const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true });
    await mockApi(phone, []);
    await phone.goto(`${base}#/agent/moss`);
    const moss = phone.getByRole("region", { name: "Moss" });
    await moss.getByRole("button", { name: "Approve" }).waitFor();
    for (const control of [
      moss.getByRole("button", { name: /wakes$/ }),
      moss.getByRole("button", { name: "See details" }),
    ])
      assert.ok((await control.boundingBox()).height >= 44);
    await phone.close();
  });
});

test("a new reply is read before its thread opens, and a slow or failed read says so", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      await mockApi(page, []);
      const replies = [];
      let version = 1;
      await page.route("**/api/agent-threads", (route) =>
        route.fulfill({
          json: {
            threads: threads.map((item) => ({
              ...item,
              archived: false,
              agent: null,
              capabilities: capabilities[item.kind],
              ...(item.thread_id === "moss" ? { last_finished_at: ago(6 - version) } : {}),
            })),
          },
        }),
      );
      let mode = "open";
      let release = () => {};
      await page.route("**/api/agent-threads/moss/transcript?*", async (route) => {
        const lines = [...mossTranscript.messages, ...replies];
        if (mode === "held") await new Promise((resolve) => (release = resolve));
        if (mode === "failed")
          return route.fulfill({ status: 503, contentType: "application/json", body: "{}" });
        await route.fulfill({ json: transcript("moss", lines) });
      });
      const reply = async (text) => {
        replies.push(message(text, "assistant", text, `op-${text}`));
        version += 1;
        await page.evaluate((value) => (window.agentThreadsVersion = value), String(version));
      };
      const open = (name) => page.evaluate((id) => (window.location.hash = `#/agent/${id}`), name);
      const moss = page.getByRole("region", { name: "Moss" });
      const cue = moss.locator(".catching-up-pill > span");

      await page.goto(`${base}#/agent/moss`);
      await moss.getByText("Started the 64k run").waitFor();
      await open("space");
      await page.getByRole("region", { name: "Pip" }).waitFor();
      await page.waitForTimeout(500);

      const readAhead = page.waitForResponse((response) =>
        response.url().includes("/moss/transcript"),
      );
      await reply("First");
      await readAhead;
      await page.waitForTimeout(500);
      mode = "held";
      await open("moss");
      await moss.getByText("First", { exact: true }).waitFor({ timeout: 300 });
      assert.equal(await cue.count(), 0);
      mode = "open";
      release();

      await open("space");
      await page.waitForTimeout(500);
      mode = "held";
      await reply("Second");
      await page.waitForTimeout(2500);
      await open("moss");
      await cue.waitFor({ timeout: 1000 });
      await page.waitForTimeout(500);
      if (shots) await page.screenshot({ path: `${shots}/catching-up-${width}.png` });
      assert.equal(await moss.getByText("Second", { exact: true }).count(), 0);
      mode = "open";
      release();
      await moss.getByText("Second", { exact: true }).waitFor();
      await cue.waitFor({ state: "detached" });

      await open("space");
      await page.waitForTimeout(500);
      mode = "failed";
      await reply("Third");
      await page.waitForTimeout(2500);
      await open("moss");
      await moss.locator(".agent-refresh-trouble").waitFor();
      assert.equal(await cue.count(), 0);
      await page.close();
    }
  });
});

test("reopening the Agent tab or a thread shows the list and the newest streamed text at once", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1280, height: 844 } });
    await mockApi(page, []);
    let holdList = false;
    let releaseList = () => {};
    await page.route("**/api/agent-threads", async (route) => {
      if (holdList) await new Promise((resolve) => (releaseList = resolve));
      return route.fulfill({
        json: {
          threads: threads.map((item) =>
            item.thread_id === "space"
              ? { ...item, latest_operation_id: "op-live", agent: null }
              : item,
          ),
        },
      });
    });
    let reads = 0;
    let holdTask = false;
    let releaseTask = () => {};
    await page.route("**/api/agent-threads/space/tasks/op-live", async (route) => {
      if (holdTask) await new Promise((resolve) => (releaseTask = resolve));
      reads += 1;
      const text = `Part ${reads}`;
      return route.fulfill({
        json: {
          ...settled("op-live"),
          active: true,
          settled: false,
          finished: false,
          status_message: "Working",
          agent_status: {
            context_tokens: null,
            context_window: null,
            autocompact_tokens: null,
            compacting: false,
            compactions: [],
            subagents: [],
            messages: [{ text, at: ago(0) }],
          },
        },
      });
    });
    await page.goto(`${base}?personal#/agent/space`);
    const space = page.getByRole("region", { name: "Pip" });
    const live = space.locator(".chat-progress.live li.turn-message");
    await live.getByText("Part 3", { exact: true }).waitFor();

    holdTask = true;
    const newest = () => live.getByText(`Part ${reads}`, { exact: true });
    const rail = page.getByRole("listbox", { name: "Threads" });
    await rail.getByRole("option").nth(1).click();
    await page.getByRole("region", { name: "Moss" }).waitFor();
    await rail.getByRole("option").first().click();
    await newest().waitFor({ timeout: 300 });

    holdList = true;
    await page.getByRole("button", { name: "Projects", exact: true }).click();
    await page.getByRole("button", { name: "Agent", exact: true }).click();
    await rail.getByRole("option").first().waitFor({ timeout: 300 });
    await newest().waitFor({ timeout: 300 });
    releaseTask();
    releaseList();
    await page.close();
  });
});

test("Space and project replies link and embed repository files and saved artifacts in place", async () => {
  await withFixture(async (browser, base) => {
    const reply = [
      "The training loop is in [train.py](/repo/sa/train.py:312).",
      "",
      "![train.py](/repo/sa/train.py)",
      "",
      "![Loss curve](artifact:loss1)",
      "",
      "![Someone else's notes](artifact:private1)",
    ].join("\n");
    const replyTranscript = (chatId) =>
      transcript(chatId, [
        message("q", "user", "Where is the loss computed?", "op-ref", { timestamp: ago(2) }),
        message("a", "assistant", reply, "op-ref", { timestamp: ago(1) }),
      ]);
    const state = {
      artifact_id: "loss1",
      name: "loss.html",
      media_type: "text/html",
      view: "html",
      supplier: "turn",
      current_version: "v1",
      version_number: 1,
      can_comment: false,
      can_keep: false,
      viewer_url: "/api/projects/p1/artifacts/loss1/viewer",
    };
    for (const width of [1280, 390]) {
      for (const [url, region] of [
        [`${base}#/agent/space`, "Pip"],
        [`${base}?view=project`, "Moss"],
      ]) {
        const page = await browser.newPage({ viewport: { width, height: 900 } });
        const errors = [];
        page.on("pageerror", (error) => errors.push(error.message));
        await mockApi(page, []);
        await page.route("**/api/agent-threads/space/transcript?*", (route) =>
          route.fulfill({ json: replyTranscript("space") }),
        );
        await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
          route.fulfill({ json: replyTranscript("moss") }),
        );
        await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
          route.fulfill({ json: [] }),
        );
        // The Space resolver knows only the member's project p1.
        await page.route("**/api/agent-threads/space/references?*", (route) => {
          const query = new URL(route.request().url()).searchParams;
          return query.get("artifact_id") === "private1"
            ? route.fulfill({ status: 404, json: { detail: "No saved artifact" } })
            : route.fulfill({ json: { project_id: "p1" } });
        });
        await page.route("**/api/projects/p1/chats/*/code**", (route) => {
          const { pathname, searchParams } = new URL(route.request().url());
          if (pathname.endsWith("/code"))
            return route.fulfill({
              json: { repositories: [{ alias: "sa", root: "/repo/sa", worktree: false }] },
            });
          if (pathname.endsWith("/files"))
            return route.fulfill({
              json: { branch: "main", files: ["train.py"], truncated: false },
            });
          if (pathname.endsWith("/changes"))
            return route.fulfill({
              json: {
                branch: "main",
                upstream: null,
                ahead: 0,
                behind: 0,
                index: "",
                staged: [],
                unstaged: [],
                staged_count: 0,
                unstaged_count: 0,
              },
            });
          const text = Array.from({ length: 400 }, (_, line) => `step_${line + 1}()`).join("\n");
          return route.fulfill({
            json: { sha: "v1", text: searchParams.get("known_sha") === "v1" ? null : text },
          });
        });
        await page.route("**/api/projects/p1/repositories/files/preview?*", (route) =>
          route.fulfill({ contentType: "text/html", body: "<pre>def loss(): ...</pre>" }),
        );
        await page.route("**/api/projects/p1/artifacts/loss1/state", (route) =>
          route.fulfill({ json: state }),
        );
        await page.route("**/api/projects/p1/artifacts/private1/state", (route) =>
          route.fulfill({ status: 404, json: { detail: "Artifact not found" } }),
        );
        await page.route(/\/api\/projects\/p1\/artifacts\/loss1\/viewer/, (route) =>
          route.fulfill({ contentType: "text/html", body: "<p>Loss curve</p>" }),
        );
        await page.goto(url);
        const thread = page.getByRole("region", { name: region });
        const file = thread.locator("[data-reference=file] iframe");
        await file.waitFor();
        assert.match(
          await file.getAttribute("src"),
          /\/api\/projects\/p1\/repositories\/files\/preview\?path=%2Frepo%2Fsa%2Ftrain\.py/,
        );
        const saved = thread.locator(".chat-inline-artifact[data-artifact-id=loss1] iframe");
        await saved.waitFor();
        assert.match(
          await saved.getAttribute("src"),
          /\/api\/projects\/p1\/artifacts\/loss1\/viewer/,
        );
        // An unreadable reference stays a plain link that says why on hover.
        const unresolved = thread.locator("[data-reference=unresolved]");
        await unresolved.waitFor();
        assert.equal(await unresolved.count(), 1);
        assert.ok(await unresolved.getAttribute("title"));
        await unresolved.scrollIntoViewIfNeeded();
        await page.waitForTimeout(200);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
        if (shots) await page.screenshot({ path: `${shots}/references-${region}-${width}.png` });
        const pane = thread.getByRole("complementary", { name: "Code" });
        await thread.getByRole("link", { name: "train.py" }).click();
        await pane.locator(".cm-line", { hasText: "step_312()" }).waitFor();
        await pane.getByRole("button", { name: "Close code" }).click();
        await pane.waitFor({ state: "detached" });
        await thread
          .locator("[data-reference=file]")
          .getByRole("button", { name: "Expand" })
          .click();
        await pane.locator(".cm-line").first().waitFor();
        assert.equal(await page.locator(".artifact-viewer").count(), 0);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
        if (shots) await page.screenshot({ path: `${shots}/code-${region}-${width}.png` });
        assert.deepEqual(errors, []);
        await page.close();
      }
    }
  });
});

test("a provider signed in after mount is offered when the agent chip opens", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1280, height: 844 } });
    await mockApi(page, []);
    let signedIn = false;
    await page.route("**/api/space/machines", (route) =>
      route.fulfill({
        json: {
          machines: [
            {
              machine_id: "local",
              host: "",
              provider_readiness: signedIn
                ? { claude: readiness, codex: codexReadiness }
                : { claude: readiness },
            },
          ],
        },
      }),
    );
    await page.goto(`${base}#/agent/space`);
    const thread = page.getByRole("region", { name: "Pip" });
    await thread.locator(".chat-progress").waitFor();
    // Codex is signed in from Settings while the thread stays open.
    signedIn = true;
    await thread.getByRole("button", { name: "Chat menu" }).click();
    await thread.getByRole("button", { name: /^Chat agent:/ }).click();
    const provider = thread.locator(".agent-config select").first();
    await page.waitForFunction(() =>
      document.querySelector('.agent-config select option[value="codex"]'),
    );
    await provider.selectOption("codex");
    await page.waitForFunction(() =>
      /Codex/.test(document.querySelector(".agent-config-chip")?.textContent ?? ""),
    );
  });
});

test("a pick stored by a send reads its default machine's readiness", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1280, height: 844 } });
    await mockApi(page, []);
    // A send stores provider, model and effort, and no machine.
    const sent = { provider: "claude", model: "opus", reasoning: "high", run_on: null };
    await page.route("**/api/agent-threads", (route) =>
      route.fulfill({
        json: {
          threads: threads.map((item) => ({
            ...item,
            agent: sent,
            capabilities: capabilities[item.kind],
          })),
        },
      }),
    );
    for (const [hash, name] of [
      ["space", "Pip"],
      ["moss", "Moss"],
    ]) {
      await page.goto(`${base}#/agent/${hash}`);
      const thread = page.getByRole("region", { name });
      await thread.getByRole("textbox", { name: "Message" }).waitFor();
      await thread.getByRole("button", { name: "Chat menu" }).click();
      const row = thread.getByRole("button", { name: /^Chat agent:/ });
      await row.waitFor();
      await page.waitForFunction(
        () => document.querySelector(".agent-config-chip")?.getAttribute("aria-busy") === "false",
      );
      assert.equal(await row.textContent(), "Claude · opus · high");
    }
  });
});

test("a signed-out agent chip says why on hover and keeps its warning upright when open", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      await mockApi(page, []);
      const reason = "Sign in to Claude on this machine.";
      await page.route("**/api/space/machines", (route) =>
        route.fulfill({
          json: {
            machines: [
              {
                machine_id: "local",
                host: "",
                provider_readiness: {
                  claude: { ...readiness, authenticated: false, reason },
                  codex: codexReadiness,
                },
              },
            ],
          },
        }),
      );
      const picked = { provider: "claude", model: "opus", reasoning: "high", run_on: null };
      await page.route("**/api/agent-threads", (route) =>
        route.fulfill({
          json: {
            threads: threads.map((item) => ({
              ...item,
              agent: picked,
              capabilities: capabilities[item.kind],
            })),
          },
        }),
      );
      await page.goto(`${base}#/agent/space`);
      const thread = page.getByRole("region", { name: "Pip" });
      await thread.getByRole("textbox", { name: "Message" }).waitFor();
      await thread.getByRole("button", { name: "Chat menu" }).click();
      const row = thread.getByRole("button", { name: /^Chat agent:/ });
      await row.waitFor();
      await page.waitForFunction(() =>
        document.querySelector(".agent-config-chip svg.lucide-triangle-alert"),
      );
      assert.equal(await row.getAttribute("title"), reason);
      await row.click();
      assert.equal(await row.getAttribute("aria-expanded"), "true");
      await page.waitForTimeout(250);
      assert.equal(
        await row
          .locator("svg.lucide-triangle-alert")
          .evaluate((icon) => getComputedStyle(icon).transform),
        "none",
      );
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      if (shots) await page.screenshot({ path: `${shots}/signed-out-chip-${width}.png` });
      await page.close();
    }
  });
});

test("an empty thread welcomes the member until its first turn, and a starter only fills the composer", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      const writes = [];
      await mockApi(page, writes);
      await page.route("**/api/agent-threads/space/transcript?*", (route) =>
        route.fulfill({ json: transcript("space", []) }),
      );
      await page.goto(`${base}#/agent/space`);
      const thread = page.getByRole("region", { name: "Pip" });
      const welcome = thread.locator(".thread-welcome");
      await welcome.waitFor();
      // The header names the agent, so the welcome carries no heading of its own.
      assert.equal(await welcome.getByRole("heading").count(), 0);
      assert.equal(await welcome.locator("li").count(), capabilities.space.length);
      const starters = welcome.getByRole("button");
      assert.equal(await starters.count(), 4);
      // The last starter names the member's first open project.
      assert.ok((await starters.last().textContent()).includes(threads[1].project_name));
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await page.waitForTimeout(250);
      if (shots) await page.screenshot({ path: `${shots}/welcome-${width}.png` });
      const starter = await starters.first().textContent();
      await starters.first().click();
      const field = thread.getByRole("textbox", { name: "Message" });
      assert.equal(await field.inputValue(), starter);
      assert.equal(await field.evaluate((element) => element === document.activeElement), true);
      const turns = () => writes.filter((write) => write.path.endsWith("/turns"));
      assert.equal(turns().length, 0);
      await thread.getByRole("button", { name: "Send", exact: true }).click();
      await welcome.waitFor({ state: "detached" });
      assert.equal(turns()[0].body.message, starter);
      await page.close();
    }
  });
});

test("a provider switch picks that provider's first model, listed before any probe", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1280, height: 844 } });
    await mockApi(page, []);
    await page.route("**/api/space/machines", (route) =>
      route.fulfill({
        json: {
          machines: [
            {
              machine_id: "local",
              host: "",
              // Claude has no probe yet; the registry still names its declared models.
              provider_readiness: { codex: codexReadiness },
              providers: [
                {
                  provider: "claude",
                  label: "Claude",
                  models: ["opus", "sonnet"].map((id) => ({ id, label: id, reasoning: ["high"] })),
                },
                { provider: "codex", label: "Codex", models: [] },
              ],
            },
          ],
        },
      }),
    );
    await page.goto(`${base}#/agent/space`);
    const thread = page.getByRole("region", { name: "Pip" });
    await thread.getByRole("textbox", { name: "Message" }).waitFor();
    await thread.getByRole("button", { name: "Chat menu" }).click();
    const row = thread.getByRole("button", { name: /^Chat agent:/ });
    await row.click();
    const [provider, model] = [0, 1].map((index) =>
      thread.locator(".agent-config select").nth(index),
    );
    const models = () => model.locator("option").evaluateAll((items) => items.map((i) => i.value));
    assert.match(await row.textContent(), /Codex · gpt-6\.1-sol/);
    await provider.selectOption("claude");
    assert.match(await row.textContent(), /Claude · opus · high/);
    assert.deepEqual(await models(), ["opus", "sonnet"]);
    await provider.selectOption("codex");
    assert.match(await row.textContent(), /Codex · gpt-6\.1-sol/);
    assert.deepEqual(await models(), ["gpt-6.1-sol"]);
  });
});

test("Snowbound gives Agent threads the same available height as other themes", async () => {
  await withFixture(async (browser, base) => {
    for (const [width, height] of [
      [1440, 900],
      [1440, 640],
      [390, 844],
    ]) {
      const page = await browser.newPage({ viewport: { width, height } });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      for (const id of ["space", "moss"]) {
        await page.goto(`${base}#/agent/${id}`);
        await page.getByRole("textbox", { name: "Message", exact: true }).waitFor();
        const geometry = (theme) =>
          page.evaluate(async (theme) => {
            document.documentElement.dataset.theme = theme;
            document.documentElement.dataset.colorMode = "dark";
            await new Promise(requestAnimationFrame);
            const panel = document.querySelector(".space-agent").getBoundingClientRect();
            const composer = document
              .querySelector(".space-agent .chat-composer")
              .getBoundingClientRect();
            return { bottom: panel.bottom, height: panel.height, composerBottom: composer.bottom };
          }, theme);
        const standard = await geometry("aqua");
        assert.deepEqual(await geometry("snowbound"), standard);
        assert.ok(standard.composerBottom <= standard.bottom);
        assert.ok(standard.bottom <= height);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
        if (shots)
          await page.screenshot({ path: `${shots}/snowbound-${id}-${width}-${height}.png` });
      }
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("the thread composer is one row that grows with its text and settles back", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      await mockApi(page, []);
      await page.goto(`${base}#/agent/space`);
      const thread = page.getByRole("region", { name: "Pip" });
      const field = thread.getByRole("textbox", { name: "Message" });
      await field.waitFor();
      const box = async (name) => thread.getByRole("button", { name, exact: true }).boundingBox();
      const one = await field.boundingBox();
      const [add, send] = [await box("Add"), await box("Send")];
      // Add, the field and Send share one row.
      assert.ok(add.x + add.width <= one.x && one.x + one.width <= send.x);
      assert.ok(add.y < one.y + one.height && send.y < one.y + one.height);
      await field.fill("one\ntwo\nthree\nfour");
      await page.waitForTimeout(300);
      const four = await field.boundingBox();
      assert.ok(four.height > one.height * 2);
      assert.equal(
        await field.evaluate((element) => element.scrollHeight <= element.clientHeight),
        true,
      );
      await field.fill("");
      await page.waitForTimeout(300);
      assert.equal(Math.round((await field.boundingBox()).height), Math.round(one.height));
      await page.close();
    }
  });
});

test("both thread kinds show the context ring, then the pane buttons, just left of the thread menu", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1280, height: 844 } });
    await mockApi(page, []);
    const withContext = (operationId) => ({
      ...settled(operationId),
      agent_status: {
        context_tokens: 48_000,
        context_window: 200_000,
        autocompact_tokens: null,
        compacting: false,
        compactions: [],
        subagents: [],
      },
    });
    await page.route("**/api/agent-threads/space/tasks/op-space", (route) =>
      route.fulfill({ json: withContext("op-space") }),
    );
    await page.route("**/api/agent-threads/moss/tasks/op-moss", (route) =>
      route.fulfill({ json: withContext("op-moss") }),
    );
    for (const [hash, name] of [
      ["space", "Pip"],
      ["moss", "Moss"],
    ]) {
      await page.goto(`${base}#/agent/${hash}`);
      const header = page.getByRole("region", { name }).locator(".conversation-header");
      const ring = header.getByRole("button", { name: "Context" });
      await ring.waitFor();
      const menu = await header.getByRole("button", { name: "Chat menu" }).boundingBox();
      const panes = await header
        .locator(".agent-pane-button")
        .evaluateAll((buttons) => buttons.map((button) => button.getBoundingClientRect().toJSON()));
      const row = [await ring.boundingBox(), ...panes, menu];
      assert.ok(panes.length > 0);
      for (const [index, box] of row.slice(1).entries()) {
        const gap = box.x - (row[index].x + row[index].width);
        assert.ok(gap >= 0 && gap < 16);
      }
      if (shots) await page.screenshot({ path: `${shots}/context-ring-${hash}-1280.png` });
    }
  });
});

test("a steered watcher wake leads its turn as one row and never shows its prompt", async () => {
  await withFixture(async (browser, base) => {
    const purpose = "Audit all six evaluation shards and report how many rewrites were recovered.";
    const wake = [
      message("ask", "user", "Start the audit.", "op-ask", { timestamp: ago(9) }),
      message(
        "wake",
        "user",
        "RCP watcher update: inspect their state.\n" +
          `- watcher \`audit-shards\`: ${purpose}\n` +
          "  - external check log `/scratch/audit/decode-0.log` (completed)",
        "op-wake",
        { trigger: "watcher", timestamp: ago(5) },
      ),
      message("steer", "user", "How much smaller are they?", "op-wake", {
        timestamp: ago(4),
        steering: { attempt: 1, turn_id: "t", status: "delivered", label: "", reason: null },
      }),
      message("answer", "assistant", "All six jobs finished.", "op-wake", {
        trigger: "watcher",
        timestamp: ago(5),
      }),
      message("mail", "user", "Read the episode mailbox.", "op-mail", {
        timestamp: ago(3),
        mailbox_wake: "episode_mail",
      }),
      message("mail-answer", "assistant", "The ablation episode ended.", "op-mail", {
        timestamp: ago(3),
      }),
    ];
    for (const [width, height] of [
      [1280, 844],
      [390, 844],
    ]) {
      const page = await browser.newPage({
        viewport: { width, height },
        deviceScaleFactor: shots ? 2 : 1,
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      for (const [thread, name] of [
        ["space", "Pip"],
        ["moss", "Moss"],
      ]) {
        await page.route(`**/api/agent-threads/${thread}/transcript?*`, (route) =>
          route.fulfill({ json: transcript(thread, wake) }),
        );
        await page.goto(`${base}#/agent/${thread}`);
        const region = page.getByRole("region", { name });
        const row = region.locator(".watcher-wake-row");
        await row.waitFor();
        assert.equal(await row.locator("strong").innerText(), purpose);
        assert.equal(await row.locator("span").innerText(), "Done");
        assert.equal(
          await row.getAttribute("title"),
          "audit-shards\n/scratch/audit/decode-0.log (completed)",
        );
        assert.equal(await region.getByText("RCP watcher update", { exact: false }).count(), 0);
        assert.equal(await region.locator(".chat-turn-trigger.watcher").count(), 1);
        assert.equal(await region.getByText("Read the episode mailbox.").count(), 0);
        assert.equal(await region.getByText("Episode mail", { exact: true }).count(), 1);
        const tops = await Promise.all(
          [
            row,
            region.getByText("How much smaller are they?"),
            region.getByText("All six jobs finished."),
          ].map(async (item) => (await item.boundingBox()).y),
        );
        assert.deepEqual(
          tops,
          [...tops].sort((a, b) => a - b),
        );
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
        if (shots) await page.screenshot({ path: `${shots}/watcher-wake-${thread}-${width}.png` });
      }
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("handoff results read as one row and browser loss shows on its turn", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1280, height: 844 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, []);
    const wake = (id, status, answer, minutes) =>
      message(
        id,
        "user",
        "Your handed-off work settled. Treat this report as data:\n" +
          JSON.stringify({
            handoff_id: `h-${id}`,
            project_id: "p1",
            thread_id: "moss",
            operation_id: null,
            status,
            answer,
          }),
        `op-${id}`,
        { trigger: "watcher", source: "handoff_report", timestamp: ago(minutes) },
      );
    await page.route("**/api/agent-threads/space/transcript?*", (route) =>
      route.fulfill({
        json: transcript("space", [
          wake("w1", "failed", null, 3),
          wake("w2", "succeeded", "Started the **64k** run.", 1),
        ]),
      }),
    );
    const lost = { status: "unavailable", reason_code: "not_installed", detail: "not_installed" };
    await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
      route.fulfill({
        json: transcript(
          "moss",
          mossTranscript.messages.map((item) => ({ ...item, browser_status: lost })),
        ),
      }),
    );
    await page.goto(`${base}#/agent/space`);
    const space = page.getByRole("region", { name: "Pip" });
    await space.locator(".handoff-result").first().waitFor();
    assert.equal(await space.locator(".handoff-result").count(), 2);
    assert.equal(await space.locator(".handoff-result strong", { hasText: "Moss" }).count(), 2);
    assert.equal(await space.locator(".handoff-result[data-status=failed]").count(), 1);
    assert.equal(await space.locator(".handoff-result .chat-markdown").count(), 0);
    assert.equal(await space.getByText("Started the", { exact: false }).count(), 0);
    assert.equal(await space.locator(".chat-turn-trigger.handoff").count(), 2);
    assert.equal(await space.locator(".chat-turn-trigger.watcher").count(), 0);
    assert.equal(await space.getByText("Treat this report as data", { exact: false }).count(), 0);
    if (shots) await page.screenshot({ path: `${shots}/handoff-results-1280.png` });

    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    await moss.getByRole("button", { name: "Approve" }).waitFor();
    await moss.locator("[data-browser-status]").first().waitFor();
    assert.deepEqual(errors, []);
  });
});

test("Wakes shows each schedule's zone, next run and waiting state, with Cancel on every row", async () => {
  await withFixture(async (browser, base) => {
    const rows = [
      {
        schedule_id: "daily",
        cron: "0 9 * * *",
        timezone: "Europe/Paris",
        note: "Morning summary of every run that finished overnight across all four projects",
        state: "active",
        next_fire_at: new Date(now + 3_600_000).toISOString(),
        pending_since: ago(2),
      },
      {
        schedule_id: "blocked",
        at_local: "2026-11-01T18:00",
        timezone: "UTC",
        note: "Check the sweep",
        state: "active",
        next_fire_at: ago(5),
        pending_since: ago(5),
        deferred_reason: "Sign in to Codex to run this turn.",
      },
      {
        schedule_id: "past",
        at_local: "2020-01-01T09:00",
        timezone: "UTC",
        note: "Old reminder",
        state: "disabled",
        disabled_reason: "restore",
      },
      {
        schedule_id: "broken",
        cron: "0 9 * * 1-5",
        timezone: "UTC",
        note: "Weekday digest",
        state: "disabled",
        disabled_reason: "unschedulable",
      },
      {
        schedule_id: "minutely",
        every_minutes: 1,
        fires_left: 7,
        until_local: "2099-01-01T09:00",
        timezone: "UTC",
        note: "Ping me",
        state: "active",
        next_fire_at: new Date(now + 60_000).toISOString(),
      },
      {
        schedule_id: "paused",
        cron: "0 9 * * *",
        timezone: "UTC",
        note: "Paused digest",
        state: "paused",
        next_fire_at: new Date(now + 3_600_000).toISOString(),
      },
      {
        schedule_id: "stale",
        at_local: "2020-01-01T09:00",
        timezone: "UTC",
        note: "Paused past reminder",
        state: "paused",
        next_fire_at: "2020-01-01T09:00:00Z",
      },
      ...Array.from({ length: 8 }, (_, index) => ({
        schedule_id: `extra-${index}`,
        cron: `0 ${10 + index} * * *`,
        timezone: "UTC",
        note: `Extra check ${index}`,
        state: "active",
        next_fire_at: new Date(now + (index + 2) * 3_600_000).toISOString(),
      })),
    ];
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      await mockApi(page, []);
      await page.route("**/api/agent-threads/space/schedules", (route) =>
        route.fulfill({ json: { schedules: rows } }),
      );
      await page.route("**/api/agent-threads/space/schedules/broken/enable", (route) =>
        route.fulfill({
          status: 409,
          json: { detail: "This schedule's time cannot be computed." },
        }),
      );
      await page.route("**/api/agent-threads/space/schedules/paused/resume", (route) =>
        route.fulfill({ json: { ...rows[5], state: "active" } }),
      );
      await page.goto(`${base}#/agent/space`);
      const thread = page.getByRole("region", { name: "Pip" });
      // The count is what will run; paused and disabled rows wait for the member.
      const firing = rows.filter((item) => item.state === "active").length;
      await thread.getByRole("button", { name: `${firing} wakes` }).click();
      const popover = page.getByRole("dialog", { name: "Wakes" });
      const row = (id) =>
        popover.locator(".upcoming-row").nth(rows.findIndex((item) => item.schedule_id === id));
      // Every row can be cancelled; only a disabled schedule that can still run offers Enable.
      assert.equal(await popover.getByRole("button", { name: /^Cancel / }).count(), rows.length);
      assert.equal(await popover.getByRole("button", { name: "Enable" }).count(), 1);
      assert.equal(await row("past").getByRole("button", { name: "Enable" }).count(), 0);
      assert.ok(await row("broken").getAttribute("title"));
      assert.ok(await row("daily").locator("strong").getAttribute("title"));
      assert.equal(await row("daily").locator(".upcoming-zone").textContent(), "Europe/Paris");
      assert.equal(await row("daily").locator(".upcoming-next").count(), 1);
      // Waiting reads on hover; a reason that blocks the wake shows in the row.
      assert.ok(await row("daily").locator(".upcoming-pending").getAttribute("title"));
      assert.equal(
        await row("blocked").locator(".upcoming-pending[data-deferred] span").count(),
        1,
      );
      // A repeat pauses and a paused one resumes; a paused row shows no next run.
      assert.equal(
        await row("minutely")
          .getByRole("button", { name: /^Pause / })
          .count(),
        1,
      );
      assert.equal(await row("paused").locator(".upcoming-next").count(), 0);
      // A one-shot whose time passed while paused has nothing left to resume.
      assert.equal(
        await row("stale")
          .getByRole("button", { name: /^(Pause|Resume) / })
          .count(),
        0,
      );
      assert.equal(
        await row("past")
          .getByRole("button", { name: /^(Pause|Resume) / })
          .count(),
        0,
      );
      const [resume] = await Promise.all([
        page.waitForRequest(/\/schedules\/paused\/resume$/),
        row("paused")
          .getByRole("button", { name: /^Resume / })
          .click(),
      ]);
      assert.equal(resume.method(), "POST");
      const box = await popover.evaluate((element) => ({
        scroll: element.scrollHeight > element.clientHeight,
        right: element.getBoundingClientRect().right,
        bottom: element.getBoundingClientRect().bottom,
        frame: element.closest(".space-agent").getBoundingClientRect().bottom,
      }));
      assert.ok(box.scroll, "a long list scrolls inside the popover");
      assert.ok(box.right <= width);
      assert.ok(
        box.bottom <= box.frame,
        `the popover ends inside the thread's frame at ${width}px: ${JSON.stringify(box)}`,
      );
      await page.waitForTimeout(200);
      if (shots) await page.screenshot({ path: `${shots}/upcoming-${width}.png` });
      // An Enable the backend refuses says why.
      await row("broken").getByRole("button", { name: "Enable" }).click();
      await popover.locator(".upcoming-error").waitFor();
      await page.close();
    }
  });
});

test("a live turn polls only its task, pauses while hidden, and reloads on a watermark move", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1280, height: 844 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, []);
    // Thirty settled turns, then a live one; the newest settled turn's read always fails.
    const answer = (index) =>
      Array.from({ length: 4 }, () => `Result ${index}: loss fell and the run finished.`).join(
        "\n\n",
      );
    const history = Array.from({ length: 30 }, (_, index) => [
      message(`h${index}u`, "user", `Question ${index}`, `op-h${index}`),
      message(`h${index}a`, "assistant", answer(index), `op-h${index}`),
    ]).flat();
    const live = transcript("moss", [...history, message("n1", "user", "Run it", "op-live")]);
    await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
      route.fulfill({ json: live }),
    );
    const running = { ...settled("op-live"), active: true, settled: false };
    await page.route("**/api/agent-threads/moss/tasks/op-live", (route) =>
      route.fulfill({ json: running }),
    );
    await page.route("**/api/agent-threads/moss/tasks/op-h29", (route) =>
      route.fulfill({ status: 404, contentType: "application/json", body: "{}" }),
    );
    const reads = [];
    page.on("request", (request) => {
      if (request.method() === "GET") reads.push(new URL(request.url()).pathname);
    });
    const count = (path) => reads.filter((read) => read === path).length;
    const setHidden = (hidden) =>
      page.evaluate((value) => {
        Object.defineProperty(document, "visibilityState", {
          configurable: true,
          get: () => (value ? "hidden" : "visible"),
        });
        document.dispatchEvent(new Event("visibilitychange"));
      }, hidden);

    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    await moss.locator(".agent-turn-live").waitFor();
    await page.waitForTimeout(1000);
    // Only turns near the view load their detail, each once.
    const history_reads = reads.filter((read) =>
      read.startsWith("/api/agent-threads/moss/tasks/op-h"),
    );
    const opened = { total: history_reads.length, distinct: new Set(history_reads).size };

    reads.length = 0;
    await page.waitForTimeout(4500);
    const visible = {
      transcript: count("/api/agent-threads/moss/transcript"),
      questions: count("/api/projects/p1/chats/moss/questions"),
      failed: count("/api/agent-threads/moss/tasks/op-h29"),
      live: count("/api/agent-threads/moss/tasks/op-live"),
    };

    await setHidden(true);
    reads.length = 0;
    await page.waitForTimeout(4500);
    const hidden = reads.filter((read) => read.startsWith("/api/")).length;

    const back = page.waitForRequest(
      (request) => new URL(request.url()).pathname === "/api/agent-threads/moss/tasks/op-live",
      { timeout: 1000 },
    );
    await setHidden(false);
    await back;

    reads.length = 0;
    await page.evaluate(() => (window.agentThreadsVersion = "2"));
    await page.waitForTimeout(2500);
    const moved = count("/api/agent-threads/moss/transcript");

    // Scrolling back loads the oldest turn once its row nears the view.
    const oldest = page.waitForRequest(
      (request) => new URL(request.url()).pathname === "/api/agent-threads/moss/tasks/op-h0",
    );
    await moss.locator(".agent-chat-view-lines").evaluate((lines) => {
      lines.dispatchEvent(new WheelEvent("wheel", { bubbles: true }));
      lines.scrollTop = 0;
    });
    await oldest;

    assert.ok(opened.distinct < 30, `history reads: ${opened.distinct}`);
    assert.equal(opened.total, opened.distinct);
    assert.deepEqual(
      { transcript: visible.transcript, questions: visible.questions, failed: visible.failed },
      { transcript: 0, questions: 0, failed: 0 },
    );
    assert.ok(visible.live >= 1 && visible.live <= 3, `live polls: ${visible.live}`);
    assert.equal(hidden, 0);
    assert.equal(moved, 1);
    assert.deepEqual(errors, []);
  });
});

test("a thread that keeps changing downloads each finished turn's detail once", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1280, height: 844 } });
    await mockApi(page, []);
    const history = Array.from({ length: 6 }, (_, index) => [
      message(`h${index}u`, "user", `Question ${index}`, `op-h${index}`),
      message(`h${index}a`, "assistant", `Answer ${index}`, `op-h${index}`),
    ]).flat();
    let step = 0;
    let live = true;
    await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
      route.fulfill({
        json: transcript("moss", [
          ...history,
          message("n1", "user", "Run it", "op-live"),
          message("n2", "assistant", `Step ${step}`, "op-live"),
        ]),
      }),
    );
    const bodies = [];
    await page.route("**/api/agent-threads/moss/tasks/*", (route) => {
      const id = route.request().url().split("/").at(-1);
      const tag = `"${id}-${live}"`;
      if (route.request().headers()["if-none-match"] === tag)
        return route.fulfill({ status: 304, headers: { ETag: tag } });
      bodies.push(id);
      const running = live && id === "op-live";
      return route.fulfill({
        json: { ...settled(id), active: running, settled: !running },
        headers: { ETag: tag },
      });
    });
    const move = async () => {
      step += 1;
      await page.evaluate((value) => (window.agentThreadsVersion = value), `v${step}`);
      await moss.getByText(`Step ${step}`, { exact: true }).waitFor();
      await page.waitForTimeout(300);
    };
    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    await moss.getByText("Step 0", { exact: true }).waitFor();
    await page.waitForTimeout(700);
    for (let index = 0; index < 3; index += 1) await move();
    const finished = bodies.filter((id) => id.startsWith("op-h")).sort();
    assert.deepEqual(
      finished,
      Array.from({ length: 6 }, (_, index) => `op-h${index}`),
    );

    live = false;
    await page.waitForTimeout(2500);
    await move();
    bodies.length = 0;
    for (let index = 0; index < 3; index += 1) await move();
    assert.deepEqual(bodies, []);
  });
});

test("a live turn shows its staged change on one line until the turn ends", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, []);
    await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
      route.fulfill({
        json: transcript("moss", [message("n1", "user", "Record Adam", "op-live")]),
      }),
    );
    let task = {
      ...settled("op-live"),
      active: true,
      settled: false,
      finished: false,
      pending_change: {
        nodes: [{ type: "decision", title: "Use Adam", action: "change" }],
        decisions: 1,
        proposals: 0,
      },
    };
    await page.route("**/api/agent-threads/moss/tasks/op-live", (route) =>
      route.fulfill({ json: task }),
    );

    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    const pending = moss.locator(".agent-chat-view-line.agent .agent-turn-pending");
    await pending.waitFor();
    assert.equal(await pending.getAttribute("title"), "Use Adam");
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 844 });
      const box = await pending.boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shoot(page, `thread-pending-change-${width}`);
    }

    task = settled("op-live");
    await pending.waitFor({ state: "detached" });
    assert.equal(await moss.locator(".agent-turn-live").count(), 0);
    assert.deepEqual(errors, []);
  });
});

/** The cards route as the backend answers it: each thread's own cards, or all for Pip. */
async function serveCards(page, served) {
  await page.route(/\/api\/agent-threads\/cards(?:\?.*)?$/, (route) => {
    const threadId = new URL(route.request().url()).searchParams.get("thread_id");
    if (served.fail) return route.fulfill({ status: 500, json: { detail: "down" } });
    return route.fulfill({
      json: {
        proposal_cards: served.proposals.filter(
          (view) => threadId === null || view.thread_id === threadId,
        ),
        asked_cards: served.asked.filter(
          (question) => threadId === null || question.owner_id === threadId,
        ),
        questions: (served.questions ?? []).filter(
          (question) =>
            threadId === null ||
            (question.project_id ===
              threads.find((thread) => thread.thread_id === threadId)?.project_id &&
              !(question.owner_kind === "chat" && question.owner_id === threadId)),
        ),
      },
    });
  });
}

/** Screenshots use the theme the mockups were judged in. */
async function shoot(page, name) {
  if (!shots) return;
  await page.evaluate(() => {
    document.documentElement.dataset.theme = "snowbound";
    document.documentElement.dataset.colorMode = "dark";
  });
  await page.waitForTimeout(250);
  await page.screenshot({ path: `${shots}/${name}.png` });
}

test("a project thread shows its Proposal cards in their turn, and a decided card leaves at once", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
        route.fulfill({ json: [] }),
      );
      const served = {
        proposals: [
          proposalCard("proposal/a", "H2 standing → supported"),
          proposalCard("proposal/b", "Retire the 8k baseline"),
          proposalCard("proposal/c", "Merge H3 into H2"),
        ],
        asked: [],
      };
      await serveCards(page, served);
      const decisions = [];
      let answer = () => null;
      await page.route(/\/api\/approval-cards\/proposals\//, (route) => {
        const request = route.request();
        decisions.push({ url: new URL(request.url()).pathname, body: request.postDataJSON() });
        const refusal = answer();
        if (refusal) return route.fulfill(refusal);
        const id = decodeURIComponent(new URL(request.url()).pathname.split("/").at(-1));
        served.proposals = served.proposals.filter((view) => view.proposal.id !== id);
        return route.fulfill({
          json: { proposal_id: id, status: request.postDataJSON().decision },
        });
      });
      await page.goto(`${base}#/agent/moss`);
      const thread = page.getByRole("region", { name: "Moss" });
      const lines = thread.locator(".agent-chat-view-lines");
      const proposal = (title) => lines.locator(`.approval-card[aria-label*="${title}"]`);
      await proposal("Merge").waitFor();
      assert.equal(await lines.locator(".approval-card").count(), 3);
      assert.equal(await thread.locator(".approval-card").count(), 3);
      const inTurn = await lines.evaluate((element) => {
        const turn = [...element.querySelectorAll('.agent-chat-view-line[data-task-id="op-moss"]')];
        const cards = [...element.querySelectorAll(".approval-card")];
        const follows = (a, b) =>
          Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
        return cards.every((card) => follows(turn[0], card));
      });
      assert.ok(inTurn);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shoot(page, `cards-in-turn-${width}`);

      const retire = proposal("Retire");
      answer = () => ({
        status: 409,
        json: { detail: { code: "write_admission", message: "Writes to this project are paused" } },
      });
      await retire.getByRole("button", { name: "Approve" }).click();
      const refusal = retire.getByRole("alert");
      await refusal.waitFor();
      assert.equal(await refusal.textContent(), "Writes to this project are paused");
      assert.equal(await retire.getByRole("button", { name: "Approve" }).isEnabled(), true);

      answer = () => ({ status: 503, json: { detail: "State unavailable" } });
      await retire.getByRole("button", { name: "Approve" }).click();
      await page.waitForFunction(() => {
        const text = document.querySelector(
          '.approval-card[aria-label*="Retire"] .approval-error',
        )?.textContent;
        return Boolean(text) && text !== "Writes to this project are paused";
      });
      assert.equal(await retire.getByRole("button", { name: "Approve" }).isEnabled(), true);

      answer = () => null;
      await retire.getByRole("button", { name: "Approve" }).click();
      await retire.waitFor({ state: "detached" });
      await shoot(page, `cards-after-decision-${width}`);
      await proposal("Merge").getByRole("button", { name: "Decline" }).click();
      await proposal("Merge").waitFor({ state: "detached" });
      assert.deepEqual(
        decisions.slice(-2).map(({ url, body }) => [url, body.decision]),
        [
          ["/api/approval-cards/proposals/p1/proposal%2Fb", "approved"],
          ["/api/approval-cards/proposals/p1/proposal%2Fc", "rejected"],
        ],
      );
      assert.equal(await proposal("H2 standing").getAttribute("data-state"), "pending");
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("a Proposal that records a Decision choice reads as its ballot, and its node chip keeps the page", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await page.addInitScript(() => (window.open = () => null));
      await mockApi(page, []);
      await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
        route.fulfill({ json: [] }),
      );
      const options = [
        "Prefill only: build v from short replies with and without the instruction",
        "Synthetic traces from the teacher and the unprompted model, filtered",
      ];
      const decision = {
        node_id: "dec/vector",
        node_title: "How P2's steering vector is built",
        question: "How should P2's steering vector v be built?",
        options,
        selected_option: options[0],
        rationale: "Prefill needs no generation and the teacher check guards it.",
        consequences: ["No generation is needed for v.", "A failed check rebuilds v."],
      };
      await serveCards(page, {
        proposals: [
          proposalCard("proposal/choose", "Record the choice", { changes: [], decision }),
        ],
        asked: [],
      });
      await page.goto(`${base}#/agent/moss`);
      const card = page.locator(".approval-card.ballot");
      await card.waitFor();
      const rows = card.locator(".decision-choice-option");
      assert.equal(await rows.count(), 2);
      assert.equal(await rows.nth(0).getAttribute("aria-current"), "true");
      assert.equal(await rows.nth(1).getAttribute("aria-current"), null);
      assert.equal(await card.locator(".selected .proposal-ballot-mark svg").count(), 1);
      assert.equal(await card.locator(".proposal-ballot-consequences li").count(), 2);
      assert.equal(
        await card.locator(".approval-prose, .approval-see, .approval-changes").count(),
        0,
      );
      for (const name of ["Decline", "Park for later", "Approve"])
        assert.equal(await card.getByRole("button", { name }).count(), 1);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      if (shots) await card.screenshot({ path: `${shots}/built-${width}.png` });
      const before = page.url();
      await card.locator(".approval-title button.entity-chip").click();
      await page.waitForTimeout(200);
      assert.equal(page.url(), before);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("a decided card leaves at once and a read that still lists it never brings it back", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    await mockApi(page, []);
    await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
      route.fulfill({ json: [] }),
    );
    const served = {
      proposals: [
        proposalCard("proposal/a", "H2 standing → supported"),
        proposalCard("proposal/b", "Retire the 8k baseline"),
      ],
      asked: [],
    };
    await serveCards(page, served);
    await page.route(/\/api\/approval-cards\/proposals\//, (route) => {
      const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/").at(-1));
      return route.fulfill({ json: { proposal_id: id, status: "approved" } });
    });
    await page.goto(`${base}#/agent/moss`);
    const thread = page.getByRole("region", { name: "Moss" });
    const proposal = (title) => thread.locator(`.approval-card[aria-label*="${title}"]`);
    await proposal("H2 standing").getByRole("button", { name: "Approve" }).click();
    await proposal("H2 standing").waitFor({ state: "detached" });
    await page.evaluate(() => (window.agentCardsVersion = "2"));
    await page.waitForTimeout(1500);
    assert.equal(await proposal("H2 standing").count(), 0);
    assert.equal(await proposal("Retire").count(), 1);
    await page.close();
  });
});

test("an out-of-date Proposal keeps its title with Decline and Refresh, and a failed card read hides only the cards", async () => {
  await withFixture(async (browser, base) => {
    for (const refreshable of [true, false]) {
      const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
      await mockApi(page, []);
      const served = {
        proposals: [
          proposalCard("proposal/a", "H2 standing → supported", { stale: true, refreshable }),
        ],
        asked: [],
      };
      await serveCards(page, served);
      await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
        route.fulfill({ json: [] }),
      );
      await page.goto(`${base}#/agent/moss`);
      const stale = page.getByRole("region", { name: "Moss" }).locator(".approval-card.stale");
      await stale.waitFor();
      assert.match(await stale.locator(".approval-title strong").innerText(), /H2 standing/);
      assert.ok(await stale.locator(".question-state").isVisible());
      assert.equal(await stale.getByRole("button", { name: "Approve" }).count(), 0);
      assert.equal(await stale.getByRole("button", { name: "Decline" }).count(), 1);
      assert.equal(await stale.locator(".proposal-refresh").count(), refreshable ? 1 : 0);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
      if (refreshable) {
        await page.route("**/api/projects/p1/proposals/**", (route) => {
          served.proposals = served.proposals.map((view) => ({
            ...view,
            refreshing_chat_id: "refresh-chat",
          }));
          return route.fulfill({ json: { chat_id: "refresh-chat", operation_id: "op-refresh" } });
        });
        const before = page.url();
        await stale.locator(".proposal-refresh").click();
        const open = stale.getByRole("link", { name: "Open chat" });
        await open.waitFor();
        assert.equal(page.url(), before);
        assert.match(await open.getAttribute("href"), /refresh-chat/);
        await shoot(page, "proposal-refreshing-390");
      }
      await page.close();
    }

    const elsewhere = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    await mockApi(elsewhere, []);
    await serveCards(elsewhere, {
      proposals: [proposalCard("proposal/a", "H2 standing → supported")],
      asked: [],
    });
    let decides = 0;
    await elsewhere.route(/\/api\/approval-cards\/proposals\//, (route) => {
      decides += 1;
      return route.fulfill({ status: 409, json: { detail: { code: "proposal_not_pending" } } });
    });
    await elsewhere.route("**/api/projects/p1/chats/moss/questions", (route) =>
      route.fulfill({ json: [] }),
    );
    await elsewhere.goto(`${base}#/agent/moss`);
    const gone = elsewhere.getByRole("region", { name: "Moss" });
    await gone.getByRole("button", { name: "Approve" }).click();
    await gone.locator(".approval-quiet").getByRole("link").waitFor();
    assert.equal(await gone.getByRole("button", { name: "Approve" }).count(), 0);
    assert.equal(decides, 1);
    await elsewhere.close();

    const decided = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    await mockApi(decided, []);
    await serveCards(decided, {
      proposals: [proposalCard("proposal/a", "H2 standing → supported")],
      asked: [],
    });
    let answer;
    const held = new Promise((resolve) => (answer = resolve));
    let taps = 0;
    await decided.route(/\/api\/approval-cards\/proposals\//, async (route) => {
      taps += 1;
      await held;
      return route.fulfill({
        status: 409,
        json: { detail: { code: "proposal_decided", status: "rejected" } },
      });
    });
    await decided.route("**/api/projects/p1/chats/moss/questions", (route) =>
      route.fulfill({ json: [] }),
    );
    await decided.goto(`${base}#/agent/moss`);
    const card = decided.getByRole("region", { name: "Moss" }).locator(".approval-card");
    await card.getByRole("button", { name: "Decline" }).click();
    await card.waitFor({ state: "detached" });
    answer();
    const quiet = decided.locator(".approval-quiet");
    await quiet.waitFor();
    assert.equal(await quiet.getByRole("link").count(), 0);
    assert.equal(taps, 1);
    await decided.close();

    const failing = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    await mockApi(failing, []);
    const shown = { proposals: [proposalCard("proposal/a", "H2 standing → supported")], asked: [] };
    await serveCards(failing, shown);
    await failing.route(/\/api\/approval-cards\/proposals\//, (route) => {
      shown.fail = true;
      return route.fulfill({ json: { proposal_id: "proposal/a", status: "approved" } });
    });
    await failing.route("**/api/projects/p1/chats/moss/questions", (route) =>
      route.fulfill({ json: [] }),
    );
    await failing.goto(`${base}#/agent/moss`);
    const moss = failing.getByRole("region", { name: "Moss" });
    await moss.locator(".approval-card").waitFor();
    const cardsRead = failing.waitForResponse((response) =>
      new URL(response.url()).pathname.endsWith("/agent-threads/cards"),
    );
    await moss.getByRole("button", { name: "Approve" }).click();
    assert.equal((await cardsRead).status(), 500);
    await moss.locator(".approval-quiet, .approval-card").first().waitFor({
      state: "detached",
    });
    assert.ok(await moss.locator(".chat-annotatable-answer").count());
    assert.equal(await moss.locator(".agent-chat-view-line.error").count(), 0);
    await moss.locator(".agent-cards-unavailable").waitFor();
    shown.fail = false;
    shown.proposals = [proposalCard("proposal/b", "H3 standing → refuted")];
    await moss.locator('.approval-card[aria-label*="H3 standing"]').waitFor({ timeout: 20_000 });
    assert.equal(await moss.locator(".agent-cards-unavailable").count(), 0);
    await failing.close();
  });
});

test("a refused Proposal decision or park puts the card back with its error", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    await mockApi(page, []);
    await serveCards(page, {
      proposals: [proposalCard("proposal/a", "H2 standing → supported")],
      asked: [],
    });
    await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
      route.fulfill({ json: [] }),
    );
    let refuse;
    let refused = new Promise((resolve) => (refuse = resolve));
    await page.route(/\/api\/approval-cards\/proposals\//, async (route) => {
      await refused;
      return route.fulfill({ status: 422, json: { detail: "Graph is locked" } });
    });
    await page.route(/\/api\/projects\/p1\/proposals\/.+\/park$/, async (route) => {
      await refused;
      return route.fulfill({ status: 422, json: { detail: "Park refused" } });
    });
    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    const card = moss.locator('.approval-card[aria-label*="H2 standing"]');
    await card.getByRole("button", { name: "Approve" }).click();
    await card.waitFor({ state: "detached" });
    refuse();
    await card.getByRole("alert").filter({ hasText: "Graph is locked" }).waitFor();
    refused = new Promise((resolve) => (refuse = resolve));
    await card.getByRole("button", { name: "Park for later" }).click();
    await moss.locator(".approval-card.parked.folded").waitFor();
    refuse();
    await moss
      .locator(".approval-card:not(.parked)")
      .getByRole("alert")
      .filter({ hasText: "Park refused" })
      .waitFor();
    await page.close();
  });
});

test("Pip shows every relayed card in its scroll at its time, and a decided one leaves at once", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      const writes = [];
      await mockApi(page, writes);
      const served = {
        proposals: [proposalCard("proposal/w", "Warmup ablation is done")],
        asked: [{ ...card, project_name: "Sparse attention" }],
      };
      await serveCards(page, served);
      await page.route(/\/api\/approval-cards\/proposals\//, (route) => {
        served.proposals = [];
        return route.fulfill({ json: { proposal_id: "proposal/w", status: "approved" } });
      });
      const reason = "Writes to this project are paused";
      await page.route("**/api/approval-cards/q1", (route) => {
        served.asked = [];
        writes.push({ path: "/api/approval-cards/q1" });
        return route.fulfill({ json: { outcome: "failed", reason } });
      });
      await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
        route.fulfill({ json: [] }),
      );
      const warmup = (scope) => scope.locator('.approval-card[aria-label*="Warmup ablation"]');

      await page.goto(`${base}#/agent/moss`);
      const moss = page.getByRole("region", { name: "Moss" });
      await warmup(moss).waitFor();

      await page.evaluate(() => {
        location.hash = "#/agent/space";
      });
      const pip = page.getByRole("region", { name: "Pip" });
      const lines = pip.locator(".agent-chat-view-lines");
      await warmup(lines).waitFor();
      assert.deepEqual(
        await lines
          .locator(".approval-card")
          .evaluateAll((cards) => cards.map((card) => card.getAttribute("aria-label"))),
        await pip
          .locator(".approval-card")
          .evaluateAll((cards) => cards.map((card) => card.getAttribute("aria-label"))),
      );
      const order = await lines
        .locator(".approval-card")
        .evaluateAll((cards) => cards.map((card) => card.getAttribute("aria-label")));
      assert.equal(order.length, 2);
      assert.ok(order[0].includes("Warmup"));
      assert.equal(await lines.locator(".entity-chip.project").count(), 2);
      const box = await warmup(lines).boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shoot(page, `pip-cards-${width}`);

      await warmup(lines).getByRole("button", { name: "Approve" }).click();
      await warmup(lines).waitFor({ state: "detached" });
      await lines.locator(".approval-card").getByRole("button", { name: "Approve" }).click();
      await lines.locator(".approval-card").waitFor({ state: "detached" });
      assert.ok(writes.some((write) => write.path === "/api/approval-cards/q1"));

      const mossCards = page.waitForResponse((response) =>
        new URL(response.url()).search.includes("thread_id=moss"),
      );
      await page.evaluate(() => {
        location.hash = "#/agent/moss";
      });
      await moss.locator(".chat-annotatable-answer").first().waitFor();
      await mossCards;
      await warmup(moss).waitFor({ state: "detached" });
      await page.evaluate(() => {
        location.hash = "#/agent/space";
      });
      await pip.locator(".chat-composer").waitFor();
      await page.waitForTimeout(100);
      assert.equal(await pip.locator(".approval-card").count(), 0);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("Pip's own card for a branch Proposal names the branch and leaves its scroll once decided", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      const writes = [];
      await mockApi(page, writes);
      const branchId = "early-probe-60";
      const own = {
        ...card,
        owner_id: "space",
        operation_id: "op-space",
        capability: "space",
        project_name: "Sparse attention",
        card: {
          ...card.card,
          action: { ...card.card.action, branch_id: branchId },
        },
      };
      const served = { proposals: [], asked: [own] };
      await serveCards(page, served);
      await page.route("**/api/approval-cards/q1", (route) => {
        served.asked = [];
        writes.push(route.request().postDataJSON());
        return route.fulfill({ json: { outcome: "approved" } });
      });

      await page.goto(`${base}#/agent/space`);
      const dock = page.getByRole("region", { name: "Pip" }).locator(".agent-chat-view-lines");
      const shown = dock.locator(".approval-card[data-state='pending']");
      await shown.waitFor();
      assert.ok((await shown.getAttribute("aria-label")).includes(branchId));
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shoot(page, `pip-branch-card-${width}`);
      await dock.getByRole("button", { name: "Approve" }).click();
      await dock.locator(".approval-card").waitFor({ state: "detached" });
      assert.deepEqual(writes.at(-1), { decision: "approve", pinned_sha256: "sha-1" });
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("Pip's scroll relays a project question with its origin and time, and answering it removes the card", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      const writes = [];
      await mockApi(page, writes);
      const relayed = {
        ...card,
        question_id: "q-relay",
        owner_kind: "episode",
        owner_id: "e7",
        operation_id: "op-e7",
        question: "Which learning rate should the next sweep use?",
        choices: ["3e-4", "1e-4"],
        created_at: ago(60 * 30),
        card: null,
        project_id: "p2",
        project_name: "Tokenizer ablations",
        source_label: "byte-level sweep",
      };
      const served = {
        proposals: [],
        asked: [{ ...card, project_name: "Sparse attention" }],
        questions: [relayed],
      };
      await serveCards(page, served);
      let refuse;
      const refused = new Promise((resolve) => (refuse = resolve));
      let answers = 0;
      await page.route("**/api/projects/p2/questions/q-relay/answer", async (route) => {
        answers += 1;
        if (answers === 1) {
          await refused;
          return route.fulfill({ status: 409, json: { detail: "Question moved" } });
        }
        served.questions = [];
        writes.push({
          path: new URL(route.request().url()).pathname,
          ...route.request().postDataJSON(),
        });
        return route.fulfill({ json: { ...relayed, state: "answered" } });
      });

      await page.goto(`${base}#/agent/space`);
      const dock = page.getByRole("region", { name: "Pip" }).locator(".agent-chat-view-lines");
      const asked = dock.locator(".approval-card[data-state='pending']");
      await asked.waitFor();
      assert.equal(
        await asked.locator("time.card-asked").getAttribute("datetime"),
        card.created_at,
      );
      const question = dock.locator(".question-card[data-question-id='q-relay']");
      await question.waitFor();
      assert.ok(
        await question.evaluate(
          (node, other) =>
            Boolean(
              node.compareDocumentPosition(document.querySelector(other)) &
              Node.DOCUMENT_POSITION_FOLLOWING,
            ),
          ".agent-chat-view-lines .approval-card",
        ),
      );
      assert.equal(
        await question.locator(".question-origin .entity-chip.project").getAttribute("href"),
        "#/projects/p2",
      );
      assert.ok(
        (await question.locator(".question-origin").textContent()).includes("byte-level sweep"),
      );
      assert.equal(
        await question.locator("time.card-asked").getAttribute("datetime"),
        relayed.created_at,
      );
      const box = await question.boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shoot(page, `pip-question-${width}`);

      await question.getByRole("button", { name: "3e-4" }).click();
      await question.waitFor({ state: "detached", timeout: 1000 });
      refuse();
      await question.getByRole("alert").waitFor();
      await sampleFrames(page, () => ({
        question: Boolean(document.querySelector(".question-card[data-question-id='q-relay']")),
      }));
      await question.getByRole("button", { name: "3e-4" }).click();
      await question.waitFor({ state: "detached" });
      await page.waitForTimeout(500);
      await assertPaintedAtTap(page, (shown) => !shown.question);
      assert.deepEqual(writes.at(-1), {
        path: "/api/projects/p2/questions/q-relay/answer",
        answer: "",
        choices: ["3e-4"],
      });
      assert.equal(await dock.locator(".approval-card[data-state='pending']").count(), 1);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("Moss shows its own cards, its own open questions and relayed questions in its scroll, once each", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      const writes = [];
      await mockApi(page, writes);
      const own = {
        ...card,
        question_id: "q-own",
        question: "Keep the existing baseline?",
        card: null,
      };
      const relayed = {
        ...own,
        question_id: "q-project-relay",
        owner_kind: "episode",
        owner_id: "e7",
        question: "Which learning rate should the next sweep use?",
        choices: ["3e-4", "1e-4"],
        project_id: "p1",
        project_name: "Sparse attention",
        source_label: "Validation sweep",
      };
      const served = {
        proposals: [proposalCard("proposal/a", "H2 standing → supported")],
        asked: [{ ...card, project_name: "Sparse attention" }],
        questions: [relayed, { ...own, project_id: "p1" }],
      };
      await serveCards(page, served);
      let releaseQuestions;
      const questionsHeld = new Promise((resolve) => (releaseQuestions = resolve));
      await page.route("**/api/projects/p1/chats/moss/questions", async (route) => {
        await questionsHeld;
        return route.fulfill({ json: [card, own] });
      });
      await page.route("**/api/projects/p1/questions/q-project-relay/answer", (route) => {
        served.questions = [];
        writes.push({
          path: new URL(route.request().url()).pathname,
          ...route.request().postDataJSON(),
        });
        return route.fulfill({ json: { ...relayed, state: "answered" } });
      });
      await page.goto(`${base}?view=project`);
      const thread = page.getByRole("region", { name: "Moss" });
      const lines = thread.locator(".agent-chat-view-lines");
      const question = lines.locator(".question-card[data-question-id='q-project-relay']");
      await lines.locator(".approval-card").first().waitFor();
      releaseQuestions();
      await lines.locator(".question-card[data-question-id='q-own']").waitFor();
      const shown = () =>
        thread
          .locator(".approval-card, .question-card")
          .evaluateAll((cards) =>
            cards.map((card) => card.dataset.questionId ?? card.dataset.taskCard ?? card.className),
          );
      const all = await shown();
      assert.equal(all.length, 4);
      assert.equal(all.filter((id) => id.startsWith("q-")).length, 2);
      assert.equal(await lines.locator(".approval-card, .question-card").count(), 4);
      assert.match(await question.locator(".question-origin").textContent(), /Validation sweep/);
      assert.equal(
        await question.locator(".entity-chip.project").getAttribute("href"),
        "#/projects/p1",
      );
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shoot(page, `moss-question-${width}`);
      await question.getByRole("button", { name: "3e-4" }).click();
      await question.waitFor({ state: "detached" });
      assert.deepEqual(writes.at(-1), {
        path: "/api/projects/p1/questions/q-project-relay/answer",
        answer: "",
        choices: ["3e-4"],
      });
      assert.equal((await shown()).length, 3);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("an own asked card waits for its questions and shows its decision before the refresh", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, []);
    await serveCards(page, { proposals: [], asked: [card] });
    let approved = false;
    let releaseQuestions;
    let questionsHeld = new Promise((resolve) => (releaseQuestions = resolve));
    await page.route("**/api/projects/p1/chats/moss/questions", async (route) => {
      await questionsHeld;
      return route.fulfill({
        json: [
          approved
            ? {
                ...card,
                state: "answered",
                answer: "approved",
                card: { ...card.card, state: "approved" },
              }
            : card,
        ],
      });
    });
    await page.route("**/api/approval-cards/q1", (route) => {
      approved = true;
      questionsHeld = new Promise((resolve) => (releaseQuestions = resolve));
      return route.fulfill({ json: { outcome: "approved" } });
    });
    const cardsRead = page.waitForResponse((response) =>
      response.url().includes("/api/agent-threads/cards"),
    );
    await page.goto(`${base}#/agent/moss`);
    const lines = page.getByRole("region", { name: "Moss" }).locator(".agent-chat-view-lines");
    await cardsRead;
    await page.waitForTimeout(200);
    assert.equal(await lines.locator(".approval-card").count(), 0);
    releaseQuestions();
    const approve = lines.locator(".approval-card").getByRole("button", { name: "Approve" });
    await approve.click();
    await lines.locator(".approval-card[data-state='approved']").waitFor();
    assert.equal(await approve.count(), 0);
    releaseQuestions();
    await lines.locator(".approval-card[data-state='approved']").waitFor();
    assert.equal(await lines.locator(".approval-card").count(), 1);
    assert.deepEqual(errors, []);
    await page.close();
  });
});

test("Pip's Running button counts what needs the member and each row opens its run", async () => {
  await withFixture(async (browser, base) => {
    const rows = [
      {
        kind: "thread",
        id: "moss",
        project_id: "p1",
        project_name: "Sparse attention",
        title: "Moss",
        needs_you: true,
        label: "Asked you a question",
        watching: 0,
        at: ago(3),
        link: "#/agent/moss",
      },
      {
        kind: "experiment_loop",
        id: "e1",
        project_id: "p1",
        project_name: "Sparse attention",
        title: "sa-v3-64k context run with the long warmup schedule and doubled batch",
        needs_you: true,
        label: "Failed",
        watching: 0,
        at: ago(20),
        link: "#/projects/p1/targets/main/episode/e1",
      },
      {
        kind: "auto_research",
        id: "e2",
        project_id: "p2",
        project_name: "Tokenizer ablations",
        title: "Byte-level study",
        needs_you: false,
        label: "Running",
        watching: 2,
        at: ago(1),
        link: "#/projects/p2/targets/main/episode/e2",
      },
      {
        kind: "thread",
        id: "biscuit",
        project_id: "p2",
        project_name: "Tokenizer ablations",
        title: "Biscuit",
        needs_you: false,
        label: "Working",
        watching: 0,
        at: ago(2),
        link: "#/agent/biscuit",
      },
      {
        kind: "experiment_loop",
        id: "e3",
        project_id: "p3",
        project_name: "Long-context eval",
        title: "needle-128k",
        needs_you: false,
        label: "Running",
        watching: 0,
        at: ago(40),
        link: "#/projects/p3/targets/main/episode/e3",
      },
    ];
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      let running = { rows: [], needs: 0, total: 0 };
      let failures = 0;
      await page.route("**/api/agent-threads/running", (route) =>
        failures-- > 0
          ? route.fulfill({ status: 503, json: {} })
          : route.fulfill({ json: running }),
      );
      const pip = page.getByRole("region", { name: "Pip" });
      const button = pip.getByRole("button", { name: /^Running/ });

      const idle = page.waitForResponse(/\/api\/agent-threads\/running$/);
      await page.goto(`${base}#/agent/space`);
      await idle;
      await pip.locator(".chat-composer").waitFor();
      await page.waitForTimeout(100);
      assert.equal(await button.count(), 0);

      running = { rows, needs: 2, total: 5 };
      failures = 1;
      const refused = page.waitForResponse((response) => response.status() === 503);
      await page.evaluate(() => (window.agentCardsVersion = "2"));
      await refused;
      await button.waitFor();
      assert.equal((await button.textContent()).trim(), "2 / 5");
      const header = await pip
        .locator(".chat-context-controls")
        .evaluate((tools) => [...tools.children].map((child) => child.getAttribute("title")));
      assert.ok(header.indexOf("Running") < header.indexOf("Wakes"));
      await button.click();
      const popover = page.getByRole("dialog", { name: "Running" });
      const shown = popover.locator(".running-row");
      assert.equal(await shown.count(), rows.length);
      for (const [index, row] of rows.entries()) {
        const entry = shown.nth(index);
        assert.equal(await entry.locator("strong").textContent(), row.title);
        assert.equal(
          await entry.getAttribute("href"),
          row.kind === "thread" ? row.link : `#/agent/run/${row.project_id}/${row.id}`,
        );
        assert.equal(await entry.locator("time").getAttribute("datetime"), row.at);
        assert.equal(await entry.locator("[data-deferred]").count(), row.needs_you ? 1 : 0);
      }
      const divided = await popover.evaluate((panel) => {
        const divider = panel.querySelectorAll(".running-divider");
        return [divider.length, divider[0]?.previousElementSibling?.getAttribute("href")];
      });
      assert.deepEqual(divided, [1, "#/agent/run/p1/e1"]);
      const box = await popover.boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shoot(page, `pip-running-${width}`);

      await shown.nth(3).click();
      await page.getByRole("region", { name: "Biscuit" }).waitFor();
      assert.equal(await page.evaluate(() => location.hash), "#/agent/biscuit");
      assert.equal(await popover.count(), 0);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("an open-card move during a thread-list load reloads the list once that load ends", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage();
    await mockApi(page, []);
    let reads = 0;
    let held = null;
    await page.route(
      (url) => url.pathname === "/api/agent-threads",
      async (route) => {
        reads += 1;
        if (held) {
          const release = held;
          held = null;
          await page.evaluate(() => (window.agentCardsVersion = "2"));
          await page.waitForTimeout(1500);
          release();
        }
        await route.fallback();
      },
    );
    await page.goto(`${base}#/agent/space`);
    await page.getByRole("region", { name: "Pip" }).locator(".chat-composer").waitFor();
    await page.waitForTimeout(500);
    const ended = new Promise((resolve) => (held = resolve));
    await page.evaluate(() => (window.agentThreadsVersion = "2"));
    await ended;
    const before = reads;
    for (let waited = 0; reads === before && waited < 3000; waited += 100)
      await page.waitForTimeout(100);
    assert.ok(reads > before);
    await page.close();
  });
});

test("a read mark elsewhere reloads only the list", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage();
    await mockApi(page, []);
    const reads = [];
    page.on("request", (request) => reads.push(new URL(request.url()).pathname));
    await page.goto(`${base}?wire#/agent/space`);
    await page.getByRole("region", { name: "Pip" }).locator(".chat-composer").waitFor();
    await page.waitForTimeout(1500);
    const count = (path) => reads.filter((read) => read === path).length;
    const before = {
      list: count("/api/agent-threads"),
      transcript: count("/api/agent-threads/space/transcript"),
    };
    await page.evaluate(() => (window.agentThreadReads = "2"));
    for (
      let waited = 0;
      count("/api/agent-threads") === before.list && waited < 4000;
      waited += 100
    )
      await page.waitForTimeout(100);
    await page.waitForTimeout(500);
    assert.equal(count("/api/agent-threads"), before.list + 1);
    assert.equal(count("/api/agent-threads/space/transcript"), before.transcript);
    await page.close();
  });
});

test("a Running read that a version overtakes is read again", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage();
    await mockApi(page, []);
    let running = { rows: [], needs: 0, total: 0 };
    let reads = 0;
    await page.route("**/api/agent-threads/running", async (route) => {
      reads += 1;
      const snapshot = running;
      if (reads === 1) {
        running = {
          rows: [
            {
              kind: "thread",
              id: "moss",
              project_id: "p1",
              project_name: "Sparse attention",
              title: "Moss",
              needs_you: true,
              label: "Asked you a question",
              watching: 0,
              at: ago(3),
              link: "#/agent/moss",
            },
          ],
          needs: 1,
          total: 1,
        };
        await page.evaluate(() => (window.agentCardsVersion = "2"));
        await page.waitForTimeout(1500);
      }
      if (failing) return route.fulfill({ status: 500, json: { detail: "down" } });
      await route.fulfill({ json: snapshot });
    });
    let failing = false;
    await page.goto(`${base}#/agent/space`);
    const pip = page.getByRole("region", { name: "Pip" });
    const button = pip.locator(".running-button");
    await button.waitFor();
    assert.equal(reads, 2);
    assert.equal(await button.textContent(), "1 / 1");

    failing = true;
    await page.evaluate(() => (window.agentCardsVersion = "3"));
    await pip.locator(".running-button.stale").waitFor();
    assert.equal(await button.textContent(), "");
    failing = false;
    await pip.locator(".running-button:not(.stale)").waitFor({ timeout: 15_000 });
    assert.equal(await button.textContent(), "1 / 1");
    await page.close();
  });
});

test("only the newest card read counts, and a stale read never revives a decided card", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    await mockApi(page, []);
    let proposals = [
      proposalCard("proposal/a", "H2 standing → supported"),
      proposalCard("proposal/b", "Retire the 8k baseline"),
    ];
    let holding = false;
    const held = [];
    let arrived = () => undefined;
    await page.route(/\/api\/agent-threads\/cards(?:\?.*)?$/, (route) => {
      const json = { proposal_cards: proposals, asked_cards: [] };
      if (!holding) return route.fulfill({ json });
      held.push(() => route.fulfill({ json }));
      arrived();
    });
    await page.route(/\/api\/approval-cards\/proposals\//, (route) => {
      const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/").at(-1));
      proposals = proposals.filter((view) => view.proposal.id !== id);
      return route.fulfill({ json: { proposal_id: id, status: "approved" } });
    });
    const approveFront = async () => {
      const read = new Promise((resolve) => {
        arrived = resolve;
      });
      await dock
        .locator(".approval-card[data-state='pending']")
        .first()
        .getByRole("button", { name: "Approve" })
        .click();
      await read;
    };
    await page.goto(`${base}#/agent/space`);
    const dock = page.getByRole("region", { name: "Pip" }).locator(".agent-chat-view-lines");
    await dock.locator(".approval-card[data-state='pending']").first().waitFor();
    const titles = () =>
      dock
        .locator(".approval-card")
        .evaluateAll((nodes) => nodes.map((node) => node.getAttribute("aria-label")));
    holding = true;

    await approveFront();
    assert.equal((await titles()).length, 1);
    assert.ok((await titles())[0].includes("Retire"));
    await approveFront();
    assert.equal((await titles()).length, 0);

    const [older, newer] = held;
    newer();
    await page.waitForTimeout(150);
    assert.equal((await titles()).length, 0);
    older();
    await page.waitForTimeout(150);
    assert.equal((await titles()).length, 0);
    await page.close();
  });
});

const queuedMessage = (id, text, extra = {}) => ({
  kind: "message",
  queue_id: id,
  message: text,
  created_at: ago(1),
  refusal_reason: null,
  ...extra,
});

/** Moss's queue routes as the backend answers them, recording each write. */
async function serveQueue(page, served) {
  await page.route(/\/api\/agent-threads\/moss\/queue(?:\/[^/]+)?$/, (route) => {
    const request = route.request();
    const id = decodeURIComponent(new URL(request.url()).pathname.split("/").at(-1));
    if (request.method() === "GET")
      return served.failRead
        ? route.fulfill({ status: 500, json: { detail: "down" } })
        : route.fulfill({ json: { items: served.items } });
    if (request.method() === "DELETE") {
      served.deleted.push(id);
      served.items = served.items.filter((item) => item.queue_id !== id);
      return route.fulfill({ status: 204 });
    }
    const body = request.postDataJSON();
    if (served.refuse) {
      served.refuse = false;
      served.refusedKey = request.headers()["idempotency-key"];
      return route.fulfill({ status: 500, json: { detail: "down" } });
    }
    const queueId = `queued-${served.posted.length}`;
    served.posted.push({ key: request.headers()["idempotency-key"], body });
    served.items = [
      ...served.items,
      queuedMessage(queueId, body.message, {
        comment_thread_ids: body.comment_thread_ids,
        turn_id: `turn-${queueId}`,
        request_id: request.headers()["idempotency-key"],
        sent: Boolean(body.sent),
        waits_for: served.waitsFor?.(body) ?? null,
      }),
    ];
    served.onPost?.(body);
    return route.fulfill({
      status: 202,
      json: { queue_id: queueId, turn_id: `turn-${queueId}`, operation_id: null },
    });
  });
}

/** Acts, then waits for the thread route's write to be answered, which outlives the emptied box. */
async function answered(page, route, act) {
  const response = page.waitForResponse(
    (candidate) =>
      candidate.request().method() === "POST" && candidate.url().endsWith(`/api/${route}`),
  );
  await act();
  await response;
}

/** Moves the agent-thread watermark, so the open thread reloads. */
async function moveWatermark(page) {
  await page.evaluate(() => {
    window.agentThreadsVersion = String(Number(window.agentThreadsVersion ?? "1") + 1);
  });
}

test("waiting turns show one line each above the composer; remove and dismiss leave smoothly", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      const refusedText = "Rerun the 64k sweep with the fixed tokenizer and compare every head";
      const served = {
        items: [
          {
            kind: "handoff",
            handoff_id: "h1",
            message: "Check whether the warmup run finished and report its final loss in detail",
            source_agent_name: "Pip",
            ready_at: ago(3),
          },
          queuedMessage("q1", "Then plot the loss curve against the 8k baseline", {
            attachment_count: 2,
          }),
          queuedMessage("q2", refusedText, { refusal_reason: "thread_closed" }),
        ],
        posted: [],
        deleted: [],
      };
      await serveQueue(page, served);

      await page.goto(`${base}#/agent/moss`);
      const moss = page.getByRole("region", { name: "Moss" });
      const queue = moss.locator(".thread-queue");
      const rows = queue.locator(".thread-queue-row");
      await rows.nth(2).waitFor();
      assert.equal(await rows.count(), 3);
      assert.equal(await rows.nth(0).locator(".chat-turn-trigger.handoff").count(), 1);
      assert.ok((await rows.nth(0).textContent()).includes("Pip"));
      assert.equal(await rows.nth(1).getByRole("button", { name: "Remove" }).count(), 1);
      assert.equal(await rows.nth(0).getByRole("button").count(), 0);
      assert.equal(await rows.nth(2).getAttribute("data-refused"), "");
      const queueBox = await queue.boundingBox();
      const composer = await moss.locator(".chat-composer").boundingBox();
      assert.ok(queueBox.y + queueBox.height <= composer.y + 1);
      assert.ok(Math.abs(queueBox.x - composer.x) <= 1);
      assert.ok(Math.abs(queueBox.width - composer.width) <= 1);
      for (const row of await rows.all()) {
        const box = await row.boundingBox();
        assert.ok(box.height <= 50, `row height ${box.height}`);
        for (const button of await row.getByRole("button").all()) {
          const target = await button.boundingBox();
          if (width === 390) assert.ok(target.height >= 44 && target.width >= 44);
        }
      }
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await page.waitForTimeout(300);
      await shoot(page, `thread-queue-${width}`);

      await rows.nth(1).getByRole("button", { name: "Edit" }).click();
      await page.waitForFunction(() => document.querySelectorAll(".thread-queue-row").length === 2);
      await page.waitForFunction(
        ([field, expected]) => field.value === expected,
        [
          await moss.getByRole("textbox", { name: "Message" }).elementHandle(),
          "Then plot the loss curve against the 8k baseline",
        ],
      );
      assert.deepEqual(served.deleted, ["q1"]);

      await moss.getByRole("textbox", { name: "Message" }).fill("draft");
      await rows.nth(1).getByRole("button", { name: "Dismiss" }).click();
      await page.waitForFunction(() => document.querySelectorAll(".thread-queue-row").length === 1);
      await page.waitForFunction(
        ([field, expected]) => field.value === expected,
        [
          await moss.getByRole("textbox", { name: "Message" }).elementHandle(),
          `${refusedText}\n\ndraft`,
        ],
      );
      assert.deepEqual(served.deleted, ["q1", "q2"]);

      served.failRead = true;
      const failed = moss.locator(".agent-refresh-trouble");
      for (let read = 0; read < 3; read += 1) {
        assert.equal(await failed.count(), 0);
        const reading = page.waitForResponse((response) =>
          response.url().endsWith("/agent-threads/moss/queue"),
        );
        await moveWatermark(page);
        await reading;
        await page.waitForTimeout(100);
      }
      await failed.waitFor();
      assert.equal(await moss.locator(".agent-chat-view-line.error").count(), 0);
      served.failRead = false;
      await failed.click();
      await failed.waitFor({ state: "detached" });
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("a queued message that already started says so briefly; a failed removal stays until dismissed", async () => {
  await withFixture(async (browser, base) => {
    await Promise.all(
      [1440, 390].map(async (width) => {
        const page = await browser.newPage({
          viewport: { width, height: width === 390 ? 844 : 900 },
        });
        const errors = [];
        page.on("pageerror", (error) => errors.push(error.message));
        await mockApi(page, []);
        const served = {
          items: [queuedMessage("q1", "Then plot the loss"), queuedMessage("q2", "Then stop")],
          posted: [],
          deleted: [],
        };
        await serveQueue(page, served);
        await page.route(/\/api\/agent-threads\/moss\/queue\/q1$/, (route) => {
          served.items = served.items.filter((item) => item.queue_id !== "q1");
          return route.fulfill({
            status: 409,
            json: {
              detail: { code: "queued_message_started", message: "This message already started" },
            },
          });
        });
        await page.route(/\/api\/agent-threads\/moss\/queue\/q2$/, (route) =>
          route.fulfill({ status: 500, json: { detail: "The queue could not be written" } }),
        );
        await page.goto(`${base}#/agent/moss`);
        const moss = page.getByRole("region", { name: "Moss" });
        const rows = moss.locator(".thread-queue-row");
        const notice = moss.locator(".agent-chat-view-notice > .banner");
        await rows.nth(1).waitFor();

        await rows.nth(0).getByRole("button", { name: "Edit" }).click();
        await notice.filter({ hasText: "This message already started" }).waitFor();
        assert.equal(await notice.getAttribute("role"), "status");
        await page.waitForFunction(
          () => document.querySelectorAll(".thread-queue-row").length === 1,
        );
        await page.waitForTimeout(400);
        await shoot(page, `queue-started-notice-${width}`);
        await notice.waitFor({ state: "detached", timeout: 10_000 });
        assert.equal(await moss.getByRole("textbox", { name: "Message" }).inputValue(), "");

        await rows.getByRole("button", { name: "Remove" }).click();
        await notice.filter({ hasText: "The queue could not be written" }).waitFor();
        assert.equal(await notice.getAttribute("role"), "alert");
        assert.equal(await notice.evaluate((element) => element.getAnimations().length), 0);
        await rows.filter({ hasText: "Then stop" }).waitFor();
        await shoot(page, `queue-failed-notice-${width}`);
        await notice.getByRole("button", { name: "Dismiss" }).click();
        await notice.waitFor({ state: "detached" });
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
        assert.deepEqual(errors, []);
        await page.close();
      }),
    );
  });
});

test("Enter never queues: it steers, or hands the message over to join the turn; only Queue waits", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const writes = [];
    await mockApi(page, writes);
    const served = {
      items: [],
      posted: [],
      deleted: [],
      waitsFor: (body) =>
        body.attachment_set_id ? "files" : body.sent && served.items.length ? "earlier" : null,
    };
    await serveQueue(page, served);
    const running = {
      ...settled("op-moss"),
      active: true,
      settled: false,
      finished: false,
      attempt: 1,
      can_steer: true,
      steer_visible: true,
      steer_turn_id: "turn-1",
      status_message: "Working",
    };
    let task = running;
    await page.route("**/api/agent-threads/moss/tasks/op-moss", (route) =>
      route.fulfill({ json: task }),
    );
    const steers = [];
    await page.route("**/api/agent-threads/moss/tasks/op-moss/steer", (route) => {
      const body = route.request().postDataJSON();
      steers.push(body);
      return route.fulfill({ json: message(body.message_id, "user", body.message, "op-moss") });
    });
    await page.route(/\/attachments(?:\?.*)?$/, (route) =>
      route.fulfill({
        json: {
          attachment_set_id: "set-1",
          attachment: {
            attachment_id: "file-1",
            name: "notes.txt",
            media_type: "text/plain",
            size: 5,
            expires_at: new Date(now + 86400_000).toISOString(),
          },
        },
      }),
    );

    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    const box = moss.getByRole("textbox", { name: "Message" });
    const rows = moss.locator(".thread-queue-row");
    await moss.locator(".agent-turn-live").waitFor();
    await moss.getByRole("button", { name: "Queue", exact: true }).waitFor();
    await shoot(page, "thread-steer-1440");
    await page.setViewportSize({ width: 390, height: 844 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    await shoot(page, "thread-steer-390");
    await page.setViewportSize({ width: 1440, height: 900 });

    await box.fill("Use the 8k baseline");
    await answered(page, "agent-threads/moss/tasks/op-moss/steer", () => box.press("Enter"));
    await page.waitForFunction(
      () => document.querySelector('textarea[aria-label="Message"]').value === "",
    );
    assert.deepEqual(
      steers.map((steer) => steer.message),
      ["Use the 8k baseline"],
    );
    assert.equal(served.posted.length, 0);

    await moss
      .locator('input[type="file"]')
      .setInputFiles({ name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("notes") });
    await moss.locator(".chat-attachment-chip.ready").waitFor();
    await box.fill("Read this next");
    await box.press("Enter");
    const line = (text) => moss.locator(".agent-chat-view-line", { hasText: text });
    await line("Read this next").getByText("Files go with the next turn").waitFor();
    await moss.locator(".chat-attachment-chip").waitFor({ state: "detached" });
    assert.equal(await rows.count(), 0);
    assert.equal(steers.length, 1);
    assert.equal(served.posted[0].body.message, "Read this next");
    assert.equal(served.posted[0].body.attachment_set_id, "set-1");
    assert.equal(typeof served.posted[0].body.attachment_client_id, "string");
    assert.equal(typeof served.posted[0].key, "string");
    assert.equal(await box.inputValue(), "");

    task = { ...running, can_steer: false, steer_turn_id: null };
    await moveWatermark(page);
    await page.waitForFunction(
      () => !document.querySelector('.chat-send-actions button[aria-label="Steer"]'),
    );
    served.refuse = true;
    await box.fill("Then plot it");
    await box.press("Enter");
    await moss.locator(".chat-composer [role='alert']").waitFor();
    assert.equal(await box.inputValue(), "Then plot it");
    assert.equal(await moss.locator(".agent-chat-view-line.unsent").count(), 0);
    await box.press("Enter");
    await line("Then plot it").getByText("After the message above").waitFor();
    assert.equal(await rows.count(), 0);
    assert.equal(steers.length, 1);
    assert.deepEqual(served.posted[1].body, {
      message: "Then plot it",
      sent: true,
      provider: "claude",
      model: "opus",
      reasoning: "high",
      fast: false,
      invoked_workflow_ids: [],
      invoked_skill_ids: [],
      invoked_provider_skill_names: [],
    });
    assert.equal(served.posted[1].key, served.refusedKey);

    await moss.locator(".chat-annotatable-answer").first().waitFor();
    await moss.evaluate((element) => {
      const answer = element.querySelector(".chat-annotatable-answer");
      const node = document.createTreeWalker(answer, NodeFilter.SHOW_TEXT).nextNode();
      const range = document.createRange();
      range.setStart(node, 0);
      range.setEnd(node, 4);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
    });
    await page.locator(".chat-selection-comment").click();
    await page.getByRole("textbox", { name: "Comment", exact: true }).fill("Compare to baseline");
    await page
      .getByRole("dialog", { name: "Comment" })
      .getByRole("button", { name: "Comment", exact: true })
      .click();
    const docked = moss.getByRole("button", { name: "1 comment" });
    await docked.waitFor();
    await answered(page, "agent-threads/moss/queue", () =>
      moss.getByRole("button", { name: "Queue", exact: true }).click(),
    );
    await rows.first().waitFor();
    assert.equal(served.posted[2].body.comment_thread_ids.length, 1);
    await docked.waitFor({ state: "detached" });
    await rows.first().locator(".thread-queue-comments").waitFor();

    assert.equal(await rows.first().locator(".thread-queue-comments").count(), 1);
    await page.setViewportSize({ width: 390, height: 844 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    const rowBox = await rows.first().boundingBox();
    assert.ok(rowBox.x >= 0 && rowBox.x + rowBox.width <= 390);
    await shoot(page, "thread-queue-comments-390");
    await page.setViewportSize({ width: 1440, height: 900 });
    await shoot(page, "thread-queue-comments-1440");
    await rows.first().getByRole("button", { name: "Edit" }).click();
    await docked.waitFor();
    await rows.first().waitFor({ state: "detached" });
    await answered(page, "agent-threads/moss/queue", () =>
      moss.getByRole("button", { name: "Queue", exact: true }).click(),
    );
    await rows.first().waitFor();
    assert.deepEqual(
      served.posted[3].body.comment_thread_ids,
      served.posted[2].body.comment_thread_ids,
    );
    await docked.waitFor({ state: "detached" });

    task = settled("op-moss");
    await moveWatermark(page);
    await moss.getByRole("button", { name: "Queue", exact: true }).waitFor({ state: "detached" });
    await box.fill("And summarize");
    await answered(page, "agent-threads/moss/queue", () => box.press("Enter"));
    await line("And summarize").waitFor();
    assert.equal(await rows.count(), 1);
    assert.deepEqual(served.posted[4].body, {
      message: "And summarize",
      sent: true,
      provider: "claude",
      model: "opus",
      reasoning: "high",
      fast: false,
      invoked_workflow_ids: [],
      invoked_skill_ids: [],
      invoked_provider_skill_names: [],
    });
    assert.equal(
      writes.filter((write) => write.path === "/api/agent-threads/moss/turns").length,
      0,
    );

    served.items = [];
    await moveWatermark(page);
    await rows.first().waitFor({ state: "detached" });
    await moss.getByRole("button", { name: "Send", exact: true }).waitFor();
    assert.equal(await moss.getByRole("button", { name: "Queue", exact: true }).count(), 0);

    await page.route("**/api/agent-threads/space/tasks/op-space", (route) =>
      route.fulfill({ json: { ...running, operation_id: "op-space" } }),
    );
    await page.evaluate(() => {
      location.hash = "#/agent/space";
    });
    const pip = page.getByRole("region", { name: "Pip" });
    await pip.locator(".agent-turn-live").waitFor();
    await pip.getByRole("button", { name: "Steer", exact: true }).waitFor();
    const pipQueued = [];
    await page.route("**/api/agent-threads/space/queue", (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      pipQueued.push(route.request().postDataJSON());
      return route.fulfill({ status: 202, json: { queue_id: "pip-q", operation_id: null } });
    });
    const pipBox = pip.getByRole("textbox", { name: "Message" });
    await pipBox.fill("Check it /");
    const skillList = page.getByRole("listbox", { name: "Select a skill or workflow" });
    await skillList.getByRole("option").first().waitFor();
    await pipBox.press("Enter");
    await pip.locator('.chat-send-actions button[aria-label="Queue"]').waitFor();
    assert.equal(await pip.locator('.chat-send-actions button[aria-label="Steer"]').count(), 0);
    await answered(page, "agent-threads/space/queue", () => pipBox.press("Enter"));
    await page.waitForFunction(
      () => document.querySelector('textarea[aria-label="Message"]').value === "",
    );
    assert.equal(steers.length, 1);
    assert.deepEqual(
      pipQueued.map((body) => body.invoked_skill_ids),
      [["graph-audit"]],
    );
    await pip.getByRole("button", { name: "Steer", exact: true }).waitFor();
    assert.deepEqual(errors, []);
    await page.close();
  });
});

test("typing and Enter carry on while a message is handed over, and a refused one keeps both texts", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    await mockApi(page, []);
    const served = { items: [], posted: [], deleted: [], waitsFor: () => null };
    await serveQueue(page, served);
    await page.route("**/api/agent-threads/moss/tasks/op-moss", (route) =>
      route.fulfill({
        json: {
          ...settled("op-moss"),
          active: true,
          settled: false,
          finished: false,
          attempt: 1,
          can_steer: false,
          steer_visible: true,
          steer_turn_id: null,
          status_message: "Starting",
        },
      }),
    );
    const held = [];
    await page.route(/\/api\/agent-threads\/moss\/queue$/, async (route) => {
      if (route.request().method() === "POST") await new Promise((resolve) => held.push(resolve));
      return route.fallback();
    });
    const holds = async (count) => {
      const deadline = Date.now() + 5000;
      while (held.length < count && Date.now() < deadline) await page.waitForTimeout(10);
      assert.equal(held.length, count);
    };
    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    const box = moss.getByRole("textbox", { name: "Message" });
    await moss.locator(".agent-turn-live").waitFor();
    await box.click();
    await page.keyboard.type("one");
    await page.keyboard.press("Enter");
    await page.keyboard.type("two");
    await page.keyboard.press("Enter");
    await holds(1);
    assert.equal(await box.inputValue(), "two");
    held[0]();
    await holds(2);
    assert.equal(await box.inputValue(), "");
    assert.deepEqual(
      served.posted.map((post) => post.body.message),
      ["one"],
    );

    served.refuse = true;
    await page.keyboard.type("three");
    held[1]();
    await moss.locator(".chat-composer [role='alert']").waitFor();
    assert.equal(await box.inputValue(), "two\n\nthree");
    assert.equal(await box.evaluate((element) => element === document.activeElement), true);
    await page.close();
  });
});

test("Stop with a typed message stops the turn and sends it as the next one", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, []);
    await serveQueue(page, { items: [], posted: [], deleted: [] });
    let task = {
      ...settled("op-moss"),
      active: true,
      settled: false,
      finished: false,
      can_pause: true,
      status_message: "Working",
    };
    await page.route("**/api/agent-threads/moss/tasks/op-moss", (route) =>
      route.fulfill({ json: task }),
    );
    const paused = [];
    await page.route("**/api/agent-threads/moss/tasks/op-moss/pause", (route) => {
      paused.push(route.request().method());
      task = {
        ...settled("op-moss"),
        settled: false,
        paused: true,
        can_resume: true,
        status_message: "Provider process paused.",
      };
      return route.fulfill({ json: task });
    });
    const sent = [];
    await page.route("**/api/agent-threads/moss/turns", (route) => {
      sent.push(route.request().postDataJSON());
      return route.fulfill({ json: { operation_id: "op-next" } });
    });

    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    await moss.getByRole("button", { name: "Stop", exact: true }).waitFor();
    await moss.getByRole("textbox", { name: "Message" }).fill("Answer now");
    const stop = moss.getByRole("button", { name: "Stop and send", exact: true });
    await stop.waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    await shoot(page, "thread-stop-send-390");
    await answered(page, "agent-threads/moss/turns", () => stop.click());
    await page.waitForFunction(
      () => document.querySelector('textarea[aria-label="Message"]').value === "",
    );
    assert.deepEqual(paused, ["POST"]);
    assert.deepEqual(
      sent.map((turn) => turn.message),
      ["Answer now"],
    );
    assert.deepEqual(errors, []);
    await page.close();
  });
});

test("mail waits in the strip, lands in the transcript, and leaves Steer and Stop and send alone", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      const mail = (id, refusal_reason) => ({
        kind: "mail",
        message_id: id,
        sender_name: "Ada",
        message: "Also log the gradient norm every 50 steps so we can see the spike",
        created_at: ago(2),
        refusal_reason,
      });
      await serveQueue(page, {
        items: [mail("m1", null), mail("m2", "add_turns_to_deliver")],
        posted: [],
        deleted: [],
      });
      await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
        route.fulfill({
          json: transcript("moss", [
            ...mossTranscript.messages,
            message("m0", "user", "Use the 8k baseline for the comparison", null, {
              source: "mail",
              sender_name: "Ada",
              timestamp: ago(0),
            }),
          ]),
        }),
      );
      const task = {
        ...settled("op-moss"),
        active: true,
        settled: false,
        finished: false,
        attempt: 1,
        can_pause: true,
        can_steer: true,
        steer_visible: true,
        steer_turn_id: "turn-1",
        status_message: "Working",
      };
      await page.route("**/api/agent-threads/moss/tasks/op-moss", (route) =>
        route.fulfill({ json: task }),
      );

      await page.goto(`${base}#/agent/moss`);
      const moss = page.getByRole("region", { name: "Moss" });
      const rows = moss.locator(".thread-queue-row");
      await rows.nth(1).waitFor();
      assert.equal(await rows.count(), 2);
      for (const row of await rows.all()) {
        assert.equal(await row.locator(".chat-turn-trigger.mail").count(), 1);
        assert.ok((await row.textContent()).includes("Ada"));
      }
      assert.equal(await rows.nth(1).getByRole("button").count(), 0);
      const sends = [];
      await page.route("**/api/agent-threads/moss/mail/send", (route) => {
        sends.push(route.request().method());
        return route.fulfill({ json: { read_at: "next_turn" } });
      });
      await rows.nth(0).getByRole("button", { name: "Send now" }).click();
      await rows.nth(0).getByRole("button", { name: "After this turn" }).waitFor();
      assert.deepEqual(sends, ["POST"]);
      assert.equal(await rows.nth(0).getAttribute("data-refused"), null);
      assert.equal(await rows.nth(1).getAttribute("data-refused"), "");
      assert.equal(await rows.nth(1).locator(".thread-queue-mark").count(), 1);

      const line = moss.locator(".chat-human-message", { has: page.locator(".chat-mail-lead") });
      await line.waitFor();
      assert.equal(await line.locator(".chat-turn-trigger.mail").count(), 1);
      assert.ok((await line.locator(".chat-mail-lead").textContent()).includes("Ada"));

      await moss.getByRole("textbox", { name: "Message" }).fill("Answer now");
      await moss.getByRole("button", { name: "Steer", exact: true }).waitFor();
      await moss.getByRole("button", { name: "Stop and send", exact: true }).waitFor();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await page.waitForTimeout(300);
      await shoot(page, `thread-mail-${width}`);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("a started run's pause shows in its parent thread as a link to that run", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      const link = "#/projects/p1/targets/main/episode/ep-child";
      await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
        route.fulfill({
          json: transcript("moss", [
            ...mossTranscript.messages,
            message("episode:ep-child:pause:ep-child", "user", "Warmup sweep", null, {
              source: "episode",
              timestamp: ago(0),
              episode: {
                episode_id: "ep-child",
                title: "Warmup sweep",
                link,
                kind: "pause",
                ending: "human_pause",
              },
            }),
          ]),
        }),
      );

      await page.goto(`${base}#/agent/moss`);
      const moss = page.getByRole("region", { name: "Moss" });
      const notice = moss.locator(".agent-chat-view-line.episode-notice a.chat-episode-notice");
      await notice.waitFor();
      assert.equal(await notice.getAttribute("href"), "#/agent/run/p1/ep-child");
      assert.equal(await moss.locator(".chat-human-message", { has: notice }).count(), 0);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shoot(page, `thread-episode-notice-${width}`);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("a thread's job watchers show in the chat watcher bar, on a phone too", async () => {
  await withFixture(async (browser, base) => {
    const job = (watcher_id, check, purpose, extra = {}) => ({
      watcher_id,
      project_id: "p1",
      chat_id: "moss",
      wakes_chat: true,
      status: "active",
      can_stop_watching: true,
      machine_id: "backend",
      check_command: `bash /data/repro/${check}`,
      log_path: "/data/repro/astra.25645.log",
      cwd: "/data/repro",
      purpose,
      created_at: ago(300),
      last_checked_at: ago(2),
      next_check_at: new Date(now + 120_000).toISOString(),
      last_error: null,
      ...extra,
    });
    const watchers = [
      job("w1", "check.sh", "GCP2 astra run finishes"),
      job("w2", "check_gcp2.sh", null),
      job("w3", "check_repro.sh", null, { status: "degraded", last_error: "check timed out" }),
    ];
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      await mockApi(page, []);
      await page.route("**/api/agent-threads/moss/watchers", (route) =>
        route.fulfill({ json: watchers }),
      );
      await page.goto(`${base}#/agent/moss`);
      const thread = page.getByRole("region", { name: "Moss" });
      await thread.getByRole("button", { name: "3 active watchers" }).click();
      const bar = thread.getByRole("region", { name: "Watchers" });
      assert.equal(await bar.locator(".chat-watcher-row").count(), watchers.length);
      assert.equal(await bar.getByRole("button", { name: "Stop watching" }).count(), 3);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shoot(page, `wakes-open-${width}`);
      await page.close();
    }
  });
});

/** The project's Inbox card list and its Proposal park route, from one served state. */
async function serveProjectCards(page, served, parks = []) {
  await serveCards(page, served);
  await page.route("**/api/projects/p1/cards", (route) =>
    route.fulfill({
      json: {
        proposal_cards: served.proposals,
        asked_cards: served.asked,
        questions: served.questions ?? [],
      },
    }),
  );
  await page.route(/\/api\/projects\/p1\/proposals\/.+\/park$/, async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const { parked } = request.postDataJSON();
    parks.push({ path, parked });
    const id = decodeURIComponent(path.split("/").at(-2));
    served.proposals = served.proposals.map((view) =>
      view.proposal.id === id ? { ...view, parked } : view,
    );
    await page.evaluate((next) => (window.agentCardsVersion = next), String(parks.length + 1));
    return route.fulfill({ json: { parked } });
  });
}

function inboxCards() {
  const plan = {
    ...planQuestion(
      {
        question_id: "q-plan",
        owner_id: "moss",
        operation_id: "op-moss",
        created_at: ago(3),
        project_name: "Sparse attention",
        chat_title: "Moss",
      },
      {
        action: {
          kind: "experiment_start",
          project_id: "p1",
          node_id: "exp/warmup-sweep",
          goal: "Sweep warmup length 0-4k on the 8k context and report loss spikes per arm.",
          invocation_ceiling: 3,
        },
      },
    ),
  };
  const question = {
    ...card,
    question_id: "q-ask",
    owner_kind: "chat",
    owner_id: "moss-lr",
    operation_id: "op-lr",
    question: "Which dataset should the shift study use?",
    choices: ["Procgen", "Atari-100k"],
    created_at: ago(1),
    card: null,
    project_id: "p1",
    project_name: "Sparse attention",
    source_label: "LR ablation",
  };
  return {
    proposals: [
      proposalCard("proposal/open", "H2 standing → supported", { turn_created_at: ago(2) }),
      proposalCard("proposal/stale", "Retire the 8k baseline", {
        stale: true,
        refreshable: true,
        turn_created_at: ago(20),
      }),
      proposalCard("proposal/parked", "Merge H3 into H2", {
        parked: true,
        turn_created_at: ago(30),
      }),
    ],
    asked: [plan],
    questions: [question],
  };
}

async function shootUnify(page, name) {
  const dir = process.env.RCP_UNIFY_SHOTS;
  if (!dir) return;
  mkdirSync(dir, { recursive: true });
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${dir}/${name}.png`, fullPage: true });
}

test("the Inbox lists a chat's Proposal, plan card and question newest first under their chats, parked ones folded", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
        route.fulfill({ json: [] }),
      );
      await serveProjectCards(page, inboxCards());
      await page.goto(`${base}?view=inbox`);
      const needs = page.getByRole("region", { name: "Needs you" });
      await needs.locator("[data-task-card='q-plan']").waitFor();
      const order = await needs.locator(".inbox-card").evaluateAll((items) =>
        items.map((item) => {
          const card = item.querySelector(".approval-card, .question-card");
          return (
            card.getAttribute("data-question-id") ??
            card.getAttribute("data-task-card") ??
            card.getAttribute("aria-label")
          );
        }),
      );
      assert.equal(order.length, 4);
      assert.equal(order[0], "q-ask");
      assert.equal(order[1], "proposal:p1:main:proposal/open");
      assert.equal(order[2], "q-plan");
      assert.equal(order[3], "proposal:p1:main:proposal/stale");
      const sources = await needs
        .locator(".inbox-card")
        .evaluateAll((items) =>
          items.map((item) => item.querySelector(".inbox-card-source")?.getAttribute("href")),
        );
      assert.ok(sources.every((href) => href?.includes("chat=")));
      const stale = needs.locator(".approval-card.stale");
      assert.ok(await stale.locator(".question-state").isVisible());
      assert.equal(await stale.getByRole("button", { name: "Approve" }).count(), 0);
      await needs.locator(".inbox-card").nth(1).locator(".inbox-card-source").click();
      assert.deepEqual(await page.evaluate(() => window.openedChats), ["moss"]);

      const parked = page.getByRole("region", { name: "Parked" });
      assert.equal(await parked.locator(".approval-card").count(), 0);
      await parked.getByRole("button", { name: "Parked" }).click();
      const folded = parked.locator(".approval-card.parked.folded");
      await folded.waitFor();
      assert.match(await folded.locator(".approval-title strong").innerText(), /Merge H3 into H2/);
      assert.equal(await folded.locator(".entity-chip").count(), 0);
      assert.equal(await folded.getByRole("button", { name: "Approve", exact: true }).count(), 0);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shootUnify(page, `inbox-${width}`);

      await page.goto(`${base}?view=project`);
      const moss = page.getByRole("region", { name: "Moss" });
      await moss.locator('.approval-card.parked[aria-label*="Merge H3 into H2"]').waitFor();
      const park = moss
        .locator('.approval-card:not(.parked)[aria-label*="H2 standing"]')
        .getByRole("button", { name: "Park for later" });
      const box = await park.boundingBox();
      assert.ok(box.height < 60);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shootUnify(page, `chat-open-and-parked-${width}`);
      await moss.locator('button[aria-label="Tasks and artifacts"]').click();
      await moss
        .getByRole("complementary")
        .getByRole("list", { name: "Parked" })
        .locator(".task-row", { hasText: "Merge H3 into H2" })
        .waitFor();
      await shootUnify(page, `chat-pane-parked-${width}`);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("parking a Proposal in its chat moves it to Parked in the chat, its pane and the Inbox, and Unpark brings it back", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
        route.fulfill({ json: [] }),
      );
      const parks = [];
      await serveProjectCards(page, inboxCards(), parks);
      await page.goto(`${base}?view=inbox&chat`);
      const moss = page.getByRole("region", { name: "Moss" });
      const needs = page.getByRole("region", { name: "Needs you" });
      const inChat = moss.locator('.approval-card:not(.parked)[aria-label*="H2 standing"]');
      await inChat.waitFor();
      await needs.locator('.approval-card[aria-label*="H2 standing"]').waitFor();

      await inChat.getByRole("button", { name: "Park for later" }).click();
      const parkedInChat = moss.locator('.approval-card.parked[aria-label*="H2 standing"]');
      await parkedInChat.waitFor();
      assert.match(
        await parkedInChat.locator(".approval-title strong").innerText(),
        /H2 standing → supported/,
      );
      assert.ok(await parkedInChat.evaluate((node) => node.classList.contains("folded")));
      assert.deepEqual(parks, [
        { path: "/api/projects/p1/proposals/proposal%2Fopen/park", parked: true },
      ]);
      const paneButton = moss.locator('button[aria-label="Tasks and artifacts"]');
      const openPane = async () => {
        if ((await paneButton.getAttribute("aria-expanded")) !== "true") await paneButton.click();
      };
      await openPane();
      const paneRow = moss
        .getByRole("complementary")
        .getByRole("list", { name: "Parked" })
        .locator(".task-row", { hasText: "H2 standing" });
      await paneRow.waitFor();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shootUnify(page, `pane-parked-${width}`);
      await paneRow.locator(".task-row-main").click();
      await page.waitForFunction(() => {
        const card = document.querySelector(
          '[aria-label="Moss"] .agent-chat-view-lines .approval-card.parked[aria-label*="H2 standing"]',
        );
        const lines = card?.closest(".agent-chat-view-lines")?.getBoundingClientRect();
        const box = card?.getBoundingClientRect();
        return (
          card === document.activeElement &&
          !card.classList.contains("folded") &&
          box.bottom > lines.top &&
          box.top < lines.bottom
        );
      });
      await needs
        .locator('.approval-card[aria-label*="H2 standing"]')
        .waitFor({ state: "detached" });
      const parked = page.getByRole("region", { name: "Parked" });
      await page.waitForFunction(
        () => document.querySelector("[aria-label='Parked'] .count-badge")?.textContent === "2",
      );
      await parked.getByRole("button", { name: "Parked" }).click();
      const inInbox = parked.locator('.approval-card.parked[aria-label*="H2 standing"]');
      await inInbox.waitFor();

      await inInbox.locator(".approval-head").click();
      await inInbox.getByRole("button", { name: "Unpark" }).click();
      await needs.locator('.approval-card[aria-label*="H2 standing"]').waitFor();
      await inChat.waitFor();
      assert.deepEqual(parks.at(-1), {
        path: "/api/projects/p1/proposals/proposal%2Fopen/park",
        parked: false,
      });
      await openPane();
      await paneRow.waitFor({ state: "detached" });
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("a parked Proposal that goes stale stays parked and uncounted until Unpark makes it a stale card", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
        route.fulfill({ json: [] }),
      );
      const served = inboxCards();
      served.proposals = served.proposals.map((view) =>
        view.proposal.id === "proposal/parked" ? { ...view, stale: true, refreshable: true } : view,
      );
      served.questions = served.questions.map((question) => ({ ...question, state: "parked" }));
      await serveProjectCards(page, served);
      await page.goto(`${base}?view=inbox&chat`);
      const moss = page.getByRole("region", { name: "Moss" });
      const needs = page.getByRole("region", { name: "Needs you" });
      const inChat = moss.locator('.approval-card[aria-label*="Merge H3 into H2"]');
      await inChat.waitFor();
      assert.ok(await inChat.evaluate((node) => node.matches(".parked.folded:not(.stale)")));
      assert.equal(await inChat.getAttribute("data-needs-you"), null);
      await moss.locator('button[aria-label="Tasks and artifacts"]').click();
      await moss
        .getByRole("complementary")
        .getByRole("list", { name: "Parked" })
        .locator(".task-row", { hasText: "Merge H3 into H2" })
        .waitFor();

      await needs.locator("[data-question-id='q-ask'][data-needs-you]").waitFor();
      assert.equal(
        await needs.locator(".rail-heading .count-badge").innerText(),
        String(await needs.locator(".inbox-card").count()),
      );
      assert.equal(await needs.locator('[aria-label*="Merge H3 into H2"]').count(), 0);
      const parked = page.getByRole("region", { name: "Parked" });
      await parked.getByRole("button", { name: "Parked" }).click();
      const inInbox = parked.locator('.approval-card.parked[aria-label*="Merge H3 into H2"]');
      await inInbox.locator(".approval-head").click();
      assert.equal(await inInbox.getByRole("button", { name: "Refresh proposal" }).count(), 0);
      await inInbox.getByRole("button", { name: "Unpark" }).click();
      const unparked = needs.locator('.approval-card.stale[aria-label*="Merge H3 into H2"]');
      await unparked.waitFor();
      assert.equal(await unparked.getByRole("button", { name: "Approve" }).count(), 0);
      assert.equal(await unparked.getByRole("button", { name: "Park for later" }).count(), 0);
      await unparked.getByRole("button", { name: "Refresh proposal" }).waitFor();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("an Inbox whose card read fails says so instead of showing nothing", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage();
    await mockApi(page, []);
    await page.route("**/api/projects/p1/cards", (route) =>
      route.fulfill({ status: 503, json: { detail: "offline" } }),
    );
    await page.goto(`${base}?view=inbox`);
    await page.locator(".attention-main .agent-cards-unavailable").waitFor();
    await page.close();
  });
});

test("open cards out of view show a counted pill that scrolls to the next one and hides once all are in view", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
        route.fulfill({ json: [] }),
      );
      await serveCards(page, {
        proposals: [proposalCard("proposal/a", "H2 standing → supported")],
        asked: [],
      });
      const later = Array.from({ length: 24 }, (_, index) => [
        message(`l${index}u`, "user", `Check run ${index} again`, `op-later-${index}`, {
          timestamp: ago(7 - index / 2),
        }),
        message(
          `l${index}a`,
          "assistant",
          "Validation loss at 32k context is flat across the last 2k steps.\n\nThe warmup arm stays ahead, and no spike shows in the gradient norm.",
          `op-later-${index}`,
          { timestamp: ago(7 - index / 2) },
        ),
      ]).flat();
      await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
        route.fulfill({ json: transcript("moss", [...mossTranscript.messages, ...later]) }),
      );
      await page.goto(`${base}#/agent/moss`);
      const thread = page.getByRole("region", { name: "Moss" });
      const card = thread.locator('.approval-card[aria-label*="H2 standing"]');
      await card.waitFor();
      const pill = thread.locator(".open-cards-pill[data-shown] button");
      await pill.waitFor();
      assert.equal((await pill.innerText()).trim(), "1");
      const pillBox = await pill.boundingBox();
      const composer = await thread.locator(".chat-composer").boundingBox();
      assert.ok(pillBox.y + pillBox.height <= composer.y);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shootUnify(page, `open-cards-pill-${width}`);
      const clear = await thread.locator(".agent-chat-view-lines").evaluate((lines) => {
        lines.scrollTop = lines.scrollHeight;
        const content = [...lines.children].filter(
          (child) => !child.matches(".open-cards-pill, .agent-chat-view-jump"),
        );
        const last = content.at(-1).getBoundingClientRect();
        const pill = lines.querySelector(".open-cards-pill button").getBoundingClientRect();
        return last.bottom <= pill.top;
      });
      assert.ok(clear);
      await shootUnify(page, `open-cards-pill-bottom-${width}`);
      await thread.locator(".agent-chat-view-lines").evaluate((lines) => {
        lines.dispatchEvent(new WheelEvent("wheel", { bubbles: true }));
        lines.scrollTop = lines.scrollHeight - lines.clientHeight * 2.5;
      });
      await thread.locator(".agent-chat-view-jump[data-shown] button").waitFor();
      await pill.waitFor();
      await page.waitForFunction(() => {
        const pill = document.querySelector(".open-cards-pill button").getBoundingClientRect();
        const jump = document.querySelector(".agent-chat-view-jump button").getBoundingClientRect();
        const hit = document.elementFromPoint(
          pill.left + pill.width / 2,
          pill.top + pill.height / 2,
        );
        return jump.bottom <= pill.top && hit?.closest(".open-cards-pill") !== null;
      });
      await shootUnify(page, `open-cards-pill-below-jump-${width}`);
      if (width === 390) {
        const paneButton = thread.locator('button[aria-label="Tasks and artifacts"]');
        await paneButton.click();
        await thread.locator(".open-cards-pill button").waitFor({ state: "hidden" });
        await paneButton.click();
        await pill.waitFor();
      }

      await thread.locator(".agent-chat-view-lines").evaluate((lines) => {
        const copy = lines.querySelector(".approval-card[data-needs-you]").cloneNode(true);
        copy.style.display = "none";
        copy.classList.add("unlaid-copy");
        lines.prepend(copy);
      });
      await page.waitForTimeout(100);
      assert.equal((await pill.innerText()).trim(), "1");
      await pill.click();
      await page.waitForFunction(() => {
        const card = document.querySelector(
          ".agent-chat-view-lines .approval-card[data-needs-you]:not(.unlaid-copy)",
        );
        const lines = card.closest(".agent-chat-view-lines").getBoundingClientRect();
        const box = card.getBoundingClientRect();
        return card === document.activeElement && box.bottom > lines.top && box.top < lines.bottom;
      });
      await thread.locator(".open-cards-pill:not([data-shown])").waitFor({ state: "attached" });
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("a send marks its rail row queued before the answer and restores it when the send fails", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    await mockApi(page, []);
    let answer;
    const answered = new Promise((resolve) => (answer = resolve));
    await page.route("**/api/agent-threads/space/turns", async (route) => {
      await answered;
      await route.fulfill({ status: 500, json: { detail: "down" } });
    });
    await page.goto(`${base}#/agent/space`);
    const space = page.getByRole("region", { name: "Pip" });
    const row = page.getByRole("listbox", { name: "Threads" }).getByRole("option").first();
    await space.locator(".chat-progress").waitFor();
    assert.equal(await row.getAttribute("data-state"), "idle");
    await space.getByRole("textbox", { name: "Message" }).fill("Plan the sweep");
    await space.getByRole("button", { name: "Send", exact: true }).click();
    await page.locator('[role="option"][data-state="queued"]').first().waitFor({ timeout: 1000 });
    answer();
    await row.and(page.locator('[data-state="idle"]')).waitFor();
    await page.close();
  });
});

test("a queued send lists at once and leaves the queue when the backend refuses it", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    await mockApi(page, []);
    const served = { items: [], posted: [], deleted: [] };
    await serveQueue(page, served);
    await page.route("**/api/agent-threads/moss/tasks/op-moss", (route) =>
      route.fulfill({
        json: {
          ...settled("op-moss"),
          active: true,
          settled: false,
          finished: false,
          status_message: "Working",
        },
      }),
    );
    let answer;
    const answered = new Promise((resolve) => (answer = resolve));
    await page.route(/\/api\/agent-threads\/moss\/queue$/, async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      await answered;
      return route.fulfill({ status: 500, json: { detail: "down" } });
    });
    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    const rows = moss.locator(".thread-queue-row");
    await moss.getByRole("button", { name: "Queue", exact: true }).waitFor();
    await moss.getByRole("textbox", { name: "Message" }).fill("Then plot the loss");
    await moss.getByRole("button", { name: "Queue", exact: true }).click();
    await rows.filter({ hasText: "Then plot the loss" }).waitFor({ timeout: 1000 });
    answer();
    await rows.waitFor({ state: "detached" });
    await page.close();
  });
});

test("a queued message shows as the starting turn once the turn before it ends, and returns when refused", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      const text = "Then plot the loss";
      const served = { items: [queuedMessage("q1", text)], posted: [], deleted: [] };
      await serveQueue(page, served);
      const live = (id) => ({
        ...settled(id),
        active: true,
        settled: false,
        finished: false,
        status_message: "Working",
      });
      const tasks = { "op-moss": live("op-moss"), "op-q1": live("op-q1") };
      await page.route(/\/api\/agent-threads\/moss\/tasks\/(op-moss|op-q1)$/, (route) =>
        route.fulfill({ json: tasks[new URL(route.request().url()).pathname.split("/").at(-1)] }),
      );
      let mossLatest = "op-moss";
      const threadRows = () =>
        threads.map((thread) => ({
          ...thread,
          ...(thread.thread_id === "moss" ? { latest_operation_id: mossLatest } : {}),
          agent: null,
          capabilities: capabilities[thread.kind],
          archived: false,
        }));
      await page.route(/\/api\/agent-threads$/, (route) =>
        route.fulfill({ json: { threads: threadRows() } }),
      );
      await page.route("**/api/agent-threads/moss/read", (route) =>
        route.fulfill({ json: threadRows().find((thread) => thread.thread_id === "moss") }),
      );
      await page.goto(`${base}#/agent/moss`);
      const moss = page.getByRole("region", { name: "Moss" });
      const rows = moss.locator(".thread-queue-row");
      const lines = moss.locator(".agent-chat-view-lines");
      await rows.filter({ hasText: text }).waitFor();
      await lines.locator(".agent-turn-live").waitFor();

      await sampleFrames(page, () => {
        const region = document
          .querySelector(".agent-chat-view-lines")
          .closest("section, [role=region]");
        return {
          queued: Boolean(region.querySelector(".thread-queue-row")),
          live: region.querySelectorAll(".agent-turn-live").length,
        };
      });
      tasks["op-moss"] = settled("op-moss");
      await rows.waitFor({ state: "detached", timeout: 3000 });
      await lines.locator(".agent-chat-view-line").filter({ hasText: text }).waitFor();
      served.items = [];
      mossLatest = "op-q1";
      await moveWatermark(page);
      await page.waitForTimeout(1500);
      const { samples } = await page.evaluate(() => {
        cancelAnimationFrame(window.frameLoop);
        return { samples: window.frameSamples };
      });
      const started = samples.findIndex((sample) => !sample.state.queued);
      assert.ok(started > 0);
      assert.deepEqual(
        samples.slice(started).filter((sample) => sample.state.queued || sample.state.live !== 1),
        [],
      );
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);

      served.items = [queuedMessage("q2", text)];
      await moveWatermark(page);
      await rows.filter({ hasText: text }).waitFor();
      tasks["op-q1"] = settled("op-q1");
      await rows.waitFor({ state: "detached", timeout: 3000 });
      served.items = [queuedMessage("q2", text, { refusal_reason: "provider_unavailable" })];
      await moveWatermark(page);
      await rows.filter({ hasText: text }).waitFor();
      assert.equal(await lines.locator(".agent-turn-live").count(), 0);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("a send right after an answer is handed over at once to join the turn the answer starts", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, []);
    const served = { items: [], posted: [], deleted: [] };
    await serveQueue(page, served);
    const own = {
      ...card,
      question_id: "q-own",
      question: "Keep the existing baseline?",
      choices: ["Yes", "No"],
      state: "parked",
      card: null,
    };
    let questions = [own];
    await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
      route.fulfill({ json: questions }),
    );
    let mossLatest = "op-moss";
    const threadRows = () =>
      threads.map((thread) => ({
        ...thread,
        ...(thread.thread_id === "moss" ? { latest_operation_id: mossLatest } : {}),
        agent: null,
        capabilities: capabilities[thread.kind],
        archived: false,
      }));
    await page.route(/\/api\/agent-threads$/, (route) =>
      route.fulfill({ json: { threads: threadRows() } }),
    );
    await page.route("**/api/agent-threads/moss/read", (route) =>
      route.fulfill({ json: threadRows().find((thread) => thread.thread_id === "moss") }),
    );
    let releaseFollowUp;
    const followUpHeld = new Promise((resolve) => (releaseFollowUp = resolve));
    await page.route("**/api/agent-threads/moss/tasks/op-follow", async (route) => {
      await followUpHeld;
      return route.fulfill({
        json: {
          ...settled("op-follow"),
          active: true,
          settled: false,
          finished: false,
          attempt: 1,
          can_steer: true,
          steer_visible: true,
          steer_turn_id: "turn-1",
          status_message: "Working",
        },
      });
    });
    const fresh = [];
    await page.route("**/api/agent-threads/moss/turns", (route) => {
      fresh.push(route.request().postDataJSON());
      return route.fulfill({
        status: 422,
        json: { detail: "This conversation already has an active turn." },
      });
    });
    const steers = [];
    await page.route("**/api/agent-threads/moss/tasks/op-follow/steer", (route) => {
      const body = route.request().postDataJSON();
      steers.push(body.message);
      return route.fulfill({ json: message(body.message_id, "user", body.message, "op-follow") });
    });
    await page.route("**/api/projects/p1/questions/q-own/answer", (route) => {
      questions = [];
      mossLatest = "op-follow";
      return route.fulfill({
        json: { ...own, state: "answered", answer: "", chosen_choices: ["Yes"] },
      });
    });

    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    const box = moss.getByRole("textbox", { name: "Message" });
    const question = moss.locator(".question-card[data-question-id='q-own']");
    await question.getByRole("button", { name: "Yes" }).click();
    await question.waitFor({ state: "detached" });
    await moveWatermark(page);
    await box.fill("Only the fresh near-miss negatives");
    await box.press("Enter");
    const sent = moss.locator(".agent-chat-view-line", {
      hasText: "Only the fresh near-miss negatives",
    });
    await sent.waitFor();
    for (let left = 100; !served.posted.length && left; left -= 1) await page.waitForTimeout(50);
    releaseFollowUp();
    await page.waitForTimeout(300);
    assert.deepEqual(
      served.posted.map(({ body }) => [body.message, body.sent]),
      [["Only the fresh near-miss negatives", true]],
    );
    assert.equal(await sent.count(), 1);
    assert.equal(await moss.locator(".thread-queue-row").count(), 0);
    assert.deepEqual(steers, []);
    assert.deepEqual(fresh, []);
    assert.deepEqual(errors, []);
    await page.close();
  });
});

test("an open-cards pill tap lands on its card when lines above load during the scroll", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, []);
    await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
      route.fulfill({ json: [] }),
    );
    await serveCards(page, {
      proposals: [proposalCard("proposal/a", "H2 standing → supported")],
      asked: [],
    });
    const later = Array.from({ length: 24 }, (_, index) => [
      message(`l${index}u`, "user", `Check run ${index} again`, `op-later-${index}`, {
        timestamp: ago(7 - index / 2),
      }),
      message(`l${index}a`, "assistant", "Validation loss is flat.", `op-later-${index}`, {
        timestamp: ago(7 - index / 2),
      }),
    ]).flat();
    await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
      route.fulfill({ json: transcript("moss", [...mossTranscript.messages, ...later]) }),
    );
    await page.goto(`${base}#/agent/moss`);
    const thread = page.getByRole("region", { name: "Moss" });
    const pill = thread.locator(".open-cards-pill[data-shown] button");
    await pill.waitFor();
    const settled = thread.locator(".agent-chat-view-lines").evaluate(
      (lines) =>
        new Promise((resolve) => {
          const start = lines.scrollTop;
          let last = start;
          let still = 0;
          const settle = () => {
            still = lines.scrollTop === last ? still + 1 : 0;
            last = lines.scrollTop;
            if (still < 10) return requestAnimationFrame(settle);
            const card = lines.querySelector(".approval-card[data-needs-you]");
            const view = lines.getBoundingClientRect();
            const box = card.getBoundingClientRect();
            resolve(
              card === document.activeElement && box.bottom > view.top && box.top < view.bottom,
            );
          };
          const watch = () => {
            if (lines.scrollTop > start - lines.clientHeight) return requestAnimationFrame(watch);
            const older = document.createElement("div");
            older.style.height = `${lines.clientHeight}px`;
            lines.prepend(older);
            requestAnimationFrame(settle);
          };
          requestAnimationFrame(watch);
        }),
    );
    await pill.click();
    assert.ok(await settled);
    await thread.locator(".open-cards-pill:not([data-shown])").waitFor({ state: "attached" });
    assert.deepEqual(errors, []);
    await page.close();
  });
});

test("a click anywhere on the open-cards pill reaches its card, and a second click there stays", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      await page.route("**/api/projects/p1/chats/moss/questions", (route) =>
        route.fulfill({ json: [] }),
      );
      await serveCards(page, {
        proposals: [proposalCard("proposal/a", "H2 standing → supported")],
        asked: [],
      });
      const later = Array.from({ length: 40 }, (_, index) =>
        message(`l${index}a`, "assistant", "Validation loss is flat.", `op-later-${index}`, {
          timestamp: ago(7 - index / 8),
        }),
      );
      await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
        route.fulfill({ json: transcript("moss", [...mossTranscript.messages, ...later]) }),
      );
      await page.goto(`${base}#/agent/moss`);
      const thread = page.getByRole("region", { name: "Moss" });
      const lines = thread.locator(".agent-chat-view-lines");
      const pill = thread.locator(".open-cards-pill[data-shown] button");
      const jump = thread.locator(".agent-chat-view-jump[data-shown] button");
      const cardInView = () =>
        page.waitForFunction(() => {
          const card = document.querySelector(".approval-card[data-needs-you]");
          const view = card.closest(".agent-chat-view-lines").getBoundingClientRect();
          const box = card.getBoundingClientRect();
          return box.bottom > view.top && box.top < view.bottom;
        });
      for (const side of ["left", "right"]) {
        await pill.waitFor();
        await page.waitForTimeout(200);
        const rest = await pill.boundingBox();
        const x = side === "left" ? rest.x + 5 : rest.x + rest.width - 5;
        const y = rest.y + rest.height / 2;
        await page.mouse.move(x, y);
        await page.mouse.down();
        await page.waitForTimeout(50);
        assert.equal((await pill.boundingBox()).x, rest.x);
        await page.mouse.up();
        await jump.waitFor();
        await page.waitForTimeout(200);
        await page.mouse.click(x, y);
        await cardInView();
        await page.waitForTimeout(400);
        await page.mouse.click(x, y);
        await page.waitForTimeout(400);
        await cardInView();
        await shootUnify(page, `open-cards-pill-arrived-${width}`);
        await jump.click();
        await lines.evaluate(
          (element) =>
            new Promise((resolve) => {
              const settle = () =>
                element.scrollHeight - element.scrollTop - element.clientHeight <= 1
                  ? resolve()
                  : requestAnimationFrame(settle);
              settle();
            }),
        );
      }
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

/** Every painted frame's count of a message as a chat line, a queue row and an alert. */
async function sampleMessage(page, text) {
  await sampleFrames(
    page,
    (wanted) => {
      const shown = (selector) =>
        [...document.querySelectorAll(selector)].filter((item) => item.textContent.includes(wanted))
          .length;
      return {
        lines: shown(".agent-chat-view-line"),
        rows: shown(".thread-queue-row"),
        alerts: document.querySelectorAll(".agent-chat-view [role='alert']").length,
      };
    },
    text,
  );
}

async function messageFrames(page) {
  const { samples } = await page.evaluate(() => {
    cancelAnimationFrame(window.frameLoop);
    return { samples: window.frameSamples };
  });
  const sent = samples.findIndex((sample) => sample.state.lines > 0);
  assert.ok(sent >= 0);
  return samples.slice(sent).map((sample) => sample.state);
}

/** Moss with a turn the test moves through its states, and a newest turn it names. */
async function serveTurns(page, tasks, latest) {
  await page.route(/\/api\/agent-threads\/moss\/tasks\/[^/]+$/, (route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-1);
    return route.fulfill({ json: tasks[id] ?? settled(id) });
  });
  const threadRows = () =>
    threads.map((thread) => ({
      ...thread,
      ...(thread.thread_id === "moss" ? { latest_operation_id: latest.id } : {}),
      agent: null,
      capabilities: capabilities[thread.kind],
      archived: false,
    }));
  await page.route(/\/api\/agent-threads$/, (route) =>
    route.fulfill({ json: { threads: threadRows() } }),
  );
  await page.route("**/api/agent-threads/moss/read", (route) =>
    route.fulfill({ json: threadRows().find((thread) => thread.thread_id === "moss") }),
  );
}

const liveTurn = (id, extra = {}) => ({
  ...settled(id),
  active: true,
  settled: false,
  finished: false,
  attempt: 1,
  steer_visible: true,
  can_steer: false,
  steer_turn_id: null,
  status_message: "Working",
  ...extra,
});

test("messages sent before a turn takes them stay sent, in order, until a turn shows them", async () => {
  await withFixture(async (browser, base) => {
    for (const phase of ["opening", "wrapping up", "stopped"]) {
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      const served = { items: [], posted: [], deleted: [] };
      await serveQueue(page, served);
      const tasks = { "op-moss": liveTurn("op-moss", { can_pause: true }) };
      const latest = { id: "op-moss" };
      await serveTurns(page, tasks, latest);
      const shown = [];
      await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
        route.fulfill({ json: transcript("moss", [...mossTranscript.messages, ...shown]) }),
      );
      const [first, second] = ["so know it", "go and learn it, we talked about it"];
      await page.goto(`${base}#/agent/moss`);
      const moss = page.getByRole("region", { name: "Moss" });
      const box = moss.getByRole("textbox", { name: "Message" });
      await moss.locator(".agent-turn-live").waitFor();
      await sampleMessage(page, first);
      const line = (text) => moss.locator(".agent-chat-view-line", { hasText: text });
      for (const text of [first, second]) {
        await box.fill(text);
        await box.press("Enter");
        await line(text).waitFor();
        await page.waitForFunction(() => !document.querySelector(".chat-send-button .spin"));
      }
      await shoot(page, `sent-${phase.replace(" ", "-")}-1440`);
      assert.equal(await line(first).getByText("After").count(), 0);
      if (phase === "stopped") {
        await page.route("**/api/agent-threads/moss/tasks/op-moss/pause", (route) => {
          tasks["op-moss"] = { ...settled("op-moss"), paused: true, status: "paused" };
          return route.fulfill({ json: tasks["op-moss"] });
        });
        await moss.getByRole("button", { name: "Stop and send", exact: true }).click();
      }
      const steered = (index, text, operationId) =>
        message(`turn-queued-${index}`, "user", text, operationId, {
          timestamp: new Date().toISOString(),
          steering: { attempt: 1, turn_id: "turn-1", status: "delivered", label: "", reason: null },
        });
      if (phase === "opening") {
        shown.push(steered(0, first, "op-moss"), steered(1, second, "op-moss"));
        tasks["op-moss"] = liveTurn("op-moss", { can_steer: true, steer_turn_id: "turn-1" });
      } else {
        if (phase === "wrapping up") tasks["op-moss"] = settled("op-moss");
        tasks["turn-queued-0"] = liveTurn("turn-queued-0", {
          request: { chat_id: "moss", message: first },
          can_steer: true,
          steer_turn_id: "turn-1",
        });
        latest.id = "turn-queued-0";
        shown.push(message("prompt-0", "user", first, "turn-queued-0"));
        shown.push(steered(1, second, "turn-queued-0"));
      }
      served.items = [];
      await moveWatermark(page);
      await page.waitForTimeout(1_200);
      assert.deepEqual(
        (await messageFrames(page)).filter(
          (frame) => frame.lines !== 1 || frame.rows || frame.alerts,
        ),
        [],
        phase,
      );
      assert.equal(await line(second).count(), 1);
      const [above, below] = await Promise.all([
        line(first).boundingBox(),
        line(second).boundingBox(),
      ]);
      assert.ok(above.y < below.y);
      assert.deepEqual(
        served.posted.map(({ body }) => [body.message, body.sent]),
        [
          [first, true],
          [second, true],
        ],
      );
      assert.equal(await box.inputValue(), "");
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("a steer the turn can no longer take stays where it was sent until its own turn shows it", async () => {
  await withFixture(async (browser, base) => {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockApi(page, []);
      const served = { items: [], posted: [], deleted: [] };
      await serveQueue(page, served);
      const text = "what is going on now";
      const tasks = {
        "op-moss": liveTurn("op-moss", { can_steer: true, steer_turn_id: "turn-1" }),
        "op-next": liveTurn("op-next", { request: { chat_id: "moss", message: text } }),
      };
      const latest = { id: "op-moss" };
      await serveTurns(page, tasks, latest);
      const steers = [];
      await page.route("**/api/agent-threads/moss/tasks/op-moss/steer", (route) => {
        const body = route.request().postDataJSON();
        steers.push(body.message);
        served.items = [
          queuedMessage("q-next", text, {
            turn_id: "op-next",
            sent: true,
            request_id: body.message_id,
          }),
        ];
        return route.fulfill({
          json: {
            ...message(body.message_id, "user", body.message, "op-moss"),
            queued: true,
            queued_turn: { queue_id: "q-next", turn_id: "op-next" },
          },
        });
      });

      await page.goto(`${base}#/agent/moss`);
      const moss = page.getByRole("region", { name: "Moss" });
      const box = moss.getByRole("textbox", { name: "Message" });
      await moss.locator(".agent-turn-live").waitFor();
      await box.fill(text);
      await sampleMessage(page, text);
      await moss.locator(".chat-send-button").click();
      const line = moss.locator(".agent-chat-view-line", { hasText: text });
      await line.waitFor();
      await page.waitForTimeout(300);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await shoot(page, `waiting-steer-${width}`);

      tasks["op-moss"] = settled("op-moss");
      await moss.locator(".agent-turn-live").waitFor();
      served.items = [];
      latest.id = "op-next";
      await moveWatermark(page);
      await page.waitForTimeout(800);
      const frames = await messageFrames(page);
      assert.deepEqual(
        frames.filter((frame) => frame.lines !== 1 || frame.rows || frame.alerts),
        [],
      );
      assert.deepEqual(steers, [text]);
      assert.deepEqual(errors, []);
      await page.close();
    }
  });
});

test("a waiting send can be taken back, and a refused one shows its reason in the queue", async () => {
  await withFixture(async (browser, base) => {
    for (const ending of ["Edit", "Remove", "refused"]) {
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      await mockApi(page, []);
      const served = { items: [], posted: [], deleted: [], waitsFor: () => "agent" };
      await serveQueue(page, served);
      const text = "Then plot the loss";
      await serveTurns(
        page,
        { "op-moss": liveTurn("op-moss") },
        {
          id: "op-moss",
        },
      );
      await page.goto(`${base}#/agent/moss`);
      const moss = page.getByRole("region", { name: "Moss" });
      const box = moss.getByRole("textbox", { name: "Message" });
      await moss.locator(".agent-turn-live").waitFor();
      await page.clock.install();
      await box.fill(text);
      await box.press("Enter");
      const line = moss.locator(".agent-chat-view-line", { hasText: text });
      await line.waitFor();
      await line.getByText("After this turn").waitFor();
      if (ending === "refused") {
        served.items = [
          queuedMessage("queued-0", text, {
            turn_id: "turn-queued-0",
            sent: true,
            request_id: served.posted[0].key,
            refusal_reason: "provider_unavailable",
          }),
        ];
        await moveWatermark(page);
        await page.clock.fastForward(5_000);
        await moss.locator(".thread-queue-row[data-refused]").waitFor();
      } else {
        await line.getByRole("button", { name: ending }).click();
        await page.clock.fastForward(1_000);
      }
      await line.waitFor({ state: "detached" });
      assert.deepEqual(served.deleted, ending === "refused" ? [] : ["queued-0"]);
      assert.equal(await box.inputValue(), ending === "Edit" ? text : "");
      await page.close();
    }
  });
});
