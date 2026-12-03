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
  chatScrollRestore,
  savedChatScroll,
  type SavedChatScroll,
} from "../chat/chatLayout";
import { flashRect, toRect } from "../comments/react/domText";
import { hashWithoutTurn, turnFromHash } from "../core/graphTarget";
import { CHAT_SCROLL_BOTTOM_TOLERANCE_PX } from "../core/uiConstants";
// Where the reader left each chat in this session; a chat without an entry
// opens at its bottom.
const chatScrollPositions = new Map<string, SavedChatScroll>();
const TURN_FLASH_DELAY_MS = 350;

function subscribeHash(listener: () => void): () => void {
  window.addEventListener("hashchange", listener);
  return () => window.removeEventListener("hashchange", listener);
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
  return { element, top: element.getBoundingClientRect().top - edge };
}

function rememberChatScroll(scrollKey: string, element: HTMLElement) {
  if (element.clientHeight === 0) return;
  chatScrollPositions.set(
    scrollKey,
    savedChatScroll(chatScrollObservation(element, 0), CHAT_SCROLL_BOTTOM_TOLERANCE_PX),
  );
}

export function useAgentWindowScroll(
  scrollKey: string,
  chatLinesRef: RefObject<HTMLDivElement | null>,
  transcript: unknown,
  questions: unknown,
  cards: unknown,
) {
  const [opening] = useState(() => chatScrollRestore(chatScrollPositions.get(scrollKey), false));
  // A saved position is applied as the transcript renders, until the view
  // reaches it or the reader scrolls.
  const restoreTopRef = useRef(opening.top);
  const shouldStickToBottomRef = useRef(opening.stick);
  // The last scroll position this view observed; a smaller one means the reader
  // moved up, and only the reader's own return to the bottom re-sticks.
  const lastScrollTopRef = useRef(0);
  const lastChatIdRef = useRef(scrollKey);
  const readingAnchorRef = useRef<ReadingAnchor | null>(null);
  const [farFromBottom, setFarFromBottom] = useState(false);
  const requestedTurn = useSyncExternalStore(
    subscribeHash,
    () => turnFromHash(window.location.hash),
    () => null,
  );
  const pendingTurnRef = useRef<string | null>(null);
  const flashTimerRef = useRef<number | undefined>(undefined);
  useEffect(() => {
    if (!requestedTurn) return;
    pendingTurnRef.current = requestedTurn;
    restoreTopRef.current = null;
    shouldStickToBottomRef.current = false;
  }, [requestedTurn]);
  useEffect(() => () => window.clearTimeout(flashTimerRef.current), []);
  const reopen = () => {
    const next = chatScrollRestore(
      chatScrollPositions.get(lastChatIdRef.current),
      Boolean(pendingTurnRef.current),
    );
    restoreTopRef.current = next.top;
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
      reply.scrollIntoView({ behavior: "smooth", block: "center" });
      window.clearTimeout(flashTimerRef.current);
      flashTimerRef.current = window.setTimeout(
        () => flashRect(toRect(reply.getBoundingClientRect())),
        TURN_FLASH_DELAY_MS,
      );
    }
    if (restoreTopRef.current !== null) {
      element.scrollTop = restoreTopRef.current;
      lastScrollTopRef.current = element.scrollTop;
      if (element.scrollHeight > element.clientHeight) {
        restoreTopRef.current = null;
        readingAnchorRef.current = readingAnchor(element);
      }
      settle();
      return;
    }
    // A refresh can render between the reader's scroll and its scroll event; their
    // position wins over a follow decided before they moved.
    if (chatReaderMovedUp(chatScrollObservation(element, lastScrollTopRef.current)))
      shouldStickToBottomRef.current = false;
    const anchor = readingAnchorRef.current;
    if (shouldStickToBottomRef.current) {
      element.scrollTop = element.scrollHeight;
      lastScrollTopRef.current = element.scrollTop;
    } else if (!reply && anchor?.element.isConnected && element.clientHeight > 0) {
      const moved =
        anchor.element.getBoundingClientRect().top -
        element.getBoundingClientRect().top -
        anchor.top;
      if (Math.abs(moved) >= 1) {
        element.scrollTop += moved;
        lastScrollTopRef.current = element.scrollTop;
      }
    }
    readingAnchorRef.current = readingAnchor(element);
    rememberChatScroll(lastChatIdRef.current, element);
    settle();
  };
  useEffect(() => {
    if (lastChatIdRef.current !== scrollKey) {
      lastChatIdRef.current = scrollKey;
      reopen();
    }
    placeRef.current();
    // Questions and cards load after the transcript and sit in it, so they move the bottom too.
  }, [scrollKey, chatLinesRef, transcript, questions, cards, requestedTurn]);
  useLayoutEffect(() => {
    const element = chatLinesRef.current;
    return () => {
      if (element && restoreTopRef.current === null)
        rememberChatScroll(lastChatIdRef.current, element);
    };
  }, [chatLinesRef]);
  useEffect(() => {
    const element = chatLinesRef.current;
    if (!element) return;
    let height = element.clientHeight;
    const observer = new ResizeObserver(() => {
      const shown = height === 0;
      height = element.clientHeight;
      if (height === 0) return;
      if (shown) {
        reopen();
        lastScrollTopRef.current = element.scrollTop;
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
    return () => {
      lines.disconnect();
      observer.disconnect();
    };
  }, [chatLinesRef]);
  const handleChatScroll = (event: React.UIEvent<HTMLDivElement>) => {
    const element = event.currentTarget;
    // A restore the transcript was still too short to reach is not the reader's move.
    if (restoreTopRef.current !== null) {
      if (element.scrollTop === lastScrollTopRef.current) return;
      restoreTopRef.current = null;
    }
    const observation = chatScrollObservation(element, lastScrollTopRef.current);
    if (chatReaderMovedUp(observation)) shouldStickToBottomRef.current = false;
    else if (chatFollowsBottom(observation, CHAT_SCROLL_BOTTOM_TOLERANCE_PX))
      shouldStickToBottomRef.current = true;
    lastScrollTopRef.current = element.scrollTop;
    readingAnchorRef.current = readingAnchor(element);
    setFarFromBottom(chatFarFromBottom(chatScrollObservation(element, 0)));
    rememberChatScroll(scrollKey, element);
  };

  const follow = () => {
    shouldStickToBottomRef.current = true;
    restoreTopRef.current = null;
    chatScrollPositions.set(scrollKey, {
      atBottom: true,
      top: chatLinesRef.current?.scrollTop ?? 0,
    });
  };

  const jumpToLatest = () => {
    const element = chatLinesRef.current;
    if (!element) return;
    follow();
    const instant = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    element.scrollTo({ top: element.scrollHeight, behavior: instant ? "auto" : "smooth" });
  };

  return {
    restoreTopRef,
    handleChatScroll,
    follow,
    farFromBottom,
    jumpToLatest,
  };
}

export type AgentWindowScroll = ReturnType<typeof useAgentWindowScroll>;
