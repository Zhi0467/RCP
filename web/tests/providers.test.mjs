import assert from "node:assert/strict";
import test from "node:test";

import {
  firstModel,
  modelChange,
  modelOptions,
  modelsFor,
  providerChange,
  providerOptions,
  reasoningFor,
  reasoningOptions,
  supportedConfig,
} from "../src/projects/providers.ts";

/** Shaped like a real `codex debug models` probe: efforts differ per model. */
const CODEX = {
  provider: "codex",
  label: "Codex",
  installed: true,
  authenticated: true,
  models: [
    {
      id: "gpt-5.6-sol",
      label: "GPT-5.6-Sol",
      reasoning: ["low", "high", "ultra"],
      default_reasoning: "low",
    },
    { id: "gpt-5.5", label: "GPT-5.5", reasoning: ["low", "high"], default_reasoning: "medium" },
  ],
};
const CLAUDE = {
  provider: "claude",
  label: "Claude",
  installed: true,
  authenticated: true,
  models: [
    { id: "opus", label: "Opus", reasoning: ["low", "medium", "max"], default_reasoning: "medium" },
  ],
};

test("every provider the backend probed is offered, under its own label", () => {
  const options = providerOptions([CODEX, CLAUDE], "codex");
  assert.deepEqual(options, [
    { id: "codex", label: "Codex" },
    { id: "claude", label: "Claude" },
  ]);
});

test("reasoning narrows to the selected model rather than the provider", () => {
  assert.deepEqual(reasoningFor(CODEX.models, "gpt-5.6-sol"), ["low", "high", "ultra"]);
  assert.deepEqual(reasoningFor(CODEX.models, "gpt-5.5"), ["low", "high"]);
});

test("an unknown model offers every effort any of the provider's models accepts", () => {
  assert.deepEqual(reasoningFor(CODEX.models, ""), ["low", "high", "ultra"]);
});

test("moving to a model that rejects the current effort falls back to an accepted one", () => {
  // `ultra` is real on sol and absent on 5.5; carrying it over would be
  // rejected at the API, which is the bug this whole path exists to prevent.
  // 5.5 advertises `medium` as its default without listing it, so the default is
  // not trusted either: the first effort the model does list is used.
  assert.deepEqual(modelChange(CODEX.models, "gpt-5.5", "ultra"), {
    model: "gpt-5.5",
    reasoning: "low",
  });
  // A default the model does list is preferred over the first listed effort.
  assert.deepEqual(modelChange(CLAUDE.models, "opus", "ultra"), {
    model: "opus",
    reasoning: "medium",
  });
});

test("a model that takes no effort drops the current one", () => {
  const models = [{ id: "no-effort-model", label: "No-effort model", reasoning: [] }];
  assert.deepEqual(modelChange(models, "no-effort-model", "medium"), {
    model: "no-effort-model",
    reasoning: "",
  });
  assert.deepEqual(reasoningOptions(models, "no-effort-model", ""), []);
});

test("a chat on a provider RCP removed continues on the project default", () => {
  const readiness = { base: { codex: {}, claude: {} } };
  const fallback = { provider: "codex", model: "", reasoning: "high", fast: false, run_on: "base" };
  const removed = { ...fallback, provider: "opencode", model: "opencode/big-pickle" };
  const supported = { ...fallback, provider: "claude", model: "opus" };
  assert.deepEqual(supportedConfig(readiness, removed, fallback), fallback);
  assert.deepEqual(supportedConfig(readiness, supported, fallback), supported);
  assert.deepEqual(supportedConfig({}, removed, fallback), removed);
});

/** Shaped like a real `agy models` probe: each model id already names its effort. */
const AGY_MODELS = [
  { id: "gemini-3.8-flash-high", label: "Gemini 3.8 Flash (High)", reasoning: [] },
  { id: "gemini-3.8-flash-low", label: "Gemini 3.8 Flash (Low)", reasoning: [] },
];

