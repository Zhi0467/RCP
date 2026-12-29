import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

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

const REPOSITORY = { alias: "repo", root: "/repo", worktree: false };

/** A fake checkout: `git.staged` and `git.unstaged` map each path to Git's letter. */
async function openChanges(viewport, repositories = [REPOSITORY]) {
  const page = await browser.newPage({ viewport });
  const git = {
    staged: { "src/train.py": "M" },
    unstaged: { "src/config.json": "M", "old.sh": "D", "src/train.py": "M" },
    ahead: 0,
    behind: 2,
    index: 1,
  };
  const requests = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const list = (side) =>
    Object.entries(side)
      .sort()
      .map(([path, change]) => ({ path, change }));
  const changes = () => ({
    branch: "main",
    upstream: "origin/main",
    ahead: git.ahead,
    behind: git.behind,
    index: String(git.index),
    staged: list(git.staged),
    unstaged: list(git.unstaged),
    staged_count: Object.keys(git.staged).length,
    unstaged_count: Object.keys(git.unstaged).length,
  });
  const refuse = (route, status, code, message, extra = {}) =>
    route.fulfill({ status, json: { detail: { code, message, ...extra } } });
  await page.route("**/api/**", (route) => route.fulfill({ json: [] }));
  await page.route("**/chats/*/cards", (route) =>
    route.fulfill({ json: { next_expiry_at: null, proposal_cards: [], asked_cards: [] } }),
  );
  await page.route("**/comment-threads**", (route) => route.fulfill({ json: { threads: [] } }));
  await page.route("**/chats/*/code**", (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const action = url.pathname.split("/").at(-1);
    if (action === "code") return route.fulfill({ json: { repositories } });
    if (action === "files")
      return route.fulfill({
        json: { branch: "main", files: ["src/config.json", "src/train.py"], truncated: false },
      });
    if (action === "file") return route.fulfill({ json: { sha: "a", text: "whole = 1\n" } });
    if (action === "changes") return route.fulfill({ json: changes() });
    if (action === "diff") {
      const staged = url.searchParams.get("staged") === "true";
      return route.fulfill({
        json: {
          binary: false,
          more: 0,
          lines: [
            "@@ -1,2 +1,3 @@",
            " a = 1",
            "-b = 2",
            `+b = ${staged ? "'staged'" : "'working'"}`,
            "+c = 3",
            "@@ -40,1 +41,1 @@",
            " z = 9",
          ],
        },
      });
    }
    const body = request.postDataJSON();
    requests.push([action, body]);
    if (action === "stage" || action === "unstage") {
      const [from, to] =
        action === "stage" ? [git.unstaged, git.staged] : [git.staged, git.unstaged];
      for (const path of body.paths) {
        to[path] = from[path];
        delete from[path];
      }
      git.index++;
    }
    if (action === "commit") {
      if (body.index !== String(git.index))
        return refuse(route, 409, "code_index_changed", "The staged files changed.", {
          changes: changes(),
        });
      git.staged = {};
      git.ahead++;
      git.index++;
    }
    if (action === "pull" || action === "push") {
      if (git.ahead && git.behind)
        return refuse(route, 422, "code_git_diverged", "Both have commits the other lacks.");
      git[action === "pull" ? "behind" : "ahead"] = 0;
    }
    return route.fulfill({ json: changes() });
  });
  await page.goto(
    `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/worktreeChat.html`,
  );
  await page.getByRole("button", { name: "Code", exact: true }).click();
  const pane = page.getByRole("complementary", { name: "Code" });
  await pane.getByRole("button", { name: /^Changes \d/ }).click();
  const button = (name) => pane.getByRole("button", { name, exact: true });
  const group = (name) => pane.getByRole("group", { name, exact: true });
  const done = async () => {
    assert.deepEqual(errors, []);
    await page.close();
  };
  return { page, pane, git, requests, button, group, done };
}

test("a member reads a diff, stages the file, commits and pushes", async () => {
  const { page, pane, git, requests, button, group, done } = await openChanges({
    width: 1280,
    height: 800,
  });
  await group("Not staged").getByTitle("src/train.py").click();
  const diff = pane.locator(".code-diff");
  assert.equal(requests[0][0], "fetch");
  await diff.locator(".code-added", { hasText: "b = 'working'" }).waitFor();
  assert.equal(await diff.locator(".code-removed").innerText(), "b = 2");
  assert.equal(await pane.locator(".code-counts").innerText(), "+2\n−1");
  const numbers = await diff.locator(".cm-lineNumbers .cm-gutterElement").allInnerTexts();
  assert.deepEqual(numbers.slice(1), ["1", "2", "2", "3", "", "41"]);

  await button("Stage src/train.py").click();
  await diff.locator(".code-added", { hasText: "b = 'staged'" }).waitFor();
  await group("Staged").locator(".code-row[aria-current]").waitFor();

  assert.equal(await button("Commit").isDisabled(), true);
  const message = pane.getByRole("textbox", { name: "Commit message" });
  await message.fill("Raise b");
  await message.press("ControlOrMeta+Enter");
  await group("Staged").waitFor({ state: "detached" });
  assert.equal(await message.inputValue(), "");
  assert.deepEqual(requests.at(-1), ["commit", { message: "Raise b", index: "2" }]);

  git.behind = 0;
  await button("Push").click();
  await page.waitForFunction(
    () => document.querySelector('[aria-label="Push"]').dataset.waiting === "false",
  );
  assert.equal(git.ahead, 0);
  await done();
});

