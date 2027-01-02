import assert from "node:assert/strict";
import test from "node:test";
import {
  capabilities,
  message,
  mockApi,
  settled,
  threads,
  transcript,
  withFixture,
} from "./fixtures/agentThreadsApi.mjs";

const spaceBranch = {
  ...threads[0],
  thread_id: "space-grant",
  is_default: false,
  agent_name: "Grant planning",
};
const mossBranch = {
  ...threads[1],
  thread_id: "moss-lr",
  is_default: false,
  agent_name: "LR ablation",
  unread: false,
  live_state: "idle",
  chat_state: "done",
};

/** The member's threads with one branch per place, and the archive and branch routes. */
async function mockBranches(page, writes) {
  await mockApi(page, writes);
  const listed = [threads[0], spaceBranch, ...threads.slice(1, 2), mossBranch, ...threads.slice(2)];
  const archived = new Set();
  await page.route("**/api/agent-threads", (route) =>
    route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        threads: listed.map((thread) => ({
          ...thread,
          agent: null,
          capabilities: capabilities[thread.kind],
          archived: archived.has(thread.thread_id),
        })),
      }),
    }),
  );
  await page.route("**/api/agent-threads/running", (route) =>
    route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ rows: [], needs: 0, total: 1 }),
    }),
  );
  await page.route("**/api/agent-threads/*/archive", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    writes.push({ path, body: request.postDataJSON() });
    if (request.postDataJSON().archived) archived.add(path.split("/").at(-2));
    else archived.delete(path.split("/").at(-2));
    return route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ archived: [], titles: {}, pinned: [] }),
    });
  });
  await page.route("**/api/agent-threads/space-grant/transcript?*", (route) =>
    route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        ...transcript("space-grant", [
          message("g1", "user", "Draft the grant aims", "op-grant"),
          message("g2", "assistant", "Three aims, drafted.", "op-grant"),
        ]),
        origin: {
          source_chat_id: "space",
          source_operation_id: "op-space",
          source_graph_target: { kind: "main" },
          source_title: "Pip",
          provider: "claude",
          model: null,
          reasoning: null,
          run_on: "local",
          pending: false,
        },
      }),
    }),
  );
  await page.route("**/api/agent-threads/space/tasks/op-space", (route) =>
    route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ ...settled("op-space"), can_branch: true }),
    }),
  );
  await page.route("**/api/agent-threads/space/branch", (route) => {
    const request = route.request();
    writes.push({ path: new URL(request.url()).pathname, body: request.postDataJSON() });
    listed.push({ ...spaceBranch, thread_id: "space-new", agent_name: "Fresh branch" });
    return route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ ...transcript("space-new", []), origin: null }),
    });
  });
}

const menuItems = async (page, region) => {
  await region.getByRole("button", { name: "Chat menu" }).click();
  const names = await page
    .getByRole("menuitem")
    .evaluateAll((items) => items.map((item) => item.textContent.trim()));
  await page.keyboard.press("Escape");
  return names;
};

