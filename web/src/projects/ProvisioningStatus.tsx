import {
  Bot,
  Check,
  ChevronDown,
  Download,
  ExternalLink,
  FolderGit2,
  LoaderCircle,
  Play,
  Server,
  TriangleAlert,
  X,
} from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { CopyButton, copiedOr } from "../core/CopyButton";
import { api, loadSpaceMachines, startProviderUpdate } from "../core/api";
import {
  agentCliFoldTone,
  agentCliRows,
  agentCliStopTitle,
  machineCardName,
  type AgentCliRow,
  type AgentCliTone,
} from "./projectSetupModel";
import { useProviderUpdateWatch } from "./MachineCard";
import { SignInCard, useProviderSignIns } from "./ProviderLogins";
import { machineHostLabel } from "./spaceMachines";
import type {
  IdentityResponse,
  ProjectProvisioningDeployKeyGrant,
  ProjectProvisioningResponse,
  SpaceMachine,
  SpaceUserSummary,
} from "../core/types";
import { OperatorActionPanel } from "./OperatorActionPanel";
import { SectionHeading } from "./TeamProjectSetup";
import "./provisioning-status.css";

/** One line naming who the project is for and what the ledger above proved. */
export function finalReviewSummary(request: ProjectProvisioningResponse): string {
  const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
  const { machines_total, repositories_total } = request.readiness;
  const clis = new Set(
    request.provider_checks.map((check) => `${check.machine_id}/${check.provider}`),
  ).size;
  const owner =
    request.final_review?.authorized_by.display_name ?? request.authorized_by.display_name;
  return (
    `Prepared for ${owner}: ${count(machines_total, "machine", "machines")}, ` +
    `${count(repositories_total, "repository", "repositories")}, and ` +
    `${count(clis, "agent CLI", "agent CLIs")}, all checked above.`
  );
}

export function gitWriteFact(writeVerified: boolean): string {
  return writeVerified ? "Git write verified" : "Git write not verified";
}

function DeployKeyGrant({ grant }: { grant: ProjectProvisioningDeployKeyGrant }) {
  return (
    <div className="provisioning-grant" title={grant.fingerprint ?? undefined}>
      <div className="provisioning-grant-actions">
        <a
          className="button primary tiny"
          href={grant.add_url}
          target="_blank"
          rel="noreferrer"
          title="Needs a repository admin"
        >
          <ExternalLink size={12} /> Add on GitHub
        </a>
        <span className="provisioning-grant-requirement">Allow write access</span>
      </div>
      {(
        [
          ["Copy title", grant.title],
          ["Copy key", grant.key],
        ] as const
      ).map(([label, value]) => (
        <div className="provisioning-grant-field" key={label}>
          <code>{value}</code>
          <CopyButton className="button secondary tiny" text={value}>
            {copiedOr(label)}
          </CopyButton>
        </div>
      ))}
    </div>
  );
}

function InvitePicker({
  selected,
  onChange,
}: {
  selected: string[];
  onChange: (next: string[]) => void;
}) {
  const [candidates, setCandidates] = useState<SpaceUserSummary[]>([]);
  useEffect(() => {
    let stopped = false;
    void Promise.all([
      api<SpaceUserSummary[]>("/api/space/users"),
      api<IdentityResponse>("/api/identity"),
    ])
      .then(([users, identity]) => {
        if (!stopped) setCandidates(users.filter((user) => user.user_id !== identity.user.user_id));
      })
      .catch(() => {
        if (!stopped) setCandidates([]);
      });
    return () => {
      stopped = true;
    };
  }, []);
  if (candidates.length === 0) return null;
  const nameOf = (userId: string) =>
    candidates.find((user) => user.user_id === userId)?.display_name ?? userId;
  return (
    <div className="provisioning-invite">
      <select
        aria-label="Invite members"
        value=""
        onChange={(event) => {
          if (event.target.value) onChange([...selected, event.target.value]);
        }}
      >
        <option value="">Invite…</option>
        {candidates
          .filter((user) => !selected.includes(user.user_id))
          .map((user) => (
            <option key={user.user_id} value={user.user_id}>
              {user.display_name}
            </option>
          ))}
      </select>
      {selected.map((userId) => (
        <button
          key={userId}
          className="provisioning-invitee"
          type="button"
          aria-label={`Remove ${nameOf(userId)}`}
          onClick={() => onChange(selected.filter((item) => item !== userId))}
        >
          {nameOf(userId)} <X size={12} />
        </button>
      ))}
    </div>
  );
}

