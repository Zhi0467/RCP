import {
  ArrowLeft,
  AudioLines,
  Check,
  Database,
  Laptop,
  LoaderCircle,
  Palette,
  Plus,
  Server,
  ServerCog,
  Smartphone,
  Trash2,
  TriangleAlert,
  Users,
} from "lucide-react";
import { useState } from "react";
import {
  clearAllProjectCaches,
  deleteSpaceMachine,
  installMachinePower,
  uninstallMachinePower,
  updateMachinePower,
} from "../core/api";
import { useMachinePower } from "./useMachinePower";
import { showMachinePowerCard } from "./machinePower";
import { MachineCard, NewMachineForm } from "./MachineCard";
import { SignInsFold, useProviderSignIns } from "./ProviderLogins";
import { ServerSettings } from "./ServerSettings";
import { TranscriptionSettings } from "../voice/TranscriptionSettings";
import { ReleaseCheckRow } from "../desktop/UpdateNotice";
import { errorMessage } from "../core/errors";
import { useSpaceMachines } from "./useSpaceMachines";
import { cliUpdateOffered, machineHostLabel } from "./spaceMachines";
import {
  AppearancePicker,
  type AppearancePickerProps,
  type TextScaleControl,
} from "../ui/AppearancePicker";
import { SettingsRail, type SettingsSection } from "../ui/SettingsRail";
import { MembersSettings, PersonalDevicesSettings, TeamDevicesSettings } from "./SpacePeople";
import type { MachinePowerStatus, ProjectCacheMetrics, UpdateNotice } from "../core/types";

export type SpaceSettingsSectionId =
  "appearance" | "members" | "devices" | "server" | "this-mac" | "machines" | "voice" | "caches";

type MachinePower = ReturnType<typeof useMachinePower>;

interface Props {
  spaceKind: "personal" | "team";
  /** The pane to open on; absent or missing opens the first. */
  initialSection?: SpaceSettingsSectionId;
  appearance: AppearancePickerProps;
  textScale?: TextScaleControl;
  updateNotice?: UpdateNotice | null;
  onReleaseCheck?: (notice: UpdateNotice) => void;
  writesDisabled?: boolean;
  /** Any project in the space: the clear-all endpoint is addressed through one. */
  cacheProjectId: string | null;
  cacheClearDisabled: boolean;
  onAllCachesCleared: (projectId: string, metrics: ProjectCacheMetrics) => void;
  onLoginChanged?: () => void;
  /** The signed-in member; their own logins fill each personal sign-ins tray. */
  viewerUserId?: string | null;
  spaceName?: string;
  /** Open this login's "Sign-ins" fold, as a login notice asks. */
  focusSignIns?: { provider: string; machine_id: string } | null;
  onClose: () => void;
}

export function showClearAllCachesWarning(clearStatus: () => void, openWarning: () => void) {
  clearStatus();
  openWarning();
}

