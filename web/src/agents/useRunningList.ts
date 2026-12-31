import { useEffect, useState } from "react";
import { RESOURCE_STALE_AFTER_FAILURES, retryBackoffMs } from "../core/resourceStore";
import type { RefreshScheduler } from "../core/refreshScheduler";
import type { RunningList } from "../core/types";
import { useRefreshRuntime } from "../core/useResource";
import { loadRunningList } from "./agentThreadsApi";

const RUNNING_READ_GAP_MS = 2000;

/** The last list any mount read, so a return to the page shows its runs at once. */
const lastLists = new WeakMap<
  RefreshScheduler,
  { list: RunningList; version: string | null | undefined }
>();

/**
 * The Running list, read once the open-card version is first reported and again
 * whenever it moves. Each read records the version it started under, so a move
 * during a read is read again. Reads are at least RUNNING_READ_GAP_MS apart, so a
 * burst of moves costs one read; a failed read retries with backoff, and the last list
 * shows stale after RESOURCE_STALE_AFTER_FAILURES failures in a row.
 */
export function useRunningList(): {
  list: RunningList | null;
  stale: boolean;
} {
  const { scheduler } = useRefreshRuntime();
  const [list, setList] = useState<RunningList | null>(
    () => lastLists.get(scheduler)?.list ?? null,
  );
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let stopped = false;
    let loading = false;
    let failures = 0;
    let lastRead = 0;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let wanted: string | null = null;
    let read = lastLists.get(scheduler)?.version;
    const stale = () => read !== wanted;
    const later = (ms: number) => {
      if (stopped || loading || timer !== null || !stale()) return;
      timer = setTimeout(load, Math.max(0, ms));
    };
    const load = () => {
      timer = null;
      loading = true;
      const version = wanted;
      lastRead = Date.now();
      loadRunningList().then(
        (next) => {
          loading = false;
          if (stopped) return;
          failures = 0;
          read = version;
          lastLists.set(scheduler, { list: next, version });
          setList(next);
          setFailed(false);
          later(RUNNING_READ_GAP_MS);
        },
        () => {
          loading = false;
          if (stopped) return;
          failures += 1;
          setFailed(failures >= RESOURCE_STALE_AFTER_FAILURES);
          later(retryBackoffMs(failures));
        },
      );
    };
    const unwatch = scheduler.watchAgentCards((version) => {
      wanted = version;
      later(lastRead + RUNNING_READ_GAP_MS - Date.now());
    });
    return () => {
      stopped = true;
      if (timer !== null) clearTimeout(timer);
      unwatch();
    };
  }, [scheduler]);
  return { list, stale: failed };
}
