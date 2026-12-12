import type { AppView, Episode, ExperimentLoopIndexEntry, GraphTargetRef } from "./types";

export const MAIN_GRAPH: GraphTargetRef = { kind: "main" };

/** Browser state identity; project ids sent to the backend stay unchanged. */
export function graphSessionKey(projectId: string, target: GraphTargetRef = MAIN_GRAPH): string {
  return target.kind === "main" ? projectId : `${projectId}:branch:${target.branch_id}`;
}

/** The episode that owns a branch; a graph-archived Experiment stays in the index only. */
export function branchOwnerEpisode(
  target: GraphTargetRef,
  episodes: Episode[],
  experimentLoops: ExperimentLoopIndexEntry[],
): Episode | null {
  if (target.kind !== "branch") return null;
  return (
    [...episodes, ...experimentLoops.map((entry) => entry.episode)].find(
      (episode) =>
        episode.graph_branch?.branch_id === target.branch_id &&
        episode.episode_id === episode.graph_branch.current_episode_id,
    ) ?? null
  );
}

/** An isolated Experiment started from main runs on the branch named for its episode. */
export function experimentStartTarget(
  current: GraphTargetRef,
  graphIsolation: boolean | undefined,
  episodeId: string | null | undefined,
): GraphTargetRef {
  return graphIsolation && current.kind === "main" && episodeId
    ? { kind: "branch", branch_id: episodeId }
    : current;
}

/** `main` or `branch:<id>`, the server's `GraphTargetRef.key`. */
export function graphTargetKey(target: GraphTargetRef): string {
  return target.kind === "main" ? "main" : `branch:${target.branch_id}`;
}

export function sameGraphTarget(
  left: GraphTargetRef = MAIN_GRAPH,
  right: GraphTargetRef = MAIN_GRAPH,
): boolean {
  return left.kind === right.kind && (left.kind === "main" || left.branch_id === right.branch_id);
}

export function graphTargetUrl(path: string, target: GraphTargetRef = MAIN_GRAPH): string {
  if (target.kind === "main") return path;
  return `${path}${path.includes("?") ? "&" : "?"}branch_id=${encodeURIComponent(target.branch_id)}`;
}

export function graphTargetFromHash(hash: string): GraphTargetRef {
  const params = new URLSearchParams(hash.split("?")[1] ?? "");
  // Preserve an invalid supplied target for backend rejection; never fall back to main.
  return params.has("branch_id")
    ? { kind: "branch", branch_id: params.get("branch_id") ?? "" }
    : MAIN_GRAPH;
}

export interface ProjectHashSelection {
  chatId?: string;
  /** A reply in that chat to scroll to once. */
  turnId?: string;
  /** A pinned page to open in Artifacts. */
  pinId?: string;
  /** Exact Auto-research selection on Runs; Experiment routes carry additional identity. */
  autoResearchEpisodeId?: string;
}

/** null view preserves the existing bare project route. */
export function projectViewHash(
  projectId: string,
  target: GraphTargetRef,
  view: AppView | null,
  selection: ProjectHashSelection = {},
): string {
  const params = new URLSearchParams();
  if (view !== null) params.set("view", view === "execution" ? "runs" : view);
  if (selection.chatId !== undefined) params.set("chat", selection.chatId);
  if (selection.turnId !== undefined) params.set("turn", selection.turnId);
  if (selection.pinId !== undefined) params.set("pin", selection.pinId);
  if (selection.autoResearchEpisodeId !== undefined) {
    params.set("mode", "auto_research");
    params.set("episode", selection.autoResearchEpisodeId);
  }
  if (target.kind === "branch") params.set("branch_id", target.branch_id);
  return `#/projects/${encodeURIComponent(projectId)}${params.size ? `?${params}` : ""}`;
}

export function graphViewHash(
  projectId: string,
  target: GraphTargetRef,
  view: AppView = "dag",
): string {
  return projectViewHash(projectId, target, view);
}

export function turnFromHash(hash: string): string | null {
  return new URLSearchParams(hash.split("?")[1] ?? "").get("turn");
}

/** The location asking its view to show `turn`. */
export function hashWithTurn(hash: string, turn: string): string {
  const [path, query = ""] = hash.split("?");
  const params = new URLSearchParams(query);
  params.set("turn", turn);
  return `${path}?${params}`;
}

export function hashWithoutTurn(hash: string): string {
  const [path, query = ""] = hash.split("?");
  const params = new URLSearchParams(query);
  params.delete("turn");
  return params.size ? `${path}?${params}` : path;
}
