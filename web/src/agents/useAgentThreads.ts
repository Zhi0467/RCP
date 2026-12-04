import { useCallback, useEffect, useState } from "react";
import { errorMessage } from "../core/errors";
import { retryBackoffMs } from "../core/resourceStore";
import type { AgentThread } from "../core/types";
import { useRefreshRuntime } from "../core/useResource";
import { loadAgentThreads } from "./agentThreadsApi";

/**
 * The member's threads. The refresh scheduler reads the `agent_threads`
 * watermark, which moves on any turn, read, rename, schedule or question; each
 * move reloads the list, and `revision` tells the open thread to reload too.
 * A move of the open-card version reloads the list alone, since a card parked,
 * decided or raised changes a thread's Needs you without a thread change; a move
 * during a load reloads once that load ends. A failed list read backs off and
 * retries at the same version.
 */
export function useAgentThreads(enabled = true) {
  const { scheduler } = useRefreshRuntime();
  const [threads, setThreads] = useState<AgentThread[] | null>(null);
  const [revision, setRevision] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(async () => {
    try {
      setThreads((await loadAgentThreads()).threads);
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
    let cardsMoved = false;
    const load = () => {
      const threadsMoved = latest !== undefined && latest !== seen && Date.now() >= retryAt;
      if (stopped || loading || !(threadsMoved || cardsMoved)) return;
      const version = latest;
      loading = true;
      cardsMoved = false;
      void reload().then((loaded) => {
        loading = false;
        if (stopped) return;
        // A version counts as seen only once its list loaded.
        if (loaded && threadsMoved) {
          failures = 0;
          retryAt = 0;
          seen = version;
          setRevision(version ?? null);
        } else if (!loaded && threadsMoved) {
          failures += 1;
          retryAt = Date.now() + retryBackoffMs(failures);
        }
        load();
      });
    };
    const unwatch = scheduler.watchAgentThreads((version) => {
      latest = version;
      load();
    });
    let cards: string | null | undefined;
    const unwatchCards = scheduler.watchAgentCards((version) => {
      cardsMoved ||= cards !== undefined && cards !== version;
      cards = version;
      load();
    });
    return () => {
      stopped = true;
      unwatch();
      unwatchCards();
    };
  }, [enabled, reload, scheduler]);
  const patch = useCallback((thread: AgentThread) => {
    setThreads(
      (current) =>
        current?.map((item) => (item.thread_id === thread.thread_id ? thread : item)) ?? current,
    );
  }, []);
  return { threads, revision, error, reload, patch };
}

/** The member's open-card version from the refresh beat; null until known. */
export function useAgentCardsVersion(): string | null {
  const { scheduler } = useRefreshRuntime();
  const [version, setVersion] = useState<string | null>(null);
  useEffect(() => scheduler.watchAgentCards(setVersion), [scheduler]);
  return version;
}
