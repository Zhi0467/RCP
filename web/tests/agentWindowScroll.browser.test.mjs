import assert from "node:assert/strict";
import test from "node:test";
import { message, mockApi, transcript, withFixture } from "./fixtures/agentThreadsApi.mjs";

test("a reader keeps their line through refreshes, the pane, and growth above it", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1000, height: 844 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockApi(page, []);
    const answer = (index) =>
      Array.from(
        { length: 4 },
        () =>
          `Result ${index}: the validation loss fell steadily across every seed, the sparse attention kernel kept its memory budget, and the long run finished without a restart.`,
      ).join("\n\n");
    const history = Array.from({ length: 30 }, (_, index) => [
      message(`h${index}u`, "user", `Question ${index}`, `op-h${index}`),
      message(`h${index}a`, "assistant", answer(index), `op-h${index}`),
    ]).flat();
    await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
      route.fulfill({ json: transcript("moss", history) }),
    );
    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    const lines = moss.locator(".agent-chat-view-lines");
    const pane = moss.getByRole("button", { name: "Tasks and artifacts" });
    const togglePane = async () => {
      await pane.click();
      await page.waitForTimeout(600);
    };
    const refresh = async (version) => {
      await page.evaluate((value) => (window.agentThreadsVersion = value), version);
      await page.waitForTimeout(2500);
    };
    await lines.getByText("Question 29", { exact: true }).waitFor();
    await page.waitForTimeout(800);

    const gap = () =>
      lines.evaluate((root) => root.scrollHeight - root.scrollTop - root.clientHeight);
    await refresh("2");
    await togglePane();
    assert.ok((await gap()) < 2, "a reader at the bottom stays there as the pane narrows the view");
    await togglePane();
    assert.ok((await gap()) < 2);

    await page.mouse.move(500, 400);
    await page.mouse.wheel(0, -120);
    await page.waitForTimeout(300);
    await lines
      .getByText("Question 15", { exact: true })
      .evaluate((element) => element.scrollIntoView({ block: "start" }));
    await page.waitForTimeout(300);
    const offset = () =>
      page.evaluate(() => {
        const root = document.querySelector(".agent-chat-view-lines");
        const line = [...root.querySelectorAll("*")].find(
          (element) => element.childElementCount === 0 && element.textContent === "Question 15",
        );
        return line.getBoundingClientRect().top - root.getBoundingClientRect().top;
      });
    const held = await offset();
    const stays = async (step) => {
      const now = await offset();
      assert.ok(Math.abs(now - held) <= 2, `${step}: the line moved from ${held} to ${now}`);
    };

    await page.waitForTimeout(1500);
    await stays("sitting");
    await refresh("3");
    await stays("refresh");
    await togglePane();
    await stays("pane open");
    await togglePane();
    await stays("pane closed");
    await lines.evaluate((root) => {
      root.querySelector(".agent-chat-view-line").style.paddingTop = "400px";
    });
    await page.waitForTimeout(300);
    await stays("growth above");
    assert.deepEqual(errors, []);
  });
});

test("a reopened place past the bottom is not reapplied once the view grows", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1000, height: 844 } });
    await mockApi(page, []);
    const answer = (index) =>
      `Result ${index}: the validation loss fell steadily across every seed, the sparse attention kernel kept its memory budget, and the long run finished without a restart. `.repeat(
        4,
      );
    const history = Array.from({ length: 30 }, (_, index) => [
      message(`h${index}u`, "user", `Question ${index}`, `op-h${index}`),
      message(`h${index}a`, "assistant", answer(index), `op-h${index}`),
    ]).flat();
    await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
      route.fulfill({ json: transcript("moss", history) }),
    );
    await page.goto(`${base}#/agent/moss`);
    const moss = page.getByRole("region", { name: "Moss" });
    const lines = moss.locator(".agent-chat-view-lines");
    const pane = moss.getByRole("button", { name: "Tasks and artifacts" });
    await lines.getByText("Question 29", { exact: true }).waitFor();
    await page.waitForTimeout(800);
    await pane.click();
    await page.waitForTimeout(600);
    await lines.evaluate((root) => {
      root.dispatchEvent(new WheelEvent("wheel", { bubbles: true }));
      root.scrollTop = root.scrollHeight - root.clientHeight - 300;
    });
    await page.waitForTimeout(300);

    await page.goto(`${base}#/agent/biscuit`);
    await page.getByRole("region", { name: "Biscuit" }).waitFor();
    await page.goto(`${base}#/agent/moss`);
    await lines.getByText("Question 29", { exact: true }).waitFor();
    await page.waitForTimeout(800);
    const gap = () =>
      lines.evaluate((root) => root.scrollHeight - root.scrollTop - root.clientHeight);
    await pane.click();
    await page.waitForTimeout(600);
    assert.ok((await gap()) < 2, "the place lies past the wider view's bottom");
    await pane.click();
    await page.waitForTimeout(600);
    assert.ok((await gap()) < 2, "the narrower view keeps the bottom it reopened at");
  });
});

