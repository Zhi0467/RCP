import { useEffect, useMemo } from "react";
import { RepositoryChanges } from "./CodeChanges";
import {
  changeCount,
  codeGit,
  useCodeGits,
  type CodeGit,
  type CodeGitShown,
  type ShownDiff,
} from "./codeGit";
import type { CodeRepository } from "./codePlaces.ts";

const REFRESH_MS = 4000;

/** Every checkout's changes: read when a turn moves the revision, and kept fresh in view. */
export function useWatchedChanges(
  base: string,
  repositories: readonly CodeRepository[],
  revision: string,
  watching: boolean,
): { all: readonly CodeGit[]; shown: readonly CodeGitShown[] } {
  const key = JSON.stringify(repositories);
  const all = useMemo(
    () => (JSON.parse(key) as CodeRepository[]).map((item) => codeGit(base, item)),
    [base, key],
  );
  useEffect(() => {
    const read = () => {
      if (document.visibilityState === "visible") all.forEach((git) => void git.read());
    };
    read();
    document.addEventListener("visibilitychange", read);
    const timer = watching ? setInterval(read, REFRESH_MS) : undefined;
    return () => {
      document.removeEventListener("visibilitychange", read);
      clearInterval(timer);
    };
  }, [all, revision, watching]);
  useEffect(() => {
    if (watching) all.forEach((git) => void git.checkRemote());
  }, [all, watching]);
  return { all, shown: useCodeGits(all) };
}

export function CodeTabs({
  tab,
  shown,
  onTab,
}: {
  tab: "files" | "changes";
  shown: readonly CodeGitShown[];
  onTab: (tab: "files" | "changes") => void;
}) {
  const count = shown.reduce((total, item) => total + changeCount(item.changes), 0);
  return (
    <div className="segmented code-tabs" role="group" aria-label="Sidebar">
      <button type="button" aria-pressed={tab === "files"} onClick={() => onTab("files")}>
        Files
      </button>
      <button type="button" aria-pressed={tab === "changes"} onClick={() => onTab("changes")}>
        Changes {count > 0 && <i>{count}</i>}
      </button>
    </div>
  );
}

export function CodeChangesList({
  repositories,
  gits,
  diff,
  onShow,
  onPulled,
  onAsk,
}: {
  repositories: readonly CodeRepository[];
  gits: readonly CodeGit[];
  diff: ShownDiff | null;
  onShow: (diff: ShownDiff) => void;
  onPulled: () => void;
  onAsk?: (text: string) => void;
}) {
  return (
    <div className="code-changes-list">
      {repositories.map((repository, index) => (
        <RepositoryChanges
          key={gits[index].url}
          git={gits[index]}
          repository={repository}
          nested={repositories.length > 1}
          shown={diff}
          onShow={onShow}
          onPulled={onPulled}
          onAsk={onAsk}
        />
      ))}
    </div>
  );
}