/** Settings that belong to the whole space rather than to one project. */
export function SpaceSettings({
  spaceKind,
  initialSection,
  appearance,
  textScale,
  updateNotice = null,
  onReleaseCheck,
  writesDisabled = false,
  cacheProjectId,
  cacheClearDisabled,
  onAllCachesCleared,
  onLoginChanged,
  viewerUserId = null,
  spaceName = "",
  focusSignIns = null,
  onClose,
}: Props) {
  // Polls while Space Settings is open. A personal space keeps This Mac in the
  // rail while the status loads, so a caller that opens it never sees another pane.
  const machinePower = useMachinePower(spaceKind);
  const spaceMachines = useSpaceMachines();
  const sections: SettingsSection[] = [
    {
      id: "appearance",
      label: "Appearance",
      icon: <Palette size={16} />,
      content: (
        <section className="settings-section appearance-settings">
          <header>
            <span>
              <Palette size={16} />
            </span>
            <h2>Appearance</h2>
          </header>
          <AppearancePicker {...appearance} textScale={textScale} />
        </section>
      ),
    },
    ...(spaceKind === "team"
      ? [
          {
            id: "members",
            label: "Members",
            icon: <Users size={16} />,
            content: <MembersSettings spaceName={spaceName} viewerUserId={viewerUserId} />,
          },
        ]
      : []),
    {
      id: "devices",
      label: "Devices",
      icon: <Smartphone size={16} />,
      content: spaceKind === "team" ? <TeamDevicesSettings /> : <PersonalDevicesSettings />,
    },
    ...(spaceKind === "team"
      ? [
          {
            id: "server",
            label: "Team server",
            icon: <ServerCog size={16} />,
            content: <ServerSettings onReleaseCheck={onReleaseCheck} />,
          },
        ]
      : []),
    ...(spaceKind === "personal" && machinePower.status?.supported !== false
      ? [
          {
            id: "this-mac",
            label: "This Mac",
            icon: <Laptop size={16} />,
            content: (
              <ThisMac spaceKind={spaceKind} power={machinePower} writesDisabled={writesDisabled} />
            ),
          },
        ]
      : []),
    {
      id: "machines",
      label: "Machines",
      icon: <Server size={16} />,
      attention: cliUpdateOffered(spaceMachines.machines ?? []),
      content: (
        <SpaceMachineList
          list={spaceMachines}
          spaceKind={spaceKind}
          writesDisabled={writesDisabled}
          viewerUserId={viewerUserId}
          focusSignIns={focusSignIns}
          onLoginChanged={onLoginChanged}
        />
      ),
    },
    {
      id: "voice",
      label: "Dictation and voice",
      icon: <AudioLines size={16} />,
      content: <TranscriptionSettings writesDisabled={writesDisabled} />,
    },
    ...(spaceKind === "personal" && cacheProjectId
      ? [
          {
            id: "caches",
            label: "Caches",
            icon: <Database size={16} />,
            content: (
              <ClearAllCaches
                projectId={cacheProjectId}
                disabled={cacheClearDisabled}
                onCleared={onAllCachesCleared}
              />
            ),
          },
        ]
      : []),
  ];
  return (
    <div className="space-settings-shell">
      <header className="space-settings-header">
        <button className="project-back" type="button" onClick={onClose} aria-label="Back">
          <ArrowLeft size={16} />
        </button>
        <h1>Space settings</h1>
        {spaceKind === "personal" && <ReleaseCheckRow notice={updateNotice} />}
      </header>
      <section className="settings-page" data-settings-level="space">
        <SettingsRail sections={sections} initialSection={initialSection} />
      </section>
    </div>
  );
}

function SpaceMachineList({
  list,
  spaceKind,
  writesDisabled,
  viewerUserId,
  focusSignIns,
  onLoginChanged,
}: {
  list: ReturnType<typeof useSpaceMachines>;
  spaceKind: "personal" | "team";
  writesDisabled: boolean;
  viewerUserId: string | null;
  focusSignIns: { provider: string; machine_id: string } | null;
  onLoginChanged?: () => void;
}) {
  const { machines, error, replace, remove } = list;
  const signIns = useProviderSignIns(viewerUserId);
  const [adding, setAdding] = useState(false);
  const focusedMachine = focusSignIns?.machine_id;
  return (
    <section className="settings-section provider-path-settings space-machine-settings">
      <header>
        <span>
          <Server size={16} />
        </span>
        <h2>Machines</h2>
      </header>
      {error && <div className="settings-error">{error}</div>}
      <div
        className="provider-machine-list"
        aria-busy={machines === null && !error ? true : undefined}
      >
        {machines?.map((machine) => (
          <MachineCard
            key={machine.machine_id}
            title={machine.name}
            hostLabel={machineHostLabel(machine.host, spaceKind)}
            osAccount={machine.os_account}
            record={machine}
            writesDisabled={writesDisabled}
            accountRequired={spaceKind === "team"}
            onRecordChange={replace}
            signIns={
              <SignInsFold
                machineName={machine.name}
                machineId={machine.machine_id}
                data={signIns}
                viewerUserId={viewerUserId}
                writesDisabled={writesDisabled}
                focusProvider={
                  focusedMachine === machine.machine_id ? (focusSignIns?.provider ?? null) : null
                }
                onLoginChanged={onLoginChanged}
              />
            }
            onDelete={
              machine.deletable
                ? async () => {
                    await deleteSpaceMachine(machine.machine_id);
                    remove(machine.machine_id);
                  }
                : undefined
            }
          />
        ))}
      </div>
      {adding ? (
        <NewMachineForm
          writesDisabled={writesDisabled}
          accountRequired={spaceKind === "team"}
          onCancel={() => setAdding(false)}
          onCreated={(machine) => {
            replace(machine);
            setAdding(false);
          }}
        />
      ) : (
        <button
          className="button secondary compact space-machine-add"
          type="button"
          disabled={writesDisabled}
          onClick={() => setAdding(true)}
        >
          <Plus size={14} /> Add machine
        </button>
      )}
    </section>
  );
}

