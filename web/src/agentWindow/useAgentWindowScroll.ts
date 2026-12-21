import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type RefObject,
} from "react";
import {
  chatFarFromBottom,
  chatFollowsBottom,
  chatReaderMovedUp,
  CHAT_SCROLL_MEMORY_LIMIT,
  chatScrollRestore,
  parseSavedChatScrolls,
  savedChatScroll,
  type ChatScrollObservation,
  type ChatTopLine,
  type SavedChatScroll,
} from "../chat/chatLayout";
import { flashRect, toRect } from "../comments/react/domText";
import { hashWithoutTurn, turnFromHash } from "../core/graphTarget";
import {
  CHAT_REVEAL_HOLD_MS,
  CHAT_SCROLL_BOTTOM_TOLERANCE_PX,
  READER_SCROLL_GRACE_MS,
} from "../core/uiConstants";
const CHAT_SCROLL_STORAGE_KEY = "rcp:chat-scroll";
const CHAT_SCROLL_STORE_DELAY_MS = 250;
const TURN_FLASH_DELAY_MS = 350;
/** Keys that scroll a focused transcript toward older lines. */
const READER_UP_KEYS = new Set(["ArrowUp", "PageUp", "Home"]);

function storedChatScrolls(): Map<string, SavedChatScroll> {
  try {
    return new Map(parseSavedChatScrolls(localStorage.getItem(CHAT_SCROLL_STORAGE_KEY)));
  } catch {
    return new Map();
  }
}

// Where the reader left each chat, kept across reloads; a chat without an entry
// opens at its bottom.
const chatScrollPositions = storedChatScrolls();
let chatScrollStoreTimer: number | undefined;

function setChatScroll(scrollKey: string, saved: SavedChatScroll) {
  chatScrollPositions.delete(scrollKey);
  chatScrollPositions.set(scrollKey, saved);
  for (const key of chatScrollPositions.keys()) {
    if (chatScrollPositions.size <= CHAT_SCROLL_MEMORY_LIMIT) break;
    chatScrollPositions.delete(key);
  }
  window.clearTimeout(chatScrollStoreTimer);
  chatScrollStoreTimer = window.setTimeout(() => {
    try {
      localStorage.setItem(CHAT_SCROLL_STORAGE_KEY, JSON.stringify([...chatScrollPositions]));
    } catch {
      return;
    }
  }, CHAT_SCROLL_STORE_DELAY_MS);
}

function subscribeHash(listener: () => void): () => void {
  window.addEventListener("hashchange", listener);
  return () => window.removeEventListener("hashchange", listener);
}

/** The turn the location asks to show, from its `turn` parameter. */
export function useRequestedTurn(): string | null {
  return useSyncExternalStore(
    subscribeHash,
    () => turnFromHash(window.location.hash),
    () => null,
  );
}

function chatScrollObservation(element: HTMLElement, previousTop: number) {
  return {
    previousTop,
    top: element.scrollTop,
    scrollHeight: element.scrollHeight,
    clientHeight: element.clientHeight,
  };
}

interface ReadingAnchor {
  element: Element;
  top: number;
  /** The row at the edge, found again by its key when a render replaced the element. */
  row: string | null;
  rowTop: number;
}

/** The first element matching `selector` whose bottom is below the view's top edge. */
function firstBelowEdge(root: HTMLElement, selector: string): HTMLElement | null {
  const edge = root.getBoundingClientRect().top;
  const items = root.querySelectorAll<HTMLElement>(selector);
  let low = 0;
  let high = items.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (items[middle].getBoundingClientRect().bottom > edge) high = middle;
    else low = middle + 1;
  }
  return items[low] ?? null;
}

/**
 * The innermost element at the top edge of the view, and how far below that edge it
 * starts. The scroller's own anchoring is off, so the chat holds this element in
 * place when content above it resizes or the view narrows.
 */
function readingAnchor(root: HTMLElement): ReadingAnchor | null {
  if (root.clientHeight === 0) return null;
  const edge = root.getBoundingClientRect().top;
  let element: Element = root;
  for (;;) {
    const next = [...element.children].find((child) => child.getBoundingClientRect().bottom > edge);
    if (!next) break;
    element = next;
  }
  if (element === root) return null;
  const row = firstBelowEdge(root, "[data-row-key]");
  return {
    element,
    top: element.getBoundingClientRect().top - edge,
    row: row?.dataset.rowKey ?? null,
    rowTop: row ? row.getBoundingClientRect().top - edge : 0,
  };
}