for (const width of [1440, 390]) {
  test(`the Space rail nests each place's branches under its original at ${width}px`, async () => {
    await withFixture(async (browser, base) => {
      const writes = [];
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      const errors = [];
      const cardReads = [];
      page.on("pageerror", (error) => errors.push(error.message));
      page.on("request", (request) => {
        const url = new URL(request.url());
        if (url.pathname === "/api/agent-threads/cards") cardReads.push(url.search);
      });
      await mockBranches(page, writes);
      await page.goto(`${base}#/agent`);
      await page.getByRole("listbox", { name: "Threads" }).getByRole("option").first().waitFor();
      if (width === 390) {
        await page.evaluate(() => (window.location.hash = "#/agent/space-grant"));
        const thread = page.getByRole("region", { name: "Grant planning" });
        await thread.locator(".chat-origin-link").waitFor();
        assert.equal(
          await thread.locator(".chat-origin-link").getAttribute("href"),
          "#/agent/space?turn=op-space",
        );
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
        await thread.getByRole("button", { name: "Threads" }).click();
      }
      const rail = page.getByRole("listbox", { name: "Threads" });
      await rail.getByRole("option").first().waitFor();
      const rows = rail.locator(".thread-row");
      assert.deepEqual(
        await rows.evaluateAll((items) =>
          items.map((item) => [
            item.querySelector(".agent-row-title").textContent,
            item.classList.contains("is-branch"),
          ]),
        ),
        [
          ["Pip", false],
          ["Grant planning", true],
          ["Moss", false],
          ["LR ablation", true],
          ["Biscuit", false],
          ["Juniper", false],
        ],
      );
      if (process.env.RCP_AGENT_SHOTS)
        await page.screenshot({ path: `${process.env.RCP_AGENT_SHOTS}/rail-${width}.png` });
      const originalLeft = (await rows.nth(0).locator("[role=option]").boundingBox()).x;
      const branchLeft = (await rows.nth(1).locator("[role=option]").boundingBox()).x;
      assert.ok(branchLeft > originalLeft);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      if (width === 390) {
        assert.deepEqual(errors, []);
        await page.close();
        return;
      }

      const pip = page.getByRole("region", { name: "Pip" });
      const spaceTurn = pip.locator('.agent-chat-view-line.agent[data-task-id="op-space"]').last();
      await spaceTurn.waitFor();
      assert.equal(await pip.locator(".running-button").count(), 1);
      assert.equal((await menuItems(page, pip)).length, 1);

      await rows.nth(1).locator("[role=option]").click();
      const grant = page.getByRole("region", { name: "Grant planning" });
      await grant.locator(".chat-origin-link").waitFor();
      assert.equal(await grant.locator(".running-button").count(), 0);
      assert.ok(cardReads.includes("?thread_id=space-grant"));
      assert.ok(cardReads.includes(""));
      assert.equal((await menuItems(page, grant)).length, 2);
      await grant.getByRole("button", { name: "Chat menu" }).click();
      await Promise.all([
        page.waitForRequest((request) => request.url().endsWith("/space-grant/archive")),
        page.getByRole("menuitem").nth(1).click(),
      ]);
      const archive = writes.find(
        (write) => write.path === "/api/agent-threads/space-grant/archive",
      );
      assert.deepEqual(archive?.body, { archived: true });

      await rows.nth(0).locator("[role=option]").click();
      await spaceTurn.waitFor();
      assert.equal(await rail.locator(".thread-row.is-branch").count(), 1);
      const filters = page.locator(".space-agent .agent-list-filters");
      await filters.locator('[data-filter="archived"]').click();
      assert.equal(await rows.count(), 1);
      await rows.nth(0).locator("[role=option]").click();
      await grant.locator(".chat-origin-link").waitFor();
      await grant.getByRole("button", { name: "Chat menu" }).click();
      await Promise.all([
        page.waitForRequest((request) => request.url().endsWith("/space-grant/archive")),
        page.getByRole("menuitem").nth(1).click(),
      ]);
      assert.deepEqual(
        writes.filter((write) => write.path === "/api/agent-threads/space-grant/archive").at(-1)
          ?.body,
        { archived: false },
      );
      await filters.locator('[data-filter="all"]').click();
      assert.equal(await rail.locator(".thread-row.is-branch").count(), 2);

      await rows.nth(0).locator("[role=option]").click();
      await spaceTurn.hover();
      await pip.getByRole("button", { name: "Branch from here" }).click();
      await page.getByRole("menuitem").click();
      await page.waitForFunction(() => window.location.hash === "#/agent/space-new");
      await page.getByRole("region", { name: "Fresh branch" }).waitFor({ timeout: 1000 });
      const branched = writes.find((write) => write.path === "/api/agent-threads/space/branch");
      assert.equal(branched.body.operation_id, "op-space");
      assert.equal(typeof branched.body.request_id, "string");
      assert.deepEqual(errors, []);
      await page.close();
    });
  });
}

