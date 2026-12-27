import assert from "node:assert/strict";
import test from "node:test";

import { chromium } from "playwright";
import { createServer } from "vite";

for (const [actionLabel, receiptLabel] of [
  ["Steer running turn", "Delivered"],
  ["Send to the running turn", "Delivered"],
]) {
  test(`the composer renders ${actionLabel} and stored receipts without retry`, async () => {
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
      let requests = [];
      let outcome = "delivered";
      let receipt;
      await page.route("**/api/agent-threads/steering-chat/tasks/task/steer*", async (route) => {
        const request = route.request().postDataJSON();
        requests.push(request);
        if (outcome === "disconnect") return route.abort("connectionfailed");
        receipt = {
          message_id: request.message_id,
          operation_id: "task",
          role: "user",
          text: request.message,
          timestamp: "2026-09-05T12:00:05Z",
          mode: "discuss",
          trigger: "human",
          attachments: [],
          queued: outcome === "queued",
          steering: {
            attempt: request.attempt,
            turn_id: request.expected_turn_id,
            status: outcome,
            label: outcome === "delivered" ? receiptLabel : "Queued",
            reason: null,
          },
        };
        await route.fulfill({ json: receipt });
      });
      await page.goto(`http://127.0.0.1:${address.port}/tests/fixtures/liveSteering.html`);
      await page.evaluate(
        (label) => window.setSteeringFixture({ steer_action_label: label }),
        actionLabel,
      );
      const composer = page.getByRole("textbox", { name: "Message", exact: true });
      const sendSteer = page.getByRole("button", { name: actionLabel, exact: true });
      const startTurn = page.getByRole("button", { name: "Send", exact: true });
      await sendSteer.waitFor();
      // The running turn owns the ordinary composer: no separate steering control.
      assert.equal(await page.getByRole("form", { name: "Steer running turn" }).count(), 0);
      assert.equal(await startTurn.count(), 0);

      assert.equal(await page.getByRole("group", { name: "Conversation mode" }).count(), 0);
      await composer.fill("Use a shorter explanation.");
      await sendSteer.click();
      await page.getByText("Use a shorter explanation.", { exact: true }).waitFor();
      while (!receipt) await new Promise((resolve) => setTimeout(resolve, 10));
      await page.locator('textarea[aria-label="Message"]:enabled').waitFor();
      assert.equal(await page.getByText(receiptLabel, { exact: true }).count(), 0);
      assert.equal(requests.length, 1);
      assert.match(requests[0].message_id, /^[0-9a-f-]{36}$/);
      assert.deepEqual(
        { ...requests[0], message_id: "UUID" },
        {
          message_id: "UUID",
          attempt: 2,
          expected_turn_id: "provider-turn",
          message: "Use a shorter explanation.",
        },
      );
      assert.equal(await composer.inputValue(), "");
      assert.equal(await page.getByText("Original prompt", { exact: true }).count(), 1);
      assert.equal(await page.getByText("Use a shorter explanation.", { exact: true }).count(), 1);

      // Reopening uses the canonical message and must retain the same receipt.
      await page.evaluate((message) => window.reopenSteeringFixture([message]), receipt);
      await page.getByText("Use a shorter explanation.", { exact: true }).waitFor();
      assert.equal(await page.getByText(receiptLabel, { exact: true }).count(), 0);
      assert.equal(requests.length, 1);

      outcome = "queued";
      await composer.fill("A steer racing completion");
      await sendSteer.click();
      await page
        .getByText("A steer racing completion", { exact: true })
        .waitFor({ state: "detached" });
      assert.equal(requests.length, 2);
      assert.notEqual(requests[0].message_id, requests[1].message_id);

      outcome = "delivered";
      outcome = "disconnect";
      await composer.fill("A steer with a lost response");
      await sendSteer.click();
      await page.getByText("Nothing was resent").waitFor();
      assert.equal(requests.length, 3);
      assert.equal(await composer.inputValue(), "A steer with a lost response");

      // The recorded runtime can be exec after a profile's app-server fallback. The
      // disabled send button alone says sending is unavailable.
      await page.evaluate(() =>
        window.setSteeringFixture({
          can_steer: false,
          steer_unavailable_reason: "Codex exec has no live input channel.",
          steer_turn_id: null,
          steer_action_label: "",
          runtime_id: "exec",
        }),
      );
      await startTurn.waitFor();
      assert.equal(await sendSteer.count(), 0);
      assert.equal(await startTurn.isDisabled(), true);
      await composer.press("Enter");
      assert.equal(requests.length, 3);
      assert.equal(await composer.inputValue(), "A steer with a lost response");

      await page.evaluate(() => window.setSteeringFixture({ steer_visible: false }));
      assert.equal(await sendSteer.count(), 0);
      assert.equal(await startTurn.isDisabled(), true);
      assert.equal(requests.length, 3);
      assert.deepEqual(errors, []);
    } finally {
      await browser?.close();
      await server.close();
    }
  });
}