/** How far the anchor moved since it was taken; null once neither it nor its row is shown. */
function anchorShift(root: HTMLElement, anchor: ReadingAnchor): number | null {
  const edge = root.getBoundingClientRect().top;
  if (anchor.element.isConnected)
    return anchor.element.getBoundingClientRect().top - edge - anchor.top;
  const row = anchor.row ? root.querySelector(`[data-row-key="${CSS.escape(anchor.row)}"]`) : null;
  return row ? row.getBoundingClientRect().top - edge - anchor.rowTop : null;
}

/** The transcript line at the top edge of the view; lines run top to bottom. */
function topLine(root: HTMLElement): ChatTopLine | null {
  const line = firstBelowEdge(root, "[data-line-id]");
  if (!line?.dataset.lineId) return null;
  return {
    lineId: line.dataset.lineId,
    offset: line.getBoundingClientRect().top - root.getBoundingClientRect().top,
  };
}

let readerInputAt = Number.NEGATIVE_INFINITY;
let readerHolding = false;
let readerInputWatched = false;

function watchReaderInput() {
  if (readerInputWatched) return;
  readerInputWatched = true;
  const options = { capture: true, passive: true };
  const mark = () => {
    readerInputAt = performance.now();
  };
  for (const type of ["wheel", "touchmove", "keydown"])
    document.addEventListener(type, mark, options);
  document.addEventListener(
    "pointerdown",
    () => {
      readerHolding = true;
      mark();
    },
    options,
  );
  for (const type of ["pointerup", "pointercancel"])
    document.addEventListener(
      type,
      () => {
        readerHolding = false;
        mark();
      },
      options,
    );
}

/**
 * Whether the reader has acted since `openedAt`. Content that shrinks and grows
 * between two looks lowers the scroll top too, and is not the reader's move.
 */
function readerActedSince(openedAt: number): boolean {
  if (readerInputAt <= openedAt) return false;
  return readerHolding || performance.now() - readerInputAt < READER_SCROLL_GRACE_MS;
}

const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function aimAt(target: Element) {
  target.scrollIntoView({ block: "center", behavior: reducedMotion() ? "auto" : "smooth" });
}

function rememberFollowing(scrollKey: string, top: number) {
  setChatScroll(scrollKey, { atBottom: true, lineId: null, offset: 0, top });
}

function rememberChatScroll(scrollKey: string, element: HTMLElement) {
  if (element.clientHeight === 0) return;
  setChatScroll(
    scrollKey,
    savedChatScroll(
      chatScrollObservation(element, 0),
      CHAT_SCROLL_BOTTOM_TOLERANCE_PX,
      topLine(element),
    ),
  );
}

/**
 * Moves the view toward a saved place and says whether it is placed. The saved line
 * waits until the transcript renders; a transcript without it falls back to `top`.
 */
function placeSavedScroll(element: HTMLElement, place: SavedChatScroll): boolean {
  const line = place.lineId
    ? element.querySelector(`[data-line-id="${CSS.escape(place.lineId)}"]`)
    : null;
  if (line) {
    element.scrollTop +=
      line.getBoundingClientRect().top - element.getBoundingClientRect().top - place.offset;
    return true;
  }
  if (place.lineId && !element.querySelector("[data-line-id]")) return false;
  element.scrollTop = place.top;
  return place.lineId !== null || element.scrollHeight > element.clientHeight;
}

