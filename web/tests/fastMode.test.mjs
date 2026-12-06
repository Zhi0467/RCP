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
const { AgentConfigChip, AgentConfigControls, profileRunConfig } = await server.ssrLoadModule(
  "/src/core/AgentConfigControls.tsx",
);
const { AgentTaskInspector } = await server.ssrLoadModule("/src/agents/AgentTaskInspector.tsx");
const { latestPersistedChatConfig } = await server.ssrLoadModule("/src/chat/chatWorkspace.ts");
const { taskRetryConfig, taskRetryRequestBody } =
  await server.ssrLoadModule("/src/taskRecovery.ts");

const { FastToggle, runnableConfig } = await server.ssrLoadModule("/src/chat/fastToggle.tsx");
const { useLaunchConfig } = await server.ssrLoadModule("/src/core/AgentConfigPicker.tsx");

const source = (fast) => ({
  provider_readiness: {},
  registry: [
    { provider: "test", models: [{ id: "fast", label: "Model", reasoning: ["low"], fast }] },
  ],
});

test("the menu offers the Fast switch only when the shown model supports it", () => {
  for (const [model, supported, offered] of [
    ["fast", true, true],
    ["fast", false, false],
    ["", true, true],
  ]) {
    const config = { provider: "test", model, reasoning: "low", fast: true, run_on: "local" };
    const markup = renderToStaticMarkup(
      React.createElement(FastToggle, {
        source: source(supported),
        config,
        effectiveModel: "fast",
        disabled: false,
        pick() {},
      }),
    );
    assert.equal(markup.includes('data-fast-mode="on"'), offered);
    assert.equal(markup.includes('type="checkbox"'), offered);
  }
});

test("a chat drops Fast only for a model its catalog says cannot take it", () => {
  for (const [supported, fast, sent] of [
    [true, true, true],
    [false, true, false],
    [true, false, false],
  ]) {
    const config = { provider: "test", model: "fast", reasoning: "low", fast, run_on: "local" };
    assert.equal(runnableConfig(source(supported), config, "").fast, sent);
  }
  const config = { provider: "test", model: "fast", reasoning: "low", fast: true, run_on: "local" };
  assert.equal(runnableConfig(null, config, "").fast, true);
  assert.equal(runnableConfig(source(true), { ...config, model: "" }, "").fast, true);
});

test("the agent chip shows a bolt only while fast is on, and the picker has no Fast field", () => {
  for (const fast of [false, true]) {
    const value = { provider: "test", model: "fast", reasoning: "low", fast, run_on: "local" };
    const chip = renderToStaticMarkup(
      React.createElement(AgentConfigChip, {
        project: source(true),
        value,
        open: false,
        label: "Chat agent",
        onToggle() {},
      }),
    );
    assert.equal(chip.includes('data-fast-mode="on"'), fast);
    const picker = renderToStaticMarkup(
      React.createElement(AgentConfigControls, {
        project: source(true),
        value,
        onChange() {},
        compact: true,
      }),
    );
    assert.equal(picker.includes('type="checkbox"'), false);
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

test("an episode launch chip and its retry never carry Fast", () => {
  const profile = { provider: "test", model: "fast", reasoning: "low", fast: true };
  const project = { ...source(true), run_on: "local" };
  for (const seed of [null, { ...profile, run_on: "local" }]) {
    function EpisodeChip() {
      const launch = useLaunchConfig(project, profile, seed);
      return React.createElement(AgentConfigChip, {
        project,
        value: launch.config,
        open: false,
        label: "Experiment agent",
        onToggle() {},
      });
    }
    const chip = renderToStaticMarkup(React.createElement(EpisodeChip));
    assert.equal(chip.includes('data-fast-mode="on"'), false);
  }
  const task = { kind: "node_chat", episode_id: "episode", request: { ...profile } };
  const body = taskRetryRequestBody(task, { ...profile, run_on: "local" });
  assert.equal("fast" in body, false);
});
