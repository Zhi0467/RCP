import {
  Check,
  ChevronDown,
  LoaderCircle,
  LockKeyhole,
  RefreshCw,
  TriangleAlert,
} from "lucide-react";
import { useState, type ReactNode, type Ref } from "react";
import {
  modelChange,
  modelOptions,
  providerChange,
  providerOptions,
  reasoningOptions,
  runtimeOptions,
  takesNoEffort,
} from "../projects/providers";
import type {
  AgentProfile,
  AgentRunConfig,
  ModelChoice,
  ProjectSnapshot,
  ProviderReadiness,
} from "./types";

/**
 * What a pick reads. `registry` is the backend's provider registry, when the source
 * carries it: every supported provider is offered, and readiness only annotates it.
 */
export type AgentConfigSource = Pick<ProjectSnapshot, "provider_readiness"> & {
  registry?: (Pick<ProviderReadiness, "provider" | "label"> & { models?: ModelChoice[] })[];
};

/** A provider's models: the probe's, else the registry's declared ones before any probe. */
export function providerModels(
  source: AgentConfigSource,
  runOn: string,
  provider: string,
): ModelChoice[] {
  const probed = source.provider_readiness[runOn]?.[provider]?.models ?? [];
  if (probed.length) return probed;
  return source.registry?.find((item) => item.provider === provider)?.models ?? [];
}

interface Props {
  project: AgentConfigSource;
  value: AgentRunConfig;
  onChange: (value: AgentRunConfig) => void;
  locked?: boolean;
  compact?: boolean;
  collapsible?: boolean;
  defaultCollapsed?: boolean;
  /** Re-probe the provider CLIs. Rendered as a control only where passed. */
  onRefreshReadiness?: () => Promise<void>;
  /** The active project's real request state; missing readiness alone is not a request. */
  readinessPending?: boolean;
  readinessError?: string | null;
  /**
   * `work_like_capable` for the profile being configured. A profile that never
   * launches a Work-like capability, such as the paper coach, is unaffected by
   * the Work readiness precondition and must not show its warning.
   */
  workLikeCapable?: boolean;
  /**
   * The profile runtime this configuration runs on. A run request cannot
   * override it, so a surface that only builds a request passes `locked` and
   * shows what the profile will use.
   */
  runtime?: {
    value: string;
    locked?: boolean;
    onChange?: (value: string) => void;
  };
  /**
   * The model the backend runs when `value.model` is empty, as the project
   * projection exports it for this surface. Shown selected, never written into
   * `value`: an unnamed profile stays unnamed and keeps following the catalog.
   */
  effectiveModel?: string;
  children?: ReactNode;
  /** The panel element, for a surface that dismisses it as a popover layer. */
  ref?: Ref<HTMLDivElement>;
}

/** A profile's pick, run on the project's base machine. */
export function profileRunConfig(profile: AgentProfile, baseMachine: string): AgentRunConfig {
  return {
    provider: profile.provider,
    model: profile.model,
    reasoning: profile.reasoning,
    fast: profile.fast ?? false,
    run_on: baseMachine,
  };
}

/**
 * The folded form of a launch picker: `provider · model · effort` as one chip
 * that opens the fields. Every launch surface shows the same chip, so what the
 * next run will use reads the same in chat, Experiment, and Auto-research.
 */
export function AgentConfigChip({
  project,
  value,
  effectiveModel = "",
  open,
  disabled = false,
  label,
  workLike = false,
  optionCount = 0,
  onToggle,
  ref,
}: {
  project: AgentConfigSource;
  value: AgentRunConfig;
  effectiveModel?: string;
  open: boolean;
  disabled?: boolean;
  label: string;
  /** The launch needs a Work-like capability, so its probe counts too. */
  workLike?: boolean;
  /** Launch options switched on inside the picker, counted so a grant stays visible. */
  optionCount?: number;
  onToggle: () => void;
  ref?: Ref<HTMLButtonElement>;
}) {
  const readiness = project.provider_readiness[value.run_on]?.[value.provider];
  const providerName =
    readiness?.label ||
    project.registry?.find((item) => item.provider === value.provider)?.label ||
    value.provider;
  const shownModel = value.model || effectiveModel;
  const models = providerModels(project, value.run_on, value.provider);
  const effort = takesNoEffort(models, shownModel) ? "" : value.reasoning;
  const notReady =
    readiness !== undefined && !launchProviderReady(project, value, workLike)
      ? readiness.reason ||
        (workLike && readiness.work_like_reason) ||
        `${providerName} is not ready`
      : undefined;
  return (
    <button
      ref={ref}
      className="agent-provider-label agent-config-chip"
      type="button"
      aria-busy={readiness === undefined}
      aria-expanded={open}
      aria-label={`${label}: ${providerName}`}
      title={notReady}
      disabled={disabled}
      onClick={onToggle}
    >
      <span className="agent-config-chip-text">
        {[providerName, shownModel, effort].filter(Boolean).join(" · ")}
      </span>
      {optionCount ? <strong className="agent-config-chip-count">{optionCount}</strong> : null}
      {readiness === undefined ? (
        <LoaderCircle className="spin" size={12} aria-label="Checking provider" />
      ) : notReady ? (
        <TriangleAlert size={12} aria-label={notReady} />
      ) : (
        <ChevronDown size={12} aria-hidden="true" />
      )}
    </button>
  );
}

