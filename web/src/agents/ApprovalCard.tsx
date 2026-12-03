import {
  ChevronRight,
  Files,
  FlaskConical,
  GitMerge,
  Lightbulb,
  LoaderCircle,
  LockKeyhole,
  Rocket,
  RotateCw,
  type LucideIcon,
} from "lucide-react";
import { useRef, useState, type ReactNode } from "react";
import { AskedTime } from "../chat/QuestionCard";
import { ApiError, refreshProposal } from "../core/api";
import { errorMessage } from "../core/errors";
import { MAIN_GRAPH, projectViewHash } from "../core/graphTarget";
import type {
  AgentQuestion,
  ApprovalCard,
  ApprovalCardKind,
  ApprovalCardResult,
  ProposalCardView,
} from "../core/types";
import { approvalCardDetails, approvalCardTitle, askedCardOpen } from "./agentThreadModel";
import { taskCardView } from "./taskCardModel";
import { decideProposalCard, resolveApprovalCard } from "./agentThreadsApi";

const ICONS: Record<ApprovalCardKind, LucideIcon> = {
  proposal: Lightbulb,
  truth_scope: LockKeyhole,
  experiment_start: FlaskConical,
  auto_research: Rocket,
  merge_branch: GitMerge,
  merge_episode: GitMerge,
};

export type Busy = "approve" | "decline" | null;

const BUSY_LABELS = { approve: "Approving", decline: "Declining" } as const;

