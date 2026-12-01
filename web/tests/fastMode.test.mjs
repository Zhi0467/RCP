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
after(() => server.close());
const { AgentConfigControls, profileRunConfig } = await server.ssrLoadModule(
  "/src/core/AgentConfigControls.tsx",
);
const { AgentTaskInspector } = await server.ssrLoadModule("/src/agents/AgentTaskInspector.tsx");
const { latestPersistedChatConfig } = await server.ssrLoadModule("/src/chat/chatWorkspace.ts");
const { taskRetryConfig, taskRetryRequestBody } =
  await server.ssrLoadModule("/src/taskRecovery.ts");

test("the picker renders Fast only when the selected or effective model supports it", () => {
  for (const [model, supported, shown] of [
    ["fast", true, true],
    ["standard", false, false],
    ["", true, true],
  ]) {
    const markup = renderToStaticMarkup(
      React.createElement(AgentConfigControls, {
        project: {
          provider_readiness: {},
          registry: [
            {
              provider: "test",
              models: [
                { id: model || "fast", label: "Model", reasoning: ["low"], fast: supported },
              ],
            },
          ],
        },
        value: { provider: "test", model, reasoning: "low", fast: true, run_on: "local" },
        effectiveModel: "fast",
        onChange() {},
        compact: true,
      }),
    );
    assert.equal(markup.includes('type="checkbox"'), shown);
  }
});

test("turn details shows only a refused fast request and its reason", () => {
  for (const [fast, state, shown] of [
    [true, "off", true],
    [false, "off", false],
    [true, "on", false],
    [true, undefined, false],
  ]) {
    const task = {
      operation_id: "turn",
      kind: "project_chat",
      status: "completed",
      settled: true,
      request: { fast },
      agent_status: { fast_mode_state: state, fast_mode_disabled_reason: "extra_usage_disabled" },
      created_at: "2026-12-01T00:00:00Z",
    };
    const markup = renderToStaticMarkup(
      React.createElement(AgentTaskInspector, {
        task,
        tasks: [task],
        loading: false,
        actionBusy: false,
        onClose() {},
      }),
    );
    assert.equal(markup.includes('data-fast-mode="off"'), shown);
    assert.equal(markup.includes('data-fast-mode-reason="extra_usage_disabled"'), shown);
  }
});

test("profile, persisted pick and retry retain fast while old requests mean off", () => {
  const profile = { provider: "codex", model: "model", reasoning: "low", fast: true };
  assert.equal(profileRunConfig(profile, "local").fast, true);
  for (const fast of [undefined, false, true]) {
    const request = { ...profile, fast };
    const task = { kind: "project_chat", request, created_at: "2026-12-01T00:00:00Z" };
    assert.equal(
      latestPersistedChatConfig([], [task], { ...profile, run_on: "local" }).fast,
      fast ?? false,
    );
    const config = taskRetryConfig(task, {
      agent_profiles: { project_chat: profile },
      run_on: "local",
    });
    assert.equal(config.fast, fast ?? false);
    assert.equal(taskRetryRequestBody(task, config).fast, fast ?? false);
  }
});

test("a model without effort or fast controls leaves no empty picker group", () => {
  for (const fast of [false, true]) {
    const markup = renderToStaticMarkup(
      React.createElement(AgentConfigControls, {
        project: {
          provider_readiness: {},
          registry: [
            { provider: "test", models: [{ id: "model", label: "Model", reasoning: [], fast }] },
          ],
        },
        value: { provider: "test", model: "model", reasoning: "", fast: false, run_on: "local" },
        onChange() {},
        compact: true,
      }),
    );
    assert.equal(markup.includes('class="agent-config-effort"'), fast);
    assert.equal(markup.includes('type="checkbox"'), fast);
  }
});
