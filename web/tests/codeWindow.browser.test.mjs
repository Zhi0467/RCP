import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

const lines = (name) =>
  `${Array.from({ length: 60 }, (_, index) => `${name}_${index + 1} = ${index}`).join("\n")}\n`;

const NO_CHANGES = {
  branch: "main",
  upstream: null,
  ahead: 0,
  behind: 0,
  index: "",
  staged: [],
  unstaged: [],
  staged_count: 0,
  unstaged_count: 0,
};

let server;
let browser;
test.before(async () => {
  server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0, strictPort: false },
  });
  await server.listen();
  browser = await chromium.launch({ headless: true });
});
test.after(async () => {
  await browser?.close();
  await server?.close();
});

async function openPage(viewport, search = "") {
  const page = await browser.newPage({ viewport });
  const errors = [];
  const previews = [];
  const writes = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/api/**", (route) => route.fulfill({ json: [] }));
  await page.route("**/chats/*/cards", (route) =>
    route.fulfill({ json: { next_expiry_at: null, proposal_cards: [], asked_cards: [] } }),
  );
  const threads = [];
  await page.route("**/comment-threads**", (route) => {
    if (route.request().method() === "GET") {
      const kind = new URL(route.request().url()).searchParams.get("target_kind");
      return route.fulfill({
        json: { threads: threads.filter((thread) => thread.target_kind === kind) },
      });
    }
    const { target, anchor, text } = route.request().postDataJSON();
    const at = "2026-01-01T00:00:00Z";
    const thread = {
      thread_id: "c1",
      project_id: "project",
      target_kind: target.kind,
      target_id: target.id,
      graph_target: "main",
      drawn_version: null,
      anchor,
      state: "open",
      created_by: "me",
      created_at: at,
      updated_at: at,
      resolved_at: null,
      sent: null,
      can_send: true,
      posts: [
        {
          post_id: "p1",
          author: { user_id: "me", display_name: "Ada" },
          text,
          created_at: at,
          mentions: [],
        },
      ],
    };
    threads.push(thread);
    return route.fulfill({ json: { thread } });
  });
  await page.route("**/repositories/files/preview?*", (route) => {
    const query = new URL(route.request().url()).searchParams;
    previews.push([route.request().method(), query.get("path"), query.get("line")]);
    return query.get("path").endsWith(".bin")
      ? route.fulfill({ status: 422, json: { detail: "Repository file is not UTF-8 text" } })
      : route.fulfill({ contentType: "text/html", body: "<p>preview</p>" });
  });
  const code = (repository, name) => (route) => {
    const url = new URL(route.request().url());
    if (route.request().method() !== "GET") writes.push(url.pathname);
    if (url.pathname.endsWith("/code"))
      return route.fulfill({ json: { repositories: [repository] } });
    if (url.pathname.endsWith("/files"))
      return route.fulfill({
        json: { branch: name, files: ["src/other.py", "src/train.py"], truncated: false },
      });
    if (url.pathname.endsWith("/changes")) return route.fulfill({ json: NO_CHANGES });
    if (!url.searchParams.get("path").endsWith(".py"))
      return route.fulfill({
        status: 422,
        json: { detail: { code: "code_file_unsupported", message: "This file can't be opened." } },
      });
    const known = url.searchParams.get("known_sha") === name;
    return route.fulfill({ json: { sha: name, text: known ? null : lines(name) } });
  };
  await page.route(
    "**/projects/project/repositories/code**",
    code({ alias: "repo", root: "/repo", worktree: false }, "shared"),
  );
  await page.route(
    "**/chats/chat/code**",
    code({ alias: "repo", root: "/trees/chat", worktree: true }, "own"),
  );
  await page.goto(
    `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/codeWindow.html${search}`,
  );
  return {
    page,
    errors,
    previews,
    writes,
    chat: page.locator(".chat-dock"),
    view: page.getByRole("region", { name: "Code", exact: true }),
  };
}

async function showsLine(page, text) {
  const line = page.locator(".code-window .cm-line", { hasText: text }).first();
  await line.waitFor();
  await page.waitForFunction((wanted) => {
    const found = [...document.querySelectorAll(".code-window .cm-line")].find(
      (item) => item.textContent === wanted,
    );
    const box = found?.getBoundingClientRect();
    const frame = document.querySelector(".code-window")?.getBoundingClientRect();
    return box && frame && box.top >= frame.top && box.bottom <= frame.bottom;
  }, text);
}