for (const width of [1440, 390]) {
  test(`inside a project, the member's branches follow the You row, and Archive returns to the original at ${width}px`, async () => {
    await withFixture(async (browser, base) => {
      const writes = [];
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await mockBranches(page, writes);
      await page.goto(`${base}?view=project&branches`);
      const moss = page.getByRole("region", { name: "Moss" });
      await moss.getByRole("button", { name: "Approve" }).waitFor();
      assert.equal((await menuItems(page, moss)).length, 1);
      const list = page.getByRole("complementary", { name: "Project conversations" });
      await page
        .getByRole("button", { name: width === 390 ? "Team agents" : "Expand conversation list" })
        .click();
      const options = list.getByRole("option");
      await options.first().waitFor();
      assert.equal(await options.count(), 4);
      assert.match(await options.nth(0).getAttribute("aria-label"), /^Moss,/);
      assert.match(await options.nth(1).getAttribute("aria-label"), /^LR ablation,/);
      const branchRow = list.locator(".your-thread-row.is-branch");
      assert.equal(await branchRow.locator(".graph-branch").textContent(), "ablation-lr");
      assert.equal(
        await list.locator(".your-thread-row:not(.is-branch) .agent-row-menu").count(),
        0,
      );
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);

      await branchRow.getByRole("button", { name: "More actions for LR ablation" }).click();
      assert.equal(await branchRow.getByRole("menuitem").count(), 2);
      if (process.env.RCP_AGENT_SHOTS)
        await page.screenshot({ path: `${process.env.RCP_AGENT_SHOTS}/project-${width}.png` });
      await page.keyboard.press("Escape");
      await options.nth(1).click();
      const branch = page.getByRole("region", { name: "LR ablation" });
      await branch.locator(".agent-chat-view-lines").waitFor();
      assert.equal((await menuItems(page, branch)).length, 2);

      await branch.getByRole("button", { name: "Chat menu" }).click();
      await page.getByRole("menuitem").nth(1).click();
      await page.getByRole("region", { name: "Moss" }).waitFor();
      if (width === 390) await page.getByRole("button", { name: "Team agents" }).click();
      await options.nth(0).and(page.locator('[aria-selected="true"]')).waitFor();
      const archive = writes.find((write) => write.path === "/api/agent-threads/moss-lr/archive");
      assert.deepEqual(archive?.body, { archived: true });
      await list.locator(".your-thread-row.is-branch").waitFor({ state: "detached" });
      await list.locator('.agent-list-filters [data-filter="archived"]').click();
      await list.locator(".your-thread-row.is-branch").waitFor();
      assert.deepEqual(errors, []);
      await page.close();
    });
  });
}

test("the last turn's branch menu and its failure stay in view at 390px", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 390, height: 640 } });
    await mockBranches(page, []);
    const earlier = Array.from({ length: 8 }, (_, index) => [
      message(`e${index}u`, "user", `Earlier question ${index}`, `op-${index}`),
      message(`e${index}a`, "assistant", "An earlier answer.\n\n".repeat(4), `op-${index}`),
    ]).flat();
    await page.route("**/api/agent-threads/space/transcript?*", (route) =>
      route.fulfill({
        contentType: "application/json",
        body: JSON.stringify(
          transcript("space", [
            ...earlier,
            message("m1", "user", "Anything need me?", "op-space"),
            message("m2", "assistant", "Nothing new.", "op-space"),
          ]),
        ),
      }),
    );
    await page.route("**/api/agent-threads/space/branch", (route) =>
      route.fulfill({ status: 503, json: { detail: "Branching is unavailable" } }),
    );
    await page.goto(`${base}#/agent/space`);
    const pip = page.getByRole("region", { name: "Pip" });
    const last = pip.locator('.agent-chat-view-line.agent[data-task-id="op-space"]');
    await last.waitFor();
    await pip.getByRole("button", { name: "Branch from here" }).click();
    await page.getByRole("menuitem").click();
    await page.getByRole("alert").waitFor();
    await page.waitForFunction(() => {
      const failure = document.querySelector(".turn-branch-error").getBoundingClientRect();
      const lines = document.querySelector(".agent-chat-view-lines").getBoundingClientRect();
      return failure.bottom <= Math.min(lines.bottom, window.innerHeight);
    });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    if (process.env.RCP_AGENT_SHOTS)
      await page.screenshot({ path: `${process.env.RCP_AGENT_SHOTS}/branch-menu-390.png` });
    await page.close();
  });
});

