import { FlaskConical, Files, Telescope, SquareStack } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import type {
  AgentCardList,
  AgentQuestion,
  ApprovalCardResult,
  AskedApprovalCardView,
  DockEpisode,
  Episode,
  AgentTask,
  ProposalCardView,
  RelayedQuestion,
} from "../core/types";
import { AskedTime, QuestionCard } from "../chat/QuestionCard";
import { retryBackoffMs } from "../core/resourceStore";
import { episodeReportPreviewUrl } from "../experiments/campaigns";
import { EpisodeControls } from "../experiments/EpisodeControls";
import { EpisodeReportLink } from "../experiments/EpisodeReportLink";
import { useEpisodeActions } from "../experiments/episodeActions";
import { AskedApprovalCard, ProposalApprovalCard } from "./ApprovalCard";
import { readAgentCards, readChatCards } from "./agentThreadsApi";
import { isPlanCardQuestion } from "./experimentPlanModel";
import { TaskCardHeader } from "./TaskCardHeader";
import { useAgentCardsVersion } from "./useAgentThreads";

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

type Decision = "approved" | "rejected";

/**
 * A card a chat reads from its card list. `turnId` is the turn that raised it and `at`
 * when it became the member's to act on; the transcript places it by them.
 */
export type ChatCard = { key: string; turnId: string | null; at: string } & (
  | { kind: "proposal"; view: ProposalCardView; decided: Decision | null; showProject: boolean }
  | { kind: "asked"; question: AgentQuestion; projectName: string | null }
  | { kind: "question"; question: RelayedQuestion }
  | { kind: "plan"; question: AgentQuestion }
  | { kind: "run"; run: DockEpisode }
);

function proposalCardKey(view: ProposalCardView): string {
  return `proposal:${view.project_id}:${view.proposal.id}`;
}

function askedCardKey(question: AgentQuestion): string {
  return `asked:${question.question_id}`;
}

/** A question handed to the member counts from that hand-over, else from when it was asked. */
function heldAt(question: { created_at: string; held_at?: string | null }): string {
  return question.held_at ?? question.created_at;
}

export function proposalChatCard(
  view: ProposalCardView,
  decided: Decision | null,
  showProject: boolean,
): ChatCard {
  return {
    kind: "proposal",
    key: proposalCardKey(view),
    turnId: view.turn_id,
    at: view.turn_created_at,
    view,
    decided,
    showProject,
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
      key: `question:${question.question_id}`,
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
  onDecided,
  onResolved,
  onAnswered,
  onChanged,
  renderPlanCard,
}: {
  card: ChatCard;
  onDecided: (view: ProposalCardView, status: Decision) => void;
  onResolved: (question: AgentQuestion, result: ApprovalCardResult) => void;
  onAnswered: (question: AgentQuestion) => void;
  onChanged: () => void | Promise<unknown>;
  /** Draws a plan card; the view that owns the card supplies it. */
  renderPlanCard?: (question: AgentQuestion) => ReactNode;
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
        onResolved={() => {
          onAnswered(card.question);
          void onChanged();
        }}
      />
    );
  if (card.kind === "proposal")
    return (
      <ProposalApprovalCard
        view={card.view}
        decided={card.decided}
        showProject={card.showProject}
        onDecided={(status) => onDecided(card.view, status)}
        onChanged={onChanged}
      />
    );
  return (
    <AskedApprovalCard
      question={card.question}
      card={card.question.card!}
      projectName={card.projectName}
      onResolved={(result) => {
        if (result) onResolved(card.question, result);
        void onChanged();
      }}
    />
  );
}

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
  const [state, setState] = useState<RunState>({
    busyAction: null,
    taskActionId: null,
    error: null,
    additionalTurns: "1",
  });
  const pending = useRef(false);
  const update = (patch: Partial<RunState>) => setState((known) => ({ ...known, ...patch }));
  const perform = async (
    field: "busyAction" | "taskActionId",
    key: string,
    act: () => Promise<Episode | AgentTask>,
  ) => {
    if (pending.current) return;
    pending.current = true;
    update({ [field]: key, error: null });
    try {
      const result = await act();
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
    } finally {
      try {
        await onChanged();
      } finally {
        pending.current = false;
        update({ [field]: null });
      }
    }
  };
  const episode = state.updated?.source === run.episode ? state.updated.episode : run.episode;
  const presentation = episode.presentation;
  const setError = (error: string | null) => update({ error });
  const report = presentation.actions.find((action) => action.kind === "open_report");
  return (
    <section
      className="approval-card open episode-run-card"
      tabIndex={-1}
      data-state="pending"
      data-phase={presentation.phase}
      aria-label={run.title}
    >
      <TaskCardHeader
        compact
        presentation={presentation}
        icon={episode.mode === "auto_research" ? Telescope : FlaskConical}
        title={run.title}
        href={run.link}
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
        <EpisodeControls
          presentation={presentation}
          episode={episode}
          busyAction={state.busyAction}
          taskActionId={state.taskActionId}
          additionalTurns={state.additionalTurns}
          onAdditionalTurnsChange={(additionalTurns) => update({ additionalTurns })}
          onOperateTask={(task, action) =>
            perform("taskActionId", task.operation_id, () => actions.operateTask(task, action))
          }
          onContinue={(id, turns, overrideBlockerIds) =>
            perform("busyAction", `continue:${id}`, () =>
              actions.addTurns(id, turns, overrideBlockerIds),
            )
          }
          onStop={(id) =>
            perform("busyAction", `stop:${id}`, () => actions.stop(id, run.episode.tasks))
          }
          onError={setError}
        />
      </div>
    </section>
  );
}

