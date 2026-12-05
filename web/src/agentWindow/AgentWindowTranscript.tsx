import { Fragment, useEffect, useMemo, useState, type ReactNode } from "react";
import {
  ChevronRight,
  History,
  Inbox,
  LoaderCircle,
  RotateCcw,
  ScrollText,
  TriangleAlert,
} from "lucide-react";
import {
  localClock,
  timeDividerLabel,
  turnCommands,
  turnSteps,
  turnStepsSummary,
} from "../agents/agentThreadModel";
import {
  isActiveTask,
  isNewestOfTurnClass,
  orderTranscriptLines,
  pausedTaskText,
  taskKindLabel,
  turnEndLineIds,
  type TaskTranscriptLine,
} from "../agents/agentTasks";
import { taskCardView } from "../agents/taskCardModel";
import type {
  AgentArtifactDescriptor,
  AgentQuestion,
  AgentTask,
  ArtifactEditOutcome,
  GraphNode,
  GraphUpdateRecovery,
  GraphUpdateResult,
  TurnOutcome,
} from "../core/types";
import type { GlossaryIndex } from "../graph/glossary";
import { ReplyLinkButton } from "../core/ReplyLinkButton";
import { CHAT_USER_MESSAGE_COLLAPSE_THRESHOLD, THREAD_TIME_GAP_MINUTES } from "../core/uiConstants";
import { MarkdownAnswer } from "../core/chatMarkdown";
import { TaskActionButton } from "../agents/taskActions";
import { LimitTaskRow } from "../agents/LimitTaskRow";
import { BrowserTurnNotice } from "../core/BrowserControls";
import {
  ArtifactCommentQuotes,
  SentCommentQuotes,
  artifactCommentLead,
} from "../chat/ArtifactCommentQuotes";
import { SentAttachments } from "../chat/SentAttachments";
import { CompactionDivider } from "../chat/AgentStatusStrip";
import { compactionAnchors } from "../chat/agentStatusModel";
import { questionTranscript } from "../chat/questions";
import { isPlanCardQuestion } from "../agents/experimentPlanModel";
import { cardTurnId } from "../agents/taskCardModel";
import { turnOutcomeChip } from "../chat/turnOutcome";
import type { AgentWindowEndpoints } from "./agentWindowEndpoints";
import type { useAgentWindowArtifacts } from "./useAgentWindowArtifacts";
import type { PendingAgentWindowTurn } from "./useAgentWindowLines";
import { AgentWindowResend } from "./AgentWindowResend";
import { TurnBranchButton } from "../chat/TurnBranchButton";

interface Props {
  transcript: TaskTranscriptLine[];
  tasks: AgentTask[];
  questions: AgentQuestion[];
  endpoints: AgentWindowEndpoints;
  artifacts: ReturnType<typeof useAgentWindowArtifacts>;
  compactionByLine: ReturnType<typeof compactionAnchors>;
  continuedTaskIds: Set<string>;
  latestGraphReceiptLineIds: Set<string>;
  renderQuestion?: (question: AgentQuestion) => ReactNode;
  /** The owner's cards that are not this transcript's questions, such as relayed ones. */
  cards?: readonly TranscriptCard[];
  /** An Experiment plan card, drawn inside its turn's answer so reply comments reach its text. */
  renderPlanCard?: (question: AgentQuestion) => ReactNode;
  lineLead?: (line: TaskTranscriptLine, task: AgentTask | undefined) => ReactNode;
  lineClassName?: (line: TaskTranscriptLine) => string;
  humanLead?: (line: TaskTranscriptLine) => ReactNode;
  humanBody?: (line: TaskTranscriptLine) => ReactNode | undefined;
  /** An agent-side line its owner renders itself, such as a structured wake report. */
  agentBody?: (line: TaskTranscriptLine) => ReactNode | undefined;
  /** What started a wake; a board chat names only watchers. */
  triggerChip?: (line: TaskTranscriptLine) => ReactNode;
  /** A window that shows browser loss once elsewhere keeps it off each turn. */
  browserNotices?: boolean;
  agentProgress?: (line: TaskTranscriptLine, task: AgentTask | undefined) => ReactNode;
  /** What the owner ends a line with, such as the cards its turn produced. */
  lineTrail?: (line: TaskTranscriptLine) => ReactNode;
  stopControl?: ReactNode;
  footer?: ReactNode;
  /** A project chat's `main` or `branch:<id>`; its replies then offer a share link. */
  replyLinkGraphTarget?: string;
  showModes?: boolean;
  nodes?: Readonly<Record<string, GraphNode>>;
  glossaryIndex?: GlossaryIndex;
  onOpenNode?: (nodeId: string) => void;
  pendingTurn?: PendingAgentWindowTurn | null;
  onResend?: () => void;
  submitting?: boolean;
  readOnly?: boolean;
  graphChangesDisabled?: boolean;
  reviewPending?: boolean;
  repairingTaskId?: string | null;
  repairErrors?: Map<string, string>;
  onResumeTask?: (task: AgentTask) => void;
  onRetryTask?: (task: AgentTask) => void;
  onDeclineLimitResume?: (task: AgentTask) => Promise<void>;
  onInspectTask?: (taskId: string) => void;
  /** Opens a new chat cut at a finished turn the backend marks `can_branch`. */
  onBranchTurn?: (operationId: string, requestId: string) => Promise<void>;
  onOpenInbox?: () => void;
  onRepairGraphUpdate?: (taskId: string, action?: GraphUpdateRecovery) => Promise<void>;
}
const NO_NODES: Readonly<Record<string, GraphNode>> = {};
const NO_ERRORS = new Map<string, string>();
const NONE_IN_ANSWERS: ReadonlySet<string> = new Set();
const NO_CARDS: readonly TranscriptCard[] = [];
const NO_PLANS: ReadonlyMap<string, AgentQuestion[]> = new Map();