for (const width of [1440, 390]) {
  test(`a turn's branch icon sits with its own answer and its menu clears the next prompt at ${width}px`, async () => {
    await withFixture(async (browser, base) => {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      await mockBranches(page, []);
      await page.route(/\/api\/agent-threads\/space\/tasks\/[^/]+$/, (route) => {
        const op = new URL(route.request().url()).pathname.split("/").at(-1);
        return route.fulfill({ json: { ...settled(op), can_branch: true } });
      });
      await page.route("**/api/agent-threads/space/transcript?*", (route) =>
        route.fulfill({
          json: transcript("space", [
            message("a1", "user", "First question", "op-a"),
            message("a2", "assistant", "First answer.", "op-a"),
            message("b1", "user", "Second question", "op-space"),
            message("b2", "assistant", "Second answer.", "op-space"),
          ]),
        }),
      );
      await page.goto(`${base}#/agent/space`);
      const first = page.locator('.agent-chat-view-line.agent[data-task-id="op-a"]');
      const icon = first.locator(".chat-turn-branch");
      await icon.waitFor({ state: "attached" });
      await first.hover();
      const next = page.locator('.agent-chat-view-line.human[data-task-id="op-space"]');
      const [answer, mark, prompt] = await Promise.all(
        [first.locator(".chat-markdown, .agent-chat-view-text").first(), icon, next].map((part) =>
          part.boundingBox(),
        ),
      );
      assert.ok(mark.y - (answer.y + answer.height) < prompt.y - (mark.y + mark.height));
      await icon.click({ force: true });
      const menu = await page.locator(".turn-branch-menu").boundingBox();
      assert.ok(menu.y + menu.height <= prompt.y);
      await page.close();
    });
  });
}

for (const width of [1440, 390]) {
  test(`the Space rail's filters sit in one row, branch times read plainly, and the origin link meets the column at ${width}px`, async () => {
    await withFixture(async (browser, base) => {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      const writes = [];
      await mockBranches(page, writes);
      await page.goto(`${base}#/agent`);
      const rail = page.getByRole("listbox", { name: "Threads" });
      await rail.getByRole("option").first().waitFor();
      if (width === 390) await page.evaluate(() => (window.location.hash = "#/agent/space-grant"));
      else await rail.getByRole("option", { name: /^Grant planning/ }).click();
      const grant = page.getByRole("region", { name: "Grant planning" });
      await grant.locator(".chat-origin-link").waitFor();
      const [link, line] = await Promise.all([
        grant.locator(".chat-origin-link").boundingBox(),
        grant.locator(".agent-chat-view-line.human").first().boundingBox(),
      ]);
      assert.ok(Math.abs(link.x - line.x) <= 1);
      await grant.getByRole("button", { name: "Chat menu" }).click();
      await Promise.all([
        page.waitForRequest((request) => request.url().endsWith("/space-grant/archive")),
        page.getByRole("menuitem").nth(1).click(),
      ]);
      await page.evaluate(() => (window.location.hash = "#/agent/moss"));
      if (width === 390) await page.getByRole("button", { name: "Threads" }).click();
      const filters = page.locator(".space-agent .agent-list-filters button");
      await filters.nth(1).waitFor();
      const [all, archived] = await Promise.all(
        [0, 1].map((index) => filters.nth(index).boundingBox()),
      );
      assert.equal(all.y, archived.y);
      assert.ok(all.width < 160);
      const unreadTime = await page
        .locator(".thread-row.is-branch time")
        .first()
        .evaluate((time) => {
          time.parentElement.classList.add("has-unread");
          return getComputedStyle(time).backgroundColor;
        });
      assert.equal(unreadTime, "rgba(0, 0, 0, 0)");
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      await page.close();
    });
  });
}

