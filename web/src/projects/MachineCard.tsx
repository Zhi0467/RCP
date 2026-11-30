import {
  Download,
  FolderPlus,
  KeyRound,
  LoaderCircle,
  Pencil,
  RotateCw,
  ScanSearch,
  ShieldAlert,
  ShieldQuestion,
  Unlink,
  WifiOff,
  X,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  ApiError,
  checkSpaceMachineCompute,
  createSpaceMachine,
  loadSpaceMachines,
  resolveSpaceMachineProvider,
  startProviderUpdate,
  trustMachineHostKey,
  updateSpaceMachine,
} from "../core/api";
import { errorMessage } from "../core/errors";
import { ArmedDeleteButton } from "../ui/ArmedDeleteButton";
import {
  createPathEditor,
  createMachineWriteQueue,
  machineEditRequest,
  type MachineSave,
  type WritablePathEdit,
} from "./spaceMachines";
import type {
  MachineLoginFailureCode,
  ProviderId,
  ProviderReadiness,
  SpaceMachine,
  SpaceMachineCreateRequest,
  SpaceMachineUpdateRequest,
} from "../core/types";
import { MachineProviderSettingRow } from "./MachineProviderSettingRow";
import { MachineBrowserRow } from "./MachineBrowserRow";
import { MachineDependenciesRow } from "./MachineDependenciesRow";
import { PathPicker } from "./PathPicker";
import { Fold } from "../core/Fold";
import { computeProbePresentation } from "../experiments/compute";
import { offeredUpdate, providerPathPresentation } from "./providerPaths";
import { OverflowMenu } from "../ui/OverflowMenu";

interface Props {
  title: string;
  /** Where the account lives, as a person names it. */
  hostLabel: string;
  osAccount: string;
  /** The space record this card edits; null while the space list has not loaded it. */
  record: SpaceMachine | null;
  writesDisabled?: boolean;
  onRecordChange: (machine: SpaceMachine) => void;
  /** Offered for a space machine no repository lives on; it detaches from projects too. */
  onDelete?: () => Promise<void>;
  /** Offered on a project's card when nothing in the project uses the machine. */
  onRemoveFromProject?: () => Promise<void>;
  /** The space page's "Sign-ins" fold for this machine's host. */
  signIns?: ReactNode;
  /** Team spaces record each machine's account; a blank one is filled from the server's login. */
  accountRequired?: boolean;
}

/** Runs one card's requests in order; a later answer never lands under an earlier one. */
type MachineRun = <T>(task: () => Promise<T>) => Promise<T>;