function capitalized(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** A tap guard that holds from the tap itself, before any render. */
function useTapGuard(): () => (() => void) | null {
  const held = useRef(false);
  return () => {
    if (held.current) return null;
    held.current = true;
    return () => {
      held.current = false;
    };
  };
}

/**
 * One approval card as the member sees it: open with its buttons, or settled to one
 * line. It decides nothing itself; its adapter runs each tap. A card with a `body`
 * shows it always, in place of See details, and names its own chip and buttons.
 * `actions` replaces the buttons, on a settled card too; `onOpen` makes the head
 * the control that folds and unfolds the card.
 */
export function ApprovalCardShell({
  icon: Icon,
  title,
  state,
  stateLabel,
  project,
  chip,
  askedAt,
  details,
  body,
  className,
  approveLabel = "Approve",
  declineLabel = "Decline",
  approveDisabled = false,
  declineDisabled = false,
  error,
  busy,
  running,
  onApprove,
  onDecline,
  actions,
  tone,
  sub,
  cardId,
  onOpen,
}: {
  icon: LucideIcon;
  title: string;
  askedAt: string;
  /** "pending" while open, else the settled outcome. */
  state: string;
  stateLabel: string;
  project: { id: string; name: string } | null;
  /** Shown under the title whether open or settled, in place of the project chip. */
  chip?: ReactNode;
  details?: ReactNode;
  body?: ReactNode;
  className?: string;
  approveLabel?: string;
  declineLabel?: string;
  approveDisabled?: boolean;
  declineDisabled?: boolean;
  error: string | null;
  busy?: Busy;
  running?: boolean;
  onApprove?: () => void;
  onDecline?: () => void;
  actions?: ReactNode;
  /** The run tone the state badge takes. */
  tone?: string | null;
  /** One quiet line under the head. */
  sub?: ReactNode;
  /** Names the card so a pane row can scroll to it. */
  cardId?: string;
  onOpen?: () => void;
}) {
  const [toggled, setOpen] = useState(false);
  const open = toggled || body !== undefined;
  const pending = state === "pending";
  const Head = onOpen ? "button" : "div";
  return (
    <section
      className={`approval-card${open ? " open" : ""}${className ? ` ${className}` : ""}`}
      tabIndex={-1}
      data-state={state}
      data-tone={tone ?? undefined}
      data-task-card={cardId}
      aria-label={title}
    >
      <Head
        className="approval-head"
        {...(onOpen ? { type: "button", "aria-expanded": open, onClick: onOpen } : {})}
      >
        <span className="approval-icon" aria-hidden="true">
          <Icon size={pending ? 16 : 14} />
        </span>
        <div className="approval-title">
          <strong>{title}</strong>
          {chip}
          {!chip && project && pending && (
            <a
              className="entity-chip project"
              href={`#/projects/${encodeURIComponent(project.id)}`}
            >
              <Files size={11} aria-hidden="true" />
              {project.name}
            </a>
          )}
        </div>
        {busy === undefined || !pending ? (
          <span className="question-state">{capitalized(stateLabel)}</span>
        ) : (
          <span className="question-state swap">
            <span>{busy ? BUSY_LABELS[busy] : capitalized(stateLabel)}</span>
            <span aria-hidden="true">{BUSY_LABELS.approve}</span>
            <span aria-hidden="true">{BUSY_LABELS.decline}</span>
          </span>
        )}
        <AskedTime at={askedAt} />
      </Head>
      {sub && <p className="approval-sub">{sub}</p>}
      {body ?? (open && <div className="approval-details">{details}</div>)}
      {error && (
        <p className="approval-error" role="alert">
          {error}
        </p>
      )}
      {actions !== undefined && actions !== null && (
        <div className="approval-actions">{actions}</div>
      )}
      {actions === undefined && pending && (
        <div className="approval-actions">
          {body === undefined && (
            <button
              className="approval-see"
              type="button"
              aria-expanded={open}
              onClick={() => setOpen(!open)}
            >
              See details
              <ChevronRight size={14} aria-hidden="true" />
            </button>
          )}
          <button
            className="button secondary"
            type="button"
            disabled={running || declineDisabled}
            onClick={onDecline}
          >
            {busy === "decline" && <LoaderCircle className="spin" size={14} />}
            {declineLabel}
          </button>
          <button
            className="button primary"
            type="button"
            disabled={running || approveDisabled}
            onClick={onApprove}
          >
            {(busy === "approve" || (running && busy === null)) && (
              <LoaderCircle className="spin" size={14} />
            )}
            {approveLabel}
          </button>
        </div>
      )}
    </section>
  );
}

/** Where an asked card stands, read from the server's card state and settled outcome. */
export function askedCardState(
  question: AgentQuestion,
  card: ApprovalCard,
): { pending: boolean; state: string; stateLabel: string } {
  const view = taskCardView(card);
  const withdrawn = view.open && !askedCardOpen(question);
  if (withdrawn)
    return {
      pending: false,
      state: question.answer?.split(":")[0] ?? "answered",
      stateLabel: question.answer ?? "",
    };
  return { pending: view.state === "pending", state: view.state, stateLabel: view.label };
}

/**
 * A protected act the agent asked for. Only this tap resolves it: Approve runs the
 * human route as the member, and Decline answers the question. Neither is a tool.
 */
export function AskedApprovalCard({
  question,
  card,
  projectName,
  onResolved,
}: {
  question: AgentQuestion;
  card: ApprovalCard;
  projectName: string | null;
  onResolved: (result: ApprovalCardResult | null) => void | Promise<unknown>;
}) {
  const [busy, setBusy] = useState<Busy>(null);
  const [declined, setDeclined] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const tap = useTapGuard();
  const server = askedCardState(question, card);
  const { state, stateLabel } =
    declined && server.pending ? { state: "declined", stateLabel: "Declined" } : server;
  const decide = async (decision: "approve" | "decline") => {
    const release = tap();
    if (!release) return;
    setBusy(decision);
    setDeclined(decision === "decline");
    setError(null);
    let result: ApprovalCardResult | null = null;
    try {
      result = await resolveApprovalCard(question.question_id, {
        decision,
        pinned_sha256: card.pinned_sha256,
      });
      if (result.outcome !== "declined") setDeclined(false);
    } catch (failure) {
      // Another tap took the card; its outcome arrives with the refresh.
      if (!(failure instanceof ApiError && failure.code === "card_taken")) {
        setDeclined(false);
        setError(errorMessage(failure));
      }
    }
    try {
      await onResolved(result);
    } finally {
      setBusy(null);
      setDeclined(false);
      release();
    }
  };
  return (
    <ApprovalCardShell
      icon={ICONS[card.kind]}
      title={approvalCardTitle(card)}
      state={state}
      stateLabel={stateLabel}
      project={projectName ? { id: card.action.project_id, name: projectName } : null}
      askedAt={question.created_at}
      details={
        <>
          {question.question && <p>{question.question}</p>}
          <dl>
            {approvalCardDetails(card).map(([label, value]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
        </>
      }
      error={error}
      busy={busy}
      running={card.state === "running" || busy !== null}
      onApprove={() => void decide("approve")}
      onDecline={() => void decide("decline")}
    />
  );
}

const PROPOSAL_DETAILS: Array<[keyof ProposalCardView["proposal"]["card"], string]> = [
  ["situation_cold", "Situation"],
  ["why_human_now", "Why now"],
  ["consequences", "Consequences"],
  ["decision_needed", "Decision needed"],
];

const QUIET_OUTCOMES = {
  stale: "Out of date",
  approved: "Already approved",
  rejected: "Already declined",
} as const;

/** The Inbox's Refresh: one server-keyed light chat, opened once it starts. */
function RefreshStaleProposal({ view }: { view: ProposalCardView }) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const run = async () => {
    setBusy(true);
    setFailure(null);
    try {
      const { chat_id } = await refreshProposal(
        `/api/projects/${encodeURIComponent(view.project_id)}`,
        view.proposal.id,
      );
      window.location.hash = projectViewHash(view.project_id, MAIN_GRAPH, "chats", {
        chatId: chat_id,
      });
    } catch (error) {
      setFailure(errorMessage(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <button
      type="button"
      className={`icon-button proposal-refresh${failure ? " failed" : ""}`}
      aria-label="Refresh proposal"
      title={failure ?? "Refresh proposal"}
      disabled={busy}
      onClick={() => void run()}
    >
      <RotateCw size={14} />
    </button>
  );
}

/**
 * A pending Proposal a turn of this thread raised, drawn live by the server. A tap
 * decides it as the member, the same as an Inbox decision.
 */
export function ProposalApprovalCard({
  view,
  showProject,
  onDecided,
  onChanged,
}: {
  view: ProposalCardView;
  showProject: boolean;
  onDecided: () => void;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState<Busy>(null);
  const [error, setError] = useState<string | null>(null);
  const [quiet, setQuiet] = useState<keyof typeof QUIET_OUTCOMES | null>(null);
  const tap = useTapGuard();
  const title = `Approve Proposal: ${view.proposal.title}?`;
  const shown = quiet ?? (view.stale ? "stale" : null);
  if (shown)
    return (
      <div className="approval-quiet" role="status" title={title} tabIndex={-1}>
        <span>{QUIET_OUTCOMES[shown]}</span>
        {shown === "stale" && view.stale && view.refreshable && (
          <RefreshStaleProposal view={view} />
        )}
        {shown === "stale" && (
          <a href={projectViewHash(view.project_id, MAIN_GRAPH, "attention")}>Open Inbox</a>
        )}
      </div>
    );
  const decide = async (decision: "approve" | "decline") => {
    const release = tap();
    if (!release) return;
    setBusy(decision);
    setError(null);
    const result = await decideProposalCard(
      view.project_id,
      view.proposal.id,
      decision === "approve" ? "approved" : "rejected",
    );
    setBusy(null);
    release();
    if (result.outcome === "decided") onDecided();
    else if (result.outcome === "already") setQuiet(result.status);
    else if (result.outcome === "gone") setQuiet("stale");
    else if (result.outcome === "retry") setError("Try again");
    else if (result.outcome === "refused") setError(result.reason);
    onChanged();
  };
  return (
    <ApprovalCardShell
      icon={Lightbulb}
      title={title}
      state="pending"
      stateLabel="Needs you"
      project={showProject ? { id: view.project_id, name: view.project_name } : null}
      askedAt={view.turn_created_at}
      details={
        <>
          <dl className="approval-prose">
            {PROPOSAL_DETAILS.map(([field, label]) =>
              view.proposal.card?.[field] ? (
                <div key={field}>
                  <dt>{label}</dt>
                  <dd>{view.proposal.card[field]}</dd>
                </div>
              ) : null,
            )}
          </dl>
          {view.changes.length > 0 && (
            <ul className="approval-changes">
              {view.changes.map((change, index) => (
                <li key={`${index}:${change.text}`}>
                  {change.label && <strong>{change.label}</strong>}
                  {change.before != null && <span>{change.before} → </span>}
                  <span>{change.text}</span>
                </li>
              ))}
            </ul>
          )}
        </>
      }
      error={error}
      busy={busy}
      running={busy !== null}
      onApprove={() => void decide("approve")}
      onDecline={() => void decide("decline")}
    />
  );
}