test("a project branch row renames and archives before the answer and returns when refused", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await mockBranches(page, []);
    let answer;
    const held = () => new Promise((resolve) => (answer = resolve));
    await page.route("**/api/agent-threads/moss-lr/archive", async (route) => {
      await held();
      return route.fulfill({ status: 500, json: { detail: "Archive refused" } });
    });
    await page.route("**/api/agent-threads/moss-lr/title", async (route) => {
      await held();
      return route.fulfill({ status: 500, json: { detail: "Rename refused" } });
    });
    await page.goto(`${base}?view=project&branches`);
    await page
      .getByRole("region", { name: "Moss" })
      .getByRole("button", { name: "Approve" })
      .waitFor();
    await page.getByRole("button", { name: "Expand conversation list" }).click();
    const list = page.getByRole("complementary", { name: "Project conversations" });
    const branchRow = list.locator(".your-thread-row.is-branch");
    await branchRow.waitFor();

    await branchRow.getByRole("button", { name: "More actions for LR ablation" }).click();
    await branchRow.getByRole("menuitem", { name: "Rename" }).click();
    await page.getByRole("textbox", { name: "Agent name" }).fill("LR sweep");
    await page.getByRole("textbox", { name: "Agent name" }).press("Enter");
    await branchRow.getByText("LR sweep").waitFor({ timeout: 1000 });
    answer();
    await branchRow.getByText("LR ablation").waitFor();
    await list.getByRole("alert").filter({ hasText: "Rename refused" }).waitFor();

    await branchRow.getByRole("button", { name: "More actions for LR ablation" }).click();
    await branchRow.getByRole("menuitem", { name: "Archive" }).click();
    await branchRow.waitFor({ state: "detached", timeout: 1000 });
    answer();
    await branchRow.waitFor();
    await list.getByRole("alert").filter({ hasText: "Archive refused" }).waitFor();
    assert.deepEqual(errors, []);
    await page.close();
  });
});

for (const width of [1440, 390]) {
  test(`a place's branches fold away, stay folded, and still show what needs the member at ${width}px`, async () => {
    await withFixture(async (browser, base) => {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      await mockBranches(page, []);
      const listed = [
        threads[0],
        threads[2],
        { ...threads[2], thread_id: "ask", is_default: false, agent_name: "Vocab sweep" },
        { ...threads[2], thread_id: "rest", is_default: false, agent_name: "Merge rules" },
      ];
      listed[2] = { ...listed[2], live_state: "needs_you", chat_state: "needs_you" };
      listed[3] = { ...listed[3], live_state: "idle", chat_state: "done" };
      await page.route("**/api/agent-threads", (route) =>
        route.fulfill({
          json: {
            threads: listed.map((item) => ({
              ...item,
              agent: null,
              archived: false,
              capabilities: capabilities[item.kind],
            })),
          },
        }),
      );
      await page.goto(`${base}#/agent`);
      const rail = page.getByRole("listbox", { name: "Threads" });
      const branches = rail.locator(".is-branch").getByRole("option");
      await branches.nth(1).waitFor();
      const fold = rail.getByRole("button", { name: /2 branches of Biscuit/ });
      assert.equal(await fold.getAttribute("data-signal"), null);
      await fold.click();
      await branches.first().waitFor({ state: "detached" });
      assert.equal(await fold.getAttribute("aria-expanded"), "false");
      assert.equal(await fold.getAttribute("data-signal"), "needs_you");
      assert.match(await fold.getAttribute("aria-label"), /needs you/);

      await page.reload();
      await fold.waitFor();
      assert.equal(await fold.getAttribute("aria-expanded"), "false");
      assert.equal(await branches.count(), 0);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);

      await page.evaluate(() => (window.location.hash = "#/agent/rest"));
      await page.getByRole("region", { name: "Merge rules" }).waitFor();
      if (width === 390) await page.getByRole("button", { name: "Threads" }).click();
      await branches.nth(1).waitFor();
      assert.equal(await fold.getAttribute("aria-expanded"), "true");
      await page.close();
    });
  });
}

