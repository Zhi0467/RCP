export const CHAT_LIST_DEFAULT_WIDTH = 260;
export const CHAT_LIST_COLLAPSED_WIDTH = 0;
export const CHAT_LIST_DIVIDER_WIDTH = 1;
export const CHAT_LIST_MIN_WIDTH = 190;
export const CHAT_LIST_MIN_WIDTH_COMPACT = 110;
export const CHAT_LIST_MAX_WIDTH = 420;
export const CHAT_SURFACE_MIN_WIDTH = 300;

export interface ChatListWidthBounds {
  minimum: number;
  maximum: number;
}

export function chatListWidthBounds(containerWidth: number): ChatListWidthBounds {
  const minimum = containerWidth < 720 ? CHAT_LIST_MIN_WIDTH_COMPACT : CHAT_LIST_MIN_WIDTH;
  const maximum = Math.max(
    minimum,
    Math.min(CHAT_LIST_MAX_WIDTH, containerWidth - CHAT_SURFACE_MIN_WIDTH),
  );
  return { minimum, maximum };
}

export function isChatListToggleShortcut(
  event: Pick<KeyboardEvent, "key" | "metaKey" | "altKey" | "ctrlKey" | "shiftKey" | "repeat">,
): boolean {
  return (
    event.metaKey &&
    !event.altKey &&
    !event.ctrlKey &&
    !event.shiftKey &&
    !event.repeat &&
    event.key.toLowerCase() === "b"
  );
}

/** Where a scrolled chat view stands, from the last position it observed. */
export interface ChatScrollObservation {
  previousTop: number;
  top: number;
  scrollHeight: number;
  clientHeight: number;
}

/**
 * True when the reader moved the view up. A position that dropped only because
 * content below shrank lands on the bottom, so it is not a move up.
 */
export function chatReaderMovedUp(observation: ChatScrollObservation): boolean {
  const distance = observation.scrollHeight - observation.top - observation.clientHeight;
  return observation.top < observation.previousTop - 1 && distance > 1;
}

/** A chat follows new content only while the reader sits at its bottom. */
export function chatFollowsBottom(observation: ChatScrollObservation, tolerance: number): boolean {
  if (chatReaderMovedUp(observation)) return false;
  return observation.scrollHeight - observation.top - observation.clientHeight <= tolerance;
}

/** Where the reader left a chat: at its bottom, or at `top` above it. */
export interface SavedChatScroll {
  atBottom: boolean;
  top: number;
}

/** Saving decides the bottom by distance alone; a nudge within the tolerance still counts. */
export function savedChatScroll(
  observation: Omit<ChatScrollObservation, "previousTop">,
  tolerance: number,
): SavedChatScroll {
  return {
    atBottom: observation.scrollHeight - observation.top - observation.clientHeight <= tolerance,
    top: observation.top,
  };
}

/**
 * Where a chat reopens: a requested turn wins, then a place the reader left above the
 * bottom, else the bottom, which `stick` follows however its content changed meanwhile.
 */
export function chatScrollRestore(
  saved: SavedChatScroll | undefined,
  turnRequested: boolean,
): { stick: boolean; top: number | null } {
  if (turnRequested) return { stick: false, top: null };
  if (saved && !saved.atBottom) return { stick: false, top: saved.top };
  return { stick: true, top: null };
}

export function chatFarFromBottom(observation: ChatScrollObservation): boolean {
  const distance = observation.scrollHeight - observation.top - observation.clientHeight;
  return distance > observation.clientHeight;
}
