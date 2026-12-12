import { ArrowDown } from "lucide-react";
import { useImperativeHandle, type ReactNode, type Ref, type RefObject } from "react";
import { useAgentWindowScroll, type AgentWindowScroll } from "./useAgentWindowScroll";

/**
 * The scrolling body of every agent window. It follows the newest line and
 * reopens each conversation where the reader left it.
 */
export function AgentWindowLines({
  scrollKey,
  linesRef,
  transcript,
  questions,
  cards,
  scroll,
  notice,
  onNearTop,
  children,
}: {
  scrollKey: string;
  linesRef: RefObject<HTMLDivElement | null>;
  transcript: unknown;
  questions: unknown;
  cards: unknown;
  scroll?: Ref<AgentWindowScroll>;
  /** A failure of the member's own action, held over the transcript's foot. */
  notice?: ReactNode;
  /** Called while the reader is within one view of the top. */
  onNearTop?: () => void;
  children: ReactNode;
}) {
  const handle = useAgentWindowScroll(scrollKey, linesRef, transcript, questions, cards);
  useImperativeHandle(scroll, () => handle);
  return (
    <div
      className="agent-chat-view-lines"
      onScroll={(event) => {
        handle.handleChatScroll(event);
        const element = event.currentTarget;
        if (onNearTop && element.scrollTop < element.clientHeight) onNearTop();
      }}
      ref={linesRef}
    >
      {children}
      {notice && <div className="agent-chat-view-notice">{notice}</div>}
      <div className="agent-chat-view-jump" data-shown={handle.farFromBottom || undefined}>
        <button
          type="button"
          className="icon-button"
          aria-label="Jump to latest"
          title="Jump to latest"
          onClick={handle.jumpToLatest}
        >
          <ArrowDown size={16} />
        </button>
      </div>
    </div>
  );
}