test("a rail row's menu offers what its thread supports and shows a refusal", async () => {
  await withFixture(async (browser, base) => {
    const writes = [];
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    await mockBranches(page, writes);
    const list = [
      { ...threads[0], latest_operation_id: "op-space" },
      { ...threads[1], latest_operation_id: "op-moss" },
      { ...mossBranch, latest_operation_id: null },
      { ...threads[2], latest_operation_id: "op-biscuit" },
    ];
    let titled = null;
    await page.route("**/api/agent-threads", (route) =>
      route.fulfill({
        json: {
          threads: list.map((item) => ({
            ...item,
            agent: null,
            archived: false,
            capabilities: capabilities[item.kind],
          })),
        },
      }),
    );
    await page.route("**/api/agent-threads/biscuit/tasks/op-biscuit", (route) =>
      route.fulfill({
        json: { ...settled("op-biscuit"), active: true, settled: false, can_pause: true },
      }),
    );
    await page.route("**/api/agent-threads/biscuit/tasks/op-biscuit/pause", (route) => {
      writes.push({ path: new URL(route.request().url()).pathname });
      return route.fulfill({ json: settled("op-biscuit") });
    });
    await page.route("**/api/agent-threads/moss/tasks/op-moss", (route) =>
      route.fulfill({ json: { ...settled("op-moss"), can_branch: false } }),
    );
    await page.route("**/api/agent-threads/moss-lr/title", async (route) => {
      titled = route.request().postDataJSON().title;
      return route.fulfill({ status: 500, json: { detail: "Rename refused" } });
    });
    await page.goto(`${base}#/agent/space`);
    const rail = page.getByRole("listbox", { name: "Threads" });
    await rail.getByRole("option").first().waitFor();
    const openMenu = async (name) => {
      await rail.getByRole("option", { name: new RegExp(`^${name},`) }).hover();
      await rail.getByRole("button", { name: `More actions for ${name}` }).click();
      return page.getByRole("menuitem").allTextContents();
    };

    assert.deepEqual(await openMenu("Moss"), [
      "Rename",
      "Mark as read",
      "Branch from latest turn",
      "Open project",
    ]);
    assert.equal(
      await page.getByRole("menuitem", { name: "Branch from latest turn" }).isDisabled(),
      true,
    );
    await Promise.all([
      page.waitForRequest((request) => request.url().endsWith("/agent-threads/moss/read")),
      page.getByRole("menuitem", { name: "Mark as read" }).click(),
    ]);

    assert.deepEqual(await openMenu("Biscuit"), ["Rename", "Stop", "Open project"]);
    await Promise.all([
      page.waitForRequest((request) => request.url().endsWith("/op-biscuit/pause")),
      page.getByRole("menuitem", { name: "Stop" }).click(),
    ]);

    assert.deepEqual(await openMenu("LR ablation"), ["Rename", "Open project", "Archive"]);
    await page.getByRole("menuitem", { name: "Rename" }).click();
    await page.getByRole("textbox", { name: "Agent name" }).fill("LR sweep");
    await page.getByRole("textbox", { name: "Agent name" }).press("Enter");
    await page.getByRole("alert").filter({ hasText: "Rename refused" }).waitFor();
    assert.equal(titled, "LR sweep");
    await rail.getByRole("option", { name: /^LR ablation,/ }).waitFor();

    assert.deepEqual(await openMenu("Pip"), ["Rename", "Branch from latest turn"]);
    await page.getByRole("menuitem", { name: "Branch from latest turn" }).click();
    await page.waitForFunction(() => window.location.hash === "#/agent/space-new");
    const made = writes.find((write) => write.path === "/api/agent-threads/space/branch");
    assert.equal(made.body.operation_id, "op-space");
    await page.close();
  });
});