export function useAgentWindowScroll(
  scrollKey: string,
  chatLinesRef: RefObject<HTMLDivElement | null>,
  transcript: unknown,
  questions: unknown,
  cards: unknown,
) {
  const [opening] = useState(() => chatScrollRestore(chatScrollPositions.get(scrollKey), false));
  // A saved place is applied as the transcript renders, until its line is placed
  // or the reader scrolls.
  const restoreRef = useRef(opening.place);
  const shouldStickToBottomRef = useRef(opening.stick);
  // The last scroll position this view observed; a smaller one means the reader
  // moved up, and only the reader's own return to the bottom re-sticks.
  const lastScrollTopRef = useRef(0);
  const lastScrollHeightRef = useRef(0);
  const observed = (element: HTMLElement) => {
    lastScrollTopRef.current = element.scrollTop;
    lastScrollHeightRef.current = element.scrollHeight;
  };
  const openedAtRef = useRef(performance.now());
  const readerMoved = (observation: ChatScrollObservation) =>
    chatReaderMovedUp(observation) &&
    (observation.scrollHeight === lastScrollHeightRef.current ||
      readerActedSince(openedAtRef.current));
  const lastChatIdRef = useRef(scrollKey);
  const readingAnchorRef = useRef<ReadingAnchor | null>(null);
  const [farFromBottom, setFarFromBottom] = useState(false);
  const requestedTurn = useRequestedTurn();
  const pendingTurnRef = useRef<string | null>(null);
  const flashTimerRef = useRef<number | undefined>(undefined);
  const revealRef = useRef<{ target: Element; until: number } | null>(null);
  const reveal = (target: Element) => {
    shouldStickToBottomRef.current = false;
    restoreRef.current = null;
    revealRef.current = { target, until: performance.now() + CHAT_REVEAL_HOLD_MS };
    aimAt(target);
  };
  const revealing = () => {
    const trip = revealRef.current;
    if (trip && trip.target.isConnected && performance.now() < trip.until) return trip.target;
    revealRef.current = null;
    return null;
  };
  useEffect(() => {
    if (!requestedTurn) return;
    pendingTurnRef.current = requestedTurn;
    restoreRef.current = null;
    shouldStickToBottomRef.current = false;
  }, [requestedTurn]);
  useEffect(() => () => window.clearTimeout(flashTimerRef.current), []);
  const reopen = () => {
    openedAtRef.current = performance.now();
    const next = chatScrollRestore(
      chatScrollPositions.get(lastChatIdRef.current),
      Boolean(pendingTurnRef.current),
    );
    restoreRef.current = next.place;
    shouldStickToBottomRef.current = next.stick;
  };
  const placeRef = useRef<() => void>(() => undefined);
  placeRef.current = () => {
    const element = chatLinesRef.current;
    if (!element) return;
    const settle = () => setFarFromBottom(chatFarFromBottom(chatScrollObservation(element, 0)));
    const turn = pendingTurnRef.current;
    const reply = turn
      ? [
          ...element.querySelectorAll(`.agent-chat-view-line[data-task-id="${CSS.escape(turn)}"]`),
        ].at(-1)
      : undefined;
    if (reply) {
      pendingTurnRef.current = null;
      window.history.replaceState(window.history.state, "", hashWithoutTurn(window.location.hash));
      reveal(reply);
      window.clearTimeout(flashTimerRef.current);
      flashTimerRef.current = window.setTimeout(
        () => flashRect(toRect(reply.getBoundingClientRect())),
        TURN_FLASH_DELAY_MS,
      );
    }
    if (restoreRef.current !== null) {
      const placed = placeSavedScroll(element, restoreRef.current);
      observed(element);
      if (placed) {
        restoreRef.current = null;
        readingAnchorRef.current = readingAnchor(element);
      }
      settle();
      return;
    }
    hold(element);
    rememberChatScroll(lastChatIdRef.current, element);
    settle();
  };
  const hold = (element: HTMLElement) => {
    const target = revealing();
    if (target) {
      aimAt(target);
      lastScrollHeightRef.current = element.scrollHeight;
      return;
    }
    // A refresh can render between the reader's scroll and its scroll event; their
    // position wins over a follow decided before they moved.
    if (readerMoved(chatScrollObservation(element, lastScrollTopRef.current)))
      shouldStickToBottomRef.current = false;
    if (element.scrollTop !== lastScrollTopRef.current)
      readingAnchorRef.current = readingAnchor(element);
    const anchor = readingAnchorRef.current;
    if (shouldStickToBottomRef.current) {
      element.scrollTop = element.scrollHeight;
      observed(element);
    } else if (anchor && element.clientHeight > 0) {
      const moved = anchorShift(element, anchor);
      if (moved !== null && Math.abs(moved) >= 1) {
        element.scrollTop += moved;
        observed(element);
      }
    }
    if (shouldStickToBottomRef.current || !anchor?.element.isConnected)
      readingAnchorRef.current = readingAnchor(element);
    lastScrollHeightRef.current = element.scrollHeight;
  };
  const holdRef = useRef(hold);
  holdRef.current = hold;
  useLayoutEffect(() => {
    const element = chatLinesRef.current;
    if (
      !element ||
      element.clientHeight === 0 ||
      lastChatIdRef.current !== scrollKey ||
      restoreRef.current !== null ||
      pendingTurnRef.current
    )
      return;
    holdRef.current(element);
  }, [scrollKey, chatLinesRef, transcript, questions, cards]);
  useEffect(() => {
    if (lastChatIdRef.current !== scrollKey) {
      lastChatIdRef.current = scrollKey;
      reopen();
    }
    placeRef.current();
    // Questions and cards load after the transcript and sit in it, so they move the bottom too.
  }, [scrollKey, chatLinesRef, transcript, questions, cards, requestedTurn]);
  useLayoutEffect(() => {
    reopen();
    placeRef.current();
  }, [chatLinesRef]);
  useLayoutEffect(() => {
    const element = chatLinesRef.current;
    return () => {
      if (!element || restoreRef.current !== null) return;
      const following =
        shouldStickToBottomRef.current &&
        !readerMoved(chatScrollObservation(element, lastScrollTopRef.current));
      if (following) rememberFollowing(lastChatIdRef.current, element.scrollTop);
      else rememberChatScroll(lastChatIdRef.current, element);
    };
  }, [chatLinesRef]);
  useEffect(() => {
    watchReaderInput();
    const element = chatLinesRef.current;
    if (!element) return;
    let height = element.clientHeight;
    const observer = new ResizeObserver(() => {
      const shown = height === 0;
      height = element.clientHeight;
      if (height === 0) return;
      if (shown) {
        reopen();
        observed(element);
      }
      placeRef.current();
    });
    observer.observe(element);
    const watch = (nodes: Iterable<Node>, observe: boolean) => {
      for (const node of nodes)
        if (node instanceof Element) {
          if (observe) observer.observe(node);
          else observer.unobserve(node);
        }
    };
    watch(element.children, true);
    const lines = new MutationObserver((records) => {
      for (const record of records) {
        watch(record.removedNodes, false);
        watch(record.addedNodes, true);
      }
    });
    lines.observe(element, { childList: true });
    const leaveBottom = () => {
      shouldStickToBottomRef.current = false;
      restoreRef.current = null;
      revealRef.current = null;
    };
    const arrive = () => {
      revealRef.current = null;
    };
    const wheel = (event: WheelEvent) => {
      if (event.deltaY < 0) leaveBottom();
    };
    const key = (event: KeyboardEvent) => {
      if (READER_UP_KEYS.has(event.key) || (event.key === " " && event.shiftKey)) leaveBottom();
    };
    const options = { passive: true };
    element.addEventListener("wheel", wheel, options);
    element.addEventListener("touchstart", leaveBottom, options);
    element.addEventListener("keydown", key);
    element.addEventListener("scrollend", arrive);
    return () => {
      lines.disconnect();
      observer.disconnect();
      element.removeEventListener("wheel", wheel);
      element.removeEventListener("touchstart", leaveBottom);
      element.removeEventListener("keydown", key);
      element.removeEventListener("scrollend", arrive);
    };
  }, [chatLinesRef]);
  const frameRef = useRef(0);
  useEffect(() => () => cancelAnimationFrame(frameRef.current), []);
  const observeScroll = (element: HTMLElement, key: string) => {
    if (lastChatIdRef.current !== key) return;
    // A position this view set itself, to restore or hold the reader's line, is not their move.
    if (element.scrollTop === lastScrollTopRef.current) return;
    restoreRef.current = null;
    const observation = chatScrollObservation(element, lastScrollTopRef.current);
    if (readerMoved(observation)) shouldStickToBottomRef.current = false;
    else if (chatFollowsBottom(observation, CHAT_SCROLL_BOTTOM_TOLERANCE_PX))
      shouldStickToBottomRef.current = true;
    observed(element);
    readingAnchorRef.current = readingAnchor(element);
    setFarFromBottom(chatFarFromBottom(chatScrollObservation(element, 0)));
    rememberChatScroll(key, element);
  };
  const handleChatScroll = (event: React.UIEvent<HTMLDivElement>) => {
    if (frameRef.current) return;
    const element = event.currentTarget;
    const key = scrollKey;
    frameRef.current = requestAnimationFrame(() => {
      frameRef.current = 0;
      observeScroll(element, key);
    });
  };

  const follow = () => {
    revealRef.current = null;
    shouldStickToBottomRef.current = true;
    restoreRef.current = null;
    rememberFollowing(scrollKey, chatLinesRef.current?.scrollTop ?? 0);
  };

  const jumpToLatest = () => {
    const element = chatLinesRef.current;
    if (!element) return;
    follow();
    element.scrollTo({ top: element.scrollHeight, behavior: reducedMotion() ? "auto" : "smooth" });
  };

  return {
    handleChatScroll,
    follow,
    reveal,
    farFromBottom,
    jumpToLatest,
  };
}

export type AgentWindowScroll = ReturnType<typeof useAgentWindowScroll>;
