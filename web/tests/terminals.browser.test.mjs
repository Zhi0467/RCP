import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

let server;
let browser;
let origin;
before(async () => {
  server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  await server.listen();
  origin = `http://127.0.0.1:${server.httpServer.address().port}`;
  browser = await chromium.launch({ headless: true });
});
after(async () => {
  await browser?.close();
  await server?.close();
});

const protectionNotice =
  "Canonical-state protection is unavailable on this machine. There is no filesystem fence around canonical state.";
const repositories = [
  {
    repository_id: "code",
    machine_id: "local",
    backend_id: "systemd_user",
    backend_name: "systemd user manager",
    containment: "mirrored",
    reason: "Local Linux supports the canonical-state mount profile.",
    path: "/srv/project/code",
    eligible: true,
    unavailable_reason: null,
    running_work: [],
  },
  {
    repository_id: "notes",
    machine_id: "local",
    backend_id: "systemd_user",
    backend_name: "systemd user manager",
    containment: "mirrored",
    reason: "Local Linux supports the canonical-state mount profile.",
    path: "/srv/project/notes",
    eligible: true,
    unavailable_reason: null,
    running_work: [],
  },
  {
    repository_id: "remote",
    machine_id: "remote",
    backend_id: null,
    backend_name: null,
    containment: null,
    reason: "SSH host is unreachable.",
    probe_state: "unreachable",
    os_name: null,
    path: "/remote/code",
    eligible: false,
    unavailable_reason: "SSH host is unreachable.",
    running_work: [],
  },
];
async function fixture(
  t,
  { failLaunch = false, cooperative = false, mac = false, worktree = null } = {},
) {
  let projectedRepositories = repositories.map((repository) =>
    cooperative && repository.eligible
      ? {
          ...repository,
          containment: "cooperative",
          backend_id: "pty",
          backend_name: "Local PTY",
          reason: protectionNotice,
        }
      : repository,
  );
  const context = await browser.newContext();
  t.after(() => context.close());
  if (mac)
    await context.addInitScript(() =>
      Object.defineProperty(navigator, "platform", { get: () => "MacIntel" }),
    );
  const page = await context.newPage();
  const errors = [];
  const input = [];
  let sessions = [];
  let opens = 0;
  let connections = 0;
  let probes = 0;
  let latestSocket;
  page.on("pageerror", (error) => errors.push(error.message));
  t.after(() => assert.deepEqual(errors, []));
  await page.route("**/api/projects/alpha/terminals**", async (route) => {
    const request = route.request();
    if (request.url().endsWith("/repositories"))
      return route.fulfill({ json: projectedRepositories });
    if (request.url().endsWith("/probe")) {
      probes++;
      return route.fulfill({ json: { pending: true } });
    }
    if (request.method() === "POST") {
      opens++;
      if (failLaunch)
        return route.fulfill({
          status: 503,
          json: { detail: "Member terminals require systemd-run; executable not found." },
        });
      const repository = projectedRepositories.find(
        (repo) => repo.repository_id === request.postDataJSON().repository_id,
      );
      const worktreeChat = request.postDataJSON().worktree_chat;
      const session = {
        session_id: `${repository.repository_id}-${worktreeChat ?? "session"}`,
        repository_id: repository.repository_id,
        worktree_chat: worktreeChat,
        path: worktreeChat ? worktree : repository.path,
        state: "live",
        containment: repository.containment,
        protection_notice: repository.containment === "cooperative" ? protectionNotice : null,
        running_work:
          repository.repository_id === "code"
            ? [{ operation_id: "work-1", title: "Update results" }]
            : [],
      };
      sessions.push(session);
      return route.fulfill({ json: session });
    }
    if (request.method() === "DELETE") {
      sessions = sessions.filter((session) => !request.url().endsWith(`/${session.session_id}`));
      return route.fulfill({ json: { ended: true } });
    }
    return route.fulfill({ json: sessions });
  });
  await page.route("**/api/projects/alpha/chats/chat/code", (route) =>
    route.fulfill({
      json: { repositories: worktree ? [{ alias: "code", root: worktree, worktree: true }] : [] },
    }),
  );
  await page.routeWebSocket("**/terminals/*/ws", (socket) => {
    connections++;
    latestSocket = socket;
    socket.send(Buffer.from("repository $ "));
    socket.onMessage((message) => {
      const event = JSON.parse(message);
      input.push(event);
      if (event.type === "input") socket.send(Buffer.from(event.data));
    });
  });
  await page.goto(`${origin}/tests/fixtures/terminals.html`);
  await page.getByRole("button", { name: /^Terminal(: \d+ open)?$/ }).click();
  await page.getByRole("button", { name: "code /srv/project/code", exact: true }).waitFor();
  return {
    page,
    input,
    opens: () => opens,
    connections: () => connections,
    probes: () => probes,
    removeSessions: () => {
      sessions = [];
    },
    send: (text) => latestSocket.send(Buffer.from(text)),
    dropLink: (reason = "SSH link dropped; terminal session ended.") => {
      sessions = [];
      latestSocket.send(JSON.stringify({ type: "ended", reason }));
      latestSocket.close();
    },
    setRepositories: (value) => {
      projectedRepositories = value;
      void page.evaluate(async () =>
        (await import("/tests/fixtures/resourceRuntime.ts")).store.invalidate(
          (await import("/src/core/resourceStore.ts")).resourceKeyId(
            (await import("/src/terminals/terminalResources.ts")).terminalsProfile("alpha").key,
          ),
        ),
      );
    },
  };
}