for (const width of [1440, 390]) {
  test(`a project's open runs list under its agent, count in its fold, and open on the page at ${width}px`, async () => {
    await withFixture(async (browser, base) => {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      await mockBranches(page, []);
      const at = new Date().toISOString();
      const run = (id, overrides) => ({
        kind: "experiment_loop",
        id,
        project_id: "p2",
        project_name: "Tokenizer ablations",
        title: id,
        needs_you: false,
        label: "Running",
        tone: "running",
        watching: 0,
        at,
        link: `#/projects/p2/targets/main/episode/${id}`,
        ...overrides,
      });
      const rows = [
        run("Vocab 32k", { needs_you: true, label: "Needs action", tone: "actionable" }),
        run("Merge sweep", { label: "Waiting on watchers", tone: "waiting" }),
        run("biscuit", { kind: "thread", title: "Biscuit", tone: null }),
      ];
      await page.route("**/api/agent-threads/running", (route) =>
        route.fulfill({ json: { rows, needs: 1, total: 3 } }),
      );
      await page.goto(`${base}#/agent`);
      const rail = page.getByRole("listbox", { name: "Threads" });
      const under = rail.getByRole("group", { name: "Under Biscuit" });
      const links = under.getByRole("option");
      await links.nth(1).waitFor();
      assert.equal(await links.count(), 2);
      assert.equal(await under.locator('[data-signal="needs_you"]').count(), 1);
      assert.match(await links.nth(1).getAttribute("title"), /Waiting on watchers/);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);

      const fold = rail.getByRole("button", { name: /2 runs of Biscuit/ });
      await fold.click();
      await links.first().waitFor({ state: "detached" });
      assert.equal(await fold.getAttribute("data-signal"), "needs_you");
      await fold.click();
      await links.nth(1).click();
      assert.equal(
        await page.evaluate(() => decodeURIComponent(location.hash)),
        "#/agent/run/p2/Merge sweep",
      );
      await page.close();
    });
  });
}

test("only working and waiting faces move, off the page's thread, and reduced motion stills them", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1200, height: 844 } });
    await mockApi(page, []);
    const states = [
      ["idle", "done"],
      ["running", "working"],
      ["needs_you", "needs_you"],
    ];
    await page.route("**/api/agent-threads", (route) =>
      route.fulfill({
        json: {
          threads: threads.slice(0, 3).map((thread, index) => ({
            ...thread,
            agent: null,
            archived: false,
            unread: false,
            live_state: states[index][0],
            chat_state: states[index][1],
            capabilities: capabilities[thread.kind],
          })),
        },
      }),
    );
    await page.goto(`${base}#/agent`);
    const working = page.locator('.agent-mark[data-mood="live"]');
    await page.locator(".agent-mark[data-moving]").nth(1).waitFor();
    const kinds = (mark) =>
      mark.evaluate((node) =>
        node.getAnimations({ subtree: true }).map((animation) => animation.constructor.name),
      );
    const playing = await kinds(working);
    assert.ok(playing.length > 1);
    assert.deepEqual([...new Set(playing)], ["Animation"]);
    assert.deepEqual(await kinds(page.locator(".agent-mark:not([data-mood])").first()), []);

    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.locator(".agent-mark[data-moving]").first().waitFor({ state: "detached" });
    assert.equal(await working.getAttribute("data-move"), "charge");
    assert.deepEqual(await kinds(working), []);
    await page.close();
  });
});