test("a reader who leaves a chat comes back to the same line", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1000, height: 844 } });
    await mockApi(page, []);
    const answer = (index) =>
      Array.from(
        { length: 1 + (index % 4) },
        () =>
          `Result ${index}: the validation loss fell steadily across every seed, the sparse attention kernel kept its memory budget, and the long run finished without a restart.`,
      ).join("\n\n");
    const history = Array.from({ length: 40 }, (_, index) => [
      message(`h${index}u`, "user", `Question ${index}`, `op-h${index}`),
      message(`h${index}a`, "assistant", answer(index), `op-h${index}`),
    ]).flat();
    let calls = 0;
    await page.route("**/api/agent-threads/moss/transcript?*", async (route) => {
      calls += 1;
      await new Promise((resolve) => setTimeout(resolve, 400));
      const shown = history.map((line, index) =>
        index === 3 && calls > 2
          ? { ...line, text: `${line.text}\n\n${answer(3).repeat(calls)}` }
          : line,
      );
      await route.fulfill({ json: transcript("moss", shown) });
    });
    await page.goto(`${base}#/agent/moss`);
    const lines = page.getByRole("region", { name: "Moss" }).locator(".agent-chat-view-lines");
    await lines.getByText("Question 39", { exact: true }).waitFor();
    await page.waitForTimeout(800);
    await page.mouse.move(500, 400);
    await page.mouse.wheel(0, -120);
    await page.waitForTimeout(300);
    await lines
      .getByText("Question 17", { exact: true })
      .evaluate((element) => element.scrollIntoView({ block: "start" }));
    await page.waitForTimeout(400);
    const offset = () =>
      lines.evaluate((root) => {
        const line = [...root.querySelectorAll("*")].find(
          (element) => element.childElementCount === 0 && element.textContent === "Question 17",
        );
        return line ? line.getBoundingClientRect().top - root.getBoundingClientRect().top : null;
      });
    const left = await offset();

    for (const round of [1, 2, 3]) {
      await page.goto(`${base}#/agent/biscuit`);
      await page.getByRole("region", { name: "Biscuit" }).waitFor();
      await page.setViewportSize({ width: round % 2 ? 1180 : 1000, height: 844 });
      await page.waitForTimeout(300);
      await page.goto(`${base}#/agent/moss`);
      await lines.getByText("Question 17", { exact: true }).waitFor();
      await page.waitForTimeout(1200);
      const back = await offset();
      assert.ok(
        back !== null && Math.abs(back - left) <= 2,
        `round ${round}: Question 17 was at ${left}, came back at ${back}`,
      );
    }
  });
});

test("a view following the bottom keeps following when content above shrinks", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1000, height: 844 } });
    await mockApi(page, []);
    const answer = (index) =>
      `Result ${index}: the validation loss fell steadily across every seed, the sparse attention kernel kept its memory budget, and the long run finished without a restart. `.repeat(
        4,
      );
    const history = Array.from({ length: 30 }, (_, index) => [
      message(`h${index}u`, "user", `Question ${index}`, `op-h${index}`),
      message(`h${index}a`, "assistant", answer(index), `op-h${index}`),
    ]).flat();
    await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
      route.fulfill({ json: transcript("moss", history) }),
    );
    await page.goto(`${base}#/agent/moss`);
    const lines = page.getByRole("region", { name: "Moss" }).locator(".agent-chat-view-lines");
    await lines.getByText("Question 29", { exact: true }).waitFor();
    await page.waitForTimeout(800);
    await lines.evaluate(async (root) => {
      const rows = root.querySelectorAll(".agent-chat-view-line");
      rows[1].style.display = "none";
      void root.scrollTop;
      await new Promise((resolve) => setTimeout(resolve));
      const growth = document.createElement("div");
      growth.style.height = "600px";
      rows[rows.length - 1].append(growth);
    });
    const followed = await lines.evaluate(
      (root) =>
        new Promise((resolve) => {
          const until = performance.now() + 5000;
          const check = () => {
            const gap = root.scrollHeight - root.scrollTop - root.clientHeight;
            if (gap < 2 || performance.now() > until) resolve(gap);
            else requestAnimationFrame(check);
          };
          check();
        }),
    );
    assert.ok(followed < 2, `left ${followed}px above the bottom`);
  });
});

test("a wheel up stops following before the scroll lands, so growth below does not pull back", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1000, height: 844 } });
    await mockApi(page, []);
    const history = Array.from({ length: 30 }, (_, index) => [
      message(`h${index}u`, "user", `Question ${index}`, `op-h${index}`),
      message(`h${index}a`, "assistant", `Result ${index}. `.repeat(40), `op-h${index}`),
    ]).flat();
    await page.route("**/api/agent-threads/moss/transcript?*", (route) =>
      route.fulfill({ json: transcript("moss", history) }),
    );
    await page.goto(`${base}#/agent/moss`);
    const lines = page.getByRole("region", { name: "Moss" }).locator(".agent-chat-view-lines");
    await lines.getByText("Question 29", { exact: true }).waitFor();
    await page.waitForTimeout(800);
    const before = await lines.evaluate((root) => {
      root.dispatchEvent(new WheelEvent("wheel", { deltaY: -120, bubbles: true }));
      const rows = root.querySelectorAll(".agent-chat-view-line");
      const growth = document.createElement("div");
      growth.style.height = "600px";
      rows[rows.length - 1].append(growth);
      return root.scrollTop;
    });
    await page.waitForTimeout(500);
    assert.equal(await lines.evaluate((root) => root.scrollTop), before);
  });
});