test("a Terminals page link names the chats and asks for the pane", async () => {
  const { parseProjectHash } = await server.ssrLoadModule(
    "/src/experiments/experimentBoardModel.ts",
  );
  assert.equal(parseProjectHash("#/projects/alpha?view=terminals").view, "chats");
  const { takeTerminalsLink } = await server.ssrLoadModule("/src/terminals/terminalPaneRequest.ts");
  const location = { hash: "#/projects/alpha?view=terminals&branch_id=b" };
  globalThis.window = {
    location,
    history: { state: null, replaceState: (_state, _title, hash) => (location.hash = hash) },
  };
  try {
    assert.equal(takeTerminalsLink(), true);
    assert.equal(location.hash, "#/projects/alpha?view=chats&branch_id=b");
    assert.equal(takeTerminalsLink(), false);
  } finally {
    delete globalThis.window;
  }
});

test("a chat's worktree offers its own shell beside the shared checkout's", async (t) => {
  const { page, opens } = await fixture(t, { worktree: "/srv/worktrees/chat/code" });
  await page.getByRole("button", { name: "code /srv/worktrees/chat/code", exact: true }).click();
  await page.locator(".xterm-rows").getByText("repository $").waitFor();
  await page.getByRole("button", { name: "New terminal", exact: true }).click();
  assert.equal(
    await page.getByRole("button", { name: "code /srv/worktrees/chat/code", exact: true }).count(),
    0,
  );
  await page.getByRole("button", { name: "code /srv/project/code", exact: true }).click();
  await page.getByRole("button", { name: "Terminal: 2 open" }).waitFor();
  assert.equal(opens(), 2);
  assert.equal(await page.locator(".terminal-tab").count(), 2);
});

test("sessions reconnect after navigating, resize and type, expose Work, and end individually", async (t) => {
  const { page, input, opens, connections } = await fixture(t);
  assert.equal(
    await page.getByRole("button", { name: /remote \/remote\/code/ }).isDisabled(),
    true,
  );
  await page.getByRole("button", { name: "code /srv/project/code", exact: true }).click();
  await page
    .locator(".terminal-work-strip")
    .filter({ hasText: "Work running: Update results" })
    .waitFor();
  await page.locator(".xterm-helper-textarea").fill("git status");
  await page.waitForFunction(() => !document.querySelector(".terminal-connection"));
  await page.locator(".xterm-helper-textarea").press("Enter");
  assert.ok(input.some((event) => event.type === "resize" && event.cols > 0 && event.rows > 0));
  // The fit addon reads the emulator's own box to size the grid and subtracts
  // no padding, so a grid that overruns the padding is cut by the pane's
  // overflow clip: the bottom row loses the cursor.
  assert.deepEqual(
    await page.locator(".terminal-emulator").evaluate((element) => {
      const grid = element.querySelector(".xterm").getBoundingClientRect();
      const box = element.getBoundingClientRect();
      const style = getComputedStyle(element);
      return {
        withinBottomPadding: grid.bottom <= box.bottom - parseFloat(style.paddingBottom) + 0.5,
        withinRightPadding: grid.right <= box.right - parseFloat(style.paddingRight) + 0.5,
      };
    }),
    { withinBottomPadding: true, withinRightPadding: true },
  );
  assert.ok(input.some((event) => event.type === "input"));
  const pasted = "a".repeat(16383) + "🌱" + "b".repeat(17000);
  const inputCount = input.length;
  await page.locator(".xterm-helper-textarea").evaluate((element, text) => {
    const clipboardData = new DataTransfer();
    clipboardData.setData("text/plain", text);
    element.dispatchEvent(new ClipboardEvent("paste", { clipboardData, bubbles: true }));
  }, pasted);
  await page.evaluate(() => new Promise(requestAnimationFrame));
  const chunks = input
    .slice(inputCount)
    .filter((event) => event.type === "input")
    .map((event) => event.data);
  assert.equal(chunks.join(""), pasted);
  assert.ok(chunks.every((chunk) => Buffer.byteLength(chunk) <= 16384));

  await page.getByRole("button", { name: "New terminal", exact: true }).click();
  await page.getByRole("button", { name: "notes /srv/project/notes", exact: true }).click();
  await page.locator(".terminal-tab.selected").filter({ hasText: "notes" }).waitFor();
  assert.equal(await page.locator(".terminal-work-strip").count(), 0);
  assert.equal(await page.locator(".terminal-work-mark").count(), 1);

  await page.getByRole("button", { name: "Close terminal pane" }).click();
  await page.getByRole("button", { name: /^Terminal(: \d+ open)?$/ }).click();
  await page.getByRole("button", { name: "End code terminal" }).waitFor();
  // Reopening the pane reconnects asynchronously; wait for the socket itself.
  for (const deadline = Date.now() + 5000; connections() < 3 && Date.now() < deadline;)
    await page.waitForTimeout(50);
  await page.waitForFunction(() => !document.querySelector(".terminal-connection"));
  assert.equal(opens(), 2);
  assert.ok(connections() >= 3);
  await page.getByRole("button", { name: "End code terminal" }).click();
  await page.getByRole("button", { name: "Terminal: 1 open" }).waitFor();
  assert.equal(await page.getByRole("button", { name: "End notes terminal" }).count(), 1);
});