for (const width of [390, 1000]) {
  test(`typing carries on while steers are on their way at ${width}px`, async () => {
    const server = await createServer({
      root: new URL("..", import.meta.url).pathname,
      logLevel: "silent",
      server: { host: "127.0.0.1", port: 0 },
    });
    let browser;
    try {
      await server.listen();
      browser = await chromium.launch();
      const page = await browser.newPage({ viewport: { width, height: 800 } });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      const steers = [];
      await page.route("**/api/agent-threads/steering-chat/tasks/task/steer*", (route) => {
        steers.push(route);
      });
      const written = async (count) => {
        const deadline = Date.now() + 5000;
        while (steers.length < count && Date.now() < deadline) await page.waitForTimeout(10);
        await page.waitForTimeout(100);
        assert.equal(steers.length, count);
        return steers[count - 1].request().postDataJSON().message;
      };
      const accept = (route) => {
        const request = route.request().postDataJSON();
        return route.fulfill({
          json: {
            message_id: request.message_id,
            operation_id: "task",
            role: "user",
            text: request.message,
            timestamp: "2026-09-05T12:00:05Z",
            mode: "discuss",
            trigger: "human",
            attachments: [],
            queued: false,
            steering: {
              attempt: request.attempt,
              turn_id: request.expected_turn_id,
              status: "delivered",
              label: "Delivered",
              reason: null,
            },
          },
        });
      };
      await page.goto(
        `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/liveSteering.html`,
      );
      const composer = page.getByRole("textbox", { name: "Message", exact: true });
      const focused = () =>
        composer.evaluate((element) => element === document.activeElement && !element.disabled);
      await page.getByRole("button", { name: "Steer running turn", exact: true }).waitFor();
      await composer.click();

      await page.keyboard.type("one");
      await page.keyboard.press("Enter");
      await page.keyboard.type("two");
      assert.equal(await composer.inputValue(), "two");
      await page.keyboard.press("Enter");
      await page.keyboard.type("thr");
      assert.equal(await focused(), true);
      assert.equal(await written(1), "one");
      const lines = page.locator(".agent-chat-view-line.human");
      assert.deepEqual((await lines.allInnerTexts()).map((text) => text.split("\n")[0]).slice(-2), [
        "one",
        "two",
      ]);
      await accept(steers[0]);
      assert.equal(await written(2), "two");
      await accept(steers[1]);
      await page.keyboard.type("ee");
      assert.equal(await composer.inputValue(), "three");
      await page.getByRole("button", { name: "Steer running turn", exact: true }).click();
      await page.keyboard.type("four");
      assert.equal(await focused(), true);
      await page.keyboard.press("Enter");
      await page.keyboard.type("fi");
      assert.equal(await written(3), "three");

      await steers[2].abort("connectionfailed");
      await page.getByText("Nothing was resent").waitFor();
      await page.waitForFunction(() =>
        document.querySelector('textarea[aria-label="Message"]').value.includes("four"),
      );
      await page.keyboard.type("ve");
      assert.equal(await composer.inputValue(), "three\n\nfour\n\nfive");
      assert.equal(await focused(), true);
      assert.equal(await written(3), "three");

      await page.keyboard.press("Enter");
      assert.equal(await written(4), "three\n\nfour\n\nfive");
      await accept(steers[3]);
      assert.equal(await composer.inputValue(), "");
      assert.deepEqual(errors, []);
    } finally {
      await browser?.close();
      await server.close();
    }
  });
}

