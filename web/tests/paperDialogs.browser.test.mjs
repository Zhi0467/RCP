import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { chromium } from "playwright";
import { createPaperTestServer, openPaper } from "./paperTestServer.mjs";

let server, browser;
before(async () => {
  server = await createPaperTestServer();
  browser = await chromium.launch({ headless: true });
});
after(async () => {
  await browser?.close();
  await server?.close();
});
async function open(t, width = 390, height = 600) {
  const { page } = await openPaper(t, {
    browser,
    origin: server.origin,
    width,
    height,
  });
  return page;
}

test("Paper dialog contains keyboard focus and restores the opener", async (t) => {
  const page = await open(t);
  const opener = page.getByRole("button", { name: "Paper history", exact: true });
  await opener.click();
  const dialog = page.getByRole("dialog", { name: "Paper history", exact: true });
  assert.ok(await dialog.evaluate((element) => element.matches("dialog:modal")));
  for (let i = 0; i < 8; i++) {
    await page.keyboard.press(i < 4 ? "Tab" : "Shift+Tab");
    // Native modals may hand focus to browser chrome, never to the inert page.
    assert.ok(
      await dialog.evaluate(
        (element) =>
          element.contains(document.activeElement) || document.activeElement === document.body,
      ),
    );
  }
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached" });
  assert.ok(await opener.evaluate((element) => document.activeElement === element));
});

test("Paper phone icon actions retain 44px touch targets", async (t) => {
  const page = await open(t);
  for (const panel of ["Write", "Coach"]) {
    await page.getByRole("button", { name: panel, exact: true }).first().click();
    const sizes = await page
      .locator(".paper-live-workspace .icon-button:visible")
      .evaluateAll((buttons) =>
        buttons.map((button) => {
          const { width, height } = button.getBoundingClientRect();
          return { width, height };
        }),
      );
    assert.ok(sizes.length > 0);
    assert.ok(sizes.every(({ width, height }) => width >= 44 && height >= 44));
  }
});

test("the Changes tab opens a file's diff in the editor and the pill switches branch", async (t) => {
  const diffs = [];
  const switches = [];
  const { page, errors } = await openPaper(t, {
    browser,
    origin: server.origin,
    width: 390,
    height: 700,
    configure(fixture) {
      const respond = fixture.respond;
      fixture.respond = (path, method, body) => {
        if (path.endsWith("/paper/git"))
          return {
            json: {
              state: "linked",
              repository: "owner/repo",
              branch: switches.at(-1)?.branch ?? "main",
              public_key: "",
              head: { commit: "abc", author: "Member" },
              unpushed: true,
              conflicts: 0,
              skipped: [],
              last_error: "",
              checked_at: "",
            },
          };
        if (path.endsWith("/paper/git/fetch")) return { json: {} };
        if (path.endsWith("/paper/git/branches")) return { json: ["main", "review"] };
        if (path.endsWith("/paper/git/branch")) {
          switches.push(body);
          return { json: {} };
        }
        if (path.endsWith("/paper/git/changes"))
          return {
            json: [
              { path: "README.md", status: "modified", added: 1, removed: 1 },
              { path: "figure.png", status: "added", added: null, removed: null },
            ],
          };
        if (path.endsWith("/paper/git/changes/diff")) {
          diffs.push(path);
          return {
            json: { lines: ["@@ -1,2 +1,2 @@", " title", "-old", "+new"], more: 3, binary: false },
          };
        }
        return respond(path, method, body);
      };
    },
  });
  await page.getByRole("button", { name: "Show files" }).click();
  await page.getByRole("button", { name: /Changes/ }).click();
  await page.getByRole("button", { name: /README\.md/ }).click();
  const diff = page.locator(".paper-git-diff-view .paper-change-diff");
  await diff.waitFor();
  assert.equal(await diff.locator(".removed").textContent(), "old");
  assert.equal(await diff.locator(".added").textContent(), "new");
  assert.equal(diffs.length, 1);
  assert.equal(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    true,
  );
  await page.getByRole("button", { name: "Close diff" }).click();
  assert.equal(await diff.count(), 0);
  await page.getByRole("button", { name: "Paper Git" }).click();
  const menu = page.getByRole("dialog", { name: "Branches" });
  const box = await menu.boundingBox();
  assert.ok(box && box.x >= 0 && box.x + box.width <= 390);
  await menu.getByRole("button", { name: "review", exact: true }).click();
  await menu.waitFor({ state: "detached" });
  assert.deepEqual(switches, [{ branch: "review", create: false }]);
  assert.deepEqual(errors, []);
});

