import assert from "node:assert/strict";
import test from "node:test";
import { MACHINE, everyState, loginRow, settingsFor } from "./fixtures/signInRows.mjs";

const model = await import("../src/projects/providerLoginsModel.ts");

test("a card shows the first state that applies: draining, signing in, signed out, limited, ready", () => {
  const all = {
    draining_since: "t",
    sign_in: { state: "pending" },
    state: "signed_out",
    limited_at: "t",
  };
  const order = [];
  let row = all;
  for (const drop of ["draining_since", "sign_in", "state", "limited_at", null]) {
    order.push(model.cardState(row));
    if (drop === "state") row = { ...row, state: "signed_in" };
    else if (drop) row = { ...row, [drop]: null };
  }
  assert.deepEqual(order, ["draining", "signing_in", "signed_out", "limited", "ready"]);
  assert.equal(
    model.cardState({ ...all, draining_since: null, sign_in: { state: "failed" } }),
    "signed_out",
  );
});

test("rows split by machine into the viewer's own, shared with the machine sign-in first, and members", () => {
  const rows = [...everyState, loginRow({ machine_id: "m-other", login_id: "elsewhere" })];
  const [claude, codex, unmanaged] = model.signInsForMachine(rows, MACHINE, "u-me");
  assert.equal(claude.own.login_id, "own-me");
  assert.deepEqual(
    claude.shared.map((row) => row.login_id),
    ["", "ana", "bo", "cy"],
  );
  assert.deepEqual(
    claude.members.map((row) => row.login_id),
    ["own-dee"],
  );
  assert.deepEqual(model.membersSignedIn(claude.members, 4), { signedIn: 1, of: 4 });
  assert.equal(codex.own, null);
  assert.equal(unmanaged.managed, false);
});

test("API sends login ids, add and remove bodies, and the setting through their routes", async () => {
  const api = await import("../src/core/api.ts");
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push([url, options.method ?? "GET", options.body ? JSON.parse(options.body) : null]);
    return new Response(JSON.stringify({}), { status: 200 });
  };
  try {
    await api.addProviderLogin("codex", MACHINE, "shared");
    await api.addProviderLogin("claude", "", "own");
    await api.removeProviderLogin("codex", MACHINE, "ana");
    await api.saveProviderLoginSetting("claude", MACHINE, "shared_then_own");
    await api.loadProviderLoginSettings();
    await api.startProviderSignIn("codex", MACHINE, "ana");
    await api.providerSignInStatus("codex", "attempt-1");
    await api.cancelProviderSignIn("codex", "attempt-1");
    await api.submitProviderSignInCode("agy", "attempt/2", "private-code");
    await api.saveProviderToken("claude", MACHINE, "own-me", "private-value");
    await api.verifyProviderLogin("claude", MACHINE, "");
    await api.signOutProvider("claude", MACHINE, "own-me");
    assert.deepEqual(calls, [
      ["/api/providers/codex/logins/add", "POST", { machine_id: MACHINE, kind: "shared" }],
      ["/api/providers/claude/logins/add", "POST", { machine_id: "", kind: "own" }],
      ["/api/providers/codex/logins/remove", "POST", { machine_id: MACHINE, login_id: "ana" }],
      [
        "/api/providers/claude/logins/setting",
        "PUT",
        { machine_id: MACHINE, setting: "shared_then_own" },
      ],
      ["/api/providers/logins/settings", "GET", null],
      ["/api/providers/codex/logins/sign-in", "POST", { machine_id: MACHINE, login_id: "ana" }],
      ["/api/providers/codex/logins/sign-in/attempt-1", "GET", null],
      ["/api/providers/codex/logins/sign-in/attempt-1/cancel", "POST", null],
      ["/api/providers/agy/logins/sign-in/attempt%2F2/code", "POST", { code: "private-code" }],
      [
        "/api/providers/claude/logins/token",
        "POST",
        { machine_id: MACHINE, login_id: "own-me", token: "private-value" },
      ],
      ["/api/providers/claude/logins/verify", "POST", { machine_id: MACHINE, login_id: "" }],
      [
        "/api/providers/claude/logins/sign-out",
        "POST",
        { machine_id: MACHINE, login_id: "own-me" },
      ],
    ]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("live login states replace project rows matched by provider, machine and login", async () => {
  const { mergeProviderLogins } = await import("../src/projects/providers.ts");
  const project = [
    loginRow({ state: "signed_out" }),
    loginRow({ login_id: "ana", state: "signed_out" }),
    loginRow({ login_id: null, kind: "own", owner_user_id: "me", state: "signed_out" }),
  ];
  const live = [
    loginRow({ login_id: "ana", state: "signed_in", generation: 4 }),
    loginRow({ login_id: "mine", kind: "own", owner_user_id: "me", state: "signed_in" }),
  ];
  assert.deepEqual(
    mergeProviderLogins(project, live).map((row) => [row.login_id, row.state]),
    [
      ["", "signed_out"],
      ["ana", "signed_in"],
      ["mine", "signed_in"],
    ],
  );
});

async function ssr(run) {
  const { createServer } = await import("vite");
  const React = (await import("react")).default;
  const { renderToStaticMarkup } = await import("react-dom/server");
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    configFile: false,
    logLevel: "silent",
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true },
  });
  try {
    const modules = {
      ...(await server.ssrLoadModule("/src/projects/ProviderLogins.tsx")),
      ...(await server.ssrLoadModule("/src/projects/ProviderLoginNotice.tsx")),
    };
    await run({ React, render: (element) => renderToStaticMarkup(element), ...modules });
  } finally {
    await server.close();
  }
}

