import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { chromium } from "playwright";
import { createPaperTestServer, openPaper } from "./paperTestServer.mjs";

const SHOTS = process.env.RCP_PAPER_COACH_SHOTS;

let server, browser;
before(async () => {
  server = await createPaperTestServer();
  browser = await chromium.launch({ headless: true });
});
after(async () => {
  await browser?.close();
  await server?.close();
});

const now = new Date().toISOString();
const turn = {
  operation_id: "turn-1",
  kind: "project_chat",
  status: "succeeded",
  native_session_id: "s1",
  request: {
    chat_id: "coach-1",
    chat_scope: "project",
    focus: "paper",
    mode: "work",
    message: "Tighten the method section and fix every figure reference.",
  },
  result: { messages: ["Rewrote the method and fixed the figure references."] },
  created_at: now,
  updated_at: now,
  active: false,
  attempt: 1,
  authorized_by: { space_id: "space", user_id: "member", display_name: "Member" },
};
const summary = {
  chat_id: "coach-1",
  graph_target: { kind: "main" },
  graph_title: "Main",
  kind: "project_chat",
  node_id: null,
  title: "Coach",
  updated_at: now,
  message_count: 2,
  last_message_preview: "",
  conversation_kind: "chat",
  orchestrator_episode_id: null,
  focus: "paper",
};
const method = Array.from({ length: 30 }, (_, index) => `line ${index + 1}`);

function seed(fixture) {
  fixture.chats.push(summary);
  fixture.turns["turn-1"] = {
    list: {
      before_version_id: "v-before",
      after_version_id: "v-after",
      files: [
        { path: "posts/two-shortcuts.html", kind: "write", clash: true, added: 1, removed: 1 },
        { path: "sections/method.md", kind: "write", clash: false, added: 2, removed: 1 },
      ],
    },
    files: {
      "sections/method.md": {
        path: "sections/method.md",
        kind: "write",
        clash: false,
        before: method.join("\n") + "\n",
        coach:
          [...method.slice(0, 18), "coupling", "a link", ...method.slice(19)].join("\n") + "\n",
        current: null,
        hunks: [{ old_start: 19, new_start: 19, old: ["line 19"], new: ["coupling", "a link"] }],
      },
    },
  };
}

