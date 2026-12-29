import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

const sha = (text) => createHash("sha256").update(text).digest("hex");
const source = Array.from({ length: 60 }, (_, index) => `value_${index + 1} = ${(index + 1) % 10}`);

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

async function openPane(viewport, extra = [], fixture = "worktreeChat") {
  const page = await browser.newPage({ viewport });
  const disk = new Map([
    ["src/train.py", `${source.join("\n")}\n`],
    ["README.md", "# Hello\n"],
    ...extra,
  ]);
  const threads = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/api/**", (route) => route.fulfill({ json: [] }));
  await page.route("**/chats/*/cards", (route) =>
    route.fulfill({ json: { next_expiry_at: null, proposal_cards: [], asked_cards: [] } }),
  );
  await page.route("**/comment-threads**", (route) => {
    if (route.request().method() === "GET") {
      const kind = new URL(route.request().url()).searchParams.get("target_kind");
      return route.fulfill({
        json: { threads: threads.filter((thread) => thread.target_kind === kind) },
      });
    }
    const body = route.request().postDataJSON();
    const thread = {
      thread_id: "c1",
      project_id: "project",
      target_kind: body.target.kind,
      target_id: body.target.id,
      graph_target: "main",
      drawn_version: null,
      anchor: body.anchor,
      state: "open",
      created_by: "me",
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
      resolved_at: null,
      sent: null,
      can_send: true,
      posts: [
        {
          post_id: "p1",
          author_id: "me",
          author_name: "Ada",
          text: body.text,
          created_at: "2026-01-01T00:00:00Z",
          mentions: [],
        },
      ],
    };
    threads.push(thread);
    return route.fulfill({ json: { thread } });
  });
  await page.route("**/chats/*/code**", (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname.endsWith("/code"))
      return route.fulfill({
        json: { repositories: [{ alias: "repo", root: "/repo", worktree: false }] },
      });
    if (url.pathname.endsWith("/files"))
      return route.fulfill({
        json: { branch: "main", files: [...disk.keys()].sort(), truncated: false },
      });
    if (url.pathname.endsWith("/search"))
      return route.fulfill({
        json: {
          matches: [{ path: "src/train.py", line: 40, text: "value_40 = 0" }],
          truncated: false,
        },
      });
    if (request.method() === "PUT") {
      const { path, text, expect_sha } = request.postDataJSON();
      const current = disk.get(path);
      if (sha(current) !== expect_sha)
        return route.fulfill({
          status: 409,
          json: {
            detail: {
              code: "code_file_changed",
              message: "This file changed since you opened it.",
              sha: sha(current),
              text: current,
            },
          },
        });
      disk.set(path, text);
      return route.fulfill({ json: { sha: sha(text) } });
    }
    const text = disk.get(url.searchParams.get("path"));
    const known = url.searchParams.get("known_sha") === sha(text);
    return route.fulfill({ json: { sha: sha(text), text: known ? null : text } });
  });
  await page.goto(
    `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/${fixture}.html`,
  );
  await page.getByRole("button", { name: "Code", exact: true }).click();
  const pane = page.getByRole("complementary", { name: "Code" });
  await pane.waitFor();
  const openFile = async () => {
    const folder = pane.getByRole("button", { name: "src", exact: true });
    await folder.waitFor();
    if ((await folder.getAttribute("aria-expanded")) === "false") await folder.click();
    await pane.getByRole("button", { name: "train.py" }).click();
    await pane.locator(".cm-content").waitFor();
  };
  const line = (number) => pane.locator(".cm-line").nth(number - 1);
  return { page, pane, disk, errors, openFile, line };
}