/** One machine account, the same card on the space and the project Settings pages. */
export function MachineCard({
  title,
  hostLabel,
  osAccount,
  record,
  writesDisabled = false,
  onRecordChange,
  onDelete,
  onRemoveFromProject,
  signIns,
  accountRequired = false,
}: Props) {
  const [busy, setBusy] = useState<"delete" | "unlink" | null>(null);
  const [editing, setEditing] = useState(false);
  // Every write on this card queues here, so no earlier answer lands after a newer one.
  const writes = useRef(createMachineWriteQueue(updateSpaceMachine)).current;
  const save = writes.save;
  const [failure, setFailure] = useState<FoldFailure | null>(null);
  const act = async (kind: "delete" | "unlink", action: () => Promise<void>) => {
    setBusy(kind);
    setFailure(null);
    try {
      await writes.run(action);
    } catch (caught) {
      setFailure({ key: kind, message: errorMessage(caught) });
    } finally {
      setBusy(null);
    }
  };
  return (
    <article
      className="provider-machine machine-card"
      data-machine-card={record?.machine_id ?? title}
    >
      {record && editing ? (
        <MachineFields
          kind="edit"
          initial={{ name: record.name, host: record.host, os_account: record.os_account }}
          hostFixedLabel={record.host ? null : hostLabel}
          accountRequired={accountRequired}
          writesDisabled={writesDisabled}
          submit={(draft) => save(record.machine_id, machineEditRequest(record, draft))}
          onSaved={(machine) => {
            onRecordChange(machine);
            setEditing(false);
          }}
          onCancel={() => setEditing(false)}
        />
      ) : (
        <header>
          <strong>{record?.name ?? title}</strong>
          {record && (
            <button
              className="icon-button"
              type="button"
              data-machine-action="edit"
              aria-label={`Edit ${record.name}`}
              disabled={writesDisabled}
              onClick={() => setEditing(true)}
            >
              <Pencil size={14} />
            </button>
          )}
          <span>
            {hostLabel}
            {osAccount ? ` · ${osAccount}` : ""}
          </span>
          {onRemoveFromProject && (
            <button
              type="button"
              data-machine-action="remove-from-project"
              aria-label="Remove from project"
              title="Remove from project"
              {...failedProps(failure, "unlink")}
              className={`icon-button${failure?.key === "unlink" ? " failed" : ""}`}
              disabled={writesDisabled || busy !== null}
              onClick={() => void act("unlink", onRemoveFromProject)}
            >
              {busy === "unlink" ? (
                <LoaderCircle className="spin" size={14} />
              ) : (
                <Unlink size={14} />
              )}
            </button>
          )}
          {/* Delete also detaches the machine from every project, so it arms first. */}
          {onDelete && (
            <ArmedDeleteButton
              data-machine-action="delete"
              label={`Remove ${title}`}
              className="icon-button"
              busy={busy === "delete"}
              disabled={writesDisabled || busy !== null}
              failure={failure?.key === "delete" ? failure.message : null}
              onConfirm={() => void act("delete", onDelete)}
            />
          )}
        </header>
      )}
      {record && (
        <>
          {record.projects.length > 0 && (
            <p className="machine-card-projects">
              {[...new Set(record.projects.map((project) => project.project_name))].join(", ")}
            </p>
          )}
          <ProviderExecutables
            record={record}
            writesDisabled={writesDisabled}
            save={save}
            run={writes.run}
            onRecordChange={onRecordChange}
          />
          <MachineBrowserRow
            key={`${record.machine_id}:${record.host}:${record.os_account}`}
            machineId={record.machine_id}
            disabled={writesDisabled}
          />
          <MachineDependenciesRow
            key={`${record.machine_id}:${record.host}:${record.os_account}:dependencies`}
            machineId={record.machine_id}
          />
          <ComputeFold
            record={record}
            writesDisabled={writesDisabled}
            save={save}
            run={writes.run}
            onRecordChange={onRecordChange}
          />
          {signIns}
          <Fold
            className="machine-writable-paths"
            title="Agent CLI limits"
            data-machine-fold="provider-limits"
          >
            {record.autocompact_providers.map((option) => (
              <MachineProviderSettingRow
                key={`${record.machine_id}:${option.provider}:autocompact`}
                record={record}
                provider={option.provider}
                setting="provider_autocompact"
                label={`${option.label} auto-compact`}
                placeholder="CLI default"
                hint={`Accepts ${option.hint}. Empty keeps the CLI's default.`}
                writesDisabled={writesDisabled}
                save={save}
                onRecordChange={onRecordChange}
              />
            ))}
            {record.shell_timeout_providers.map((option) => (
              <MachineProviderSettingRow
                key={`${record.machine_id}:${option.provider}:shell-timeout`}
                record={record}
                provider={option.provider}
                setting="provider_shell_timeout"
                label={`${option.label} shell timeout (minutes)`}
                placeholder={String(option.default_minutes)}
                hint="Whole minutes, 2–120. Empty keeps the provider default."
                writesDisabled={writesDisabled}
                save={save}
                onRecordChange={onRecordChange}
              />
            ))}
          </Fold>
          <WritablePaths
            record={record}
            writesDisabled={writesDisabled}
            save={save}
            onRecordChange={onRecordChange}
          />
          <HiddenFolders
            record={record}
            writesDisabled={writesDisabled}
            save={save}
            onRecordChange={onRecordChange}
          />
        </>
      )}
    </article>
  );
}

