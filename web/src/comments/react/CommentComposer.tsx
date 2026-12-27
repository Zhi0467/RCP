import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useOverlayHost } from "../../ui/overlayHost";
import type { Point } from "../box.ts";
import { anchorQuote } from "../model.ts";
import type { CommentAnchor, CommentTarget } from "../types.ts";
import { CommentEditor } from "./CommentEditor";
import { clearCommentHighlight, showCommentHighlight } from "./commentHighlight.ts";
import { dropFailedComment, keepFailedComment } from "./failedComments.ts";
import type { CommentsController } from "./useCommentActions";
import "../comments.css";

/** A new thread waiting for its first post: where it was drawn and on what. */
export interface CommentOffer {
  target: CommentTarget;
  anchor: CommentAnchor;
  drawnVersion: string | null;
  /** Where the popover opens, in window coordinates. */
  point: PopoverAnchor | null;
  /** The selected text, kept highlighted while the popover is open. */
  range?: Range;
  /** Removes the drawn mark, when the popover closes. */
  clear?: () => void;
  /** What the field starts with. */
  text?: string;
}

/** A popover's top-left, below its anchor. */
export interface PopoverAnchor extends Point {
  /** The anchor's top edge: without room below, the popover opens above it. */
  top?: number;
}

const MARGIN = 8;

/** Keeps a fixed popover beside its point and inside the window. */
function usePopoverPlacement(point: PopoverAnchor | null) {
  const ref = useRef<HTMLElement | null>(null);
  const [place, setPlace] = useState<{ left: number; top: number } | null>(null);
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const { width, height } = element.getBoundingClientRect();
    const x = point?.x ?? window.innerWidth - width - MARGIN;
    const below = point ? point.y + MARGIN : 80;
    const above = point ? (point.top ?? point.y) - height - MARGIN : below;
    const y = below + height > window.innerHeight - MARGIN && above >= MARGIN ? above : below;
    setPlace({
      left: Math.max(MARGIN, Math.min(x, window.innerWidth - width - MARGIN)),
      top: Math.max(MARGIN, Math.min(y, window.innerHeight - height - MARGIN)),
    });
  }, [point]);
  return { ref, style: place ?? { visibility: "hidden" as const } };
}

/** A fixed popover that closes on Escape; the composer and the chat thread share it. */
export function CommentPopover({
  point,
  label,
  className = "",
  closeOutside = false,
  onClose,
  children,
}: {
  point: PopoverAnchor | null;
  label: string;
  className?: string;
  /** A press outside it closes it too, except on the selection's Comment offer. */
  closeOutside?: boolean;
  onClose: () => void;
  children: ReactNode;
}) {
  const { ref, style } = usePopoverPlacement(point);
  const host = useOverlayHost();
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") close.current();
    };
    const press = (event: PointerEvent) => {
      const target = event.target as Element | null;
      if (ref.current?.contains(target) || target?.closest?.(".chat-selection-comment")) return;
      close.current();
    };
    window.addEventListener("keydown", escape);
    if (closeOutside) document.addEventListener("pointerdown", press);
    return () => {
      window.removeEventListener("keydown", escape);
      document.removeEventListener("pointerdown", press);
    };
  }, [closeOutside, ref]);
  if (!host) return null;
  return createPortal(
    <section
      ref={ref as React.RefObject<HTMLElement>}
      className={`rcp-comment-composer ${className}`}
      role="dialog"
      aria-label={label}
      style={style}
    >
      {children}
    </section>,
    host,
  );
}

/** The popover at a selection: its quote and a Comment field with `@`. Submitting closes
 *  it at once and the comment saves behind it; one the server refuses comes back here
 *  with its text and the reason, after any offer already open. */
export function CommentComposer({
  offer,
  offerKey,
  comments,
  onClose,
  onCreated,
}: {
  offer: CommentOffer | null;
  /** Starts the field over for each new key; without one, a replaced offer keeps its text. */
  offerKey?: string | number;
  comments: CommentsController;
  onClose: () => void;
  onCreated?: (threadId: string) => void;
}) {
  const { failed } = comments;
  const shown = offer ?? failed?.offer;
  if (!shown) return null;
  const close = () => {
    if (offer) onClose();
    else if (failed) dropFailedComment(failed.id);
  };
  return (
    <OfferPopover
      key={offer ? `offer:${offerKey ?? ""}` : failed?.id}
      offer={shown}
      error={offer ? null : (failed?.error ?? null)}
      comments={comments}
      onClose={close}
      onSubmit={(text, typed) => {
        const { threadId, failure } = comments.create(
          shown.target,
          shown.anchor,
          text,
          shown.drawnVersion,
        );
        const again = { ...shown, clear: undefined, text: typed };
        void failure.then((reason) => {
          if (reason !== null) keepFailedComment(comments.owner, again, reason);
        });
        onCreated?.(threadId);
        close();
      }}
    />
  );
}

function OfferPopover({
  offer,
  error,
  comments,
  onClose,
  onSubmit,
}: {
  offer: CommentOffer;
  /** Why the server refused it before. Such a comment arrives unasked, so it neither
   *  takes focus nor goes away on a press elsewhere. */
  error: string | null;
  comments: CommentsController;
  onClose: () => void;
  onSubmit: (text: string, typed: string) => void;
}) {
  useEffect(() => {
    const owner = {};
    if (offer.range) showCommentHighlight(owner, [], [offer.range]);
    return () => clearCommentHighlight(owner);
  }, [offer.range]);
  return (
    <CommentPopover
      point={offer.point}
      label="Comment"
      closeOutside={error === null}
      onClose={onClose}
    >
      <blockquote>{anchorQuote(offer.anchor)}</blockquote>
      <CommentEditor
        label="Comment"
        members={comments.members}
        busy={false}
        initialText={offer.text}
        autoFocus={error === null}
        secondary={
          <button type="button" onClick={onClose}>
            Cancel
          </button>
        }
        onSubmit={async (text, typed) => {
          onSubmit(text, typed);
          return true;
        }}
      />
      {error && (
        <div className="rcp-comments-notice" role="alert">
          {error}
        </div>
      )}
    </CommentPopover>
  );
}