for (const [kind, width] of [
  ["node_chat", 390],
  ["project_chat", 1000],
]) {
  test(`${kind} stops the addressed turn before sending its draft`, async () => {
    const server = await createServer({
      root: new URL("..", import.meta.url).pathname,
      logLevel: "silent",
      server: { host: "127.0.0.1", port: 0 },
    });
    let browser;
    try {
      await server.listen();
      browser = await chromium.launch();
      const page = await browser.newPage({ viewport: { width, height: 800 } });
      const starts = [];
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      let rejectPause = true;
      await page.route("**/api/**", (route) =>
        route.fulfill({
          json: route.request().url().includes("/worktree")
            ? { show_chooser: false, binding: null, integration_options: [] }
            : [],
        }),
      );
      await page.route("**/api/agent-threads/steering-chat/tasks/task/pause*", (route) =>
        route.fulfill(
          rejectPause
            ? { status: 409, json: { detail: "Could not stop" } }
            : { json: { operation_id: "task", active: true, pausing: true } },
        ),
      );
      await page.route(`**/api/projects/project/tasks/${kind}`, (route) => {
        starts.push(route.request().postDataJSON());
        return route.fulfill({ json: { operation_id: "next" } });
      });
      const url = `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/liveSteering.html${kind === "node_chat" ? "?node" : ""}`;
      await page.goto(url);
      const composer = page.getByRole("textbox", { name: "Message" });
      const stop = page.getByRole("button", { name: "Stop and send", exact: true });
      const stopped = {
        active: false,
        paused: true,
        can_pause: false,
        can_steer: false,
        status_message: "Provider process paused.",
      };
      await composer.fill("Tell me where you stopped");
      await stop.click({ timeout: 5000 });
      await page.getByText("Could not stop", { exact: true }).waitFor();
      assert.equal(await composer.inputValue(), "Tell me where you stopped");
      assert.equal(starts.length, 0);

      rejectPause = false;
      await stop.click();
      assert.equal(starts.length, 0);
      await page.evaluate(() => window.setSteeringFixture({ operation_id: "newer" }));
      await page.evaluate((state) => window.setSteeringFixture(state), stopped);
      await page.getByRole("button", { name: "Send", exact: true }).waitFor();
      assert.equal(await composer.inputValue(), "Tell me where you stopped");
      assert.equal(starts.length, 0);

      await page.reload();
      await composer.fill("Keep this draft when I switch chats");
      await stop.click();
      await page.evaluate(() => window.reopenSteeringFixture([]));
      await page.evaluate((state) => window.setSteeringFixture(state), stopped);
      await page.getByRole("button", { name: "Send", exact: true }).waitFor();
      assert.equal(starts.length, 0);

      await page.reload();
      await page.evaluate(() => {
        window.setSteeringFixture({ parent_operation_id: "parent" });
        window.reopenSteeringFixture([
          {
            message_id: "original",
            operation_id: "parent",
            role: "user",
            text: "Original prompt",
            timestamp: "2026-09-05T11:59:00Z",
            mode: "discuss",
            trigger: "human",
            attachments: [],
          },
        ]);
      });
      await composer.fill("Stop here and explain");
      assert.equal(await page.getByText("Original prompt", { exact: true }).count(), 1);
      assert.equal(await stop.count(), 1);
      await stop.click();
      await Promise.all([
        page.waitForResponse((response) => response.url().endsWith("/tasks/" + kind)),
        page.evaluate((state) => window.setSteeringFixture(state), stopped),
      ]);
      assert.equal(starts.length, 1);
      assert.equal(starts[0].chat_id, "steering-chat");
      assert.equal(starts[0].session_id, "native-session");
      assert.equal(starts[0].message, "Stop here and explain");
      assert.equal(starts[0].node_id, kind === "node_chat" ? "test-node" : null);
      assert.deepEqual(errors, []);
    } finally {
      await browser?.close();
      await server.close();
    }
  });
}