/** A text field saved on blur or Enter, reset whenever the saved value changes. */
function useSavedText(saved: string, commit: (value: string) => Promise<void>) {
  const [draft, setDraft] = useState(saved);
  const [base, setBase] = useState(saved);
  const [saving, setSaving] = useState(false);
  if (base !== saved) {
    // A newer saved value replaces the draft only when nobody is typing over it.
    setBase(saved);
    if (draft === base || draft.trim() === saved) setDraft(saved);
  }
  const submit = () => {
    const value = draft.trim();
    if (saving) return;
    if (value === saved) {
      setDraft(saved);
      return;
    }
    setSaving(true);
    void commit(value).finally(() => setSaving(false));
  };
  return {
    draft,
    saving,
    inputProps: {
      value: draft,
      onChange: (event: { target: { value: string } }) => setDraft(event.target.value),
      onBlur: submit,
      onKeyDown: (event: { key: string }) => {
        if (event.key === "Enter") submit();
      },
    },
  };
}

interface MachineFoldProps {
  record: SpaceMachine;
  writesDisabled: boolean;
  save: MachineSave;
  run: MachineRun;
  onRecordChange: (machine: SpaceMachine) => void;
}

/** One failed control in a fold: a red edge, its message on hover, and the
 * control itself as the retry. */
interface FoldFailure {
  key: string;
  message: string;
}

function failedProps(failure: FoldFailure | null, key: string) {
  return failure?.key === key
    ? { className: "failed", "aria-invalid": true, title: failure.message }
    : {};
}

/** Saved changes and actions from a fold; a failure marks the control that caused it. */
function useFoldUpdate({ record, save, onRecordChange }: MachineFoldProps) {
  const [failure, setFailure] = useState<FoldFailure | null>(null);
  const attempt = async (key: string, action: () => Promise<void>) => {
    setFailure(null);
    try {
      await action();
    } catch (caught) {
      setFailure({ key, message: errorMessage(caught) });
    }
  };
  const update = (key: string, request: SpaceMachineUpdateRequest) =>
    attempt(key, async () => onRecordChange(await save(record.machine_id, request)));
  return { failure, attempt, update };
}

function ComputeFold(props: MachineFoldProps) {
  const { record, writesDisabled, run, onRecordChange } = props;
  const { failure, attempt, update } = useFoldUpdate(props);
  const [toggling, setToggling] = useState(false);
  const [checking, setChecking] = useState(false);
  const jobsRoot = useSavedText(record.jobs_root, (jobs_root) =>
    update("jobs_root", { jobs_root }),
  );
  const accessHint = useSavedText(record.access_hint, (access_hint) =>
    update("access_hint", { access_hint }),
  );
  const check = async () => {
    setChecking(true);
    await attempt("check", () =>
      run(async () => onRecordChange(await checkSpaceMachineCompute(record.machine_id))),
    );
    setChecking(false);
  };
  // A route check describes the saved settings; an edit not yet saved masks it.
  const unsaved = toggling || jobsRoot.saving || jobsRoot.draft.trim() !== record.jobs_root;
  const probeLine = (route: "scheduler" | "helper") => {
    const probe = unsaved ? null : record.compute_probes[route];
    const presentation = computeProbePresentation(probe);
    return (
      <div className={`compute-probe ${presentation.tone}`} data-compute-route={route}>
        <span className="compute-probe-dot" aria-hidden="true" />
        <span>{presentation.label}</span>
        {probe?.backend_id && <span>{probe.backend_id}</span>}
        {probe?.diagnostic && <span>{probe.diagnostic}</span>}
        {probe?.required_action && <em>{probe.required_action}</em>}
      </div>
    );
  };
  return (
    <Fold
      className="machine-writable-paths machine-compute"
      title="Compute"
      data-machine-fold="compute"
    >
      {/* Slurm only changes what agents are told about this machine; the helper is
          RCP's own launcher, and only it uses the job folder. */}
      <div className="compute-route" data-compute-row="slurm">
        <strong>Slurm</strong>
        <div
          role="group"
          aria-label="Slurm"
          data-machine-setting="job_manager"
          {...failedProps(failure, "job_manager")}
          className={`segmented${failure?.key === "job_manager" ? " failed" : ""}`}
        >
          {(["slurm", "none"] as const).map((job_manager) => (
            <button
              type="button"
              key={job_manager}
              aria-pressed={(record.job_manager === "slurm") === (job_manager === "slurm")}
              disabled={writesDisabled || toggling}
              onClick={() => {
                // Undecided shows as Off; clicking Off still records the choice so no check overrides it.
                if (record.job_manager === job_manager) return;
                setToggling(true);
                void update("job_manager", { job_manager }).finally(() => setToggling(false));
              }}
            >
              {job_manager === "slurm" ? "On" : "Off"}
            </button>
          ))}
        </div>
        {record.job_manager === "slurm" && probeLine("scheduler")}
        <button
          type="button"
          data-machine-action="check-compute"
          aria-label="Check compute again"
          title="Check compute again"
          {...failedProps(failure, "check")}
          className={`icon-button${failure?.key === "check" ? " failed" : ""}`}
          disabled={writesDisabled || checking}
          onClick={() => void check()}
        >
          {checking ? <LoaderCircle className="spin" size={14} /> : <RotateCw size={14} />}
        </button>
      </div>
      {record.agents_run_here && (
        <div className="compute-route" data-compute-row="helper">
          <strong>Helper</strong>
          {probeLine("helper")}
          {record.host && (
            <input
              {...jobsRoot.inputProps}
              {...failedProps(failure, "jobs_root")}
              aria-label="Job output folder"
              placeholder="Job folder (~/.rcp/jobs)"
              data-machine-setting="jobs_root"
              disabled={writesDisabled || jobsRoot.saving}
            />
          )}
        </div>
      )}
      {record.reach.map(({ from, probe }) => {
        const presentation = computeProbePresentation(probe);
        return (
          <div
            className={`compute-probe compute-reach ${presentation.tone}`}
            key={`reach:${from}`}
            data-compute-reach={from}
          >
            <strong>From {from}</strong>
            <span className="compute-probe-dot" aria-hidden="true" />
            <span>{presentation.label}</span>
            {probe?.required_action ? <em>{probe.required_action}</em> : null}
            {probe && presentation.tone === "error" && !probe.required_action ? (
              <em>{probe.diagnostic}</em>
            ) : null}
          </div>
        );
      })}
      <input
        {...accessHint.inputProps}
        {...failedProps(failure, "access_hint")}
        aria-label="Access hint"
        placeholder="Access hint for agents"
        maxLength={512}
        data-machine-setting="access_hint"
        disabled={writesDisabled || accessHint.saving}
      />
    </Fold>
  );
}