test("a link on the project's own repository asks for no deploy key", async (t) => {
  const { page, errors } = await openPaper(t, {
    browser,
    origin: server.origin,
    configure(fixture) {
      const respond = fixture.respond;
      fixture.respond = (path, method, body) => {
        if (path.endsWith("/paper/git"))
          return {
            json: {
              state: "pending",
              repository: "owner/repo",
              branch: "main",
              folder: "",
              public_key: "",
              key_source: "code",
              head: { commit: "", author: "" },
              unpushed: false,
              conflicts: 0,
              skipped: [],
              last_error: "",
              checked_at: "",
            },
          };
        return respond(path, method, body);
      };
    },
  });
  await page.getByRole("button", { name: "Paper Git" }).click();
  await page.getByRole("button", { name: "Link", exact: true }).waitFor();
  assert.equal(await page.getByRole("button", { name: "Copy key" }).count(), 0);
  assert.equal(await page.locator(".paper-git-key").count(), 0);
  assert.deepEqual(errors, []);
});

test("a pending link chooses its folder from the branch's folders", async (t) => {
  const links = [];
  const tree = {
    "": [
      { name: "paper", folders: true },
      { name: "src", folders: false },
    ],
    paper: [{ name: "sections", folders: false }],
    "paper/sections": [],
  };
  const { page, errors } = await openPaper(t, {
    browser,
    origin: server.origin,
    width: 390,
    height: 844,
    configure(fixture) {
      const respond = fixture.respond;
      fixture.respond = (path, method, body, query) => {
        if (path.endsWith("/paper/git"))
          return {
            json: {
              state: "pending",
              repository: "owner/repo",
              branch: "main",
              folder: "",
              public_key: "ssh-ed25519 AAAA",
              key_source: "",
              head: { commit: "", author: "" },
              unpushed: false,
              skipped: [],
              last_error: "",
              checked_at: "",
            },
          };
        if (path.endsWith("/paper/git/folders")) {
          const folder = query.get("path");
          return { json: { branch: "main", path: folder, folders: tree[folder], more: 0 } };
        }
        if (path.endsWith("/paper/git/link")) {
          links.push(body);
          return { json: { state: "pending" } };
        }
        return respond(path, method, body, query);
      };
    },
  });
  await page.getByRole("button", { name: "Paper Git" }).click();
  const picker = page.getByRole("button", { name: "Folder", exact: true });
  assert.equal(await picker.textContent(), "repo");
  await picker.click();
  const folders = page.getByRole("group", { name: "Repository folders" });
  await folders.getByRole("button", { name: "paper", exact: true }).click();
  await folders.getByRole("button", { name: "sections", exact: true }).click();
  assert.equal(await picker.textContent(), "paper/sections");
  const crumbs = folders.getByRole("navigation", { name: "Folder path" });
  assert.deepEqual(await crumbs.getByRole("button").allTextContents(), [
    "repo",
    "paper",
    "sections",
  ]);
  assert.equal(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    true,
  );
  await Promise.all([
    page.waitForResponse((response) => response.url().endsWith("/paper/git/link")),
    page.getByRole("button", { name: "Link", exact: true }).click(),
  ]);
  await crumbs.getByRole("button", { name: "paper", exact: true }).click();
  assert.equal(await picker.textContent(), "paper");
  assert.deepEqual(links, [{ folder: "paper/sections" }]);
  assert.deepEqual(errors, []);
});
