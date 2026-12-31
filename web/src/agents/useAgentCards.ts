import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { graphTargetKey } from "../core/graphTarget";
import {
  RESOURCE_STALE_AFTER_FAILURES,
  retryBackoffMs,
  type ResourceStore,
} from "../core/resourceStore";
import { useRefreshRuntime } from "../core/useResource";
import type {
  AgentCardList,
  AgentQuestion,
  DockEpisode,
  Episode,
  ProposalCardView,
  RunPhase,
  RunPresentation,
} from "../core/types";
import { readAgentCards, readChatCards, readProjectCards } from "./agentThreadsApi";
import { isParkedPlan, isPlanCardQuestion } from "./planCards";
import { predictedRunPresentation } from "./taskCardModel";
import { useAgentCardsVersion } from "./useAgentThreads";

export function proposalCardKey(view: ProposalCardView): string {
  return `proposal:${view.project_id}:${graphTargetKey(view.graph_target)}:${view.proposal.id}`;
}

export function askedCardKey(question: AgentQuestion): string {
  return `asked:${question.question_id}`;
}

export function questionCardKey(question: { question_id: string }): string {
  return `question:${question.question_id}`;
}

/** The length of the Inbox's Needs you list: its open cards of every kind, parked ones left out. */
export function needsYouCardCount(cards: {
  proposals: readonly ProposalCardView[];
  asked: readonly AgentQuestion[];
  plans: readonly AgentQuestion[];
  questions: readonly unknown[];
}): number {
  return (
    cards.proposals.filter((view) => !view.parked).length +
    cards.asked.length +
    cards.plans.filter((question) => !isParkedPlan(question)).length +
    cards.questions.length
  );
}

/** Whose cards a chat or a project's Inbox reads; null reads none. */
export type CardSource =
  | { threadId: string | null }
  | { projectId: string; chatId: string }
  | { inboxProjectId: string }
  | null;

/** Card lists kept per scope so a remounted view paints its last read at once. */
export const AGENT_CARDS_CACHE_LIMIT = 32;

type CardCache = Map<string, { epoch: string | null; list: AgentCardList }>;

const cardCaches = new WeakMap<ResourceStore, CardCache>();

function cardCache(store: ResourceStore): CardCache {
  let cache = cardCaches.get(store);
  if (!cache) {
    cache = new Map();
    cardCaches.set(store, cache);
  }
  return cache;
}

export function cachedAgentCards(store: ResourceStore, scope: string): AgentCardList | null {
  const entry = cardCache(store).get(scope);
  return entry && entry.epoch === store.currentEpoch() ? entry.list : null;
}

export function cacheAgentCards(
  store: ResourceStore,
  scope: string,
  epoch: string | null,
  list: AgentCardList,
): void {
  const cache = cardCache(store);
  cache.delete(scope);
  cache.set(scope, { epoch, list });
  for (const oldest of cache.keys()) {
    if (cache.size <= AGENT_CARDS_CACHE_LIMIT) break;
    cache.delete(oldest);
  }
  for (const listener of cacheListeners) listener();
}

const cacheListeners = new Set<() => void>();
const subscribeToCache = (listener: () => void) => {
  cacheListeners.add(listener);
  return () => cacheListeners.delete(listener);
};
const NO_RUNS: readonly DockEpisode[] = [];

/** The runs a thread's own view last read, without reading them again. */
export function useCachedThreadRuns(threadId: string | null): readonly DockEpisode[] {
  const { store } = useRefreshRuntime();
  const snapshot = () => (threadId && cachedAgentCards(store, threadId)?.episodes) || NO_RUNS;
  return useSyncExternalStore(subscribeToCache, snapshot, snapshot);
}

const unsettleListeners = new Set<(key: string) => void>();

/** A card settled here at once whose decision did not land shows again in every list. */
export function unsettleAgentCard(key: string): void {
  for (const listener of unsettleListeners) listener(key);
}

/** A run's display as a tap predicts it; `base` is the phase the tap saw, `cause` what rolls it back. */
type RunPrediction = { base: RunPhase; presentation: RunPresentation; cause: string };

const predictionListeners = new Set<(episodeId: string, next: RunPrediction | null) => void>();

function publishRunPrediction(episodeId: string, next: RunPrediction | null): void {
  for (const listener of predictionListeners) listener(episodeId, next);
}

/**
 * Shows a run tapped here with `presentation` in every list at once, until a read shows
 * its phase moved from the one the tap saw. Null takes the prediction back.
 */
export function predictAgentRun(episode: Episode, presentation: RunPresentation | null): void {
  publishRunPrediction(
    episode.episode_id,
    presentation && {
      base: episode.presentation.phase,
      presentation,
      cause: `run:${episode.episode_id}`,
    },
  );
}