test("a member edits beside the chat while the agent changes the same file", async () => {
  const { page, pane, disk, errors, openFile, line } = await openPane({ width: 1280, height: 800 });
  await openFile();
  const chat = await page.locator(".chat-dock .chat-composer, .chat-dock footer").first();
  const paneBox = await pane.boundingBox();
  const chatBox = await chat.boundingBox();
  assert.ok(chatBox.x + chatBox.width <= paneBox.x + 1, "the pane sits beside the chat");

  await line(1).click();
  await page.keyboard.press("End");
  await page.keyboard.type("0");
  await pane.getByTitle("Unsaved").first().waitFor();
  disk.set("src/train.py", disk.get("src/train.py").replace("value_3 = 3", "value_3 = 33"));
  await pane.locator(".cm-line", { hasText: "value_3 = 33" }).waitFor();
  assert.equal(await line(1).innerText(), "value_1 = 10");

  disk.set("src/train.py", disk.get("src/train.py").replace("value_5 = 5", "value_5 = 55"));
  await line(1).click();
  await page.keyboard.press("ControlOrMeta+s");
  await page.waitForFunction(() => !document.querySelector(".code-main .code-dot"));
  assert.match(disk.get("src/train.py"), /value_1 = 10\n[^]*value_3 = 33\n[^]*value_5 = 55\n/);

  await line(2).click();
  await page.keyboard.press("End");
  await page.keyboard.type("2");
  disk.set("src/train.py", disk.get("src/train.py").replace("value_2 = 2\n", "value_2 = 9\n"));
  const clash = pane.getByRole("alert");
  await clash.waitFor();
  assert.match(await clash.innerText(), /value_2 = 9/);
  assert.equal(await pane.getByRole("button", { name: "Save", exact: true }).isDisabled(), true);
  await clash.getByRole("button", { name: "Keep mine" }).click();
  await pane.getByRole("button", { name: "Save", exact: true }).click();
  await page.waitForFunction(() => !document.querySelector(".code-main .code-dot"));
  assert.match(disk.get("src/train.py"), /value_2 = 22\n/);
  assert.deepEqual(errors, []);
  await page.close();
});

test("unsaved text outlives the pane, and search opens a file at its line", async () => {
  const { page, pane, errors, openFile, line } = await openPane({ width: 1280, height: 800 });
  await openFile();
  await line(1).click();
  await page.keyboard.press("Home");
  await page.keyboard.type("kept ");
  await pane.getByRole("button", { name: "Close code" }).click();
  await pane.waitFor({ state: "detached" });
  await page.getByRole("button", { name: "Switch chat" }).click();
  await page.getByRole("button", { name: "Code", exact: true }).click();
  await openFile();
  assert.equal(await line(1).innerText(), "kept value_1 = 1");

  await pane.getByRole("searchbox", { name: "Search files and text" }).fill("value_40");
  await pane.getByTitle("src/train.py:40").click();
  await page.waitForFunction(() => {
    const found = [...document.querySelectorAll(".code-pane .cm-line")].find(
      (item) => item.textContent === "value_40 = 0",
    );
    const box = found?.getBoundingClientRect();
    return box && box.top > 100 && box.bottom < 750;
  });
  assert.deepEqual(errors, []);
  await page.close();
});

test("a code comment pins at its line and docks at the chat's composer", async () => {
  const { page, pane, errors, openFile, line } = await openPane({ width: 1280, height: 800 });
  await openFile();
  await line(14).dblclick();
  await page.locator(".chat-selection-comment").click();
  await page.getByRole("dialog", { name: "Comment" }).getByRole("textbox").fill("Why 14?");
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: "1 comment" }).waitFor();
  const pin = page.locator("button.rcp-comment-pin");
  await pin.waitFor();
  await page.waitForFunction(() => {
    const pinBox = document.querySelector("button.rcp-comment-pin")?.getBoundingClientRect();
    const lineBox = document.querySelectorAll(".cm-line")[13]?.getBoundingClientRect();
    return (
      pinBox &&
      lineBox &&
      Math.abs(pinBox.y + pinBox.height / 2 - (lineBox.y + lineBox.height / 2)) < 4 &&
      pinBox.right <= lineBox.x + 1
    );
  });
  assert.equal(await pane.getByTitle("Unsaved").count(), 0);
  assert.deepEqual(errors, []);
  await page.close();
});

