import type { AgentRunConfig, ModelChoice, ProviderReadiness } from "../core/types";
import type { ProjectLoginNotice, ProviderLoginState } from "../core/types";
import { sameLogin } from "./providerLoginsModel.ts";

/**
 * Turning the backend provider registry into select options.
 *
 * The frontend knows no provider facts of its own. Ids, labels, models, and
 * reasoning efforts all arrive from `src/rcp/providers/` by way of a
 * readiness probe, so adding a provider there is enough to make it appear here.
 */

export interface Option {
  id: string;
  label: string;
}

/**
 * Keep a saved value selectable even when the provider no longer offers it —
 * the CLI is unreachable, the model was retired, the manifest predates the
 * catalog. Dropping it would silently rewrite what the human saved.
 */
export function withSaved(options: Option[], saved: string): Option[] {
  if (!saved || options.some((option) => option.id === saved)) return options;
  return [...options, { id: saved, label: saved }];
}

export function providerOptions(
  providers: Pick<ProviderReadiness, "provider" | "label">[],
  saved: string,
): Option[] {
  return withSaved(
    providers.map((item) => ({ id: item.provider, label: item.label || item.provider })),
    saved,
  );
}

/**
 * The agent a next turn starts on. A machine's readiness lists every provider RCP
 * supports, so one missing from it was removed from RCP, and its chats and runs
 * continue on `fallback`.
 */
export function supportedConfig(
  readiness: Record<string, Record<string, unknown>>,
  config: AgentRunConfig,
  fallback: AgentRunConfig,
): AgentRunConfig {
  const supported = Object.keys(readiness[config.run_on] ?? {});
  return supported.length > 0 && !supported.includes(config.provider) ? fallback : config;
}

export function readinessFor(
  providers: ProviderReadiness[],
  provider: string,
): ProviderReadiness | undefined {
  return providers.find((item) => item.provider === provider);
}

export function modelsFor(providers: ProviderReadiness[], provider: string): ModelChoice[] {
  return readinessFor(providers, provider)?.models ?? [];
}

/**
 * Runtimes the provider offers. Unlike a model, a runtime has no "provider
 * default" entry: the backend resolves an omitted value to a concrete name
 * before any surface sees it, so every option here is a real runtime.
 */
export function runtimeOptions(readiness: ProviderReadiness | undefined, saved: string): Option[] {
  return withSaved(
    (readiness?.runtimes ?? []).map(({ id, label }) => ({ id, label })),
    saved,
  );
}

/**
 * Only catalogued models are offered; there is no "provider default" entry. An
 * empty saved value is shown, and run, as the head of the catalog.
 */
export function modelOptions(models: ModelChoice[], saved: string): Option[] {
  return withSaved(
    models.map(({ id, label }) => ({ id, label })),
    saved,
  );
}

/** The model the backend runs for an empty saved value: the first one vendored. */
export function firstModel(models: ModelChoice[]): string {
  return models[0]?.id ?? "";
}

/** Efforts the chosen model accepts; every known effort when the model is unknown. */
export function reasoningFor(models: ModelChoice[], model: string): string[] {
  const chosen = models.find((item) => item.id === model);
  if (chosen) return chosen.reasoning;
  return [...new Set(models.flatMap((item) => item.reasoning))];
}

/**
 * Whether the catalog says this model runs without an effort, so none is offered
 * or kept: a listed model with no efforts, or the provider default when no
 * listed model takes one. An unlisted model keeps its saved effort.
 */
export function takesNoEffort(models: ModelChoice[], model: string): boolean {
  if (model === "") {
    return models.length > 0 && models.every((item) => item.reasoning.length === 0);
  }
  const chosen = models.find((item) => item.id === model);
  return chosen !== undefined && chosen.reasoning.length === 0;
}

export function reasoningOptions(models: ModelChoice[], model: string, saved: string): Option[] {
  if (takesNoEffort(models, model)) return [];
  return withSaved(
    reasoningFor(models, model).map((id) => ({ id, label: id })),
    saved,
  );
}

/**
 * Move to a provider, dropping the model with it. A model id belongs to one
 * provider — carrying `gpt-5.5` over to Claude would offer a value Claude
 * rejects — so the choice becomes the new provider's first catalogued model.
 * The effort survives when that model accepts it, which the common
 * `low`..`xhigh` levels do.
 */
export function providerChange(
  models: ModelChoice[],
  provider: string,
  reasoning: string,
  fast?: boolean,
): { provider: string; model: string; reasoning?: string; fast?: boolean } {
  return { provider, ...modelChange(models, firstModel(models), reasoning, fast) };
}

/**
 * Move to a model, keeping the current effort only if the new model accepts it.
 * Codex's efforts differ per model — `gpt-5.6-sol` takes `ultra` and `gpt-5.5`
 * does not — so an unchecked carry-over would be rejected at the API.
 */
export function modelChange(
  models: ModelChoice[],
  model: string,
  reasoning: string,
  fast?: boolean,
): { model: string; reasoning?: string; fast?: boolean } {
  const pick = {
    model,
    ...(fast === undefined
      ? {}
      : { fast: fast && Boolean(models.find((item) => item.id === model)?.fast) }),
  };
  if (takesNoEffort(models, model)) return { ...pick, reasoning: "" };
  const accepted = reasoningFor(models, model);
  if (accepted.length === 0 || accepted.includes(reasoning)) return pick;
  // The catalog's default is trusted only when the model's own list contains it.
  const fallback = models.find((item) => item.id === model)?.default_reasoning ?? "";
  return { ...pick, reasoning: accepted.includes(fallback) ? fallback : accepted[0] };
}

/**
 * Overlay the live account states on the project's own account list. The
 * project snapshot says which logins this project uses; the live list says
 * what each is now, matched by provider, machine and login. Nothing outside the
 * project's logins is shown.
 */
export function mergeProviderLogins(
  projectLogins: ProjectLoginNotice[],
  live: ProviderLoginState[] | null,
): ProjectLoginNotice[] {
  if (!live) return projectLogins;
  // A missing own sign-in has no id yet; once added, it is the owner's own row.
  const added = (entry: ProjectLoginNotice) =>
    entry.login_id === null
      ? live.find(
          (state) =>
            state.provider === entry.provider &&
            state.machine_id === entry.machine_id &&
            state.kind === "own" &&
            state.owner_user_id === entry.owner_user_id,
        )
      : undefined;
  return projectLogins.map(
    (entry) => live.find((state) => sameLogin(state, entry)) ?? added(entry) ?? entry,
  );
}