function withPrediction(episode: Episode, predicted: ReadonlyMap<string, RunPrediction>): Episode {
  const prediction = predicted.get(episode.episode_id);
  return prediction ? { ...episode, presentation: prediction.presentation } : episode;
}

/**
 * Orders overlapping reads by when they started. An answer lands unless a read started
 * later has already landed, so a read that the next version move outruns still shows
 * its cards instead of waiting for a quiet moment.
 */
export function readOrder() {
  let started = 0;
  let landed = 0;
  return {
    begin: () => ++started,
    lands: (ticket: number) => {
      if (ticket < landed) return false;
      landed = ticket;
      return true;
    },
  };
}

/**
 * Runs one `read` at a time. Calls made during a read share the single read that
 * follows it, so each call still gets an answer that started after it was made.
 */
export function oneAtATime(read: () => Promise<void>): () => Promise<void> {
  let running: Promise<void> | null = null;
  let following: Promise<void> | null = null;
  const run = (): Promise<void> => {
    if (!running) {
      running = read().finally(() => {
        running = null;
      });
      return running;
    }
    following ??= running.then(() => {
      following = null;
      return run();
    });
    return following;
  };
  return run;
}

async function readInboxCards(projectId: string): Promise<AgentCardList | null> {
  const list = await readProjectCards(projectId);
  return list && { ...list, next_expiry_at: null };
}

/**
 * The member's open cards for one project thread, for every thread when `threadId`
 * is null, for one shared or node chat, or for a project's Inbox. They reload when the
 * open-card version or the revision moves, and after each tap, one read at a time
 * (`oneAtATime`). An answer counts unless a later read already landed (`readOrder`), or
 * its scope is no longer shown. A failed
 * read keeps the last cards and backs off before reading again;
 * they show unavailable after RESOURCE_STALE_AFTER_FAILURES failures in a row. A card
 * decided or answered here leaves at once and stays gone until a read no longer lists it,
 * unless `unsettleAgentCard` brings it back after its decision failed. A run's predicted
 * display stays until a read shows its phase moved; the beat runs at the live pace while
 * a run is running.
 */
