import { useEffect } from "react";
import { chatIdForTask } from "../chat/chatWorkspace";
import { graphTargetKey } from "../core/graphTarget";
import type { Episode } from "../core/types";
import { useRefreshRuntime, useResource } from "../core/useResource";
import { episodeProfile, episodesProfile } from "../experiments/episodeResources";
import type { AgentRunRoute } from "./agentThreadModel";

/** The conversation a run's agent works in: an orchestrator's branch, or an Experiment's own chat. */
export function runChatId(episode: Episode): string | null {
  if (episode.mode === "auto_research") return episode.graph_target.branch_id ?? null;
  for (const task of episode.tasks) {
    const chatId = chatIdForTask(task);
    if (chatId) return chatId;
  }
  return null;
}

/** The newest run of the conversation `episode` ran in, so added turns show the run they started. */
export function currentRun(episode: Episode, episodes: readonly Episode[]): Episode {
  const chatId = runChatId(episode);
  if (!chatId) return episode;
  return episodes
    .filter((item) => item.mode === episode.mode && runChatId(item) === chatId)
    .reduce((newest, item) => (item.created_at > newest.created_at ? item : newest), episode);
}

export interface OpenRun {
  route: AgentRunRoute;
  episode: Episode | null;
  error: unknown;
}

/**
 * The run the Space's Agent page shows, kept current while it is open. A run the
 * project's list leaves out, such as one on an archived branch, is read by itself.
 */
export function useOpenRun(route: AgentRunRoute | null): OpenRun | null {
  const { scheduler } = useRefreshRuntime();
  const projectId = route?.projectId ?? null;
  const list = useResource(
    "space-run:episodes",
    projectId ? episodesProfile(projectId) : null,
    undefined,
    true,
  );
  const listed = list.value?.find((item) => item.episode_id === route?.episodeId) ?? null;
  const exact = useResource(
    "space-run:episode",
    route && list.value && !listed ? episodeProfile(route.projectId, route.episodeId) : null,
    undefined,
    true,
  );
  const found = listed ?? exact.value?.episode ?? null;
  const episode = found && currentRun(found, list.value ?? []);
  const currentRef = episode ? graphTargetKey(episode.graph_target) : "main";
  useEffect(
    () => (projectId ? scheduler.holdProject({ projectId, currentRef }) : undefined),
    [scheduler, projectId, currentRef],
  );
  if (!route) return null;
  const missing = exact.value && !exact.value.episode ? new Error("Run not found") : null;
  return { route, episode, error: episode ? null : (missing ?? exact.error ?? list.error) };
}
