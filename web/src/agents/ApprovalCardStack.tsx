import { useAgentLinks } from "./spaceAgentLinks";
import { FlaskConical, Files, Telescope, SquareStack } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import type {
  AgentQuestion,
  DockEpisode,
  Episode,
  AgentTask,
  GraphTargetRef,
  ProposalCardView,
  RelayedQuestion,
  RunPresentation,
} from "../core/types";
import { AskedTime, QuestionCard } from "../chat/QuestionCard";
import { questionNeedsHuman } from "../chat/questions";
import { errorMessage } from "../core/errors";
import { sameGraphTarget } from "../core/graphTarget";
import { episodeReportPreviewUrl } from "../experiments/campaigns";
import { EpisodeControls } from "../experiments/EpisodeControls";
import { EpisodeReportLink } from "../experiments/EpisodeReportLink";
import { useEpisodeActions } from "../experiments/episodeActions";
import { AskedApprovalCard, ProposalApprovalCard, type NodeOpener } from "./ApprovalCard";
import { TaskCardHeader } from "./TaskCardHeader";
import { predictedRunPresentation } from "./taskCardModel";
import {
  askedCardKey,
  predictAgentRun,
  proposalCardKey,
  questionCardKey,
  unsettleAgentCard,
} from "./useAgentCards";

export function AgentCardsUnavailable() {
  return (
    <span
      className="agent-cards-unavailable"
      role="img"
      aria-label="Approval cards couldn't load. Retrying."
      title="Approval cards couldn't load. Retrying."
    >
      <SquareStack size={16} />
    </span>
  );
}

/**
 * A card a chat reads from its card list. `turnId` is the turn that raised it and `at`
 * when it became the member's to act on; the transcript places it by them.
 */
export type ChatCard = { key: string; turnId: string | null; at: string } & (
  | { kind: "proposal"; view: ProposalCardView; showProject: boolean; showBranch: boolean }
  | { kind: "asked"; question: AgentQuestion; projectName: string | null }
  | { kind: "question"; question: RelayedQuestion }
  | { kind: "plan"; question: AgentQuestion }
  | { kind: "run"; run: DockEpisode }
);

/** A question handed to the member counts from that hand-over, else from when it was asked. */
function heldAt(question: { created_at: string; held_at?: string | null }): string {
  return question.held_at ?? question.created_at;
}

/** `chatTarget` is the chat's graph; null where the card's own target is shown elsewhere. */
export function proposalChatCard(
  view: ProposalCardView,
  showProject: boolean,
  chatTarget: GraphTargetRef | null,
): ChatCard {
  return {
    kind: "proposal",
    key: proposalCardKey(view),
    turnId: view.turn_id,
    at: view.turn_created_at,
    view,
    showProject,
    showBranch: chatTarget !== null && !sameGraphTarget(view.graph_target, chatTarget),
  };
}

export function askedChatCard(question: AgentQuestion, projectName: string | null): ChatCard {
  return {
    kind: "asked",
    key: askedCardKey(question),
    turnId: question.operation_id,
    at: heldAt(question),
    question,
    projectName,
  };
}

/**
 * A chat's relayed cards: plan cards, each run's open questions, other relayed questions,
 * then the runs that need the member. Runs that only report their state are listed in
 * the agent pane.
 */
export function relayedChatCards(
  plans: readonly AgentQuestion[],
  episodes: readonly DockEpisode[],
  questions: readonly RelayedQuestion[],
): ChatCard[] {
  return [
    ...plans.map((question): ChatCard => ({
      kind: "plan",
      key: `plan:${question.question_id}`,
      turnId: question.operation_id,
      at: heldAt(question),
      question,
    })),
    ...[...episodes.flatMap((run) => run.questions), ...questions].map((question): ChatCard => ({
      kind: "question",
      key: questionCardKey(question),
      turnId: question.operation_id,
      at: heldAt(question),
      question,
    })),
    ...episodes
      .filter((run) => run.episode.presentation.needs_you)
      .map((run): ChatCard => ({
        kind: "run",
        key: `run:${run.episode.episode_id}`,
        turnId: null,
        at: run.episode.ended_at ?? run.episode.created_at,
        run,
      })),
  ];
}

/** One card in a chat's transcript; each decides only itself. */
export function ChatCardView({
  card,
  onSettled,
  onChanged,
  renderPlanCard,
  nodeOpener,
}: {
  card: ChatCard;
  /** The card was decided or answered here, so it leaves the scroll; `resumes` predicts its run going on. */
  onSettled: (card: ChatCard, resumes?: boolean) => void;
  onChanged: () => void | Promise<unknown>;
  /** Draws a plan card; the view that owns the card supplies it. */
  renderPlanCard?: (question: AgentQuestion) => ReactNode;
  nodeOpener?: NodeOpener;
}) {
  if (card.kind === "plan") return renderPlanCard?.(card.question) ?? null;
  if (card.kind === "run") return <RunCard run={card.run} onChanged={onChanged} />;
  if (card.kind === "question")
    return (
      <QuestionCard
        question={card.question}
        apiBase={`/api/projects/${encodeURIComponent(card.question.project_id)}`}
        origin={
          <span className="question-origin">
            <a
              className="entity-chip project"
              href={`#/projects/${encodeURIComponent(card.question.project_id)}`}
            >
              <Files size={11} aria-hidden="true" />
              {card.question.project_name}
            </a>
            {card.question.source_label && (
              <span title={card.question.source_label}>{card.question.source_label}</span>
            )}
          </span>
        }
        onSettle={(action) => onSettled(card, action === "answer")}
        onRollback={() => unsettleAgentCard(card.key)}
        onResolved={() => void onChanged()}
      />
    );
  if (card.kind === "proposal")
    return (
      <ProposalApprovalCard
        view={card.view}
        showProject={card.showProject}
        showBranch={card.showBranch}
        onDecided={() => onSettled(card)}
        onChanged={onChanged}
        nodeOpener={nodeOpener}
      />
    );
  return (
    <AskedApprovalCard
      question={card.question}
      card={card.question.card!}
      projectName={card.projectName}
      onResolved={(result) => {
        if (result) onSettled(card);
        return onChanged();
      }}
    />
  );
}