const shot = (page, name) =>
  process.env.RCP_AGENT_SHOTS
    ? page.screenshot({ path: `${process.env.RCP_AGENT_SHOTS}/code-window-${name}.png` })
    : null;

test("an Inbox source opens read-only at its line, on a desktop and a phone", async () => {
  for (const width of [1280, 390]) {
    const { page, view, errors, previews, writes } = await openPage({ width, height: 800 });
    await page.getByRole("button", { name: "Open source" }).click();
    await showsLine(page, "shared_12 = 11");
    await shot(page, `inbox-${width}`);
    assert.equal(await view.getByRole("button", { name: "Save" }).count(), 0);
    await view.locator(".cm-content").click();
    await page.keyboard.type("x");
    await page.keyboard.press("Control+s");
    assert.equal(await view.getByTitle("Unsaved").count(), 0);
    assert.deepEqual([writes, previews], [[], []]);

    await view.getByRole("button", { name: "Files" }).click();
    await view.getByText("other.py").click();
    await view.locator(".paper-path", { hasText: "src/other.py" }).waitFor();
    const box = await view.boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= width);
    await page.getByRole("button", { name: "Close viewer" }).click();
    assert.equal(await page.locator(".artifact-viewer").count(), 0);
    assert.deepEqual(errors, []);
    await page.close();
  }
});

for (const [name, search] of [
  ["a floating chat", ""],
  ["the Paper coach", "?coach"],
])
  test(`${name} edits its own folder's file in the window and only reads the shared copy`, async () => {
    const { page, chat, view, errors, previews } = await openPage(
      { width: 1280, height: 800 },
      search,
    );
    await chat.getByRole("link", { name: "the chat's copy" }).click();
    await showsLine(page, "own_40 = 39");
    await view.locator(".cm-line", { hasText: "own_40 = 39" }).click();
    await page.keyboard.type("x");
    await view.locator("header").getByTitle("Unsaved").waitFor();
    assert.equal(await view.getByRole("button", { name: "Save" }).isEnabled(), true);
    await view.locator(".cm-line", { hasText: "own_38 = 37" }).dblclick();
    await page.locator(".chat-selection-comment").click();
    const comment = page.getByRole("dialog", { name: "Comment" });
    await comment.getByRole("textbox").click();
    await shot(page, `chat${search.slice(1)}`);
    await comment.getByRole("textbox").fill("Why 37?");
    await page.keyboard.press("Enter");
    await chat.getByRole("button", { name: "1 comment" }).waitFor();
    await page.locator("button.rcp-comment-pin").click();
    await page
      .getByRole("dialog", { name: /Comment/ })
      .getByText("Why 37?")
      .waitFor();
    await page.keyboard.press("Escape");

    await page.getByRole("button", { name: "Close viewer" }).click();
    await chat.getByRole("link", { name: "the shared copy" }).click();
    await showsLine(page, "shared_40 = 39");
    assert.equal(await view.getByRole("button", { name: "Save" }).count(), 0);
    assert.deepEqual(previews, []);
    assert.deepEqual(errors, []);
    await page.close();
  });

test("images keep their viewer, and a file code can't show previews in place or says why", async () => {
  const { page, chat, view, errors, previews } = await openPage({ width: 1280, height: 800 });
  await chat.getByRole("link", { name: "the plot" }).click();
  await page.locator(".artifact-viewer > iframe").waitFor();
  assert.equal(await view.count(), 0);

  const close = page.getByRole("button", { name: "Close viewer" });
  await close.click();
  await chat.getByRole("link", { name: "the log" }).click();
  await view.locator("iframe").waitFor();
  assert.ok(previews.some(([, path, line]) => path === "/repo/big.log" && line === "9000"));

  await close.click();
  await chat.getByRole("link", { name: "the data" }).click();
  await view.getByText("This file can't be opened.").waitFor();
  assert.equal(await view.locator("iframe").count(), 0);
  assert.deepEqual(errors, []);
  await page.close();
});