type CheckMark = "ready" | "needs" | "failed" | "checking" | "waiting";

export function checkMark(
  item: { ready: boolean; diagnostic?: string | null },
  setupRunning: boolean,
): CheckMark {
  if (item.ready) return "ready";
  if (item.diagnostic) return "failed";
  return setupRunning ? "checking" : "waiting";
}

export function provisioningTone(
  request: Pick<
    ProjectProvisioningResponse,
    "can_review" | "diagnostic" | "setup_running" | "operator_action"
  >,
): "ready" | "failed" | "running" | "action" | "waiting" {
  if (request.can_review) return "ready";
  if (request.setup_running) return "running";
  if (request.diagnostic) return "failed";
  return request.operator_action ? "action" : "waiting";
}

function CheckRow({
  mark,
  icon,
  name,
  state,
  title,
  children,
}: {
  mark: CheckMark;
  icon: ReactNode;
  name: ReactNode;
  state: string;
  title?: string;
  children?: ReactNode;
}) {
  return (
    <div className="provisioning-check" title={title}>
      <span className={`provisioning-mark ${mark}`} />
      <span className="provisioning-check-name">
        {icon}
        {name}
      </span>
      <span className={`provisioning-check-state ${mark}`}>{state}</span>
      {children}
    </div>
  );
}

const CLI_MARKS: Record<AgentCliTone, CheckMark> = {
  ready: "ready",
  needs: "needs",
  failed: "failed",
  checking: "checking",
  waiting: "waiting",
};

function useViewerUserId(): string | null {
  const [userId, setUserId] = useState<string | null>(null);
  useEffect(() => {
    let stopped = false;
    void api<IdentityResponse>("/api/identity")
      .then((identity) => {
        if (!stopped) setUserId(identity.user.user_id);
      })
      .catch(() => undefined);
    return () => {
      stopped = true;
    };
  }, []);
  return userId;
}

/**
 * The machine's built-in login for one CLI, signed in right on its row.
 * A login RCP does not manage, or one it already holds as signed in, cannot be
 * fixed here, so the row keeps its state with the diagnostic on hover.
 */
function CliSignIn({ row: cli }: { row: AgentCliRow }) {
  const viewerUserId = useViewerUserId();
  const data = useProviderSignIns(viewerUserId);
  const [entering, setEntering] = useState(false);
  const row = data.rows?.find(
    (item) =>
      item.provider === cli.provider && item.machine_id === cli.machineId && item.login_id === "",
  );
  if (!viewerUserId || !row?.managed || (row.state === "signed_in" && !row.sign_in)) {
    return <span title={cli.detail ?? data.error ?? undefined}>{cli.state}</span>;
  }
  return (
    <SignInCard
      row={row}
      viewerUserId={viewerUserId}
      writesDisabled={false}
      entering={entering}
      onEntering={setEntering}
      onChanged={data.refresh}
    />
  );
}

/**
 * Runs the CLI's own updater on its machine and follows it until it ends.
 * The watch starts only once the backend admitted the update, and a run that
 * ended with a warning offers the button again with the warning on hover.
 */
function CliUpdate({ row }: { row: AgentCliRow }) {
  const [state, setState] = useState<"idle" | "starting" | "updating" | "done">("idle");
  const [failure, setFailure] = useState<string | null>(row.detail);
  const pollError = useProviderUpdateWatch(state === "updating", async () => {
    const machines = await loadSpaceMachines();
    const readiness = machines.find((item) => item.machine_id === row.machineId)
      ?.provider_readiness[row.provider];
    if (!readiness || readiness.updating) return true;
    setFailure(readiness.update_warning ?? null);
    setState(readiness.update_warning ? "idle" : "done");
    return false;
  });
  if (state === "done") return <span className="sign-in-state">Updated</span>;
  const busy = state !== "idle";
  return (
    <button
      className="button compact"
      type="button"
      title={(busy ? pollError : failure) || undefined}
      disabled={busy}
      onClick={() => {
        setState("starting");
        startProviderUpdate(row.machineId, row.provider).then(
          () => setState("updating"),
          (cause: unknown) => {
            setFailure(cause instanceof Error ? cause.message : String(cause));
            setState("idle");
          },
        );
      }}
    >
      {busy ? <LoaderCircle className="spin" size={14} /> : <Download size={14} />}
      Update
    </button>
  );
}