function ClearAllCaches({
  projectId,
  disabled,
  onCleared,
}: {
  projectId: string;
  disabled: boolean;
  onCleared: (projectId: string, metrics: ProjectCacheMetrics) => void;
}) {
  const [open, setOpen] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [status, setStatus] = useState<{ kind: "saved" | "error"; text: string } | null>(null);

  const clear = async () => {
    if (clearing) return;
    setClearing(true);
    setStatus(null);
    try {
      const result = await clearAllProjectCaches(projectId);
      onCleared(projectId, result);
      setOpen(false);
      const kept = result.project_pages_not_rebuilt;
      setStatus(
        kept.length === 0
          ? { kind: "saved", text: "All project caches cleared." }
          : {
              kind: "error",
              text: `All project caches cleared. These project pages could not be rebuilt and keep their previous copy: ${kept.join(", ")}.`,
            },
      );
    } catch (failure) {
      setStatus({ kind: "error", text: errorMessage(failure) });
    } finally {
      setClearing(false);
    }
  };

  return (
    <section className="settings-section cache-settings space-cache-settings">
      <header>
        <span>
          <Database size={16} />
        </span>
        <h2>Caches</h2>
      </header>
      <div className="app-cache-danger-row">
        <TriangleAlert size={16} aria-hidden="true" />
        <strong>Every project</strong>
        <button
          className="button danger compact"
          type="button"
          disabled={disabled || clearing}
          onClick={() =>
            showClearAllCachesWarning(
              () => setStatus(null),
              () => setOpen(true),
            )
          }
        >
          <Trash2 size={14} /> Clear all project caches
        </button>
      </div>
      {status && !open && (
        <div className={`settings-save-status ${status.kind}`} role="status">
          {status.kind === "saved" ? <Check size={16} /> : <TriangleAlert size={16} />}
          <span>{status.text}</span>
        </div>
      )}
      {open && (
        <div
          className="modal-backdrop"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !clearing) setOpen(false);
          }}
        >
          <section
            className="project-delete-dialog app-cache-clear-dialog"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="app-cache-clear-title"
            aria-describedby="app-cache-clear-warning"
          >
            <header>
              <TriangleAlert size={20} aria-hidden="true" />
              <h2 id="app-cache-clear-title">Clear caches for every project?</h2>
            </header>
            <p id="app-cache-clear-warning">
              Rebuildable remote-source copies and session slices for all projects will be removed.
              Canonical research and original provider data are not affected.
            </p>
            {status?.kind === "error" && (
              <div className="project-delete-error" role="alert">
                {status.text}
              </div>
            )}
            <footer>
              <button
                className="button secondary"
                type="button"
                autoFocus
                disabled={clearing}
                onClick={() => setOpen(false)}
              >
                Cancel
              </button>
              <button
                className="button danger"
                type="button"
                disabled={clearing}
                onClick={() => void clear()}
              >
                {clearing ? <LoaderCircle className="spin" size={14} /> : <Trash2 size={14} />}
                {clearing ? "Clearing…" : "Clear all project caches"}
              </button>
            </footer>
          </section>
        </div>
      )}
    </section>
  );
}

