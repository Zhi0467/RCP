import { useEffect } from "react";
import { chatsResourceProfile } from "../chat/chatResources";
import { chatIdForTask } from "../chat/chatWorkspace";
import { graphTargetKey, MAIN_GRAPH } from "../core/graphTarget";
import type { ChatSummary, Episode, GraphTargetRef } from "../core/types";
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

/** The newest run of a conversation, so added turns show the run they started; null for other chats. */
export function newestRun(chatId: string | null, episodes: readonly Episode[]): Episode | null {
  if (!chatId) return null;
  return episodes
    .filter((item) => runChatId(item) === chatId)
    .reduce<Episode | null>(
      (newest, item) => (newest && newest.created_at >= item.created_at ? newest : item),
      null,
    );
}

export interface OpenRun {
  route: AgentRunRoute;
  /** The run the conversation belongs to; null while it loads and for any other chat. */
  episode: Episode | null;
  /** The conversation to show, once known. */
  chat: { chatId: string | null; target: GraphTargetRef } | null;
  /** The open chat as its project lists it, when no run owns it. */
  summary: ChatSummary | null;
  error: unknown;
}

/**
 * The run or project chat the Space's Agent page shows, kept current while it is open. A run the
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
  const byChat = route && "chatId" in route ? route : null;
  const episodeId = route && "episodeId" in route ? route.episodeId : null;
  const listed = list.value?.find((item) => item.episode_id === episodeId) ?? null;
  const exact = useResource(
    "space-run:episode",
    projectId && episodeId && list.value && !listed ? episodeProfile(projectId, episodeId) : null,
    undefined,
    true,
  );
  const found = listed ?? exact.value?.episode ?? null;
  const episode =
    newestRun(byChat ? byChat.chatId : found && runChatId(found), list.value ?? []) ?? found;
  const chat = episode
    ? { chatId: runChatId(episode), target: episode.graph_target }
    : byChat && (list.value || list.error)
      ? byChat
      : null;
  const chats = useResource(
    "space-run:chats",
    byChat && !episode
      ? chatsResourceProfile(
          byChat.projectId,
          `/api/projects/${encodeURIComponent(byChat.projectId)}`,
        )
      : null,
    undefined,
    true,
  );
  const summary =
    (byChat && !episode && chats.value?.summaries.find((item) => item.chat_id === byChat.chatId)) ||
    null;
  const currentRef = graphTargetKey(chat?.target ?? MAIN_GRAPH);
  useEffect(
    () => (projectId ? scheduler.holdProject({ projectId, currentRef }) : undefined),
    [scheduler, projectId, currentRef],
  );
  if (!route) return null;
  const missing = exact.value && !exact.value.episode ? new Error("Run not found") : null;
  return {
    route,
    episode,
    chat,
    summary,
    error: chat ? null : (missing ?? exact.error ?? list.error),
  };
}