/** The CLI fold; `inline` rows carry their own fix, keyed by revision so a new stop starts fresh. */
function AgentCliFold({
  rows,
  inline,
  revision,
}: {
  rows: AgentCliRow[];
  inline: boolean;
  revision: number;
}) {
  const ready = rows.filter((row) => row.tone === "ready").length;
  const needsAction = rows.some((row) => row.tone === "needs" || row.tone === "failed");
  const [open, setOpen] = useState(needsAction);
  useEffect(() => {
    if (needsAction) setOpen(true);
  }, [needsAction]);
  const tone = agentCliFoldTone(rows);
  return (
    <details
      className="provisioning-check provisioning-cli-fold"
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>
        <span className={`provisioning-mark ${CLI_MARKS[tone]}`} />
        <span className="provisioning-check-name">
          <Bot size={14} aria-hidden />
          Agent CLIs
        </span>
        <span className={`provisioning-check-state ${CLI_MARKS[tone]}`}>
          {ready === rows.length ? "Ready" : `${ready}/${rows.length} ready`}
          <ChevronDown size={14} aria-hidden />
        </span>
      </summary>
      <div className="provisioning-cli-rows">
        {rows.map((row) => {
          const action = inline && (row.need === "sign_in" || row.need === "update");
          return (
            <div
              key={`${row.key}:${revision}`}
              className="provisioning-cli-row"
              title={row.facts || undefined}
            >
              <span className={`provisioning-mark ${CLI_MARKS[row.tone]}`} />
              <span>
                {row.label}
                {row.version && <code>{row.version}</code>}
              </span>
              <span className={`provisioning-check-state ${CLI_MARKS[row.tone]}`}>
                {!action ? (
                  row.state
                ) : row.need === "sign_in" ? (
                  <CliSignIn row={row} />
                ) : (
                  <CliUpdate row={row} />
                )}
              </span>
              {row.detail && !action && <p className="provisioning-check-note">{row.detail}</p>}
            </div>
          );
        })}
      </div>
    </details>
  );
}