function ThisMac({
  spaceKind,
  power,
  writesDisabled,
}: {
  spaceKind: "personal" | "team";
  power: MachinePower;
  writesDisabled: boolean;
}) {
  const { status: loaded, setStatus, error: loadError } = power;
  const [installOpen, setInstallOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<{ idle_hold?: boolean; lid_mode?: boolean }>({});
  const status = loaded && {
    ...loaded,
    idle_hold: { ...loaded.idle_hold, enabled: pending.idle_hold ?? loaded.idle_hold.enabled },
  };
  const toggle = async (change: { idle_hold: boolean } | { lid_mode: boolean }) => {
    if (busy || writesDisabled) return;
    setError(null);
    setPending((current) => ({ ...current, ...change }));
    try {
      setStatus(await updateMachinePower(change));
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setPending((current) => {
        const next = { ...current };
        for (const [key, value] of Object.entries(change) as [keyof typeof next, boolean][])
          if (next[key] === value) delete next[key];
        return next;
      });
    }
  };
  const run = async (action: () => Promise<MachinePowerStatus>) => {
    if (busy || writesDisabled) return;
    setBusy(true);
    setError(null);
    try {
      setStatus(await action());
      setInstallOpen(false);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  };
  if (loadError)
    return (
      <div className="settings-error" role="alert">
        {loadError}
      </div>
    );
  if (!showMachinePowerCard(spaceKind, status) || !status) return null;
  const disabled = writesDisabled || busy;
  // A damaged or removed install shows the toggle off, so turning it on repairs.
  const lidEnabled =
    pending.lid_mode ?? (status.lid_mode.enabled && status.installed && !status.latched);
  const label = (value: string) => value.replaceAll("_", " ");
  const mode = (value: { enabled: boolean; active: boolean }) =>
    value.active ? "active" : value.enabled ? "waiting" : "off";
  const reasons = status.demand_reasons.map(label).join(", ");
  // Each toggle carries its own state; the rarer diagnostics sit in the tag's title.
  // Not being installed is the ordinary state of lid-closed mode off, not a problem.
  const installProblem = status.install_problem !== "not_installed" ? status.install_problem : null;
  const lidState = status.latched
    ? "latched off"
    : installProblem
      ? `installation ${label(installProblem)}`
      : mode(status.lid_mode);
  const lidDetails = [
    status.last_release && `Last release: ${label(status.last_release.cause)}`,
    status.latched && `Latch: ${label(status.latched)}`,
    status.external_owner && "External owner",
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <section className="settings-section provider-path-settings machine-power-settings">
      <header>
        <span>
          <Laptop size={16} />
        </span>
        <h2>This Mac</h2>
      </header>
      <div className="machine-power-controls">
        <label
          className={
            status.idle_hold.enabled ? "settings-repository selected" : "settings-repository"
          }
        >
          <input
            type="checkbox"
            checked={status.idle_hold.enabled}
            disabled={disabled}
            onChange={(event) => {
              const enabled = event.target.checked;
              void toggle({ idle_hold: enabled });
            }}
          />
          <span className="settings-check">{status.idle_hold.enabled && <Check size={12} />}</span>
          <strong>Stay awake while RCP is working</strong>
          {status.idle_hold.active && (
            <span className="tag" title={reasons}>
              Awake
            </span>
          )}
        </label>
        <label className={lidEnabled ? "settings-repository selected" : "settings-repository"}>
          <input
            type="checkbox"
            checked={lidEnabled}
            disabled={disabled}
            onChange={(event) => {
              const enabled = event.target.checked;
              if (enabled && !status.installed) {
                setError(null);
                setInstallOpen(true);
              } else void toggle({ lid_mode: enabled });
            }}
          />
          <span className="settings-check">{lidEnabled && <Check size={12} />}</span>
          <strong>Lid-closed mode</strong>
          {lidState !== "off" && (
            <span className="tag" title={lidDetails || undefined}>
              {lidState}
            </span>
          )}
        </label>
        {(status.installed || status.install_problem === "partial") && (
          <button
            className="button secondary compact"
            type="button"
            disabled={disabled}
            onClick={() => void run(uninstallMachinePower)}
          >
            Uninstall
          </button>
        )}
      </div>
      {error && !installOpen && (
        <div className="settings-error" role="alert">
          {error}
        </div>
      )}
      {installOpen && (
        <div
          className="modal-backdrop"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !busy) setInstallOpen(false);
          }}
          onKeyDown={(event) => {
            if (event.key === "Escape" && !busy) setInstallOpen(false);
          }}
        >
          <section
            className="project-delete-dialog"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="machine-power-install-title"
            aria-describedby="machine-power-install-warning"
          >
            <header>
              <TriangleAlert size={20} />
              <h2 id="machine-power-install-title">Enable lid-closed mode?</h2>
            </header>
            <ul id="machine-power-install-warning">
              <li>Use it on a desk, not in a bag; the Mac gets warm.</li>
              <li>The battery drains, down to the 20% floor.</li>
              <li>
                Any process in this macOS account, including agent shells, can toggle the flag once
                this is installed.
              </li>
              <li>A reboot always clears the flag, including one you set yourself.</li>
            </ul>
            {error && (
              <div className="project-delete-error" role="alert">
                {error}
              </div>
            )}
            <footer>
              <button
                className="button secondary"
                type="button"
                autoFocus
                disabled={busy}
                onClick={() => setInstallOpen(false)}
              >
                Cancel
              </button>
              <button
                className="button primary"
                type="button"
                disabled={disabled}
                onClick={() =>
                  void run(async () => {
                    const installed = await installMachinePower();
                    setStatus(installed);
                    return installed.installed ? updateMachinePower({ lid_mode: true }) : installed;
                  })
                }
              >
                {busy ? "Installing…" : "Install"}
              </button>
            </footer>
          </section>
        </div>
      )}
    </section>
  );
}
