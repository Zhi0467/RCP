import { useAgentLinks } from "./spaceAgentLinks";
import {
  Check,
  ChevronRight,
  Files,
  FlaskConical,
  GitMerge,
  Lightbulb,
  LoaderCircle,
  LockKeyhole,
  MessageSquare,
  Rocket,
  RotateCw,
  Split,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { chatsResourceKey } from "../chat/chatResources";
import { AskedTime } from "../chat/QuestionCard";
import { ApiError, refreshProposal } from "../core/api";
import { errorMessage } from "../core/errors";
import { BranchTag } from "../core/BranchTag";
import { projectViewHash } from "../core/graphTarget";
import { resourceKeyId } from "../core/resourceStore";
import { useRefreshRuntime } from "../core/useResource";
import type {
  AgentQuestion,
  ApprovalCard,
  ApprovalCardKind,
  ApprovalCardResult,
  DecisionBallotView,
  GraphTargetRef,
  ProposalCardView,
} from "../core/types";
import { approvalCardDetails, approvalCardTitle, askedCardOpen } from "./agentThreadModel";
import { nodeLink } from "./EpisodePlanCard";
import { taskCardView } from "./taskCardModel";
import { decideProposalCard, parkProposal, resolveApprovalCard } from "./agentThreadsApi";
import { proposalCardKey, unsettleAgentCard } from "./useAgentCards";

const ICONS: Record<ApprovalCardKind, LucideIcon> = {
  proposal: Lightbulb,
  truth_scope: LockKeyhole,
  experiment_start: FlaskConical,
  auto_research: Rocket,
  merge_branch: GitMerge,
  merge_episode: GitMerge,
};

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
  needsYou,
  stateLabel,
  project,
  branch,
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
  running,
  onApprove,
  onDecline,
  extraAction,
  actions,
  tone,
  sub,
  cardId,
  onOpen,
  onReveal,
}: {
  icon: LucideIcon;
  title: string;
  askedAt: string;
  /** "pending" while open, else the settled outcome. */
  state: string;
  /** Open and the member's to act on: the transcript's open-card count includes it. */
  needsYou?: boolean;
  stateLabel: string;
  project: { id: string; name: string } | null;
  /** Shown after the project chip while open. */
  branch?: ReactNode;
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
  running?: boolean;
  /** Approve is left out without it. */
  onApprove?: () => void;
  onDecline?: () => void;
  /** One more button, between Decline and Approve. */
  extraAction?: ReactNode;
  actions?: ReactNode;
  /** The run tone the state badge takes. */
  tone?: string | null;
  /** One quiet line under the head. */
  sub?: ReactNode;
  /** Names the card so a pane row can scroll to it. */
  cardId?: string;
  onOpen?: () => void;
  /** Unfolds the card when a pane row or a tap on the card itself focuses it. */
  onReveal?: () => void;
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
      data-needs-you={needsYou || undefined}
      data-tone={tone ?? undefined}
      data-task-card={cardId}
      aria-label={title}
      onFocus={onReveal && ((event) => event.target === event.currentTarget && onReveal())}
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
          {pending && branch}
        </div>
        <span className="question-state">{capitalized(stateLabel)}</span>
        <AskedTime at={askedAt} />
      </Head>
      {sub && <p className="approval-sub">{sub}</p>}
      {body ?? (open && details !== undefined && <div className="approval-details">{details}</div>)}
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
            {declineLabel}
          </button>
          {extraAction}
          {onApprove && (
            <button
              className="button primary"
              type="button"
              disabled={running || approveDisabled}
              onClick={onApprove}
            >
              {running && <LoaderCircle className="spin" size={14} />}
              {approveLabel}
            </button>
          )}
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
  const [decided, setDecided] = useState<"approve" | "decline" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const tap = useTapGuard();
  const server = askedCardState(question, card);
  const { state, stateLabel } =
    decided && server.pending
      ? decided === "approve"
        ? { state: "approved", stateLabel: "Approved" }
        : { state: "declined", stateLabel: "Declined" }
      : server;
  const decide = async (decision: "approve" | "decline") => {
    const release = tap();
    if (!release) return;
    setDecided(decision);
    setError(null);
    let result: ApprovalCardResult | null = null;
    try {
      result = await resolveApprovalCard(question.question_id, {
        decision,
        pinned_sha256: card.pinned_sha256,
      });
      if (result.outcome !== (decision === "approve" ? "approved" : "declined")) setDecided(null);
    } catch (failure) {
      // Another tap took the card; its outcome arrives with the refresh.
      if (!(failure instanceof ApiError && failure.code === "card_taken")) {
        setDecided(null);
        setError(errorMessage(failure));
      }
    }
    try {
      await onResolved(result);
    } finally {
      setDecided(null);
      release();
    }
  };
  return (
    <ApprovalCardShell
      icon={ICONS[card.kind]}
      title={approvalCardTitle(card)}
      state={state}
      needsYou={state === "pending"}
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
      running={card.state === "running"}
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

type QuietOutcome = keyof typeof QUIET_OUTCOMES;

/** What a Proposal card decided at once shows when it comes back, by card key. */
const rolledBack = new Map<string, { error?: string; quiet?: QuietOutcome }>();

/** Refresh starts one server-keyed light chat and stays in place; Open chat enters it. */
function RefreshStaleProposal({
  view,
  onStarted,
}: {
  view: ProposalCardView;
  onStarted: (chatId: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const run = async () => {
    setBusy(true);
    setFailure(null);
    try {
      const { chat_id } = await refreshProposal(
        `/api/projects/${encodeURIComponent(view.project_id)}`,
        view.proposal.id,
        view.graph_target,
      );
      onStarted(chat_id);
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

function ProposalRefreshing({ view, chatId }: { view: ProposalCardView; chatId: string }) {
  const links = useAgentLinks();
  return (
    <span className="proposal-refreshing">
      <LoaderCircle size={14} className="spin" aria-hidden />
      <span>Agent refreshing</span>
      <a
        className="icon-button"
        aria-label="Open chat"
        title="Open chat"
        href={links.chat(
          chatId,
          projectViewHash(view.project_id, view.graph_target, "chats", { chatId }),
        )}
      >
        <MessageSquare size={14} />
      </a>
    </span>
  );
}

function ProposalDetails({ view }: { view: ProposalCardView }) {
  return (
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
      {view.changes.length > 0 && <ProposalChanges changes={view.changes} />}
    </>
  );
}

function ProposalChanges({ changes }: { changes: ProposalCardView["changes"] }) {
  return (
    <ul className="approval-changes">
      {changes.map((change, index) => (
        <li key={`${index}:${change.text}`}>
          {change.label && <strong>{change.label}</strong>}
          {change.before != null && <span>{change.before} → </span>}
          <span>{change.text}</span>
        </li>
      ))}
    </ul>
  );
}

function DecisionBallot({
  ballot,
  changes,
}: {
  ballot: DecisionBallotView;
  changes: ProposalCardView["changes"];
}) {
  return (
    <div className="approval-details proposal-ballot">
      <div className="decision-choice-options">
        {ballot.options.map((option) => {
          const selected = option === ballot.selected_option;
          return (
            <div
              key={option}
              className={`decision-choice-option${selected ? " selected" : ""}`}
              aria-current={selected || undefined}
            >
              <span className="proposal-ballot-mark" aria-hidden="true">
                {selected && <Check size={12} strokeWidth={3} />}
              </span>
              <span className="decision-choice-option-label">{option}</span>
            </div>
          );
        })}
      </div>
      {ballot.rationale && <p className="proposal-ballot-rationale">{ballot.rationale}</p>}
      {ballot.consequences.length > 0 && (
        <ul className="proposal-ballot-consequences" title="Consequences">
          {ballot.consequences.map((consequence) => (
            <li key={consequence}>{consequence}</li>
          ))}
        </ul>
      )}
      {changes.length > 0 && <ProposalChanges changes={changes} />}
    </div>
  );
}

/** Opens one node of a card's graph: in place where the view shows that graph, else in a new tab. */
export type NodeOpener = (projectId: string, target: GraphTargetRef) => (nodeId: string) => void;

const newTabNodeOpener: NodeOpener = (projectId, target) => (nodeId) =>
  void window.open(nodeLink(projectId, target, nodeId), "_blank", "noopener");

function proposalCardTitle(view: ProposalCardView): string {
  return view.decision?.question ?? `Approve Proposal: ${view.proposal.title}?`;
}

/** A parked Proposal's row in the chat's pane; a tap shows its card. */
export function ProposalPaneRow({ view, onShow }: { view: ProposalCardView; onShow: () => void }) {
  const title = proposalCardTitle(view);
  return (
    <li className="task-row" data-phase="parked">
      <div className="task-row-line">
        <button type="button" className="task-row-main" onClick={onShow}>
          <span className="approval-icon" aria-hidden="true">
            <Lightbulb size={14} />
          </span>
          <strong title={title}>{title}</strong>
          <span className="question-state">Parked</span>
        </button>
      </div>
    </li>
  );
}

/**
 * A pending Proposal, drawn live by the server, the same in a chat and the Inbox. A tap
 * decides it as the member; Park for later folds it to one line until Unpark. Parked wins
 * over stale: only after Unpark does a stale card offer Refresh.
 */
export function ProposalApprovalCard({
  view,
  showProject,
  showBranch,
  onDecided,
  onChanged,
  nodeOpener = newTabNodeOpener,
}: {
  view: ProposalCardView;
  showProject: boolean;
  /** The card's graph differs from the chat's. */
  showBranch: boolean;
  onDecided: () => void;
  onChanged: () => void;
  nodeOpener?: NodeOpener;
}) {
  const key = proposalCardKey(view);
  const [parking, setParking] = useState(false);
  const [error, setError] = useState<string | null>(() => rolledBack.get(key)?.error ?? null);
  const [quiet, setQuiet] = useState<QuietOutcome | null>(() => rolledBack.get(key)?.quiet ?? null);
  const [parkedHere, setParkedHere] = useState<{
    source: ProposalCardView;
    to: boolean;
  } | null>(null);
  const [refreshedHere, setRefreshedHere] = useState<{
    source: ProposalCardView;
    chatId: string;
  } | null>(null);
  const [expanded, setExpanded] = useState(false);
  const tap = useTapGuard();
  const { store } = useRefreshRuntime();
  useEffect(() => {
    rolledBack.delete(key);
  }, [key]);
  const changed = () => {
    store.invalidate(resourceKeyId(chatsResourceKey(view.project_id)));
    onChanged();
  };
  const title = proposalCardTitle(view);
  if (quiet)
    return (
      <div className="approval-quiet" role="status" title={title} tabIndex={-1}>
        <span>
          {QUIET_OUTCOMES[quiet]}: {view.proposal.title}
        </span>
        {quiet === "stale" && (
          <a href={projectViewHash(view.project_id, view.graph_target, "attention")}>Open Inbox</a>
        )}
      </div>
    );
  const parked = parkedHere?.source === view ? parkedHere.to : view.parked;
  const refreshingChat =
    refreshedHere?.source === view ? refreshedHere.chatId : view.refreshing_chat_id;
  const folded = parked && !expanded;
  const decide = async (decision: "approve" | "decline") => {
    const release = tap();
    if (!release) return;
    setError(null);
    onDecided();
    const result = await decideProposalCard(
      view.project_id,
      view.proposal.id,
      view.graph_target,
      decision === "approve" ? "approved" : "rejected",
    );
    release();
    const back =
      result.outcome === "already"
        ? { quiet: result.status }
        : result.outcome === "gone"
          ? { quiet: "stale" as const }
          : result.outcome === "retry"
            ? { error: "Try again" }
            : result.outcome === "refused"
              ? { error: result.reason }
              : null;
    if (back) {
      rolledBack.set(key, back);
      setQuiet(back.quiet ?? null);
      setError(back.error ?? null);
      unsettleAgentCard(key);
    }
    changed();
  };
  const park = async () => {
    const release = tap();
    if (!release) return;
    setParkedHere({ source: view, to: !parked });
    setExpanded(false);
    setParking(true);
    setError(null);
    try {
      const result = await parkProposal(
        view.project_id,
        view.proposal.id,
        view.graph_target,
        !parked,
      );
      setParkedHere({ source: view, to: result.parked });
    } catch (failure) {
      setParkedHere({ source: view, to: parked });
      setError(errorMessage(failure));
    }
    setParking(false);
    release();
    changed();
  };
  const parkButton = (
    <button
      className="button secondary"
      type="button"
      disabled={parking}
      aria-busy={parking || undefined}
      onClick={() => void park()}
    >
      {parked ? "Unpark" : "Park for later"}
    </button>
  );
  const ballot = view.decision;
  const chip = ballot && !parked && (
    <>
      {showProject && (
        <a
          className="entity-chip project"
          href={`#/projects/${encodeURIComponent(view.project_id)}`}
        >
          <Files size={11} aria-hidden="true" />
          {view.project_name}
        </a>
      )}
      <button
        type="button"
        className="entity-chip"
        onClick={() => nodeOpener(view.project_id, view.graph_target)(ballot.node_id)}
      >
        <Split size={11} aria-hidden="true" />
        {ballot.node_title}
      </button>
    </>
  );
  return (
    <ApprovalCardShell
      icon={Lightbulb}
      title={title}
      chip={chip || undefined}
      className={
        [
          parked ? `parked${folded ? " folded" : ""}` : view.stale ? "stale" : "",
          ballot ? "ballot" : "",
        ]
          .filter(Boolean)
          .join(" ") || undefined
      }
      cardId={proposalCardKey(view)}
      onReveal={parked ? () => setExpanded(true) : undefined}
      state="pending"
      needsYou={!parked}
      stateLabel={
        parked ? "Parked" : refreshingChat ? "Refreshing" : view.stale ? "Out of date" : "Needs you"
      }
      project={showProject ? { id: view.project_id, name: view.project_name } : null}
      branch={
        showBranch && (
          <BranchTag refs={null} target={view.graph_target} name={view.branch_name ?? undefined} />
        )
      }
      askedAt={view.turn_created_at}
      onOpen={parked ? () => setExpanded(!expanded) : undefined}
      details={folded || ballot ? undefined : <ProposalDetails view={view} />}
      body={
        ballot && !folded ? <DecisionBallot ballot={ballot} changes={view.changes} /> : undefined
      }
      actions={folded ? null : undefined}
      error={error}
      running={parking}
      onApprove={view.stale ? undefined : () => void decide("approve")}
      onDecline={() => void decide("decline")}
      extraAction={
        view.stale && !parked ? (
          refreshingChat ? (
            <ProposalRefreshing view={view} chatId={refreshingChat} />
          ) : (
            view.refreshable && (
              <RefreshStaleProposal
                view={view}
                onStarted={(chatId) => {
                  setRefreshedHere({ source: view, chatId });
                  changed();
                }}
              />
            )
          )
        ) : (
          parkButton
        )
      }
    />
  );
}
