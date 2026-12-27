import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { EditorView } from "@codemirror/view";
import { findText } from "../comments/anchors.ts";
import type { CommentThread } from "../comments/types.ts";
import { linesWhere } from "../comments/where.ts";
import {
  CommentComposer,
  type CommentOffer,
  type PopoverAnchor,
} from "../comments/react/CommentComposer";
import { CommentPins } from "../comments/react/CommentPins";
import { CommentThreadPopover } from "../comments/react/CommentThreadPopover";
import { insideElement } from "../comments/react/domText.ts";
import { MAX_QUOTE_CHARS } from "../comments/react/threadModel.ts";
import { useComments, type DockThreads } from "../comments/react/useComments";
import {
  SelectionCommentButton,
  useSelectionComment,
  type SelectionCommentOffer,
} from "../comments/react/useSelectionComment";
import {
  takeCommentThreadRequest,
  useCommentThreadRequest,
} from "../comments/commentThreadRequest";
import { commentedField, setCommented, type CommentedRange } from "./codeEditorState";
import { codeTargetId, type CodePlace } from "./codePlaces.ts";

const PIN_WIDTH = 22;
const CONTEXT_CHARS = 160;

/** Shared comments on the open file: Comment on a selection, a pin on each quoted line,
 *  and the thread behind a pin. A new comment docks at the chat's composer. */
export function CodeComments({
  projectId,
  chatId,
  place,
  where,
  view,
  shown,
  subscribe,
  dock,
  canPost,
}: {
  projectId: string;
  chatId: string;
  place: CodePlace | null;
  /** The file's path as the agent reads it. */
  where: string;
  view: RefObject<EditorView | null>;
  /** Names the document the view shows, once it does. */
  shown: string | null;
  /** Calls back when the text or its layout changes, which moves the pins. */
  subscribe: (listener: () => void) => () => void;
  dock: DockThreads | null;
  canPost: boolean;
}) {
  const targetId = place && codeTargetId(chatId, place);
  const ids = useMemo(() => (targetId ? [targetId] : []), [targetId]);
  const [offer, setOffer] = useState<CommentOffer | null>(null);
  const [picked, setPicked] = useState<{ id: string; point: PopoverAnchor | null } | null>(null);
  const scope = useMemo(() => ({ kind: "project" as const, projectId }), [projectId]);
  const comments = useComments({
    scope,
    kind: "code",
    ids,
    canPost,
    dock,
    picker: Boolean(offer || picked),
  });
  useEffect(() => {
    setOffer(null);
    setPicked(null);
  }, [targetId]);

  const { threads } = comments;
  useEffect(() => {
    const editor = view.current;
    if (!shown || !editor) return;
    const text = editor.state.doc.toString();
    const ranges = threads.flatMap((thread): CommentedRange[] => {
      if (thread.state !== "open" || thread.anchor.kind !== "text") return [];
      const match = findText(text, thread.anchor.text, thread.anchor.surrounding_text);
      return match ? [{ thread: thread.thread_id, from: match.start, to: match.end }] : [];
    });
    editor.dispatch({ effects: setCommented.of(ranges) });
  }, [threads, shown, view]);

  const rangeOf = (thread: CommentThread) =>
    view.current?.state
      .field(commentedField, false)
      ?.find((item) => item.thread === thread.thread_id);
  const position = (thread: CommentThread) => {
    const editor = view.current;
    const range = shown && editor ? rangeOf(thread) : undefined;
    if (!editor || !range) return null;
    const line = editor.coordsAtPos(Math.min(range.from, editor.state.doc.length));
    const gutter = editor.dom.querySelector(".code-pins")?.getBoundingClientRect();
    if (!line || !gutter) return null;
    const point = {
      x: gutter.left + (gutter.width - PIN_WIDTH) / 2,
      y: (line.top + line.bottom) / 2,
      margin: true as const,
    };
    return insideElement(point, editor.scrollDOM) ? point : null;
  };

  const locate = (thread: CommentThread) => {
    const range = rangeOf(thread);
    if (range)
      view.current?.dispatch({ effects: EditorView.scrollIntoView(range.from, { y: "center" }) });
  };
  const locateRef = useRef(locate);
  locateRef.current = locate;
  const request = useCommentThreadRequest();
  useEffect(() => {
    if (!targetId || !shown || !comments.loaded) return;
    const threadId = takeCommentThreadRequest(projectId, "code", targetId);
    const thread = threadId && comments.threads.find((item) => item.thread_id === threadId);
    if (!thread) return;
    setPicked({ id: thread.thread_id, point: null });
    const frame = requestAnimationFrame(() => locateRef.current(thread));
    return () => cancelAnimationFrame(frame);
  }, [request, projectId, targetId, shown, comments.loaded, comments.threads]);

  const resolve = (selection: Selection): SelectionCommentOffer | null => {
    const editor = view.current;
    const range = editor?.state.selection.main;
    if (!editor || !range || range.empty || !targetId) return null;
    if (!selection.anchorNode || !editor.contentDOM.contains(selection.anchorNode)) return null;
    const { doc } = editor.state;
    const raw = doc.sliceString(range.from, range.to);
    const from = range.from + raw.length - raw.trimStart().length;
    const quote = raw.trim().slice(0, MAX_QUOTE_CHARS);
    const to = from + quote.length;
    const end = editor.coordsAtPos(to, -1);
    if (!quote || !end) return null;
    const start = editor.coordsAtPos(from);
    return {
      rect: end,
      firstLine: start ? { left: start.left, right: end.right, top: start.top } : undefined,
      open: (point) => {
        editor.contentDOM.blur();
        setOffer({
          target: { kind: "code", id: targetId },
          anchor: {
            kind: "text",
            text: quote,
            surrounding_text: doc.sliceString(from, to + CONTEXT_CHARS),
            comment: "",
            where: linesWhere(where, doc.lineAt(from).number, doc.lineAt(to).number),
          },
          drawnVersion: null,
          point,
        });
      },
    };
  };
  const selection = useSelectionComment(canPost && !offer && shown !== null, resolve);
  const open = picked && threads.find((item) => item.thread_id === comments.currentId(picked.id));
  return (
    <>
      <CommentPins
        threads={threads}
        position={position}
        selected={comments.currentId(picked?.id ?? null)}
        revision={shown}
        subscribe={subscribe}
        onPick={(thread) => {
          const point = position(thread);
          setPicked({
            id: thread.thread_id,
            point: point && { x: point.x, y: point.y + 12, top: point.y - 12 },
          });
        }}
      />
      <SelectionCommentButton offer={selection.offer} onOpen={() => selection.setOffer(null)} />
      <CommentComposer offer={offer} comments={comments} onClose={() => setOffer(null)} />
      {open && (
        <CommentThreadPopover
          thread={open}
          point={picked!.point}
          comments={comments}
          wholeLabel=""
          onLocate={() => locate(open)}
          onClose={() => setPicked(null)}
        />
      )}
    </>
  );
}