/** Shared turn bodies; owners supply their questions, progress, and controls. */
export function AgentWindowTranscript({
  transcript,
  tasks: relatedTasks,
  questions,
  endpoints,
  artifacts,
  compactionByLine,
  continuedTaskIds,
  latestGraphReceiptLineIds,
  renderQuestion,
  cards = NO_CARDS,
  renderPlanCard,
  lineLead,
  lineClassName,
  humanLead,
  humanBody,
  agentBody,
  triggerChip = watcherChip,
  browserNotices = true,
  agentProgress,
  lineTrail,
  stopControl,
  footer,
  replyLinkGraphTarget,
  showModes = true,
  nodes = NO_NODES,
  glossaryIndex,
  onOpenNode,
  pendingTurn = null,
  onResend,
  submitting = false,
  readOnly = false,
  graphChangesDisabled = false,
  reviewPending = false,
  repairingTaskId = null,
  repairErrors = NO_ERRORS,
  onResumeTask,
  onRetryTask,
  onDeclineLimitResume,
  onInspectTask,
  onBranchTurn,
  onOpenInbox,
  onRepairGraphUpdate,
}: Props) {
  const [expandedHumanMessageIds, setExpandedHumanMessageIds] = useState<Set<string>>(
    () => new Set(),
  );
  const [expiryClock, setExpiryClock] = useState(() => Date.now());
  const [timeShownIds, setTimeShownIds] = useState<Set<string>>(() => new Set());
  const relatedActive = relatedTasks.some(isActiveTask);
  const taskById = useMemo(
    () => new Map(relatedTasks.map((task) => [task.operation_id, task])),
    [relatedTasks],
  );
  const toggleHumanMessage = (messageId: string) =>
    setExpandedHumanMessageIds((current) => {
      const next = new Set(current);
      if (next.has(messageId)) next.delete(messageId);
      else next.add(messageId);
      return next;
    });
  useEffect(() => {
    if (!transcript.some((line) => line.attachments?.length)) return;
    const timer = window.setInterval(() => setExpiryClock(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, [transcript]);
  const plansByLine = renderPlanCard ? planCardPlacement(transcript, questions) : NO_PLANS;
  const liveRows = agentProgress
    ? []
    : relatedTasks
        .filter(
          (task) =>
            task.active &&
            !(pendingTurn?.error && pendingTurn.clientId === task.operation_id) &&
            !transcript.some((line) => line.running && line.taskId === task.operation_id),
        )
        .map((task): TaskTranscriptLine => ({
          lineId: `task:${task.operation_id}:running`,
          taskId: task.operation_id,
          timestamp: task.created_at,
          shownAt: null,
          role: "agent",
          text: "",
          running: true,
        }));
  const shownLines = liveRows.length
    ? orderTranscriptLines([...transcript, ...liveRows])
    : transcript;
  const turnEnds = turnEndLineIds(shownLines);
  const entries = agentWindowEntries(
    shownLines,
    questions,
    cards,
    new Set([...plansByLine.values()].flat().map((question) => question.question_id)),
  );
  const dividers = timeDividers(entries);
  const now = new Date();
  const toggleTime = (lineId: string, target: EventTarget) => {
    if (!(target instanceof Element) || !lineTapShowsTime(target, window.getSelection())) return;
    setTimeShownIds((current) => {
      const next = new Set(current);
      if (next.has(lineId)) next.delete(lineId);
      else next.add(lineId);
      return next;
    });
  };
  return (
    <>
      {entries.map((entry) => {
        if (entry.kind === "card")
          return (
            <Fragment key={entry.key}>
              {entry.question
                ? renderPlanCard && isPlanCardQuestion(entry.question)
                  ? renderPlanCard(entry.question)
                  : renderQuestion?.(entry.question)
                : entry.node}
            </Fragment>
          );
        if (entry.kind === "question")
          return (
            <Fragment key={entry.question.question_id}>{renderQuestion?.(entry.question)}</Fragment>
          );
        const line = entry.line;
        const messageId = line.lineId;
        const task = taskById.get(line.taskId);
        const activeLineTask = task && !line.steering && isActiveTask(task) ? task : null;
        const pausedLineTask =
          !line.steering &&
          task?.paused &&
          task.can_resume &&
          !continuedTaskIds.has(task.operation_id)
            ? task
            : null;
        // Only the newest turn's error row carries Retry; the header shows no second one.
        const retryLineTask =
          line.role === "error" &&
          task?.can_retry &&
          !task.can_resume &&
          isNewestOfTurnClass(task, relatedTasks)
            ? task
            : null;
        const limitLineTask =
          line.role === "error" &&
          task?.limit_reset &&
          !continuedTaskIds.has(task.operation_id) &&
          isNewestOfTurnClass(task, relatedTasks)
            ? task
            : null;
        const pendingLine = line.role === "human" && pendingTurn?.clientId === line.taskId;
        const failedTurn = pendingLine && pendingTurn?.error ? pendingTurn : null;
        const sentComments = line.sentComments;
        const collapsible =
          line.role === "human" &&
          (sentComments?.message ?? line.text).length > CHAT_USER_MESSAGE_COLLAPSE_THRESHOLD;
        const expanded = expandedHumanMessageIds.has(messageId);
        const artifactComments = line.artifactComments;
        const commentLead = artifactComments
          ? artifactCommentLead(line.text, artifactComments)
          : null;
        const compaction = compactionByLine.get(line.lineId);
        const ownBody = line.role === "agent" ? agentBody?.(line) : undefined;
        const plans = plansByLine.get(line.lineId) ?? [];
        const divider = dividers.get(line.lineId);
        const shownAt = lineTime(line);
        return (
          <Fragment key={line.lineId}>
            {compaction?.placement === "before" && (
              <CompactionDivider compactions={compaction.compactions} />
            )}
            {divider && (
              <div className="chat-time-divider">
                <time dateTime={divider.toISOString()}>{timeDividerLabel(divider, now)}</time>
              </div>
            )}
            <div
              className={`agent-chat-view-line ${limitLineTask ? "limit" : (lineClassName?.(line) ?? line.role)}${failedTurn ? " unsent" : ""}`}
              data-line-id={line.lineId}
              data-source={line.source ?? undefined}
              data-task-id={line.taskId}
              data-time-shown={timeShownIds.has(line.lineId) ? "" : undefined}
              onClick={
                shownAt || turnEnds.has(line.lineId)
                  ? (event) => toggleTime(line.lineId, event.target)
                  : undefined
              }
            >
              {lineLead?.(line, task)}
              {browserNotices && (
                <BrowserTurnNotice status={line.browserStatus} turnId={line.taskId} />
              )}
              {showModes && line.role === "human" && line.mode === "discuss" && (
                <span className="chat-turn-mode discuss">Discuss</span>
              )}
              {failedTurn && (
                <AgentWindowResend
                  error={failedTurn.error!}
                  disabled={submitting}
                  onResend={() => onResend?.()}
                />
              )}
              {triggerChip(line)}
              {ownBody !== undefined ? (
                ownBody
              ) : line.role === "agent" ? (
                line.running ? (
                  agentProgress ? (
                    agentProgress(line, activeLineTask ?? undefined)
                  ) : (
                    activeLineTask && (
                      <InlineTaskProgress
                        task={activeLineTask}
                        control={activeLineTask === relatedTasks.at(-1) ? stopControl : null}
                      />
                    )
                  )
                ) : (
                  (line.text || plans.length > 0) && (
                    <>
                      {agentProgress?.(line, task)}
                      <div className="chat-markdown chat-annotatable-answer">
                        {line.text && (
                          <MarkdownAnswer
                            text={line.text}
                            nodes={nodes}
                            glossaryIndex={glossaryIndex}
                            onOpenNode={onOpenNode}
                            onOpenRepositoryFileLink={(href) =>
                              void artifacts.openRepositoryFile(messageId, line.taskId, href)
                            }
                            renderEmbed={(src, alt) =>
                              artifacts.renderInlineArtifact(line.taskId, line.artifacts, src, alt)
                            }
                          />
                        )}
                        {plans.map((question) => (
                          <Fragment key={question.question_id}>
                            {renderPlanCard?.(question)}
                          </Fragment>
                        ))}
                      </div>
                      {/* Outside the annotatable wrapper: a selection clamp or the
                        keyboard flow must never stage this diagnostic as answer text. */}
                      {artifacts.repositoryFileErrors.get(messageId) && (
                        <strong className="chat-repository-file-error" role="alert">
                          {artifacts.repositoryFileErrors.get(messageId)}
                        </strong>
                      )}
                    </>
                  )
                )
              ) : line.role === "human" ? (
                (humanBody?.(line) ?? (
                  <>
                    <div
                      className={`chat-human-message${collapsible && !expanded ? " collapsed" : ""}`}
                    >
                      {humanLead?.(line)}
                      {sentComments ? (
                        <>
                          <SentCommentQuotes comments={sentComments} />
                          {artifactComments && (
                            <ArtifactCommentQuotes
                              lead=""
                              comments={artifactComments}
                              onOpen={() =>
                                endpoints.openArtifactPanel?.(artifactComments.artifact_id)
                              }
                            />
                          )}
                        </>
                      ) : artifactComments && commentLead !== null ? (
                        <ArtifactCommentQuotes
                          lead={commentLead}
                          comments={artifactComments}
                          onOpen={() => endpoints.openArtifactPanel?.(artifactComments.artifact_id)}
                        />
                      ) : (
                        <span className="agent-chat-view-text">{line.text}</span>
                      )}
                    </div>
                    {collapsible && (
                      <button
                        type="button"
                        className="chat-message-toggle"
                        aria-expanded={expanded}
                        onClick={() => toggleHumanMessage(messageId)}
                      >
                        {expanded ? "See less" : "See more"}
                      </button>
                    )}
                    {line.steering && (
                      <div className="chat-steering-receipt" role="status">
                        <strong>{line.steering.label}</strong>
                        {line.steering.reason && <span>{line.steering.reason}</span>}
                      </div>
                    )}
                    <SentAttachments
                      attachments={line.attachments}
                      projectId={endpoints.projectId!}
                      now={expiryClock}
                    />
                    {agentProgress ? (
                      agentProgress(line, task)
                    ) : pausedLineTask ? (
                      <InlinePausedTask
                        task={pausedLineTask}
                        disabled={readOnly}
                        onResume={() => onResumeTask?.(pausedLineTask)}
                        onRetry={() => onRetryTask?.(pausedLineTask)}
                      />
                    ) : null}
                  </>
                ))
              ) : limitLineTask?.limit_reset ? (
                <LimitTaskRow
                  task={limitLineTask}
                  limit={limitLineTask.limit_reset}
                  disabled={readOnly}
                  onResume={() => onResumeTask?.(limitLineTask)}
                  onRetry={() => onRetryTask?.(limitLineTask)}
                  onDecline={() => onDeclineLimitResume?.(limitLineTask) ?? Promise.resolve()}
                />
              ) : pausedLineTask ? null : (
                <span className="agent-chat-view-text">{line.text}</span>
              )}
              {retryLineTask && !limitLineTask && onRetryTask && (
                <button
                  type="button"
                  className="icon-button chat-error-retry"
                  aria-label="Retry"
                  title="Retry"
                  disabled={readOnly}
                  onClick={() => onRetryTask?.(retryLineTask)}
                >
                  <RotateCcw size={14} />
                </button>
              )}
              {artifacts.renderArtifacts(line)}
              {line.artifactOmissions && (
                <p className="chat-artifact-omissions" role="status">
                  {line.artifactOmissions.discovery_failed
                    ? "Artifact discovery failed"
                    : `Artifacts omitted: ${Object.entries(line.artifactOmissions)
                        .filter(([, count]) => typeof count === "number" && count > 0)
                        .map(([reason, count]) => `${reason.replaceAll("_", " ")}: ${count}`)
                        .join("; ")}`}
                </p>
              )}
              {/* A published version shows itself; every outcome still tells new from updated. */}
              {line.artifactEditOutcomes
                ?.filter((outcome) => outcome.status !== "published")
                .map((outcome) => (
                  <p key={outcome.artifact_id} className="chat-artifact-omissions" role="status">
                    {artifactEditOutcomeText(
                      outcome,
                      line.artifactEditOutcomes ?? [],
                      line.artifacts ?? [],
                    )}
                  </p>
                ))}
              {line.role === "agent" && (line.graphUpdate || turnOutcomeChip(line.turnOutcome)) && (
                <div className="chat-turn-receipts">
                  <TurnOutcomeChip outcome={line.turnOutcome} />
                  {line.graphUpdate && (
                    <GraphUpdateReceipt
                      update={line.graphUpdate}
                      taskId={line.taskId}
                      repairBusy={repairingTaskId === line.taskId}
                      repairDisabled={
                        !onRepairGraphUpdate ||
                        readOnly ||
                        graphChangesDisabled ||
                        relatedActive ||
                        submitting ||
                        reviewPending
                      }
                      repairContinued={continuedTaskIds.has(line.taskId)}
                      latestReceipt={latestGraphReceiptLineIds.has(line.lineId)}
                      canApplyAgain={taskById.get(line.taskId)?.can_apply_again === true}
                      repairError={repairErrors.get(line.taskId) ?? null}
                      onInspectTask={onInspectTask}
                      onOpenInbox={onOpenInbox}
                      onRepair={
                        onRepairGraphUpdate
                          ? () => void onRepairGraphUpdate(line.taskId)
                          : undefined
                      }
                      onApplyAgain={
                        onRepairGraphUpdate
                          ? () => void onRepairGraphUpdate(line.taskId, "apply_again")
                          : undefined
                      }
                    />
                  )}
                </div>
              )}
              {lineTrail?.(line)}
              <div className="chat-answer-annotations">
                {replyLinkGraphTarget &&
                  endpoints.projectId &&
                  line.role === "agent" &&
                  !line.running &&
                  line.text && (
                    <ReplyLinkButton
                      projectId={endpoints.projectId}
                      graphTarget={replyLinkGraphTarget}
                      operationId={line.taskId}
                    />
                  )}
                {onBranchTurn && !readOnly && task?.can_branch && turnEnds.has(line.lineId) && (
                  <TurnBranchButton operationId={task.operation_id} onBranch={onBranchTurn} />
                )}
                {onInspectTask && task && turnEnds.has(line.lineId) && (
                  <button
                    type="button"
                    className="chat-answer-annotation-button chat-turn-details"
                    aria-label="Turn details"
                    title="Turn details"
                    onClick={() => onInspectTask(line.taskId)}
                  >
                    <ScrollText size={12} aria-hidden="true" />
                  </button>
                )}
              </div>
              {shownAt && line.trigger !== "schedule" && (
                <time className="chat-line-time" dateTime={shownAt.toISOString()}>
                  {localClock(shownAt)}
                </time>
              )}
            </div>
            {!agentProgress && pendingLine && !task && !failedTurn && (
              <div className="agent-chat-view-line agent">
                <InlineTaskProgress task={null} />
              </div>
            )}
            {compaction?.placement === "after" && (
              <CompactionDivider compactions={compaction.compactions} />
            )}
          </Fragment>
        );
      })}
      {footer}
    </>
  );
}

function watcherChip(line: TaskTranscriptLine): ReactNode {
  return line.trigger === "watcher" ? (
    <span className="chat-turn-trigger watcher">Watcher</span>
  ) : null;
}

/** When a line happened; a line with no shown time of its own uses its timestamp. */
function lineTime(line: TaskTranscriptLine): Date | null {
  const value = line.shownAt === undefined ? line.timestamp : line.shownAt;
  const at = value ? new Date(value) : null;
  return at && Number.isFinite(at.getTime()) ? at : null;
}

/** The lines that open a new day or follow a quiet gap, with the time each divider shows.
 *  Cards, receipt-only lines and lines with no time are not counted. */
export function timeDividers(entries: ReturnType<typeof agentWindowEntries>): Map<string, Date> {
  const dividers = new Map<string, Date>();
  let previous: Date | null = null;
  for (const entry of entries) {
    if (entry.kind !== "line") continue;
    const line = entry.line;
    if (line.role === "agent" && !line.text && line.graphUpdate) continue;
    const at = lineTime(line);
    if (!at) continue;
    if (
      !previous ||
      at.toDateString() !== previous.toDateString() ||
      at.getTime() - previous.getTime() >= THREAD_TIME_GAP_MINUTES * 60_000
    )
      dividers.set(line.lineId, at);
    previous = at;
  }
  return dividers;
}

const TAP_IGNORED =
  'a, button, input, textarea, select, summary, label, [role="button"], [role="menu"], [class*="chip"], .chat-input-reference, .approval-card';

/** A tap on a line shows its time, unless it lands on a link, control or chip, or selects text. */
export function lineTapShowsTime(
  target: Pick<Element, "closest">,
  selection: Pick<Selection, "isCollapsed" | "toString"> | null,
): boolean {
  if (target.closest(TAP_IGNORED)) return false;
  return !selection || selection.isCollapsed || !selection.toString();
}

/**
 * Plan cards by the line that shows them: the last finished answer of the turn that
 * raised each, or that last revised it. A card whose turn has no answer here keeps the ordinary card place,
 * still drawn as a plan card.
 */
export function planCardPlacement(
  lines: TaskTranscriptLine[],
  questions: AgentQuestion[],
): Map<string, AgentQuestion[]> {
  const placed = new Map<string, AgentQuestion[]>();
  const byAge = [...questions].sort((a, b) => a.created_at.localeCompare(b.created_at));
  for (const question of byAge) {
    if (!isPlanCardQuestion(question)) continue;
    const owner = lines
      .filter(
        (line) =>
          line.taskId === cardTurnId(question) &&
          line.role === "agent" &&
          line.source !== "voice" &&
          !line.running,
      )
      .at(-1);
    if (owner) placed.set(owner.lineId, [...(placed.get(owner.lineId) ?? []), question]);
  }
  return placed;
}

/**
 * A card its owner draws in the transcript. One whose turn is in this transcript sits
 * after that turn; any other sits at `at`, when it became the member's.
 */
export type TranscriptCard = {
  key: string;
  turnId: string | null;
  at: string;
  node: ReactNode;
};

type PlacedCard = {
  kind: "card";
  key: string;
  turnId: string | null;
  at: string;
  question?: AgentQuestion;
  node?: ReactNode;
};

/** A question still waiting on the member sits after its turn's answer, where the reader is. */
function awaitsMember(question: AgentQuestion): boolean {
  if (question.state !== "pending" && question.state !== "parked") return false;
  return !question.card || taskCardView(question.card).open;
}

/** Cards remain inside their owning turn, even when settlement stamps both messages together. */
export function agentWindowEntries(
  lines: TaskTranscriptLine[],
  questions: AgentQuestion[],
  placed: readonly TranscriptCard[] = [],
  inAnswers: ReadonlySet<string> = NONE_IN_ANSWERS,
) {
  const cardIds = new Set(
    questions.filter((question) => question.card).map((question) => question.question_id),
  );
  const visible = lines.filter(
    (line) => !(line.role === "human" && line.questionId && cardIds.has(line.questionId)),
  );
  const turnIds = new Set(visible.map((line) => line.taskId));
  const waitsInTurn = (question: AgentQuestion) =>
    awaitsMember(question) && turnIds.has(question.operation_id);
  const entries: Array<
    ReturnType<typeof questionTranscript<TaskTranscriptLine>>[number] | PlacedCard
  > = questionTranscript(
    visible,
    questions.filter((question) => !question.card && !waitsInTurn(question)),
  );
  const cards: PlacedCard[] = [
    ...questions
      .filter(
        (question) =>
          (question.card || waitsInTurn(question)) && !inAnswers.has(question.question_id),
      )
      .map((question) => ({
        kind: "card" as const,
        key: question.question_id,
        turnId: question.operation_id,
        at: question.created_at,
        question,
      })),
    ...placed.map((card) => ({ kind: "card" as const, ...card })),
  ];
  for (const card of cards.sort((a, b) => a.at.localeCompare(b.at) || a.key.localeCompare(b.key))) {
    const ownerLines = entries.flatMap((entry, index) =>
      entry.kind === "line" && entry.line.taskId === card.turnId ? [index] : [],
    );
    const answers = card.question
      ? ownerLines.filter((index) => {
          const entry = entries[index];
          return (
            entry.kind === "line" && entry.line.role === "agent" && entry.line.source !== "voice"
          );
        })
      : [];
    const laterAnswer = answers.find((index) => {
      const entry = entries[index];
      return entry.kind === "line" && Date.parse(entry.line.timestamp) >= Date.parse(card.at);
    });
    // Reconstructed task answers carry the launch time rather than their completion time.
    const afterTurn = ownerLines.length ? ownerLines.at(-1)! + 1 : -1;
    let index =
      card.question && awaitsMember(card.question) && ownerLines.length
        ? afterTurn
        : (laterAnswer ?? answers[0] ?? afterTurn);
    if (index < 0)
      index = entries.findIndex(
        (entry) => entry.kind === "line" && Date.parse(entry.line.timestamp) > Date.parse(card.at),
      );
    if (index < 0) index = entries.length;
    while (index < entries.length) {
      const entry = entries[index];
      if (entry.kind !== "card" || entry.turnId !== card.turnId || entry.at > card.at) break;
      index += 1;
    }
    entries.splice(index, 0, card);
  }
  return entries;
}
export function InlineTaskProgress({
  task,
  control,
}: {
  task: AgentTask | null;
  control?: ReactNode;
}) {
  const running = task
    ? turnCommands(task)
        .filter((command) => command.seconds === null)
        .at(-1)
    : undefined;
  const label = task?.agent_status?.compacting
    ? "Compacting context"
    : (running?.text ??
      (task ? task.status_message || `${taskKindLabel(task.kind)} is running` : "Starting turn"));
  return (
    <>
      {task && <TurnProgress task={task} live />}
      <span className="chat-task-live" role="status" aria-live="polite" aria-atomic="true">
        {label}
      </span>
      <span className="agent-turn-live">
        <LoaderCircle className="spin" size={12} aria-hidden="true" />
        <span aria-hidden="true">{label}</span>
        {control}
      </span>
    </>
  );
}

/** A turn's steps: open while it runs, folded under one line once it settles. */
export function TurnProgress({ task, live = false }: { task: AgentTask; live?: boolean }) {
  const steps = turnSteps(task);
  if (!steps.length) return null;
  const list = (
    <ol>
      {steps.map((step) =>
        step.kind === "message" ? (
          <li key={step.id} className="turn-message chat-markdown">
            <MarkdownAnswer text={step.text} />
          </li>
        ) : (
          <li key={step.id}>
            {step.text}
            {step.seconds !== null && <span>{step.seconds}s</span>}
          </li>
        ),
      )}
    </ol>
  );
  if (live) return <div className="chat-progress live">{list}</div>;
  return (
    <details className="chat-progress">
      <summary>
        <ChevronRight className="chev" size={12} aria-hidden="true" />
        {turnStepsSummary(steps)}
      </summary>
      {list}
    </details>
  );
}

function InlinePausedTask({
  task,
  disabled,
  onResume,
  onRetry,
}: {
  task: AgentTask;
  disabled: boolean;
  onResume: () => void;
  onRetry: () => void;
}) {
  return (
    <div className="chat-task-inline paused" role="status" aria-label="Agent turn paused">
      <span>{pausedTaskText(task)}</span>
      {task.can_resume && (
        <TaskActionButton
          action="resume"
          className="button compact primary"
          disabled={disabled}
          onClick={onResume}
        />
      )}
      {task.can_retry && <TaskActionButton action="retry" disabled={disabled} onClick={onRetry} />}
    </div>
  );
}

function TurnOutcomeChip({ outcome }: { outcome: TurnOutcome | null | undefined }) {
  const chip = turnOutcomeChip(outcome);
  if (!chip) return null;
  return (
    <span className="chat-turn-outcome" data-outcome={chip.status}>
      {chip.label}
      {chip.reason ? ` · ${chip.reason}` : ""}
    </span>
  );
}

function GraphUpdateReceipt({
  update,
  taskId,
  repairBusy,
  repairDisabled,
  repairContinued,
  latestReceipt,
  canApplyAgain,
  repairError,
  onInspectTask,
  onOpenInbox,
  onRepair,
  onApplyAgain,
}: {
  update: GraphUpdateResult;
  taskId: string;
  repairBusy: boolean;
  repairDisabled: boolean;
  repairContinued: boolean;
  latestReceipt: boolean;
  canApplyAgain: boolean;
  repairError: string | null;
  onInspectTask?: (taskId: string) => void;
  onOpenInbox?: () => void;
  onRepair?: () => void;
  onApplyAgain?: () => void;
}) {
  if (update.status === "none") return null;
  const proposalCount = update.proposal_ids.length;
  const applied = (
    <>
      <History size={12} />
      {update.applied_revision === null
        ? "Graph updated"
        : `Graph updated · r${update.applied_revision}`}
    </>
  );
  const proposals = (
    <>
      <Inbox size={12} />
      {proposalCount} proposal{proposalCount === 1 ? "" : "s"} sent to Inbox
    </>
  );
  return (
    <div className={`chat-graph-receipt ${update.status}`}>
      <div className="chat-graph-receipt-actions">
        {update.status === "applied" &&
          (onInspectTask ? (
            <button type="button" onClick={() => onInspectTask(taskId)}>
              {applied}
            </button>
          ) : (
            <span>{applied}</span>
          ))}
        {update.status === "rejected" && (
          <strong>
            <TriangleAlert size={12} /> Graph update rejected
          </strong>
        )}
        {update.status === "unavailable" && (
          <strong>
            <TriangleAlert size={12} />{" "}
            {update.commit_status === "present"
              ? "Graph update committed, but canonical state became unreachable"
              : update.commit_status === "unknown"
                ? "Graph update may have been committed: canonical state unreachable"
                : "Graph update not applied: canonical state unreachable"}
          </strong>
        )}
        {update.status === "applied" &&
          proposalCount > 0 &&
          (onOpenInbox ? (
            <button type="button" onClick={onOpenInbox}>
              {proposals}
            </button>
          ) : (
            <span>{proposals}</span>
          ))}
        {onRepair &&
          latestReceipt &&
          update.status === "rejected" &&
          update.repairable &&
          !repairContinued && (
            <button type="button" disabled={repairBusy || repairDisabled} onClick={onRepair}>
              <RotateCcw className={repairBusy ? "spin" : undefined} size={12} />
              Repair graph update
            </button>
          )}
        {onApplyAgain && latestReceipt && update.status === "unavailable" && canApplyAgain && (
          <button type="button" disabled={repairBusy || repairDisabled} onClick={onApplyAgain}>
            <RotateCcw className={repairBusy ? "spin" : undefined} size={12} />
            Apply again
          </button>
        )}
      </div>
      {update.change_summary.length > 0 && (
        <ul className="chat-graph-change-summary">
          {update.change_summary.map((item, index) => (
            <li key={`${index}:${item}`}>{item}</li>
          ))}
        </ul>
      )}
      {(update.status === "rejected" || update.status === "unavailable") &&
        update.validation_messages.length > 0 && (
          <ul className="chat-graph-validation">
            {update.validation_messages.map((item, index) => (
              <li key={`${index}:${item}`}>{item}</li>
            ))}
          </ul>
        )}
      {repairError && (
        <strong className="chat-graph-repair-error" role="alert">
          {repairError}
        </strong>
      )}
    </div>
  );
}

const ARTIFACT_EDIT_FAILURES: Record<NonNullable<ArtifactEditOutcome["reason"]>, string> = {
  missing: "the file was removed",
  type_changed: "the file type changed",
  too_large: "the file is too large",
  unverified: "the edited file could not be verified",
};

/** Say why an artifact of this session has no new version under this reply. */
function artifactEditOutcomeText(
  outcome: ArtifactEditOutcome,
  outcomes: ArtifactEditOutcome[],
  artifacts: AgentArtifactDescriptor[],
): string {
  if (outcome.status === "forked")
    return "The artifact changed during this turn, so the edit was saved as a separate artifact.";
  if (outcome.status === "failed")
    return `Edit not published: ${outcome.reason ? ARTIFACT_EDIT_FAILURES[outcome.reason] : "it could not be read"}. The current version is kept.`;
  // Only artifacts this turn created; one it updated in place has its own outcome.
  const separate = artifacts.filter(
    (item) => !outcomes.some((other) => other.artifact_id === item.artifact_id),
  );
  return separate.length
    ? `Not edited in place; the current version is kept. ${separate.map((item) => item.name).join(", ")} is a separate artifact.`
    : "Not edited in place; the current version is kept.";
}