test("a catalog whose models take no effort offers no effort, even a saved one", () => {
  assert.deepEqual(reasoningOptions(AGY_MODELS, "gemini-3.8-flash-low", "medium"), []);
  assert.deepEqual(reasoningOptions(AGY_MODELS, "", "medium"), []);
  assert.deepEqual(modelChange(AGY_MODELS, "", "medium"), { model: "", reasoning: "" });
  assert.deepEqual(providerChange(AGY_MODELS, "agy", "high"), {
    provider: "agy",
    model: "gemini-3.8-flash-high",
    reasoning: "",
  });
});

test("an unlisted model keeps its saved effort", () => {
  assert.deepEqual(reasoningOptions(AGY_MODELS, "gemini-next-preview", "medium"), [
    { id: "medium", label: "medium" },
  ]);
  assert.deepEqual(modelChange(AGY_MODELS, "gemini-next-preview", "medium"), {
    model: "gemini-next-preview",
  });
});

test("an effort the new model still accepts is left alone", () => {
  assert.deepEqual(modelChange(CODEX.models, "gpt-5.5", "high"), { model: "gpt-5.5" });
});

test("a saved value the provider no longer offers stays selectable", () => {
  // An unreachable CLI reports no models at all. Silently dropping the saved
  // model would rewrite the manifest choice the human made.
  assert.deepEqual(modelOptions([], "gpt-5.4"), [{ id: "gpt-5.4", label: "gpt-5.4" }]);
  assert.deepEqual(reasoningOptions(CODEX.models, "gpt-5.5", "minimal").at(-1), {
    id: "minimal",
    label: "minimal",
  });
});

test("only catalogued models are offered; there is no provider-default entry", () => {
  assert.deepEqual(modelOptions(CLAUDE.models, ""), [{ id: "opus", label: "Opus" }]);
  assert.deepEqual(modelOptions(CODEX.models, ""), [
    { id: "gpt-5.6-sol", label: "GPT-5.6-Sol" },
    { id: "gpt-5.5", label: "GPT-5.5" },
  ]);
});

test("the catalog head is what a provider switch selects; nothing is invented without one", () => {
  assert.equal(firstModel(CODEX.models), "gpt-5.6-sol");
  assert.equal(firstModel([]), "");
});

test("an unknown provider contributes no models instead of throwing", () => {
  assert.deepEqual(modelsFor([CODEX, CLAUDE], "gemini"), []);
  assert.deepEqual(modelsFor([CODEX, CLAUDE], "claude"), CLAUDE.models);
});

test("switching provider picks that provider's first catalogued model", () => {
  // Offering `gpt-5.5` under Claude would be a value Claude rejects; the model
  // choice belongs to the provider, so it becomes Claude's first model.
  // `max` is shared, so only the model changes.
  assert.deepEqual(providerChange(CLAUDE.models, "claude", "max"), {
    provider: "claude",
    model: "opus",
  });
});

test("an effort the new model does not accept falls back to that model's default", () => {
  assert.deepEqual(providerChange(CLAUDE.models, "claude", "ultra"), {
    provider: "claude",
    model: "opus",
    reasoning: "medium",
  });
});

test("switching to a provider with no known catalog leaves the model empty", () => {
  assert.deepEqual(providerChange([], "gemini", "high"), { provider: "gemini", model: "" });
});

test("a fast pick survives supported model changes and clears for unsupported models", () => {
  const models = [
    { id: "fast", label: "Fast", reasoning: ["low"], fast: true },
    { id: "standard", label: "Standard", reasoning: ["low"] },
  ];
  assert.equal(modelChange(models, "fast", "low", true).fast, true);
  assert.equal(modelChange(models, "standard", "low", true).fast, false);
  assert.equal(modelChange(models, "unknown", "low", true).fast, false);
  assert.equal(providerChange(models, "other", "low", true).fast, true);
  assert.equal(providerChange([], "other", "low", true).fast, false);
});