type Kept = { changes: number } & (
  | { kind: "proposal"; view: ProposalCardView; status: Decision }
  | { kind: "asked"; question: AskedApprovalCardView }
);

/** Whose cards a chat reads; null reads none. */
export type CardSource = { threadId: string | null } | { projectId: string; chatId: string } | null;

/**
 * The member's open cards for one project thread, for every thread when `threadId`
 * is null, or for one shared or node chat. They reload when the open-card version or the thread
 * revision moves, and after each tap. A card decided here keeps its settled line
 * through the open-card version change its own tap causes, and drops at a fetch
 * after a later change that no longer lists it. Only the newest fetch's answer counts.
 * A failed read hides the cards and backs off before reading again. An answered
 * question leaves at once and stays gone until a read no longer lists it.
 */
export function useAgentCards(source: CardSource, revision: string | null) {
  const version = useAgentCardsVersion();
  const threadId = source && "threadId" in source ? source.threadId : null;
  const chatProject = source && "chatId" in source ? source.projectId : null;
  const chatId = source && "chatId" in source ? source.chatId : null;
  const scope =
    source === null ? null : chatId ? `chat:${chatProject}:${chatId}` : (threadId ?? "");
  const [loaded, setLoaded] = useState<{
    scope: string | null;
    list: AgentCardList | null;
  } | null>(null);
  const [readScope, setReadScope] = useState<string | null>(null);
  const [kept, setKept] = useState<ReadonlyMap<string, Kept>>(() => new Map());
  const [answered, setAnswered] = useState<ReadonlySet<string>>(() => new Set());
  const latest = useRef(0);
  const versionChanges = useRef(0);
  const failures = useRef(0);
  const retry = useRef<number | undefined>(undefined);
  const [retryTick, setRetryTick] = useState(0);
  const refetch = useCallback(async () => {
    window.clearTimeout(retry.current);
    if (scope === null) return;
    const mine = ++latest.current;
    const changes = versionChanges.current;
    const list =
      chatProject && chatId
        ? await readChatCards(chatProject, chatId)
        : await readAgentCards(threadId ?? undefined);
    if (mine !== latest.current) return;
    failures.current = list ? 0 : failures.current + 1;
    if (!list) {
      retry.current = window.setTimeout(
        () => setRetryTick((tick) => tick + 1),
        retryBackoffMs(failures.current),
      );
    }
    setLoaded({ scope, list });
    if (list) setReadScope(scope);
    setKept((known) => {
      const listed = new Set([
        ...(list?.proposal_cards ?? []).map(proposalCardKey),
        ...(list?.asked_cards ?? []).map(askedCardKey),
      ]);
      const next = new Map(
        [...known].filter(([key, entry]) => changes <= entry.changes + 1 || listed.has(key)),
      );
      return next.size === known.size ? known : next;
    });
    if (list) {
      const listed = new Set(
        [...(list.questions ?? []), ...(list.episodes ?? []).flatMap((run) => run.questions)].map(
          (question) => question.question_id,
        ),
      );
      setAnswered((known) => {
        const next = new Set([...known].filter((id) => listed.has(id)));
        return next.size === known.size ? known : next;
      });
    }
  }, [chatId, chatProject, scope, threadId]);
  const shownVersion = useRef(version);
  useEffect(() => {
    versionChanges.current += 1;
    const moved = shownVersion.current !== null && shownVersion.current !== version;
    shownVersion.current = version;
    if (moved) void refetch();
  }, [refetch, version]);
  useEffect(() => setKept(new Map()), [scope]);
  useEffect(() => {
    void refetch();
  }, [refetch, revision, retryTick]);
  useEffect(() => () => window.clearTimeout(retry.current), []);
  const keep = useCallback((key: string, entry: Kept) => {
    setKept((known) => new Map(known).set(key, entry));
  }, []);
  const markDecided = useCallback(
    (view: ProposalCardView, status: Decision) =>
      keep(proposalCardKey(view), {
        kind: "proposal",
        view,
        status,
        changes: versionChanges.current,
      }),
    [keep],
  );
  const list = loaded?.scope === scope ? loaded.list : null;
  const markResolved = (question: AgentQuestion, result: ApprovalCardResult) => {
    const served = list?.asked_cards.find((item) => item.question_id === question.question_id);
    if (!served?.card) return;
    const { outcome, reason, rejected } = result;
    keep(askedCardKey(served), {
      kind: "asked",
      question: {
        ...served,
        state: "answered",
        answer: outcome,
        card: { ...served.card, result: { outcome, reason, rejected } },
      },
      changes: versionChanges.current,
    });
  };
  const entries = list ? [...kept.values()] : [];
  const served = list?.proposal_cards ?? [];
  const servedKeys = new Set(served.map(proposalCardKey));
  const proposals = [
    ...served,
    ...entries.flatMap((entry) =>
      entry.kind === "proposal" &&
      !servedKeys.has(proposalCardKey(entry.view)) &&
      (threadId === null || entry.view.thread_id === threadId)
        ? [entry.view]
        : [],
    ),
  ];
  const plans = (list?.asked_cards ?? []).filter(isPlanCardQuestion);
  const servedAsked = (list?.asked_cards ?? []).filter((question) => !isPlanCardQuestion(question));
  const askedKeys = new Set(servedAsked.map(askedCardKey));
  const keptAsked = (key: string) => {
    const entry = kept.get(key);
    return entry?.kind === "asked" ? entry.question : undefined;
  };
  const asked: AskedApprovalCardView[] = [
    ...servedAsked.map((question) => keptAsked(askedCardKey(question)) ?? question),
    ...entries.flatMap((entry) =>
      entry.kind === "asked" && !askedKeys.has(askedCardKey(entry.question))
        ? [entry.question]
        : [],
    ),
  ];
  const questions = (list?.questions ?? []).filter(
    (question) => !answered.has(question.question_id),
  );
  const episodes = (list?.episodes ?? []).map((run) => ({
    ...run,
    questions: run.questions.filter((question) => !answered.has(question.question_id)),
  }));
  const markAnswered = useCallback((question: AgentQuestion) => {
    setAnswered((known) => new Set(known).add(question.question_id));
  }, []);
  const decisionOf = (view: ProposalCardView): Decision | null => {
    const entry = kept.get(proposalCardKey(view));
    return entry?.kind === "proposal" ? entry.status : null;
  };
  return {
    proposals,
    asked,
    plans,
    episodes,
    questions,
    /** No read for this source has succeeded yet. */
    unread: scope !== null && readScope !== scope,
    unavailable: loaded?.scope === scope && loaded.list === null,
    decisionOf,
    markDecided,
    markResolved,
    markAnswered,
    refetch,
  };
}