const PROVIDER_UPDATE_POLL_MS = 2000;

function ProviderExecutables(props: MachineFoldProps) {
  const { record, writesDisabled, run, onRecordChange } = props;
  const { failure, attempt, update } = useFoldUpdate(props);
  const [resolving, setResolving] = useState<ProviderId | null>(null);
  const resolve = async (provider: ProviderId) => {
    setResolving(provider);
    await attempt(`resolve:${provider}`, () =>
      run(async () =>
        onRecordChange(await resolveSpaceMachineProvider(record.machine_id, provider)),
      ),
    );
    setResolving(null);
  };
  const refresh = () =>
    run(async () => {
      const fresh = (await loadSpaceMachines()).find(
        (machine) => machine.machine_id === record.machine_id,
      );
      if (fresh) onRecordChange(fresh);
      return fresh;
    });
  return (
    <section
      className="machine-agent-clis"
      aria-label="Agent CLIs"
      data-machine-fold="provider-executables"
    >
      <strong>Agent CLIs</strong>
      <div className="provider-path-list">
        {record.providers.map(({ provider, label }) => (
          <ProviderPathRow
            key={`${record.machine_id}:${provider}`}
            record={record}
            provider={provider}
            label={label || provider}
            writesDisabled={writesDisabled}
            resolving={resolving}
            failure={failure}
            onSave={(path) => update(`path:${provider}`, { provider_paths: { [provider]: path } })}
            onResolve={() => void resolve(provider)}
            onUpdate={async () => {
              let started = false;
              await attempt(`update:${provider}`, async () => {
                await startProviderUpdate(record.machine_id, provider);
                started = true;
              });
              return started;
            }}
            onRefresh={refresh}
          />
        ))}
      </div>
    </section>
  );
}

/** Polls a running CLI update until the refreshed card confirms it ended. */
export function useProviderUpdateWatch(watching: boolean, onPoll: () => Promise<boolean>) {
  const pollCard = useRef(onPoll);
  pollCard.current = onPoll;
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!watching) return;
    let cancelled = false;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const running = await pollCard.current();
        if (cancelled) return;
        if (!running) {
          setError(null);
          return;
        }
        setError(null);
      } catch (failure) {
        if (cancelled) return;
        setError(errorMessage(failure));
      }
      if (!cancelled) timer = window.setTimeout(() => void poll(), PROVIDER_UPDATE_POLL_MS);
    };
    timer = window.setTimeout(() => void poll(), PROVIDER_UPDATE_POLL_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [watching]);
  return error;
}

