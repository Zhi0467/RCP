import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../core/api";
import { errorMessage } from "../core/errors";
import type { CodeRepository } from "./codePlaces.ts";

export interface CodeTreeList {
  branch: string | null;
  files: string[];
  truncated: boolean;
}

export interface CodeMatch {
  path: string;
  line: number;
  text: string;
}

export type FoundMatch = CodeMatch & { alias: string };

const kept = new Map<string, unknown>();

/** Reads `url`, showing what it last answered meanwhile; null reads nothing. `at` names
 *  the thing read, when the same address can answer for another folder later. */
function useCodeRead<T>(url: string | null, at: string | null, revision: string) {
  const [, redraw] = useState(0);
  const [failure, setFailure] = useState<{ at: string | null; message: string } | null>(null);
  const wanted = useRef(at);
  wanted.current = at;
  const read = useCallback(async () => {
    if (!url || !at) return;
    try {
      const value = await api<T>(url);
      kept.set(at, value);
      if (wanted.current === at) setFailure(null);
    } catch (cause) {
      if (wanted.current === at) setFailure({ at, message: errorMessage(cause) });
    }
    if (wanted.current === at) redraw((count) => count + 1);
  }, [url, at]);
  useEffect(() => {
    void read();
    const returned = () => document.visibilityState === "visible" && void read();
    document.addEventListener("visibilitychange", returned);
    return () => document.removeEventListener("visibilitychange", returned);
  }, [read, revision]);
  return {
    value: at ? (kept.get(at) as T | undefined) : undefined,
    error: failure && failure.at === at ? failure.message : null,
    read,
  };
}

export function useCodeRepositories(base: string | null, revision: string) {
  return useCodeRead<{ repositories: CodeRepository[] }>(base, base, revision);
}

export function useCodeTree(
  base: string,
  repository: CodeRepository | undefined,
  revision: string,
) {
  return useCodeRead<CodeTreeList>(
    repository ? `${base}/${encodeURIComponent(repository.alias)}/files` : null,
    repository ? `tree:${repository.alias}:${repository.root}` : null,
    revision,
  );
}

const SEARCH_DELAY_MS = 220;

export function useCodeSearch(base: string, repositories: readonly CodeRepository[], text: string) {
  const query = text.trim();
  const [found, setFound] = useState<{
    query: string;
    matches: FoundMatch[];
    truncated: boolean;
    error: string | null;
  } | null>(null);
  const key = JSON.stringify(repositories.map((item) => [item.alias, item.root]));
  useEffect(() => {
    if (!query) {
      setFound(null);
      return;
    }
    const aliases = (JSON.parse(key) as [string, string][]).map(([alias]) => alias);
    const cancel = new AbortController();
    const timer = setTimeout(async () => {
      const answers = await Promise.allSettled(
        aliases.map((alias) =>
          api<{ matches: CodeMatch[]; truncated: boolean }>(
            `${base}/${encodeURIComponent(alias)}/search?${new URLSearchParams({ query })}`,
            { signal: cancel.signal },
          ),
        ),
      );
      if (cancel.signal.aborted) return;
      const failed = answers.find((answer) => answer.status === "rejected");
      setFound({
        query,
        matches: answers.flatMap((answer, index) =>
          answer.status === "fulfilled"
            ? answer.value.matches.map((match) => ({ ...match, alias: aliases[index] }))
            : [],
        ),
        truncated: answers.some(
          (answer) => answer.status === "fulfilled" && answer.value.truncated,
        ),
        error: failed ? errorMessage(failed.reason) : null,
      });
    }, SEARCH_DELAY_MS);
    return () => {
      clearTimeout(timer);
      cancel.abort();
    };
  }, [base, key, query]);
  return { query, found, searching: Boolean(query) && found?.query !== query };
}
