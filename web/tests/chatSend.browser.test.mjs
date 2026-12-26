import assert from "node:assert/strict";
import test from "node:test";

import { chromium } from "playwright";
import { createServer } from "vite";

test("a failed send stays in place and Resend reuses its request id", async () => {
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
    const page = await browser.newPage({ viewport: { width: 1000, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(`http://127.0.0.1:${address.port}/tests/fixtures/chatSend.html`);
    const composer = page.getByRole("textbox", { name: "Message", exact: true });
    const lines = page.locator(".agent-chat-view-lines");
    await composer.waitFor();
    await page.waitForTimeout(600);

    // A reader who moves up even slightly from the bottom keeps their position
    // across a refresh; nothing pulls them back down.
    await lines.evaluate((element) => (element.scrollTop = element.scrollHeight));
    await page.waitForTimeout(100);
    const bottom = await lines.evaluate((element) => element.scrollTop);
    await lines.evaluate((element) => {
      element.dispatchEvent(new WheelEvent("wheel", { bubbles: true }));
      element.scrollTop -= 30;
    });
    await page.waitForTimeout(100);
    await page.evaluate(() => window.refreshChatFixture());
    await page.waitForTimeout(100);
    assert.equal(await lines.evaluate((element) => element.scrollTop), bottom - 30);

    await composer.fill("Lost on the way");
    await page.getByRole("button", { name: "Send", exact: true }).click();
    const failed = lines.getByRole("button", { name: "Resend", exact: true });
    await failed.waitFor();
    // The message stays where it was sent, after every admitted turn, and the
    // composer keeps a copy.
    assert.equal(await lines.getByText("Lost on the way", { exact: true }).count(), 1);
    assert.equal(
      await lines
        .locator(".agent-chat-view-line.human")
        .last()
        .getByText("Lost on the way", { exact: true })
        .count(),
      1,
    );
    assert.equal(await composer.inputValue(), "Lost on the way");

    await failed.click();
    await page.getByText("Starting", { exact: true }).first().waitFor();
    assert.equal(await failed.count(), 0);
    assert.equal(await lines.getByText("Lost on the way", { exact: true }).count(), 1);
    assert.equal(await composer.inputValue(), "");
    const calls = await page.evaluate(() => window.startCalls);
    assert.equal(calls.length, 2);
    assert.match(calls[0].requestId, /^[0-9a-f-]{36}$/);
    assert.equal(calls[1].requestId, calls[0].requestId);
    // Starting before a provider process exists shows no steering refusal.
    assert.equal(await page.getByText("No live provider process", { exact: false }).count(), 0);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("Jump to latest returns a reader far up the transcript to the bottom", async () => {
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
    const page = await browser.newPage({ viewport: { width: 1000, height: 900 } });
    await page.goto(`http://127.0.0.1:${address.port}/tests/fixtures/chatSend.html`);
    const lines = page.locator(".agent-chat-view-lines");
    const jump = page.getByRole("button", { name: "Jump to latest", exact: true });
    await page.getByRole("textbox", { name: "Message", exact: true }).waitFor();
    assert.equal(await jump.isVisible(), false);

    await lines.evaluate((element) => {
      element.dispatchEvent(new WheelEvent("wheel", { bubbles: true }));
      element.scrollTop = 0;
    });
    await jump.waitFor({ state: "visible" });
    await jump.click();
    await page.waitForFunction(() => {
      const element = document.querySelector(".agent-chat-view-lines");
      return element.scrollHeight - element.scrollTop - element.clientHeight < 2;
    });
    await jump.waitFor({ state: "hidden" });
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("a never-run chat keeps fast typing and shows one line per send", async () => {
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
    const page = await browser.newPage({ viewport: { width: 1000, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    // A development build reports a render loop on the console instead of throwing.
    page.on("console", (message) => {
      if (message.type() === "error" && message.text().includes("Maximum update depth"))
        errors.push(message.text());
    });
    await page.goto(`http://127.0.0.1:${address.port}/tests/fixtures/chatSend.html?fresh`);
    const composer = page.getByRole("textbox", { name: "Message", exact: true });
    const lines = page.locator(".agent-chat-view-lines");
    await composer.waitFor();

    const text = "Every keystroke arrives in a chat that never ran";
    await composer.pressSequentially(text, { delay: 0 });
    assert.equal(await composer.inputValue(), text);

    await page.getByRole("button", { name: "Send", exact: true }).click();
    await lines.getByText(text, { exact: true }).waitFor();
    // The held start shows the message once, though both the store and the
    // chat hold it.
    assert.equal(await lines.locator(".agent-chat-view-line.human").count(), 1);
    // A lost request keeps that one line, now with Resend.
    await page.evaluate(() => window.failHeldStart());
    await lines.getByRole("button", { name: "Resend", exact: true }).waitFor();
    assert.equal(await lines.locator(".agent-chat-view-line.human").count(), 1);
    assert.equal(
      await lines.locator(".agent-chat-view-line.human.unsent button[aria-label=Resend]").count(),
      1,
    );
    assert.equal(await lines.locator(".agent-turn-live").count(), 0);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("on a touch phone Return types a newline and only the send button sends", async () => {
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
    const page = await browser.newPage({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
    });
    await page.goto(`http://127.0.0.1:${address.port}/tests/fixtures/chatSend.html`);
    const composer = page.getByRole("textbox", { name: "Message", exact: true });
    await composer.waitFor();
    await composer.click();
    await page.keyboard.type("first");
    await page.keyboard.press("Enter");
    await page.keyboard.type("second");
    assert.equal(await composer.inputValue(), "first\nsecond");
    assert.deepEqual(await page.evaluate(() => window.startCalls), []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("archived floating, orchestrator and run chats only compose after Restore", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0, strictPort: false },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    for (const surface of ["floating", "orchestrator", "run"]) {
      await page.goto(
        `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/chatSend.html?archived=${surface}`,
      );
      const restore = page.getByRole("button", { name: "Restore", exact: true });
      await restore.waitFor();
      assert.equal(await page.getByRole("textbox", { name: "Message", exact: true }).count(), 0);
      assert.equal(await page.getByRole("button", { name: "Orchestrator send" }).count(), 0);
      assert.deepEqual(await page.evaluate(() => window.startCalls), []);
      await restore.click();
      await page.getByRole("textbox", { name: "Message", exact: true }).waitFor();
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("Retry in a project chat swaps the banner for the starting turn, and a refusal says why", async () => {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0, strictPort: false },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 1000, height: 900 } });
    await page.goto(
      `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/chatSend.html?recover`,
    );
    const banner = page.locator(".chat-task-inline.failed");
    await banner.getByRole("button", { name: "Retry" }).click();
    await page.locator(".agent-turn-live").getByText("Starting turn").waitFor();
    assert.equal(await banner.count(), 0);
    assert.equal(await page.getByText("Provider failed").count(), 0);
    assert.deepEqual(await page.evaluate(() => window.retryCalls), ["old-work"]);
    await page.evaluate(() => window.refuseRetry("Pick another model"));
    await banner.getByText("Pick another model").waitFor();
    assert.equal(await banner.getByRole("button", { name: "Retry" }).count(), 1);
    assert.equal(await page.locator(".agent-turn-live").count(), 0);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("Retry of a Discuss turn refills the composer and the next send supersedes it", async () => {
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
    const page = await browser.newPage({ viewport: { width: 1000, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(`http://127.0.0.1:${address.port}/tests/fixtures/chatSend.html?retry`);
    const composer = page.getByRole("textbox", { name: "Message", exact: true });
    await composer.waitFor();
    await page.getByRole("button", { name: "Retry", exact: true }).click();
    assert.equal(await composer.inputValue(), "Ask it again");
    await page.getByRole("button", { name: "Send", exact: true }).click();
    await page.waitForFunction(() => window.startCalls.length === 1);
    const [call] = await page.evaluate(() => window.startCalls);
    assert.equal(call.message, "Ask it again");
    assert.equal(call.supersedes, "old-discuss");
    assert.deepEqual(await page.evaluate(() => window.retryCalls), []);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("Retry of a Discuss turn from outside the chat refills its composer", async () => {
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
    const page = await browser.newPage({ viewport: { width: 1000, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(`http://127.0.0.1:${address.port}/tests/fixtures/chatSend.html?retry`);
    const composer = page.getByRole("textbox", { name: "Message", exact: true });
    await composer.waitFor();
    await page.evaluate(() => window.retryFromInspector());
    await page.waitForFunction(() =>
      [...document.querySelectorAll("textarea")].some((field) => field.value === "Ask it again"),
    );
    assert.equal(await composer.inputValue(), "Ask it again");
    await page.getByRole("button", { name: "Send", exact: true }).click();
    await page.waitForFunction(() => window.startCalls.length === 1);
    const [call] = await page.evaluate(() => window.startCalls);
    assert.equal(call.message, "Ask it again");
    assert.equal(call.supersedes, "old-discuss");
    assert.deepEqual(await page.evaluate(() => window.retryCalls), []);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("a reply link scrolls the long transcript to its reply, flashes it, and stays there", async () => {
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
    const page = await browser.newPage({ viewport: { width: 1000, height: 900 } });
    await page.addInitScript(() => {
      window.flashes = 0;
      new MutationObserver((records) => {
        for (const record of records)
          for (const node of record.addedNodes)
            if (node instanceof Element && node.classList.contains("rcp-comment-flash"))
              window.flashes += 1;
      }).observe(document, { childList: true, subtree: true });
    });
    await page.goto(
      `http://127.0.0.1:${address.port}/tests/fixtures/chatSend.html#/projects/project?turn=old-5`,
    );
    await page.getByRole("textbox", { name: "Message", exact: true }).waitFor();
    await page.waitForFunction(() => !window.location.hash.includes("turn="));
    await page.waitForTimeout(150);
    await page.evaluate(() => window.refreshChatFixture());
    await page.waitForFunction(() => window.flashes > 0);
    await page.waitForTimeout(800);
    const inView = await page.evaluate(() => {
      const lines = document.querySelector(".agent-chat-view-lines").getBoundingClientRect();
      const reply = [
        ...document.querySelectorAll('.agent-chat-view-line[data-task-id="old-5"]'),
      ].at(-1);
      const rect = reply.getBoundingClientRect();
      return rect.bottom > lines.top && rect.top < lines.bottom;
    });
    assert.equal(inView, true);
  } finally {
    await browser?.close();
    await server.close();
  }
});