for (const width of [1280, 390])
  test(`a finished Coach turn folds its files; a row's diff line takes a comment the chat's next message sends at ${width}px`, async (t) => {
    const { page, errors } = await openPaper(t, {
      browser,
      origin: server.origin,
      width,
      init: `window.paperCoachFixture = { tasks: [${JSON.stringify(turn)}], started: [] };`,
      configure: seed,
    });
    await page.getByRole("button", { name: "Coach", exact: true }).first().click();
    const folded = page.getByRole("button", { name: /2 files changed/ });
    await folded.waitFor();
    assert.equal(await folded.getAttribute("aria-expanded"), "false");
    await folded.click();
    const rows = page.locator(".paper-turn-file");
    assert.deepEqual(await rows.locator(".paper-turn-path").allTextContents(), [
      "posts/two-shortcuts.html",
      "sections/method.md",
    ]);
    assert.match(await rows.first().getAttribute("class"), /clash/);

    await rows.nth(1).click();
    const diff = page.getByRole("complementary", { name: "Changes to sections/method.md" });
    await diff.waitFor();
    const added = diff.getByRole("button", { name: "Comment on new line 20" });
    await added.click();
    await page.getByRole("textbox", { name: "Comment", exact: true }).fill("Keep the old wording.");
    await page.getByRole("button", { name: "Comment", exact: true }).click();
    const docked = page.locator(".chat-annotation-count");
    await docked.waitFor({ state: "attached" });

    const dock = page.locator(".paper-coach-body > .chat-dock");
    const pane = await diff.boundingBox();
    if (width === 390) {
      assert.equal(await dock.isVisible(), false, "the diff takes the chat's place");
      assert.equal(Math.round(pane.width), width);
    } else {
      const chat = await dock.boundingBox();
      assert.ok(pane.x + pane.width <= chat.x + 1, "the diff sits beside the chat");
    }
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/coach-${width}.png` });
    if (width === 1280) {
      await page.getByTestId("paper-files").getByText("intro.md").click();
    } else {
      await diff.getByRole("button", { name: "Close diff" }).click();
    }
    await diff.waitFor({ state: "detached" });
    await dock.waitFor({ state: "visible" });
    await docked.waitFor();
    const field = dock.locator(".chat-composer textarea").first();
    await field.fill("Please address this.");
    await field.press("Enter");
    await page.waitForFunction(() => window.paperCoachFixture.started.length === 1);
    const [started] = await page.evaluate(() => window.paperCoachFixture.started);
    assert.equal(started.request.focus, "paper");
    assert.equal(started.request.reasoning, "high");
    assert.equal(started.request.chat_id, "coach-1");
    assert.deepEqual(started.request.comment_thread_ids, ["c1"]);

    const thread = await page.evaluate(() =>
      fetch("/api/projects/p/comment-threads?target_kind=reply&chat_id=coach-1")
        .then((response) => response.json())
        .then((page) => page.threads[0]),
    );
    const { kind, path, label, text } = thread.anchor;
    assert.deepEqual(
      [thread.target_kind, thread.target_id, kind, path, label, text],
      ["reply", "turn-1", "element", "sections/method.md", "new line 20", "a link"],
    );
    assert.deepEqual(errors, []);
  });

test("a failed action on a diff-line comment reports inside its popover", async (t) => {
  const { page } = await openPaper(t, {
    browser,
    origin: server.origin,
    width: 390,
    init: `window.paperCoachFixture = { tasks: [${JSON.stringify(turn)}], started: [] };`,
    configure: seed,
  });
  await page.getByRole("button", { name: "Coach", exact: true }).first().click();
  await page.getByRole("button", { name: /2 files changed/ }).click();
  await page.locator(".paper-turn-file").nth(1).click();
  const diff = page.getByRole("complementary", { name: "Changes to sections/method.md" });
  await diff.getByRole("button", { name: "Comment on new line 20" }).click();
  await page.getByRole("textbox", { name: "Comment", exact: true }).fill("Keep the old wording.");
  await page.getByRole("button", { name: "Comment", exact: true }).click();
  await diff.locator(".paper-turn-pin").click();
  const popover = page.getByRole("dialog", { name: "Comment", exact: true });
  await popover.locator(".rcp-comment-resolve").click();
  const notice = popover.getByRole("status");
  await page.waitForFunction(
    () => document.querySelector(".rcp-comments-notice")?.textContent.trim().length > 0,
  );
  assert.equal(await notice.count(), 1);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/turn-comment-error-390.png` });
});

test("Fix with Coach sends the compile log as the member's Coach message", async (t) => {
  const log = "paper.tex:4: Undefined control sequence";
  const { page, context, errors } = await openPaper(t, {
    browser,
    origin: server.origin,
    init: `window.paperCoachFixture = { tasks: [${JSON.stringify(turn)}], started: [] };`,
    configure: (fixture) => {
      seed(fixture);
      fixture.tree.files.push({
        ...fixture.tree.files[0],
        file_id: "f2",
        path: "paper.tex",
        format: "latex",
      });
    },
  });
  await context.route("**/paper/compile", (route) =>
    route.fulfill({ json: { status: "error", log_tail: log, pdf_url: null } }),
  );
  await page.getByTestId("paper-files").getByText("paper.tex").click();
  const fix = page.getByRole("alert").getByRole("button", { name: "Fix with Coach" });
  await fix.click();
  await page.waitForFunction(() => window.paperCoachFixture.started.length === 1);
  const [started] = await page.evaluate(() => window.paperCoachFixture.started);
  assert.equal(started.request.focus, "paper");
  assert.equal(started.request.chat_id, "coach-1");
  assert.ok(started.request.message.includes(log));
  assert.ok(started.request.message.includes("paper.tex"));
  const coach = page.getByRole("group", { name: "Paper panel" }).getByRole("button", {
    name: "Coach",
  });
  assert.equal(await coach.getAttribute("aria-pressed"), "true");
  assert.deepEqual(errors, []);
});
