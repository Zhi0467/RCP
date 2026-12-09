import assert from "node:assert/strict";
import { after, test } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const server = await createServer({
  root: new URL("..", import.meta.url).pathname,
  configFile: false,
  logLevel: "silent",
  server: { middlewareMode: true, hmr: false },
  optimizeDeps: { noDiscovery: true },
});
const { AgentStatusStrip, ProviderLimitsSection } = await server.ssrLoadModule(
  "/src/chat/AgentStatusStrip.tsx",
);

after(() => server.close());

function reading(weekUsed) {
  return {
    provider_label: "Codex",
    observed_at: "2026-12-05T10:00:00Z",
    windows: [
      { label: "5-hour", used: 0.42, resets_at: "2026-12-05T14:10:00Z" },
      { label: "Week", used: weekUsed, resets_at: "2026-12-08T09:00:00Z" },
    ],
  };
}

function strip(limits, contextTokens = 161_000) {
  const task = {
    operation_id: "turn",
    active: true,
    finished: false,
    runtime_id: "",
    runtime_label: "",
    parent_operation_id: null,
    native_session_id: null,
    request: { provider: "codex", model: null },
    agent_status: {
      context_tokens: contextTokens,
      context_window: 400_000,
      autocompact_tokens: null,
      compacting: false,
      compactions: [],
      subagents: [],
      messages: [],
    },
    provider_limits: limits,
  };
  return renderToStaticMarkup(React.createElement(AgentStatusStrip, { tasks: [task] }));
}

test("the context chip shows whatever is known, and shows with nothing known", () => {
  for (const html of [strip(reading(0.71), null), strip(null, null)])
    assert.match(html, /agent-status-chip context/);
  assert.match(
    renderToStaticMarkup(React.createElement(AgentStatusStrip, { tasks: [] })),
    /agent-status-chip context/,
  );
});

test("the context chip stays as it is until a window passes 90%", () => {
  for (const html of [strip(null), strip(reading(0.71))]) {
    assert.doesNotMatch(html, /data-near-limit/);
    assert.doesNotMatch(html, /title=/);
  }
  const near = strip(reading(0.94));
  assert.match(near, /data-near-limit="true"/);
  assert.match(near, /title="[^"]+"/);
});

test("the limits section has one row per window with its bar, percent and reset", () => {
  const html = renderToStaticMarkup(
    React.createElement(ProviderLimitsSection, { reading: reading(0.94) }),
  );
  const rows = html.match(/<div[^>]*>.*?<\/div>/g);
  assert.equal(rows.length, 2);
  assert.match(rows[0], /width:42%/);
  assert.match(rows[0], />42%/);
  assert.doesNotMatch(rows[0], /data-near-limit/);
  assert.match(rows[1], /data-near-limit="true"/);
  assert.match(rows[1], />94%/);
  const unknownReset = renderToStaticMarkup(
    React.createElement(ProviderLimitsSection, {
      reading: { ...reading(0.5), windows: [{ label: "Gemini", used: 0.5, resets_at: null }] },
    }),
  );
  assert.equal(unknownReset.match(/<dd/g).length, 2);
});

test("a reset on another day names that day, even within 24 hours", async () => {
  const { formatLimitReset } = await server.ssrLoadModule("/src/chat/agentStatusModel.ts");
  const now = new Date(2026, 11, 8, 20, 30).getTime();
  const tomorrow = new Date(2026, 11, 9, 19, 0);
  const later = new Date(2026, 11, 8, 23, 0);
  const weekday = tomorrow.toLocaleDateString([], { weekday: "short" });
  assert.ok(formatLimitReset(tomorrow.toISOString(), now).startsWith(weekday));
  assert.ok(!formatLimitReset(later.toISOString(), now).includes(weekday));
  assert.notEqual(
    formatLimitReset(new Date(2026, 11, 15, 19, 0).toISOString(), now),
    formatLimitReset(new Date(2026, 11, 8, 19, 0).toISOString(), now),
  );
});