function UpdateOffer({
  version,
  readiness,
  disabled,
  onClick,
}: {
  version: string;
  readiness: ProviderReadiness | undefined;
  disabled: boolean;
  onClick: () => void;
}) {
  const hover = [`Installed ${readiness?.version ?? ""}`, readiness?.update_warning];
  return (
    <button
      type="button"
      className="provider-path-state available"
      title={hover.filter(Boolean).join(" · ")}
      disabled={disabled}
      onClick={onClick}
    >
      Update to {version}
    </button>
  );
}

function ProviderPathRow({
  record,
  provider,
  label,
  writesDisabled,
  resolving,
  failure,
  onSave,
  onResolve,
  onUpdate,
  onRefresh,
}: {
  record: SpaceMachine;
  provider: ProviderId;
  label: string;
  writesDisabled: boolean;
  resolving: ProviderId | null;
  failure: FoldFailure | null;
  onSave: (path: string) => Promise<void>;
  onResolve: () => void;
  /** Resolves true once the backend accepted the update. */
  onUpdate: () => Promise<boolean>;
  onRefresh: () => Promise<SpaceMachine | undefined>;
}) {
  const recorded = record.provider_paths[provider] ?? "";
  const path = useSavedText(recorded, onSave);
  const readiness = record.provider_readiness[provider];
  const [started, setStarted] = useState(false);
  const [starting, setStarting] = useState(false);
  const watching = started || readiness?.updating === true;
  const updating = starting || watching;
  const pollError = useProviderUpdateWatch(watching, async () => {
    const fresh = await onRefresh();
    const running = !fresh || fresh.provider_readiness[provider]?.updating === true;
    if (!running) setStarted(false);
    return running;
  });
  const updateFailure = failure?.key === `update:${provider}` ? failure.message : null;
  const resolveFailure = failure?.key === `resolve:${provider}` ? failure.message : null;
  const presented = providerPathPresentation(readiness, path.draft.trim(), recorded, {
    updating,
    failure: updateFailure,
  });
  const state = {
    ...presented,
    note: updating ? (pollError ?? undefined) : (updateFailure ?? resolveFailure ?? presented.note),
  };
  const offered = offeredUpdate(readiness, path.draft.trim(), recorded, {
    updating,
    failure: updateFailure,
  });
  const startUpdate = () => {
    setStarting(true);
    void onUpdate().then((accepted) => {
      setStarted(accepted);
      setStarting(false);
    });
  };
  return (
    <div
      className="provider-path-row"
      data-provider={provider}
      data-updating={updating || undefined}
    >
      <strong>{label}</strong>
      <input
        type="text"
        {...path.inputProps}
        aria-label={`${label} executable`}
        {...failedProps(failure, `path:${provider}`)}
        data-machine-setting="provider_path"
        disabled={writesDisabled || path.saving}
      />
      {offered ? (
        <UpdateOffer
          version={offered}
          readiness={readiness}
          disabled={writesDisabled || resolving !== null}
          onClick={startUpdate}
        />
      ) : (
        <span className={`provider-path-state ${state.kind}`} title={state.note}>
          {state.label}
        </span>
      )}
      {updating || resolving === provider ? (
        <span className="icon-button compact provider-path-menu" role="status" aria-label="Working">
          <LoaderCircle className="spin" size={14} />
        </span>
      ) : (
        <OverflowMenu
          portal
          label={`${label} actions`}
          className="provider-path-menu"
          triggerClassName={`icon-button compact${resolveFailure || updateFailure ? " failed" : ""}`}
          disabled={writesDisabled || resolving !== null}
          items={[
            { label: "Resolve", icon: ScanSearch, onSelect: onResolve },
            {
              label: "Update",
              icon: Download,
              onSelect: startUpdate,
            },
          ]}
        />
      )}
    </div>
  );
}