test("a commit stops when the agent staged something meanwhile", async () => {
  const { pane, git, button, group, done } = await openChanges({ width: 1280, height: 800 });
  await pane.getByRole("textbox", { name: "Commit message" }).fill("Mine");
  git.staged["agent.py"] = "A";
  git.index++;
  await button("Commit").click();
  await pane.getByRole("alert").getByText("The staged files changed.").waitFor();
  await group("Staged").getByTitle("agent.py").waitFor();
  assert.equal(await pane.getByRole("textbox", { name: "Commit message" }).inputValue(), "Mine");
  await button("Commit").click();
  await group("Staged").waitFor({ state: "detached" });
  await done();
});

test("with nothing staged a commit takes everything but never a conflict", async () => {
  const { pane, git, requests, button, group, done } = await openChanges({
    width: 1280,
    height: 800,
  });
  await button("Unstage all").click();
  await group("Staged").waitFor({ state: "detached" });
  await pane.getByRole("textbox", { name: "Commit message" }).fill("All of it");
  git.unstaged["clash.py"] = "!";
  await group("Not staged").getByTitle("clash.py").waitFor();
  assert.equal(await button("Commit all").isDisabled(), true);
  delete git.unstaged["clash.py"];
  await group("Not staged").getByTitle("clash.py").waitFor({ state: "detached" });
  await button("Commit all").click();
  await pane.getByText("No changes").waitFor();
  assert.deepEqual(
    requests.slice(-2).map(([action]) => action),
    ["stage", "commit"],
  );
  await done();
});

test("commits on both sides go to the agent, after what was already typed", async () => {
  const { page, pane, git, button, done } = await openChanges({ width: 1280, height: 800 });
  git.ahead = 1;
  const composer = page.getByRole("textbox", { name: "Message", exact: true });
  await composer.fill("Hello");
  await button("Full screen").click();
  await button("Pull").click();
  await pane.getByRole("button", { name: "Ask the agent" }).click();
  assert.equal(
    await composer.inputValue(),
    "Hello\n\nIn /repo, merge origin/main into main, then push it.",
  );
  await page.waitForFunction(() => document.activeElement.getAttribute("aria-label") === "Message");
  await done();
});

test("the tree marks changed files, and Open file leaves the diff", async () => {
  const { pane, button, group, done } = await openChanges({ width: 1280, height: 800 });
  await group("Not staged").getByTitle("old.sh").click();
  await pane.locator(".code-diff .cm-content").waitFor();
  assert.equal(await button("Open file").count(), 0);
  await group("Not staged").getByTitle("src/config.json").click();
  await button("Open file").click();
  await pane.locator(".paper-well .cm-line", { hasText: "whole = 1" }).waitFor();
  await button("Files").first().click();
  const row = pane.locator(".code-files").getByTitle("src/config.json");
  assert.equal(await row.locator(".code-letter").innerText(), "M");
  await done();
});

test("several repositories each carry their own changes and remote", async () => {
  const { pane, button, done } = await openChanges({ width: 1280, height: 800 }, [
    REPOSITORY,
    { alias: "lib", root: "/lib", worktree: true },
  ]);
  const lib = pane.getByRole("region", { name: "Changes in lib" });
  await lib.getByRole("button", { name: "Pull" }).waitFor();
  assert.equal(await button("Pull").count(), 2);
  await done();
});

test("on a phone the list and the diff take turns, with full-size targets", async () => {
  const { page, pane, button, group, done } = await openChanges({ width: 390, height: 780 });
  const names = ["Pull", "Push", "Stage all", "Stage old.sh", "Commit"];
  for (const name of names) assert.ok((await button(name).boundingBox()).height >= 44, name);
  await group("Staged").getByTitle("src/train.py").click();
  await pane.locator(".code-diff .code-added").first().waitFor();
  await group("Staged").waitFor({ state: "hidden" });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
  await button("Files").click();
  await group("Staged").waitFor();
  await done();
});