test("full screen gives the code the whole Agents page, and leaving restores the chat", async () => {
  const { page, pane, errors, openFile, line } = await openPane(
    { width: 1280, height: 800 },
    [],
    "agentsList",
  );
  await openFile();
  await line(1).click();
  await page.keyboard.press("Home");
  await page.keyboard.type("kept ");
  const list = page.getByRole("complementary", { name: "Project conversations" });
  const message = page.locator(".chat-dock textarea").first();
  await message.fill("half a thought");
  const settled = (width) =>
    page.waitForFunction((wanted) => {
      const { width } = document.querySelector("#code-pane").getBoundingClientRect();
      return Math.abs(width - wanted) < 1;
    }, width);
  const before = await pane.boundingBox();
  const listBefore = await list.boundingBox();

  await pane.getByRole("button", { name: "Full screen", exact: true }).click();
  await settled(1280);
  await list.waitFor({ state: "hidden" });
  await message.waitFor({ state: "hidden" });
  assert.equal(await line(1).innerText(), "kept value_1 = 1");
  assert.ok(await page.getByRole("button", { name: "Code", exact: true }).isVisible());

  await pane.getByRole("button", { name: "Exit full screen" }).click();
  await settled(before.width);
  await message.waitFor();
  assert.equal(await message.inputValue(), "half a thought");
  await page.waitForFunction(
    (width) => document.querySelector(".conversation-list").offsetWidth === width,
    Math.round(listBefore.width),
  );

  await pane.getByRole("button", { name: "Full screen", exact: true }).click();
  await settled(1280);
  await pane.getByRole("button", { name: "Close code" }).click();
  await message.waitFor();
  await list.waitFor();
  await page.getByRole("button", { name: "Code", exact: true }).click();
  await settled(before.width);
  assert.deepEqual(errors, []);
  await page.close();
});

test("the file tree joins lone folders, walks by arrow keys and collapses", async () => {
  const { page, pane, errors } = await openPane({ width: 1280, height: 800 }, [
    ["lib/core/deep/a.json", "{}\n"],
    ["lib/core/deep/more/b.sh", "ls\n"],
  ]);
  const row = (name) => pane.getByRole("button", { name, exact: true });
  const focused = () => page.evaluate(() => document.activeElement.textContent.trim());
  await row("lib/core/deep").click();
  await page.keyboard.press("ArrowRight");
  assert.equal(await focused(), "more");
  await page.keyboard.press("ArrowRight");
  await row("b.sh").waitFor();
  await page.keyboard.press("ArrowDown");
  assert.equal(await focused(), "b.sh");
  await page.keyboard.press("ArrowLeft");
  assert.equal(await focused(), "more");
  await page.keyboard.press("ArrowLeft");
  await row("b.sh").waitFor({ state: "detached" });
  const icon = (name) => row(name).locator("[data-kind]").getAttribute("data-kind");
  assert.deepEqual([await icon("a.json"), await icon("README.md")], ["json", "markdown"]);

  await row("a.json").click();
  await pane.locator(".cm-content").waitFor();
  assert.equal(await row("a.json").getAttribute("aria-current"), "true");
  assert.equal((await row("a.json").boundingBox()).height, 22);
  await row("Collapse folders").click();
  await row("a.json").waitFor({ state: "detached" });
  assert.equal(await row("lib/core/deep").getAttribute("aria-expanded"), "false");
  assert.deepEqual(errors, []);
  await page.close();
});

test("on a phone the pane covers the chat and the tree gives way to the file", async () => {
  const { page, pane, errors, openFile } = await openPane({ width: 390, height: 780 });
  await openFile();
  const tree = pane.getByRole("searchbox", { name: "Search files and text" });
  await tree.waitFor({ state: "hidden" });
  const dock = await page.locator(".chat-dock").boundingBox();
  const box = await pane.boundingBox();
  assert.ok(Math.abs(box.width - dock.width) <= 2);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
  for (const name of ["Files", "Save", "Close code"]) {
    const target = await pane.getByRole("button", { name, exact: true }).boundingBox();
    assert.ok(target.height >= 44, name);
  }
  assert.equal(await pane.getByRole("button", { name: "Full screen" }).count(), 0);
  await pane.getByRole("button", { name: "Files" }).click();
  await tree.waitFor();
  const file = await pane.getByRole("button", { name: "README.md", exact: true }).boundingBox();
  assert.ok(file.height >= 44);
  const collapse = pane.getByRole("button", { name: "Collapse folders" });
  await page.mouse.move(195, 20);
  await page.waitForFunction(
    () => getComputedStyle(document.querySelector(".code-collapse")).opacity === "1",
  );
  assert.ok((await collapse.boundingBox()).height >= 44);
  assert.deepEqual(errors, []);
  await page.close();
});