test("Option-drag selects text while a full-screen program reports the mouse", async (t) => {
  const { page, send } = await fixture(t, { mac: true });
  await page.getByRole("button", { name: "code /srv/project/code", exact: true }).click();
  await page.locator(".xterm-rows").getByText("repository $").waitFor();
  await page.waitForFunction(() => !document.querySelector(".terminal-connection"));
  // Codex turns on button, drag, and any-motion reporting with SGR encoding.
  send("\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h https://example.test/sign-in");
  await page.locator(".xterm-rows").getByText("sign-in").waitFor();
  const box = await page.locator(".xterm-screen").boundingBox();
  await page.keyboard.down("Alt");
  await page.mouse.move(box.x + 4, box.y + 6);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2, box.y + 6, { steps: 5 });
  await page.mouse.up();
  await page.keyboard.up("Alt");
  assert.ok((await page.locator(".xterm-selection div").count()) > 0);
});

test("both themes and all modes show the cooperative warning, repaint the emulator, and keep mobile controls reachable", async (t) => {
  const { page } = await fixture(t, { cooperative: true });
  await page.emulateMedia({ colorScheme: "dark" });
  await page.getByRole("button", { name: "code /srv/project/code", exact: true }).click();
  await page.locator(".xterm-screen").waitFor();
  for (const theme of ["Aqua", "Classic"]) {
    await page.getByRole("button", { name: theme, exact: true }).click();
    for (const mode of ["Light", "Dark", "System"]) {
      await page.getByRole("button", { name: mode, exact: true }).click();
      await page.waitForFunction(
        ({ theme, mode }) =>
          document.documentElement.dataset.theme === theme.toLowerCase() &&
          document.documentElement.dataset.colorMode === (mode === "Light" ? "light" : "dark"),
        { theme, mode },
      );
      const warning = page.getByRole("alert").filter({ hasText: protectionNotice });
      assert.ok(await warning.isVisible());
      const style = await warning.evaluate((element) => {
        const actual = getComputedStyle(element);
        const tokenSample = document.createElement("div");
        tokenSample.style.color = "var(--walnut)";
        tokenSample.style.backgroundColor = "var(--amber-soft)";
        document.body.appendChild(tokenSample);
        const expected = getComputedStyle(tokenSample);
        const result = {
          readableInk: actual.color === expected.color,
          warningSurface: actual.backgroundColor === expected.backgroundColor,
          distinctSurface:
            actual.backgroundColor !== getComputedStyle(element.parentElement).backgroundColor,
          fullSize: parseFloat(actual.fontSize) >= 14,
          opacity: actual.opacity,
          icon: !!element.querySelector("svg"),
        };
        tokenSample.remove();
        return result;
      });
      assert.deepEqual(style, {
        readableInk: true,
        warningSurface: true,
        distinctSurface: true,
        fullSize: true,
        opacity: "1",
        icon: true,
      });
      await page.waitForFunction(
        () =>
          getComputedStyle(document.querySelector(".xterm-viewport")).backgroundColor ===
          getComputedStyle(document.querySelector(".terminal-active")).backgroundColor,
      );
    }
  }
  await page.emulateMedia({ colorScheme: "light" });
  await page.waitForFunction(
    () =>
      document.documentElement.dataset.colorMode === "light" &&
      getComputedStyle(document.querySelector(".xterm-viewport")).backgroundColor ===
        getComputedStyle(document.querySelector(".terminal-active")).backgroundColor,
  );
  await page.setViewportSize({ width: 390, height: 844 });
  assert.ok(await page.getByRole("button", { name: "End code terminal" }).isVisible());
  assert.ok(await page.getByRole("alert").filter({ hasText: protectionNotice }).isVisible());
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
});