export function useAgentCards(source: CardSource, revision: string | null) {
  const { store, scheduler } = useRefreshRuntime();
  const version = useAgentCardsVersion();
  const threadId = source && "threadId" in source ? source.threadId : null;
  const chatProject = source && "chatId" in source ? source.projectId : null;
  const chatId = source && "chatId" in source ? source.chatId : null;
  const inboxProject = source && "inboxProjectId" in source ? source.inboxProjectId : null;
  const scope =
    source === null
      ? null
      : inboxProject
        ? `inbox:${inboxProject}`
        : chatId
          ? `chat:${chatProject}:${chatId}`
          : (threadId ?? "");
  const [loaded, setLoaded] = useState<{
    scope: string | null;
    list: AgentCardList | null;
    failures: number;
  } | null>(null);
  const [readScope, setReadScope] = useState<string | null>(null);
  const [settled, setSettled] = useState<ReadonlySet<string>>(() => new Set());
  const [predicted, setPredicted] = useState<ReadonlyMap<string, RunPrediction>>(() => new Map());
  const order = useRef(readOrder());
  const shownScope = useRef(scope);
  useLayoutEffect(() => {
    shownScope.current = scope;
    return () => {
      shownScope.current = null;
    };
  }, [scope]);
  const failures = useRef(0);
  const retry = useRef<number | undefined>(undefined);
  const [retryTick, setRetryTick] = useState(0);
  const read = useCallback(async () => {
    window.clearTimeout(retry.current);
    if (scope === null || shownScope.current !== scope) return;
    const mine = order.current.begin();
    const epoch = store.currentEpoch();
    const list = inboxProject
      ? await readInboxCards(inboxProject)
      : chatProject && chatId
        ? await readChatCards(chatProject, chatId)
        : await readAgentCards(threadId ?? undefined);
    if (shownScope.current !== scope || !order.current.lands(mine)) return;
    failures.current = list ? 0 : failures.current + 1;
    if (!list) {
      retry.current = window.setTimeout(
        () => setRetryTick((tick) => tick + 1),
        retryBackoffMs(failures.current),
      );
    }
    setLoaded((current) =>
      list
        ? { scope, list, failures: 0 }
        : {
            scope,
            list: current?.scope === scope ? current.list : null,
            failures: current?.scope === scope ? current.failures + 1 : 1,
          },
    );
    if (list) cacheAgentCards(store, scope, epoch, list);
    if (list) setReadScope(scope);
    if (list) {
      const listed = new Set([
        ...(list.proposal_cards ?? []).map(proposalCardKey),
        ...(list.asked_cards ?? []).map(askedCardKey),
        ...[
          ...(list.questions ?? []),
          ...(list.episodes ?? []).flatMap((run) => run.questions),
        ].map(questionCardKey),
      ]);
      setSettled((known) => {
        const next = new Set([...known].filter((id) => listed.has(id)));
        return next.size === known.size ? known : next;
      });
      const phases = new Map(
        [...(list.episodes ?? []).map((run) => run.episode), ...(list.run ? [list.run] : [])].map(
          (episode) => [episode.episode_id, episode.presentation.phase],
        ),
      );
      setPredicted((known) => {
        const next = new Map(
          [...known].filter(([id, prediction]) => phases.get(id) === prediction.base),
        );
        return next.size === known.size ? known : next;
      });
    }
  }, [chatId, chatProject, inboxProject, scope, store, threadId]);
  const refetch = useMemo(() => oneAtATime(read), [read]);
  const shown = useRef<{
    refetch: typeof refetch;
    revision: string | null;
    retryTick: number;
    version: string | null;
  } | null>(null);
  useEffect(() => {
    const before = shown.current;
    shown.current = { refetch, revision, retryTick, version };
    const versionFirstKnown =
      before !== null &&
      before.version === null &&
      before.refetch === refetch &&
      before.revision === revision &&
      before.retryTick === retryTick;
    if (!versionFirstKnown) void refetch();
  }, [refetch, revision, retryTick, version]);
  useEffect(() => () => window.clearTimeout(retry.current), []);
  useEffect(() => {
    const unsettle = (key: string) =>
      setSettled((known) => {
        if (!known.has(key)) return known;
        const next = new Set(known);
        next.delete(key);
        return next;
      });
    const unpredict = (key: string) =>
      setPredicted((known) => {
        const next = new Map([...known].filter(([, prediction]) => prediction.cause !== key));
        return next.size === known.size ? known : next;
      });
    const predict = (episodeId: string, prediction: RunPrediction | null) =>
      setPredicted((known) => {
        const next = new Map(known);
        if (prediction)
          next.set(episodeId, {
            ...prediction,
            base: known.get(episodeId)?.base ?? prediction.base,
          });
        else next.delete(episodeId);
        return next;
      });
    const both = (key: string) => {
      unsettle(key);
      unpredict(key);
    };
    unsettleListeners.add(both);
    predictionListeners.add(predict);
    return () => {
      unsettleListeners.delete(both);
      predictionListeners.delete(predict);
    };
  }, []);
  const cached = scope === null ? null : cachedAgentCards(store, scope);
  const list = (loaded?.scope === scope ? loaded.list : null) ?? cached;
  const proposals = (list?.proposal_cards ?? []).filter(
    (view) => !settled.has(proposalCardKey(view)),
  );
  const plans = (list?.asked_cards ?? []).filter(isPlanCardQuestion);
  const asked = (list?.asked_cards ?? []).filter(
    (question) => !isPlanCardQuestion(question) && !settled.has(askedCardKey(question)),
  );
  const questions = (list?.questions ?? []).filter(
    (question) => !settled.has(questionCardKey(question)),
  );
  const episodes: DockEpisode[] = (list?.episodes ?? []).map((run) => ({
    ...run,
    episode: withPrediction(run.episode, predicted),
    questions: run.questions.filter((question) => !settled.has(questionCardKey(question))),
  }));
  const run = list?.run ? withPrediction(list.run, predicted) : null;
  const shownEpisodes = useRef(episodes);
  shownEpisodes.current = episodes;
  /** A child's last open question answered here predicts the child resuming. */
  const settle = useCallback((card: { key: string }, resumes = false) => {
    setSettled((known) => new Set(known).add(card.key));
    const asker = resumes
      ? shownEpisodes.current.find((item) =>
          item.questions.some((question) => questionCardKey(question) === card.key),
        )
      : undefined;
    if (asker && asker.questions.every((question) => questionCardKey(question) === card.key))
      publishRunPrediction(asker.episode.episode_id, {
        base: asker.episode.presentation.phase,
        presentation: predictedRunPresentation(asker.episode.presentation, "running"),
        cause: card.key,
      });
  }, []);
  const awaitingRun = predicted.size > 0;
  useEffect(() => (awaitingRun ? scheduler.quicken() : undefined), [awaitingRun, scheduler]);
  return {
    proposals,
    asked,
    plans,
    episodes,
    run,
    questions,
    /** No read for this source has succeeded yet. */
    unread: scope !== null && readScope !== scope && !cached,
    unavailable: loaded?.scope === scope && loaded.failures >= RESOURCE_STALE_AFTER_FAILURES,
    settle,
    refetch,
  };
}