export function WritablePaths({
  record,
  writesDisabled,
  save,
  onRecordChange,
}: {
  record: SpaceMachine;
  writesDisabled: boolean;
  save: MachineSave;
  onRecordChange: (machine: SpaceMachine) => void;
}) {
  const [picking, setPicking] = useState(false);
  // One pending edit at a time, shared by add and remove.
  const [pending, setPending] = useState<WritablePathEdit | null>(null);
  const [error, setError] = useState<string | null>(null);
  const editor = useRef(createPathEditor(save)).current;
  editor.sync(record);

  const edit = async (change: WritablePathEdit) => {
    setPending(change);
    try {
      onRecordChange(await editor.edit(change));
    } finally {
      setPending(null);
    }
  };

  const remove = async (path: string) => {
    if (editor.pending) return;
    setError(null);
    try {
      await edit({ kind: "remove", path });
    } catch (failure) {
      setError(errorMessage(failure));
    }
  };

  return (
    <Fold
      className="machine-writable-paths"
      title="Writable paths"
      status={record.writable_paths.length}
      data-machine-writable-paths=""
    >
      <header>
        <button
          className="button secondary compact"
          type="button"
          data-machine-action="add-path"
          disabled={writesDisabled || picking || pending !== null}
          onClick={() => {
            setError(null);
            setPicking(true);
          }}
        >
          <FolderPlus size={14} /> Add path
        </button>
      </header>
      {record.writable_paths.length ? (
        <ul>
          {record.writable_paths.map((path) => (
            <li key={path}>
              <code>{path}</code>
              <button
                className="icon-button"
                type="button"
                data-machine-action="remove-path"
                aria-label={`Remove ${path}`}
                disabled={writesDisabled || pending !== null}
                onClick={() => void remove(path)}
              >
                {pending?.kind === "remove" && pending.path === path ? (
                  <LoaderCircle className="spin" size={14} />
                ) : (
                  <X size={14} />
                )}
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {error && <p role="alert">{error}</p>}
      {picking && (
        <PathPicker
          machineId={record.machine_id}
          pickLabel="Add this folder"
          onClose={() => setPicking(false)}
          onPick={async (path) => {
            await edit({ kind: "add", path });
            setPicking(false);
          }}
        />
      )}
    </Fold>
  );
}

/** Machine additions share the same serialized list editor and folder picker as grants. */
export function HiddenFolders({
  record,
  writesDisabled,
  save,
  onRecordChange,
}: {
  record: SpaceMachine;
  writesDisabled: boolean;
  save: MachineSave;
  onRecordChange: (machine: SpaceMachine) => void;
}) {
  const [picking, setPicking] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const editor = useRef(createPathEditor(save, "hidden_folders")).current;
  editor.sync(record);
  const projection = record.hidden_read;
  const defaults = projection?.default_paths ?? [];
  const status = projection?.readiness;
  const edit = async (change: WritablePathEdit) => {
    setPending(true);
    setError(null);
    try {
      onRecordChange(await editor.edit(change));
    } finally {
      setPending(false);
    }
  };
  return (
    <Fold
      className="machine-writable-paths"
      title="Hidden folders"
      status={
        <>
          {(record.hidden_folders ?? []).length}
          {status && status.status !== "enforced" && (
            <span data-hidden-read-status="unhidden" data-tone="bad">
              {" "}
              Unhidden
            </span>
          )}
        </>
      }
      data-machine-hidden-folders=""
    >
      <header>
        <button
          type="button"
          className="button secondary compact"
          data-machine-action="add-hidden-folder"
          disabled={writesDisabled || pending || picking}
          onClick={() => setPicking(true)}
        >
          <FolderPlus size={14} /> Add folder
        </button>
      </header>
      {status ? (
        <div role="status" data-hidden-read-status={status.status}>
          <strong>{status.status === "enforced" ? "Enforced" : "Unhidden"}</strong>
          {status.reasons.length > 0 && (
            <ul>
              {status.reasons.map((reason) => (
                <li key={reason} data-hidden-read-reason={reason}>
                  {hiddenReadReason(reason)}
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : (
        <p role="status" data-hidden-read-status="unchecked">
          Checked at launch
        </p>
      )}
      {defaults.length > 0 && (
        <ul aria-label="Default hidden paths">
          {defaults.map((path) => (
            // The list's name says these are defaults; each row says it only on hover.
            <li key={path} data-hidden-default="" title="Default">
              <code>{path}</code>
            </li>
          ))}
        </ul>
      )}
      <ul aria-label="Added hidden folders">
        {(record.hidden_folders ?? []).map((path) => (
          <li key={path}>
            <code>{path}</code>
            <button
              type="button"
              className="icon-button"
              aria-label={`Remove ${path}`}
              data-machine-action="remove-hidden-folder"
              disabled={writesDisabled || pending}
              onClick={() => {
                void edit({ kind: "remove", path }).catch((failure) =>
                  setError(errorMessage(failure)),
                );
              }}
            >
              <X size={14} />
            </button>
          </li>
        ))}
      </ul>
      {error && <p role="alert">{error}</p>}
      {picking && (
        <PathPicker
          machineId={record.machine_id}
          pickLabel="Hide this folder"
          onClose={() => setPicking(false)}
          onPick={async (path) => {
            await edit({ kind: "add", path });
            setPicking(false);
          }}
        />
      )}
    </Fold>
  );
}

function hiddenReadReason(reason: string): string {
  const reasons: Record<string, string> = {
    wrapper_unavailable: "This host cannot enforce secret hiding.",
    userns_blocked: "This host blocks the Linux isolation needed to hide secrets.",
    provider_native_tools_uncovered: "This provider's file tools cannot enforce secret hiding.",
    browser_unwrapped_macos: "Browser file operations remain unhidden on macOS.",
    deploy_key_agent_unconfirmed:
      "Deploy keys remain readable until SSH-agent signing is confirmed.",
    ssh_key_agent_unconfirmed: "SSH keys remain readable until SSH-agent signing is confirmed.",
    credential_compatibility_exception: "Credentials required by tools remain readable.",
    hidden_folder_conflict:
      "A hidden folder now covers a path tools need, so that folder stays readable.",
  };
  return reasons[reason] ?? reason;
}

const LOGIN_FAILURES: Record<MachineLoginFailureCode, { label: string; icon: typeof KeyRound }> = {
  authentication_failed: { label: "SSH login refused", icon: KeyRound },
  host_key_unknown: { label: "Unknown host key", icon: ShieldQuestion },
  host_key_changed: { label: "Host key changed", icon: ShieldAlert },
  unreachable: { label: "Machine unreachable", icon: WifiOff },
};

function loginFailure(
  failure: unknown,
): { code: MachineLoginFailureCode; fingerprint: string | null } | null {
  if (
    !(failure instanceof ApiError) ||
    !failure.code ||
    !Object.hasOwn(LOGIN_FAILURES, failure.code)
  )
    return null;
  const fingerprint = failure.detail?.fingerprint;
  return {
    code: failure.code as MachineLoginFailureCode,
    fingerprint: typeof fingerprint === "string" ? fingerprint : null,
  };
}

/** Adds one machine account to the space list, for setup and project Settings to pick. */
export function NewMachineForm({
  writesDisabled = false,
  accountRequired = false,
  onCreated,
  onCancel,
  create = createSpaceMachine,
  trust = trustMachineHostKey,
}: {
  writesDisabled?: boolean;
  /** Team spaces record each machine's account; a blank one is filled from the server's login. */
  accountRequired?: boolean;
  onCreated: (machine: SpaceMachine) => void;
  onCancel: () => void;
  create?: (request: SpaceMachineCreateRequest) => Promise<SpaceMachine>;
  trust?: (host: string, fingerprint: string) => Promise<unknown>;
}) {
  return (
    <MachineFields
      kind="create"
      initial={EMPTY_MACHINE}
      accountRequired={accountRequired}
      writesDisabled={writesDisabled}
      submit={create}
      trust={trust}
      onSaved={onCreated}
      onCancel={onCancel}
    />
  );
}

const EMPTY_MACHINE: SpaceMachineCreateRequest = { name: "", host: "", os_account: "" };

/**
 * A machine card's Name, SSH host and Account, shared by Add machine and the
 * card's edit. Submit is offered once a field differs from `initial`.
 */
function MachineFields({
  kind,
  initial,
  hostFixedLabel = null,
  accountRequired,
  writesDisabled,
  submit: send,
  trust = trustMachineHostKey,
  onSaved,
  onCancel,
}: {
  kind: "create" | "edit";
  initial: SpaceMachineCreateRequest;
  /** Set for the backend's own card, whose host cannot change. */
  hostFixedLabel?: string | null;
  accountRequired: boolean;
  writesDisabled: boolean;
  submit: (draft: SpaceMachineCreateRequest) => Promise<SpaceMachine>;
  trust?: (host: string, fingerprint: string) => Promise<unknown>;
  onSaved: (machine: SpaceMachine) => void;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState<SpaceMachineCreateRequest>(initial);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [failure, setFailure] = useState<ReturnType<typeof loginFailure>>(null);
  const trimmed: SpaceMachineCreateRequest = {
    name: draft.name.trim(),
    host: draft.host.trim(),
    os_account: draft.os_account.trim(),
  };
  const valid =
    trimmed.name !== "" &&
    (hostFixedLabel !== null || trimmed.host !== "") &&
    Object.keys(machineEditRequest(initial, trimmed)).length > 0;
  const submit = async (before?: () => Promise<unknown>) => {
    setSaving(true);
    setError(null);
    try {
      await before?.();
      setFailure(null);
      onSaved(await send(trimmed));
    } catch (caught) {
      const login = loginFailure(caught);
      if (login) setFailure(login);
      else setError(errorMessage(caught));
    } finally {
      setSaving(false);
    }
  };
  const shown = failure ? LOGIN_FAILURES[failure.code] : null;
  const FailureIcon = shown?.icon;
  // Trust is the host-key recovery; any other failure turns the submit into one retry.
  const retrying = failure !== null && failure.code !== "host_key_unknown";
  return (
    <div
      className="new-machine-form"
      data-new-machine-form={kind === "create" ? "" : undefined}
      data-machine-edit-form={kind === "edit" ? "" : undefined}
      data-login-failure={failure?.code}
    >
      <label>
        <span>Name</span>
        <input
          value={draft.name}
          maxLength={80}
          placeholder="GPU server"
          autoFocus={kind === "edit"}
          onChange={(event) => setDraft({ ...draft, name: event.target.value })}
        />
      </label>
      <label>
        <span>SSH host</span>
        <input
          value={draft.host}
          placeholder={hostFixedLabel ?? "gpu.example.edu"}
          disabled={hostFixedLabel !== null}
          aria-invalid={failure ? true : undefined}
          onChange={(event) => {
            setFailure(null);
            setDraft({ ...draft, host: event.target.value });
          }}
        />
      </label>
      <label>
        <span>Account</span>
        <input
          value={draft.os_account}
          placeholder={accountRequired ? "From login" : "Optional"}
          disabled={hostFixedLabel !== null}
          onChange={(event) => setDraft({ ...draft, os_account: event.target.value })}
        />
      </label>
      {failure?.code === "host_key_unknown" && failure.fingerprint && FailureIcon && shown && (
        <div className="new-machine-login" role="alert" aria-label={shown.label}>
          <FailureIcon size={14} aria-hidden="true" />
          <code data-host-key-fingerprint="">{failure.fingerprint}</code>
          <button
            className="button secondary compact"
            type="button"
            data-machine-action="trust-host-key"
            disabled={writesDisabled || saving}
            onClick={() => {
              const { fingerprint } = failure;
              void submit(() => trust(trimmed.host, fingerprint!));
            }}
          >
            Trust
          </button>
        </div>
      )}
      <div className="new-machine-actions">
        <button
          className={retrying ? "icon-button primary" : "button primary compact"}
          type="button"
          data-machine-action={retrying ? "retry-login" : kind === "create" ? "create" : "save"}
          title={retrying ? shown?.label : undefined}
          aria-label={retrying ? `${shown?.label}. Try again` : undefined}
          disabled={writesDisabled || saving || !valid}
          onClick={() => void submit()}
        >
          {saving ? (
            <LoaderCircle className="spin" size={14} />
          ) : retrying ? (
            <RotateCw size={14} aria-hidden="true" />
          ) : null}
          {retrying ? null : kind === "create" ? "Create machine" : "Save"}
        </button>
        <button
          className="button secondary compact"
          type="button"
          data-machine-action="cancel"
          disabled={saving}
          onClick={onCancel}
        >
          Cancel
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