export function ProvisioningStatus({
  request,
  spaceMachines = [],
  busy,
  onSetup,
  onCancel,
  onComplete,
}: {
  request: ProjectProvisioningResponse;
  spaceMachines?: SpaceMachine[];
  busy: string | null;
  onSetup: () => void;
  onCancel: () => void;
  onComplete: (inviteUserIds: string[]) => void;
}) {
  const [invitees, setInvitees] = useState<string[]>([]);
  const grantPending = request.repositories.some((repository) => repository.deploy_key_grant);
  const cliRows = agentCliRows(
    request.provider_checks,
    (machineId) => machineCardName(spaceMachines, machineId),
    request.setup_running,
  );
  const stopRow =
    request.provider_stop && request.cancelled_at === null
      ? cliRows.find((row) => row.need !== null)
      : undefined;
  const inlineStop = stopRow !== undefined && stopRow.need !== "connection";
  const stopTitle = inlineStop ? agentCliStopTitle(cliRows) : null;
  return (
    <div className="setup-section provisioning-status">
      <SectionHeading
        eyebrow={request.target_project_id ? "Repository setup" : "Adding your RCP project"}
        title={request.name ?? "Shared project setup"}
      />
      <div
        className={`provisioning-state ${provisioningTone(request)}`}
        role="status"
        title={stopTitle ? undefined : (request.next_action ?? undefined)}
      >
        <span className="provisioning-state-dot" />
        <strong>{stopTitle ?? request.operator_action?.title ?? request.status_label}</strong>
      </div>
      {request.diagnostic && (
        <div className="setup-error" role="alert">
          <TriangleAlert size={16} />
          <span>{request.diagnostic}</span>
        </div>
      )}

      {(request.can_start_setup || request.can_cancel) && (
        <div className="provisioning-controls">
          {request.can_start_setup && (
            <button
              className="button primary provisioning-setup-button"
              type="button"
              disabled={busy !== null || request.setup_running}
              onClick={onSetup}
            >
              {busy === "setup" || request.setup_running ? (
                <LoaderCircle className="spin" size={16} />
              ) : (
                <Play size={16} />
              )}
              {request.setup_started_at === null || request.setup_running
                ? "Set up"
                : "Resume setup"}
            </button>
          )}
          {request.can_cancel && (
            <button
              className="button secondary"
              type="button"
              disabled={busy !== null}
              onClick={onCancel}
            >
              Cancel request
            </button>
          )}
        </div>
      )}

      {request.operator_action && !grantPending && !inlineStop && (
        <OperatorActionPanel step={request.operator_action} resumesInPage />
      )}

      <section className="provisioning-checklist" aria-label="Setup checks">
        {request.machines.map((machine) => {
          const card = spaceMachines.find((item) => item.machine_id === machine.machine_id);
          return (
            <CheckRow
              key={machine.machine_id}
              mark={checkMark(machine, request.setup_running)}
              icon={<Server size={14} aria-hidden />}
              name={card?.name ?? machine.machine_id}
              state={machine.status_label}
              title={[
                card && machineHostLabel(card.host, "team"),
                card?.os_account,
                machine.resolved_central_root ?? machine.intended_central_root,
              ]
                .filter(Boolean)
                .join("\n")}
            />
          );
        })}
        {request.repositories.map((repository) => (
          <CheckRow
            key={repository.alias}
            mark={
              repository.deploy_key_grant ? "needs" : checkMark(repository, request.setup_running)
            }
            icon={<FolderGit2 size={14} aria-hidden />}
            name={repository.repository?.identity ?? repository.alias}
            state={repository.deploy_key_grant ? "Needs deploy key" : repository.status_label}
            title={[
              repository.repository && repository.alias,
              request.kind === "add_repository" &&
                (repository.count_as_project_truth
                  ? "Counts as project truth"
                  : "Outside project truth"),
              repository.source_kind !== "server_only" && gitWriteFact(repository.write_verified),
              repository.resolved_path ?? repository.intended_path,
            ]
              .filter(Boolean)
              .join("\n")}
          >
            {repository.source_kind === "server_only" && (
              <p className="provisioning-check-note">Server only. Its code is not backed up.</p>
            )}
            {repository.deploy_key_grant && <DeployKeyGrant grant={repository.deploy_key_grant} />}
            {repository.diagnostic && (
              <p className="provisioning-check-diagnostic">{repository.diagnostic}</p>
            )}
            {request.cancelled_at !== null &&
              request.cancellation_disposition === "prepared_state_preserved" &&
              repository.deploy_key_label &&
              repository.settings_url && (
                <p className="provisioning-check-diagnostic">
                  <a href={repository.settings_url} target="_blank" rel="noreferrer">
                    Remove deploy key
                  </a>{" "}
                  <code>{repository.deploy_key_label}</code>
                </p>
              )}
          </CheckRow>
        ))}
        {request.provider_checks.length > 0 && (
          <AgentCliFold rows={cliRows} inline={inlineStop} revision={request.revision} />
        )}
      </section>

      {request.final_review && (
        <section className="provisioning-final-review">
          <h2>Final review</h2>
          <p>{finalReviewSummary(request)}</p>
          {request.can_review && request.kind === "create_team_project" && (
            <InvitePicker selected={invitees} onChange={setInvitees} />
          )}
          {request.can_review && (
            <button
              className="button primary"
              type="button"
              disabled={busy !== null}
              onClick={() => onComplete(invitees)}
            >
              {busy === "complete" ? (
                <LoaderCircle className="spin" size={14} />
              ) : (
                <Check size={14} />
              )}{" "}
              {request.kind === "add_repository" || request.kind === "connect_repository"
                ? "Confirm repository"
                : "Confirm and create project"}
            </button>
          )}
        </section>
      )}
    </div>
  );
}
