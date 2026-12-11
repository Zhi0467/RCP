import { useCallback, useEffect, useState } from "react";
import { errorMessage } from "../core/errors";
import { retryBackoffMs } from "../core/resourceStore";
import type { AgentThread } from "../core/types";
import { useRefreshRuntime } from "../core/useResource";
import { loadAgentThreads } from "./agentThreadsApi";

/** The last list any mount loaded, so a new mount shows it at once while it reloads. */
let lastList: { threads: AgentThread[] | null; revision: string | null } = {
  threads: null,
  revision: null,
};

/**
 * The member's threads. The refresh scheduler reads the `agent_threads`
 * watermark, which moves on any turn, read, rename, schedule or question; each
 * move reloads the list, and `revision` tells the open thread to reload alongside it.
 * A move of the open-card version or of the read marks reloads the list alone,
 * since a card parked, decided or raised changes a thread's Needs you and a read on
 * another device changes its unread mark without a thread change; a move during a
 * load reloads once that load ends. A failed list read backs off and retries at the
 * same version. A first open with no list yet reads it at once, before any answer.
 */
export function useAgentThreads(enabled = true) {
  const { scheduler } = useRefreshRuntime();
  const [threads, setThreads] = useState<AgentThread[] | null>(() => lastList.threads);
  const [revision, setRevision] = useState<string | null>(() => lastList.revision);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(async () => {
    try {
      const loaded = (await loadAgentThreads()).threads;
      lastList = { ...lastList, threads: loaded };
      setThreads(loaded);
      setError(null);
      return true;
    } catch (failure) {
      setError(errorMessage(failure));
      return false;
    }
  }, []);
  useEffect(() => {
    if (!enabled) return;
    let stopped = false;
    let loading = false;
    let failures = 0;
    let retryAt = 0;
    // Undefined until the first answer, so the first answer always loads the list.
    let latest: string | null | undefined;
    let seen: string | null | undefined;
    let listMoved = false;
    const load = () => {
      const threadsMoved = latest !== undefined && latest !== seen && Date.now() >= retryAt;
      if (stopped || loading || !(threadsMoved || listMoved)) return;
      const version = latest;
      loading = true;
      listMoved = false;
      if (threadsMoved) {
        lastList = { ...lastList, revision: version ?? null };
        setRevision(version ?? null);
      }
      void reload().then((loaded) => {
        loading = false;
        if (stopped) return;
        // A version counts as seen only once its list loaded.
        if (loaded && threadsMoved) {
          failures = 0;
          retryAt = 0;
          seen = version;
        } else if (!loaded && threadsMoved) {
          failures += 1;
          retryAt = Date.now() + retryBackoffMs(failures);
        }
        load();
      });
    };
    if (!lastList.threads) {
      loading = true;
      void reload().then(() => {
        loading = false;
        load();
      });
    }
    const unwatch = scheduler.watchAgentThreads((version) => {
      latest = version;
      load();
    });
    let cards: string | null | undefined;
    const unwatchCards = scheduler.watchAgentCards((version) => {
      listMoved ||= cards !== undefined && cards !== version;
      cards = version;
      load();
    });
    let reads: string | null | undefined;
    const unwatchReads = scheduler.watchAgentThreadReads((version) => {
      listMoved ||= reads !== undefined && reads !== version;
      reads = version;
      load();
    });
    return () => {
      stopped = true;
      unwatch();
      unwatchCards();
      unwatchReads();
    };
  }, [enabled, reload, scheduler]);
  const patch = useCallback((thread: AgentThread) => {
    setThreads((current) => {
      const next =
        current?.map((item) => (item.thread_id === thread.thread_id ? thread : item)) ?? current;
      lastList = { ...lastList, threads: next };
      return next;
    });
  }, []);
  const upsert = useCallback((thread: AgentThread) => {
    setThreads((current) => {
      const list = current ?? [];
      const next = list.some((item) => item.thread_id === thread.thread_id)
        ? list.map((item) => (item.thread_id === thread.thread_id ? thread : item))
        : [...list, thread];
      lastList = { ...lastList, threads: next };
      return next;
    });
  }, []);
  return { threads, revision, error, reload, patch, upsert };
}

/** The member's open-card version from the refresh beat; null until known. */
export function useAgentCardsVersion(): string | null {
  const { scheduler } = useRefreshRuntime();
  const [version, setVersion] = useState<string | null>(null);
  useEffect(() => scheduler.watchAgentCards(setVersion), [scheduler]);
  return version;
}
