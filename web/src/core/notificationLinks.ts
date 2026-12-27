// A notification carries one generic link, `#/projects/{p}/targets/{t}/{kind}/{id}`,
// built by the backend without knowing Web routes. App resolves it once into the
// ordinary route for that item, so route construction stays in one place.

import {
  AUTO_RESEARCH_ROUTE_PREFIX,
  experimentBoardHref,
  experimentBoardRouteToken,
} from "../experiments/experimentBoardModel";
import { MAIN_GRAPH, projectViewHash } from "./graphTarget";
import type { Episode, ExperimentLoopIndexEntry, GraphTargetRef } from "./types";

export type NotificationItemKind =
  | "proposal"
  | "decision"
  | "blocker"
  | "episode"
  | "artifact"
  | "node"
  | "paper"
  | "consolidation"
  | "comment"
  | "chat"
  | "reply";

export interface NotificationLink {
  projectId: string;
  target: string;
  kind: NotificationItemKind;
  itemId: string;
}

const LINK_PATTERN =
  /^#\/projects\/([^/?#]+)\/targets\/([^/?#]+)\/(proposal|decision|blocker|episode|artifact|node|paper|consolidation|comment|chat|reply)\/([^/?#]+)$/;

export function buildNotificationLink(link: NotificationLink): string {
  const segment = (value: string) =>
    encodeURIComponent(value).replace(
      /[.!'()*]/g,
      (char) => `%${char.charCodeAt(0).toString(16).toUpperCase()}`,
    );
  return `#/projects/${segment(link.projectId)}/targets/${segment(link.target)}/${segment(link.kind)}/${segment(link.itemId)}`;
}

export function parseNotificationLink(hash: string): NotificationLink | null {
  const match = LINK_PATTERN.exec(hash.slice(hash.indexOf("#")));
  if (!match) return null;
  try {
    return {
      projectId: decodeURIComponent(match[1]),
      target: decodeURIComponent(match[2]),
      kind: match[3] as NotificationItemKind,
      itemId: decodeURIComponent(match[4]),
    };
  } catch {
    return null;
  }
}

/** A notification link is resolved in place; it never names a project route of its own. */
export function isNotificationLinkHash(hash: string): boolean {
  return parseNotificationLink(hash) !== null;
}

/**
 * Graph items and consolidation rows open in the Inbox; App then opens a graph
 * node itself, resolved or not.
 */
export function graphNotificationHash(link: NotificationLink): string {
  const target =
    link.kind === "consolidation" && link.target.startsWith("branch:")
      ? { kind: "branch" as const, branch_id: link.target.slice("branch:".length) }
      : MAIN_GRAPH;
  return projectViewHash(link.projectId, target, "attention");
}

/**
 * An episode opens its exact run when it is still listed, else the Runs view.
 * An Auto-research run opens on its own branch, so the reader lands where it writes.
 */
export function episodeNotificationHash(
  link: NotificationLink,
  episode: Episode | null,
  experimentEntries: ExperimentLoopIndexEntry[],
): string {
  if (episode?.mode === "auto_research" && episode.graph_target?.kind === "branch") {
    return projectViewHash(link.projectId, episode.graph_target, "execution", {
      autoResearchEpisodeId: episode.episode_id,
    });
  }
  return episodeRunHash(link.projectId, link.itemId, episode, experimentEntries);
}

/**
 * A chat opens the Chats view on it; a reply opens its chat and scrolls to it.
 * A reply whose chat is unknown opens the Chats view alone.
 */
export function chatNotificationHash(link: NotificationLink, chatId: string | null): string {
  const branchId = link.target.replace(/^branch:/, "");
  const target: GraphTargetRef =
    branchId === "main" ? MAIN_GRAPH : { kind: "branch", branch_id: branchId };
  if (!chatId) return projectViewHash(link.projectId, target, "chats");
  return projectViewHash(link.projectId, target, "chats", {
    chatId,
    ...(link.kind === "reply" ? { turnId: link.itemId } : {}),
  });
}

/** The fields of `GET …/comment-threads/{t}` that place a thread. */
export interface CommentThreadPlace {
  target_kind: "artifact" | "paper" | "reply" | "code";
  target_id: string;
  /** `main` or `branch:{id}`. */
  graph_target: string;
  /** The chat a `reply` or `code` thread goes to. */
  chat_id?: string | null;
}

export function commentThreadGraphTarget(thread: CommentThreadPlace): GraphTargetRef {
  return thread.graph_target.startsWith("branch:")
    ? { kind: "branch", branch_id: thread.graph_target.slice("branch:".length) }
    : MAIN_GRAPH;
}

/**
 * A comment opens the view that shows its target: Paper on its file, Chats on
 * the reply's or the code's chat, or Artifacts, where App then opens the artifact itself.
 */
export function commentThreadHash(projectId: string, thread: CommentThreadPlace): string {
  const target = commentThreadGraphTarget(thread);
  if (thread.target_kind === "paper") {
    return `${projectViewHash(projectId, target, "paper")}&paper_file=${encodeURIComponent(thread.target_id)}`;
  }
  if (thread.target_kind === "reply" || thread.target_kind === "code") {
    return projectViewHash(
      projectId,
      target,
      "chats",
      thread.chat_id ? { chatId: thread.chat_id } : {},
    );
  }
  return projectViewHash(projectId, target, "artifacts");
}

/** The exact run route for one episode id: an Auto-research route, or the Experiment's board entry. */
export function episodeRunHash(
  projectId: string,
  episodeId: string,
  episode: Episode | null,
  experimentEntries: ExperimentLoopIndexEntry[],
): string {
  if (episode?.mode === "auto_research") {
    return experimentBoardHref(projectId, `${AUTO_RESEARCH_ROUTE_PREFIX}${episode.episode_id}`);
  }
  const entry = experimentEntries.find((item) => item.episode?.episode_id === episodeId);
  return entry
    ? experimentBoardHref(projectId, experimentBoardRouteToken(entry))
    : projectViewHash(projectId, MAIN_GRAPH, "execution");
}

// Read once at load, like a pairing code, so a sign-in in between keeps it.
export const initialNotificationLink: NotificationLink | null =
  typeof window === "undefined" ? null : parseNotificationLink(window.location.hash);