/** The error of a run control that left the chat at the tap and came back refused. */
const runRollbacks = new Map<string, string>();

type RunState = {
  busyAction: string | null;
  taskActionId: string | null;
  error: string | null;
  additionalTurns: string;
  updated?: { source: Episode; episode: Episode };
};

/** A run that needs the member: its published state and its controls. */
function RunCard({
  run,
  onChanged,
}: {
  run: DockEpisode;
  onChanged: () => void | Promise<unknown>;
}) {
  const actions = useEpisodeActions(run.episode.project_id);
  const runId = run.episode.episode_id;
  const [state, setState] = useState<RunState>(() => ({
    busyAction: null,
    taskActionId: null,
    error: runRollbacks.get(runId) ?? null,
    additionalTurns: "1",
  }));
  useEffect(() => {
    runRollbacks.delete(runId);
  });
  const pending = useRef(false);
  const update = (patch: Partial<RunState>) => setState((known) => ({ ...known, ...patch }));
  const perform = async (
    field: "busyAction" | "taskActionId",
    key: string,
    predicted: RunPresentation | null,
    act: () => Promise<Episode | AgentTask>,
  ) => {
    if (pending.current) return;
    pending.current = true;
    update({ [field]: key, error: null });
    const source = run.episode;
    if (predicted) predictAgentRun(source, predicted);
    try {
      let result: Episode | AgentTask;
      try {
        result = await act();
      } catch (failure) {
        if (predicted) {
          runRollbacks.set(runId, failure instanceof Error ? failure.message : String(failure));
          predictAgentRun(source, null);
        }
        throw failure;
      }
      const episode: Episode =
        "operation_id" in result
          ? {
              ...run.episode,
              tasks: run.episode.tasks.map((task) =>
                task.operation_id === result.operation_id ? { ...task, ...result } : task,
              ),
            }
          : result;
      update({ updated: { source: run.episode, episode } });
      if (!("operation_id" in result)) predictAgentRun(source, result.presentation);
    } finally {
      try {
        await onChanged();
      } finally {
        pending.current = false;
        update({ [field]: null });
      }
    }
  };
  const links = useAgentLinks();
  const episode = state.updated?.source === run.episode ? state.updated.episode : run.episode;
  const presentation = episode.presentation;
  const setError = (error: string | null) => update({ error });
  const archive = () =>
    perform(
      "busyAction",
      `archive:${runId}`,
      { ...presentation, phase: presentation.section, needs_you: false },
      () => actions.archive(runId, true),
    ).catch((failure: unknown) => setError(errorMessage(failure)));
  const report = presentation.actions.find((action) => action.kind === "open_report");
  return (
    <section
      className="approval-card open episode-run-card"
      tabIndex={-1}
      data-state="pending"
      data-phase={presentation.phase}
      data-needs-you={
        (presentation.needs_you && !run.questions.some(questionNeedsHuman)) || undefined
      }
      aria-label={run.title}
    >
      <TaskCardHeader
        compact
        presentation={presentation}
        icon={episode.mode === "auto_research" ? Telescope : FlaskConical}
        title={run.title}
        href={links.run(run.link)}
        meta={<AskedTime at={episode.ended_at ?? episode.created_at} />}
      />
      {state.error && (
        <p className="approval-error" role="alert">
          {state.error}
        </p>
      )}
      <div className="approval-actions">
        {report?.report_episode_id && (
          <EpisodeReportLink
            className="approval-see"
            projectId={episode.project_id}
            graphTarget={episode.graph_target}
            episodeId={report.report_episode_id}
            href={episodeReportPreviewUrl(episode.project_id, report.report_episode_id)}
            onOpenError={setError}
          >
            Report
          </EpisodeReportLink>
        )}
        {presentation.needs_you && (
          <button
            className="button secondary compact"
            type="button"
            disabled={state.busyAction !== null || state.taskActionId !== null}
            onClick={() => void archive()}
          >
            Archive
          </button>
        )}
        <EpisodeControls
          presentation={presentation}
          episode={episode}
          busyAction={state.busyAction}
          taskActionId={state.taskActionId}
          additionalTurns={state.additionalTurns}
          onAdditionalTurnsChange={(additionalTurns) => update({ additionalTurns })}
          onOperateTask={(task, action) =>
            perform(
              "taskActionId",
              task.operation_id,
              action === "pause" ? null : predictedRunPresentation(presentation, "running"),
              () => actions.operateTask(task, action),
            )
          }
          onContinue={(id, turns, overrideBlockerIds) =>
            perform(
              "busyAction",
              `continue:${id}`,
              predictedRunPresentation(presentation, "running"),
              () => actions.addTurns(id, turns, overrideBlockerIds),
            )
          }
          onStop={(id) =>
            perform(
              "busyAction",
              `stop:${id}`,
              predictedRunPresentation(presentation, "stopping"),
              () => actions.stop(id, run.episode.tasks),
            )
          }
          onError={setError}
        />
      </div>
    </section>
  );
}