/** Whether a launch may go to this provider: unknown readiness is still being
 *  probed and does not block, a probe that found it missing or signed out does.
 *  A Work-like launch also needs the Work probe, read as the full picker reads it. */
export function launchProviderReady(
  project: AgentConfigSource,
  value: AgentRunConfig,
  workLike = false,
  continued = false,
): boolean {
  const readiness = project.provider_readiness[value.run_on]?.[value.provider];
  if (readiness === undefined) return true;
  // `authenticated` is the viewer's login for a new turn. A continued session keeps
  // the login the server bound it to, and the server refuses it if that is unusable.
  if (!readiness.installed || (!continued && !readiness.authenticated)) return false;
  return !workLike || (readiness.work_like_available !== false && !readiness.work_like_reason);
}

export async function settleReadinessRefresh(refresh: () => Promise<void>): Promise<void> {
  try {
    await refresh();
  } catch {
    // App owns the visible readiness error; this click must not reject unhandled.
  }
}

export function AgentConfigControls({
  project,
  value,
  onChange,
  locked = false,
  compact = false,
  collapsible = false,
  defaultCollapsed = false,
  onRefreshReadiness,
  readinessPending = false,
  readinessError = null,
  workLikeCapable = true,
  runtime,
  effectiveModel = "",
  children,
  ref,
}: Props) {
  const [expanded, setExpanded] = useState(!defaultCollapsed);
  const [reprobing, setReprobing] = useState(false);
  const onMachine = project.provider_readiness[value.run_on] ?? {};
  const readiness = onMachine[value.provider];
  // Work-like launches need more than an authenticated CLI, but only where this
  // profile can launch one. `reason` also carries benign notes, such as a
  // discovered path, so the badge reads the backend's own decisions rather than
  // treating any prose as a fault.
  const workBlocked =
    workLikeCapable &&
    (readiness?.work_like_available === false || Boolean(readiness?.work_like_reason));
  const workReason = workBlocked ? readiness?.work_like_reason : null;
  const readinessMessage =
    readiness === undefined
      ? readinessPending
        ? `Checking ${value.provider}…`
        : readinessError || `${value.provider} status is unavailable. Re-check it.`
      : workReason ||
        (readiness.authenticated
          ? `${readiness.version || value.provider} ready`
          : readiness.reason || `${value.provider} is not ready`);
  // A ready or pending provider is a mark with its sentence on hover; a fault stays written.
  const readinessQuiet =
    readiness === undefined ? readinessPending : readiness.authenticated && !workBlocked;
  const update = (patch: Partial<AgentRunConfig>) => onChange({ ...value, ...patch });
  const className = compact ? "agent-config compact" : "agent-config";
  const providerName = readiness?.label || value.provider;

  // Everything offered below comes from the backend registry's probe of this
  // machine: which providers exist, what they are called, which models they
  // accept, and which reasoning efforts each of those models accepts.
  const models = providerModels(project, value.run_on, value.provider);
  const providers = providerOptions(project.registry ?? Object.values(onMachine), value.provider);
  // What the select shows is what runs: the chosen model, else the backend's
  // exported effective model. An empty value with no known head shows blank.
  const shownModel = value.model || effectiveModel;
  const supportsFast = models.find((model) => model.id === shownModel)?.fast ?? false;
  const modelChoices = modelOptions(models, shownModel);
  const reasoningChoices = reasoningOptions(models, shownModel, value.reasoning);
  const runtimeChoices = runtimeOptions(readiness, runtime?.value ?? "");

  const contents = (
    <>
      <div className="agent-config-fields">
        <label>
          <span>Provider</span>
          <select
            value={value.provider}
            disabled={locked}
            onChange={(event) => {
              const next = onMachine[event.target.value];
              update(
                providerChange(
                  providerModels(project, value.run_on, event.target.value),
                  event.target.value,
                  value.reasoning,
                  value.fast ?? false,
                ),
              );
              // The runtime belongs to the provider, so it moves with it. Only
              // this machine's readiness can name the new provider's default,
              // and the list above cannot offer a provider without it.
              if (next) runtime?.onChange?.(next.default_runtime);
            }}
          >
            {providers.map(({ id, label }) => (
              <option value={id} key={id}>
                {label}
              </option>
            ))}
          </select>
        </label>
        {runtime && (
          <label className={runtime.locked ? "agent-runtime-fixed" : undefined}>
            <span>
              Runtime {runtime.locked ? <LockKeyhole size={12} aria-hidden="true" /> : null}
            </span>
            <select
              value={runtime.value}
              // One choice is not a choice, and a request cannot override the
              // profile's runtime. Both read as the locked control they are.
              disabled={locked || runtime.locked || runtimeChoices.length < 2}
              onChange={(event) => runtime.onChange?.(event.target.value)}
            >
              {runtimeChoices.map(({ id, label }) => (
                <option value={id} key={id}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        )}
        <label>
          <span>Model</span>
          <select
            value={shownModel}
            disabled={locked}
            onChange={(event) =>
              update(modelChange(models, event.target.value, value.reasoning, value.fast ?? false))
            }
          >
            {!shownModel && <option value="" disabled />}
            {modelChoices.map(({ id, label }) => (
              <option value={id} key={id}>
                {label}
              </option>
            ))}
          </select>
        </label>
        {(reasoningChoices.length > 0 || supportsFast) && (
          <div className="agent-config-effort">
            {reasoningChoices.length > 0 && (
              <label>
                <span>Reasoning</span>
                <select
                  value={value.reasoning}
                  disabled={locked}
                  onChange={(event) => update({ reasoning: event.target.value })}
                >
                  {reasoningChoices.map(({ id, label }) => (
                    <option value={id} key={id}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {supportsFast && (
              <label className="agent-fast-mode">
                <input
                  type="checkbox"
                  checked={value.fast ?? false}
                  disabled={locked}
                  onChange={(event) => update({ fast: event.target.checked })}
                />
                <span>Fast</span>
              </label>
            )}
          </div>
        )}
      </div>
      {!compact && (
        <>
          <div
            className={
              readiness === undefined
                ? readinessPending
                  ? "agent-readiness pending"
                  : "agent-readiness warning"
                : readiness.authenticated && !workBlocked
                  ? "agent-readiness ready"
                  : "agent-readiness warning"
            }
            title={readinessQuiet ? readinessMessage : undefined}
          >
            {readiness === undefined ? (
              readinessPending ? (
                <LoaderCircle className="spin" size={14} />
              ) : (
                <TriangleAlert size={14} />
              )
            ) : readiness.authenticated && !workBlocked ? (
              <Check size={14} />
            ) : (
              <TriangleAlert size={14} />
            )}
            <span className={readinessQuiet ? "visually-hidden" : undefined}>
              {readinessMessage}
            </span>
            {onRefreshReadiness && (
              <button
                type="button"
                className="icon-button compact"
                disabled={reprobing || readinessPending}
                aria-label="Re-check provider CLIs"
                onClick={() => {
                  setReprobing(true);
                  void settleReadinessRefresh(onRefreshReadiness).finally(() =>
                    setReprobing(false),
                  );
                }}
              >
                {reprobing ? <LoaderCircle className="spin" size={14} /> : <RefreshCw size={14} />}
              </button>
            )}
          </div>
        </>
      )}
      {children}
    </>
  );

  if (!collapsible)
    return (
      <div className={className} ref={ref}>
        {contents}
      </div>
    );

  return (
    <details
      className={`${className} collapsible`}
      open={expanded}
      onToggle={(event) => setExpanded(event.currentTarget.open)}
    >
      <summary className="agent-config-summary" aria-label={`${providerName} agent settings`}>
        <span>{providerName}</span>
        <ChevronDown size={12} aria-hidden="true" />
      </summary>
      <div className="agent-config-body">{contents}</div>
    </details>
  );
}