const count = (html, pattern) => (html.match(pattern) ?? []).length;

test("Sign-ins fold draws trays per setting, unmanaged rules, and device-code privacy", () =>
  ssr(({ React, render, SignInsFold }) => {
    const fold = (rows, settings, viewerUserId = "u-me") =>
      render(
        React.createElement(SignInsFold, {
          machineName: "gpu-1",
          machineId: MACHINE,
          viewerUserId,
          writesDisabled: false,
          data: {
            rows,
            settings,
            error: null,
            refresh: async () => {},
            saveSetting: async () => {},
          },
        }),
      );
    const panels = (html) =>
      Object.fromEntries(
        html
          .split('data-sign-ins-provider="')
          .slice(1)
          .map((part) => [part.slice(0, part.indexOf('"')), part]),
      );
    const team = fold(everyState, settingsFor());
    const { claude, codex, unmanaged } = panels(team);

    // Personal sign-ins come first for Claude, with every card state present.
    assert.deepEqual(
      [...claude.matchAll(/data-tray="(\w+)"/g)].map((match) => match[1]),
      ["own", "shared"],
    );
    assert.match(claude, />Shared sign-in</);
    assert.match(claude, /class="sign-in-name"[^>]*>Abe</);
    assert.doesNotMatch(claude, /class="sign-in-name"[^>]*>Ana</);
    assert.deepEqual(
      [...claude.matchAll(/data-card-state="(\w+)"/g)].map((match) => match[1]),
      ["ready", "ready", "limited", "signed_out", "draining", "ready"],
    );
    assert.equal(count(claude, /data-sign-in-add="shared"/g), 1);
    assert.equal(count(claude, /data-sign-in-add="own"/g), 0);
    assert.equal(count(claude, /sign-ins-members"/g), 1);

    // Shared is first for Codex.
    assert.deepEqual(
      [...codex.matchAll(/data-tray="(\w+)"/g)].map((match) => match[1]),
      ["shared", "own"],
    );
    for (const managed of [claude, codex]) {
      assert.match(managed, /title="Only you can use these sign-ins\.">Personal sign-ins</);
      assert.equal(count(managed, /data-sign-ins-swap=/g), 1);
      assert.doesNotMatch(managed, /role="switch"|data-sign-ins-swap=""[^>]*disabled/);
    }
    // The personal tray offers an add slot when the viewer has no Codex login.
    assert.equal(count(codex, /data-sign-in-add="own"/g), 1);

    // Device codes reach only the member who started the sign-in.
    assert.equal(count(team, /ABCD-1234/g), 1);
    assert.equal(count(team, /data-sign-in-action="cancel"/g), 2);
    const otherViewer = fold(everyState, settingsFor(), "u-eve");
    assert.equal(count(otherViewer, /ABCD-1234|example\.invalid/g), 0);
    assert.equal(count(otherViewer, /data-sign-in-action="cancel"/g), 2);

    // An unmanaged CLI: its machine card only, no switch, add or ⋯.
    assert.equal(count(unmanaged, /data-card-state=/g), 1);
    assert.equal(count(unmanaged, /data-tray|data-sign-in-add|sign-in-more/g), 0);

    // A space with no other members has no Members row; trays stay the same.
    const alone = fold(everyState, { ...settingsFor(), other_member_count: 0 });
    assert.equal(count(alone, /sign-ins-members/g), 0);
    assert.equal(count(alone, /data-tray="own"/g), 2);
  }));

test("a login notice offers one action, except on another member's own login", () =>
  ssr(({ React, render, ProviderLoginNotice }) => {
    const shared = loginRow({ state: "signed_out" });
    const html = render(
      React.createElement(ProviderLoginNotice, {
        viewerUserId: "u-me",
        onOpenSignIns() {},
        states: [
          // The same login twice is one row.
          shared,
          shared,
          loginRow({ state: "signed_out", kind: "own", login_id: "own-me", owner_user_id: "u-me" }),
          loginRow({
            state: "signed_out",
            kind: "own",
            login_id: "own-dee",
            owner_user_id: "u-dee",
            owner_display_name: "Dee",
          }),
          loginRow({ login_id: "ana" }),
        ],
      }),
    );
    assert.deepEqual(
      [...html.matchAll(/data-login-notice="([\w-]+)"/g)].map((match) => match[1]),
      ["open", "open", "other-member"],
    );
    assert.equal(count(html, /data-login-notice-action="open-sign-ins"/g), 2);
    assert.match(html, /aria-label="Dismiss"/);
    assert.match(html, /provider-login-notice-owner">Dee</);
    // A row is one line: no paragraphs.
    assert.equal(count(html, /<p[ >]/g), 0);
  }));

test("a dismissed sign-in notice stays hidden until that login signs out again", async () => {
  const stored = new Map();
  globalThis.localStorage = {
    getItem: (key) => stored.get(key) ?? null,
    setItem: (key, value) => stored.set(key, String(value)),
    removeItem: (key) => stored.delete(key),
    key: (index) => [...stored.keys()][index] ?? null,
    get length() {
      return stored.size;
    },
  };
  const { loginNoticeDismissKey: key } = model;
  const banners = "../src/ui/bannerDismissal.ts";
  const signOut = {
    provider: "claude",
    machine_id: "m-gpu",
    login_id: "",
    generation: 3,
    changed_at: "t1",
  };
  try {
    const first = await import(`${banners}?tab=1`);
    assert.equal(first.isBannerDismissed(key(signOut)), false);
    first.dismissBanner(key(signOut));
    // A new page load reads the device's record.
    const reloaded = await import(`${banners}?tab=2`);
    assert.equal(reloaded.isBannerDismissed(key(signOut)), true);
    // Another failure of the same sign-out moves only its time.
    assert.equal(reloaded.isBannerDismissed(key({ ...signOut, changed_at: "t2" })), true);
    assert.equal(reloaded.isBannerDismissed(key({ ...signOut, generation: 5 })), false);
    assert.equal(reloaded.isBannerDismissed(key({ ...signOut, machine_id: "" })), false);
    assert.equal(reloaded.isBannerDismissed(key({ ...signOut, login_id: "ana" })), false);
    // A cleared condition forgets only its own dismissals.
    reloaded.dismissBanner("compute-route:gpu:helper:timeout");
    reloaded.forgetBanners("compute-route:gpu:helper:");
    assert.equal(reloaded.isBannerDismissed("compute-route:gpu:helper:timeout"), false);
    assert.equal(reloaded.isBannerDismissed(key(signOut)), true);
    globalThis.localStorage = {
      getItem: () => {
        throw new Error("unavailable");
      },
      setItem: () => {
        throw new Error("unavailable");
      },
    };
    const blocked = key({ ...signOut, generation: 4 });
    assert.equal(reloaded.isBannerDismissed(blocked), false);
    reloaded.dismissBanner(blocked);
    assert.equal(reloaded.isBannerDismissed(blocked), true);
  } finally {
    delete globalThis.localStorage;
  }
});

test("paste-code input belongs only to the starter while a URL is awaiting a code", () => {
  const pending = {
    state: "pending",
    started_by: "u-me",
    awaiting_code: true,
    verification_url: "https://accounts.google.com/o/oauth2/auth?state=example",
  };
  assert.equal(model.showsPasteCode(pending, "u-me"), true);
  assert.equal(model.showsPasteCode(pending, "u-other"), false);
  assert.equal(model.showsPasteCode(pending, null), false);
  assert.equal(model.showsPasteCode(null, "u-me"), false);
  assert.equal(model.showsPasteCode({ ...pending, awaiting_code: false }, "u-me"), false);
  assert.equal(model.showsPasteCode({ ...pending, verification_url: null }, "u-me"), false);
  assert.equal(model.showsPasteCode({ ...pending, state: "failed" }, "u-me"), false);
});

test("paste-code form shows Google's link, protected input and cancel only to its starter", () =>
  ssr(({ React, render, SignInCard }) => {
    const url = "https://accounts.google.com/o/oauth2/auth?state=example";
    const row = loginRow({
      provider: "agy",
      label: "Antigravity",
      sign_in_methods: ["paste_code"],
      state: "signed_out",
      sign_in: {
        attempt_id: "agy-attempt",
        state: "pending",
        started_by: "u-me",
        awaiting_code: true,
        verification_url: url,
      },
    });
    const draw = (viewerUserId) =>
      render(
        React.createElement(SignInCard, {
          row,
          viewerUserId,
          writesDisabled: false,
          entering: false,
          onEntering() {},
          async onChanged() {},
        }),
      );
    const mine = draw("u-me");
    assert.match(mine, /<form class="sign-in-token sign-in-device"/);
    assert.match(mine, /title="https:\/\/accounts.google.com\/o\/oauth2\/auth\?state=example"/);
    assert.match(mine, /<a [^>]*aria-label="Open sign-in"/);
    assert.match(mine, /type="password"[^>]*aria-label="Antigravity code"/);
    assert.match(mine, /title="Submit code"/);
    assert.equal(count(mine, /data-sign-in-action="cancel"/g), 1);
    assert.doesNotMatch(draw("u-other"), /accounts.google.com|<form|type="password"/);
  }));

test("limited sign-ins show a reset clock only for a known estimate flag", () =>
  ssr(({ React, render, SignInCard }) => {
    for (const estimated of [false, true, undefined]) {
      const html = render(
        React.createElement(SignInCard, {
          row: loginRow({
            limited_at: "2026-11-27T11:00:00Z",
            limit_resets_at: "2026-11-27T16:10:00Z",
            limit_reset_estimated: estimated,
          }),
          viewerUserId: "u-me",
          writesDisabled: false,
          entering: false,
          onEntering() {},
          async onChanged() {},
        }),
      );
      const label = html.match(/class="sign-in-state"[^>]*>([^<]*)</)[1];
      assert.equal(/\d{2}:\d{2}/.test(label), estimated === false);
    }
  }));
