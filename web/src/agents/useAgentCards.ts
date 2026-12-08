import { useCallback, useEffect, useRef, useState } from "react";
import { graphTargetKey } from "../core/graphTarget";
import { retryBackoffMs, type ResourceStore } from "../core/resourceStore";
import { useRefreshRuntime } from "../core/useResource";
import type { AgentCardList, AgentQuestion, ProposalCardView } from "../core/types";
import { readAgentCards, readChatCards, readProjectCards } from "./agentThreadsApi";
import { isParkedPlan, isPlanCardQuestion } from "./planCards";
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
}

const unsettleListeners = new Set<(key: string) => void>();

/** A card settled here at once whose decision did not land shows again in every list. */
export function unsettleAgentCard(key: string): void {
  for (const listener of unsettleListeners) listener(key);
}

async function readInboxCards(projectId: string): Promise<AgentCardList | null> {
  const list = await readProjectCards(projectId);
  return list && { ...list, next_expiry_at: null };
}

/**
 * The member's open cards for one project thread, for every thread when `threadId`
 * is null, for one shared or node chat, or for a project's Inbox. They reload when the
 * open-card version or the revision moves, and after each tap. Only the newest fetch's
 * answer counts. A failed read hides the cards and backs off before reading again. A card
 * decided or answered here leaves at once and stays gone until a read no longer lists it,
 * unless `unsettleAgentCard` brings it back after its decision failed.
 */
export function useAgentCards(source: CardSource, revision: string | null) {
  const { store } = useRefreshRuntime();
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
  } | null>(null);
  const [readScope, setReadScope] = useState<string | null>(null);
  const [settled, setSettled] = useState<ReadonlySet<string>>(() => new Set());
  const latest = useRef(0);
  const failures = useRef(0);
  const retry = useRef<number | undefined>(undefined);
  const [retryTick, setRetryTick] = useState(0);
  const refetch = useCallback(async () => {
    window.clearTimeout(retry.current);
    if (scope === null) return;
    const mine = ++latest.current;
    const epoch = store.currentEpoch();
    const list = inboxProject
      ? await readInboxCards(inboxProject)
      : chatProject && chatId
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
    }
  }, [chatId, chatProject, inboxProject, scope, store, threadId]);
  const shownVersion = useRef(version);
  useEffect(() => {
    const moved = shownVersion.current !== null && shownVersion.current !== version;
    shownVersion.current = version;
    if (moved) void refetch();
  }, [refetch, version]);
  useEffect(() => {
    void refetch();
  }, [refetch, revision, retryTick]);
  useEffect(() => () => window.clearTimeout(retry.current), []);
  useEffect(() => {
    const unsettle = (key: string) =>
      setSettled((known) => {
        if (!known.has(key)) return known;
        const next = new Set(known);
        next.delete(key);
        return next;
      });
    unsettleListeners.add(unsettle);
    return () => {
      unsettleListeners.delete(unsettle);
    };
  }, []);
  const cached = scope === null ? null : cachedAgentCards(store, scope);
  const list = loaded?.scope === scope ? loaded.list : cached;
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
  const episodes = (list?.episodes ?? []).map((run) => ({
    ...run,
    questions: run.questions.filter((question) => !settled.has(questionCardKey(question))),
  }));
  const settle = useCallback((card: { key: string }) => {
    setSettled((known) => new Set(known).add(card.key));
  }, []);
  return {
    proposals,
    asked,
    plans,
    episodes,
    run: list?.run ?? null,
    questions,
    /** No read for this source has succeeded yet. */
    unread: scope !== null && readScope !== scope && !cached,
    unavailable: loaded?.scope === scope && loaded.list === null,
    settle,
    refetch,
  };
}