test("launch failure displays the real missing systemd diagnostic", async (t) => {
  const { page } = await fixture(t, { failLaunch: true });
  await page.getByRole("button", { name: "code /srv/project/code", exact: true }).click();
  await page.getByRole("alert").filter({ hasText: "systemd-run; executable not found" }).waitFor();
  assert.equal(await page.locator(".xterm-screen").count(), 0);
  assert.equal(await page.locator(".terminal-protection-warning").count(), 0);
});

test("the Terminal button hides for unavailable local machines and returns for cooperative support", async (t) => {
  const { page, setRepositories } = await fixture(t);
  await page.getByRole("button", { name: "Close terminal pane" }).click();
  const tab = page.getByRole("button", { name: /^Terminal(: \d+ open)?$/ });
  for (const unavailable of [[{ ...repositories[0], eligible: false, containment: null }], []]) {
    setRepositories(unavailable);
    await page.getByRole("button", { name: "Refresh project", exact: true }).click();
    await tab.waitFor({ state: "hidden" });
    assert.ok(await page.getByRole("heading", { name: "Research", exact: true }).isVisible());
    setRepositories([{ ...repositories[0], containment: "cooperative", reason: protectionNotice }]);
    await page.getByRole("button", { name: "Refresh project", exact: true }).click();
    await tab.waitFor({ state: "visible" });
  }
});

test("an open session keeps the Terminal button after its machine stops being eligible", async (t) => {
  const { page, setRepositories, removeSessions } = await fixture(t);
  await page.getByRole("button", { name: "code /srv/project/code", exact: true }).click();
  await page.waitForFunction(() => !document.querySelector(".terminal-connection"));
  await page.getByRole("button", { name: "Close terminal pane" }).click();
  const tab = page.getByRole("button", { name: /^Terminal(: \d+ open)?$/ });
  // The machine can no longer launch a shell. One is already running on it,
  // and this button is the only way back to it and the only way to end it.
  setRepositories([{ ...repositories[0], eligible: false, containment: null }]);
  let settled = page.waitForResponse((response) =>
    response.url().endsWith("/api/projects/alpha/terminals"),
  );
  await page.getByRole("button", { name: "Refresh project", exact: true }).click();
  await settled;
  assert.ok(await tab.isVisible());
  // Once that session is gone, an ineligible machine offers nothing.
  removeSessions();
  settled = page.waitForResponse((response) =>
    response.url().endsWith("/api/projects/alpha/terminals"),
  );
  await page.getByRole("button", { name: "Refresh project", exact: true }).click();
  await settled;
  await tab.waitFor({ state: "hidden" });
});

test("remote-only probe pending and failure remain visible and Refresh retries", async (t) => {
  const { page, setRepositories, probes } = await fixture(t);
  await page.getByRole("button", { name: "Close terminal pane" }).click();
  setRepositories([
    {
      ...repositories[2],
      probe_state: "pending",
      reason: "Checking remote terminal capability…",
      unavailable_reason: "Checking remote terminal capability…",
    },
  ]);
  await page.getByRole("button", { name: "Refresh project", exact: true }).click();
  await page.getByRole("button", { name: /^Terminal(: \d+ open)?$/ }).click();
  await page.getByRole("button", { name: /Checking remote terminal capability/ }).waitFor();
  const diagnostic = "SSH authentication failed: permission denied.";
  setRepositories([
    {
      ...repositories[2],
      probe_state: "authentication_failed",
      reason: diagnostic,
      unavailable_reason: diagnostic,
    },
  ]);
  await page.getByRole("button", { name: "Refresh terminals", exact: true }).click();
  const row = page.getByRole("button", { name: /SSH authentication failed/ });
  await row.waitFor();
  assert.ok(await row.isDisabled());
  assert.equal(probes(), 1);
  await page.getByRole("button", { name: "Close terminal pane" }).click();
  await page.getByRole("button", { name: "Refresh project", exact: true }).click();
  assert.ok(await page.getByRole("button", { name: /^Terminal(: \d+ open)?$/ }).isVisible());
});

test("SSH link loss removes the session and retains the reason without reconnect", async (t) => {
  const { page, dropLink, opens, connections } = await fixture(t);
  await page.getByRole("button", { name: "code /srv/project/code", exact: true }).click();
  await page.waitForFunction(() => !document.querySelector(".terminal-connection"));
  await page.locator(".xterm-screen").waitFor();
  await page.waitForFunction(() => !document.querySelector(".terminal-connection"));
  dropLink();
  await page
    .getByRole("status")
    .filter({ hasText: "SSH link dropped; terminal session ended." })
    .waitFor();
  await page.getByRole("button", { name: "code /srv/project/code", exact: true }).waitFor();
  assert.equal(await page.getByRole("button", { name: "Reconnect", exact: true }).count(), 0);
  assert.equal(
    await page.getByRole("button", { name: "End code terminal", exact: true }).count(),
    0,
  );
  await page.getByRole("button", { name: "Refresh terminals", exact: true }).click();
  assert.ok(await page.getByRole("status").filter({ hasText: "SSH link dropped" }).isVisible());
  assert.equal(opens(), 1);
  assert.equal(connections(), 1);
});

test("an ordinary end leaves no banner behind", async (t) => {
  const { page, dropLink } = await fixture(t);
  await page.getByRole("button", { name: "code /srv/project/code", exact: true }).click();
  await page.locator(".xterm-rows").getByText("repository $").waitFor();
  dropLink(null);
  await page.locator(".xterm-screen").waitFor({ state: "detached" });
  assert.equal(await page.getByRole("status").count(), 0);
});

test("a pending remote probe refreshes the button without a project refresh", async (t) => {
  const { page, setRepositories } = await fixture(t);
  await page.getByRole("button", { name: "Close terminal pane" }).click();
  setRepositories([{ ...repositories[2], probe_state: "pending" }]);
  const loaded = page.waitForResponse((response) =>
    response.url().endsWith("/terminals/repositories"),
  );
  await page.getByRole("button", { name: "Refresh project", exact: true }).click();
  await loaded;
  setRepositories([]);
  await page.getByRole("button", { name: /^Terminal(: \d+ open)?$/ }).waitFor({ state: "hidden" });
});

test("session polling cannot discard the SSH exit reason before it arrives", async (t) => {
  const { page, removeSessions, dropLink } = await fixture(t);
  await page.getByRole("button", { name: "code /srv/project/code", exact: true }).click();
  await page.locator(".xterm-screen").waitFor();
  await page.waitForFunction(() => !document.querySelector(".terminal-connection"));
  removeSessions();
  await page.getByRole("button", { name: "Refresh project", exact: true }).click();
  await page.getByRole("status").filter({ hasText: "Session no longer running." }).waitFor();
  assert.equal(
    await page.getByRole("button", { name: "End code terminal", exact: true }).count(),
    0,
  );
  assert.equal(await page.getByRole("button", { name: "Reconnect", exact: true }).count(), 0);
  dropLink();
  await page
    .getByRole("status")
    .filter({ hasText: "SSH link dropped; terminal session ended." })
    .waitFor();
});

test("phone repository cards hold their full long path inside the card", async (t) => {
  const longPath = "/srv/research-projects/very-long-project-directory-name/checkouts/code";
  const { page, setRepositories } = await fixture(t);
  setRepositories(
    repositories.map((repository) => ({
      ...repository,
      path: `${longPath}/${repository.repository_id}`,
    })),
  );
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "Refresh terminals" }).click();
  await page.getByText(`${longPath}/code`, { exact: true }).waitFor();
  // A column rail with a capped height shrinks flex items down to their
  // min-height, so a wrapped path would spill out of the card's bottom edge.
  const spills = await page.locator(".terminal-repository").evaluateAll((cards) =>
    cards.flatMap((card) => {
      const box = card.getBoundingClientRect();
      return [...card.children]
        .filter((child) => {
          const inner = child.getBoundingClientRect();
          return inner.bottom > box.bottom + 0.5 || inner.right > box.right + 0.5;
        })
        .map((child) => `${card.textContent}: ${child.textContent}`);
    }),
  );
  assert.deepEqual(spills, []);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
});
