import type { Point } from "../box.ts";
import type { CommentAnchor, CommentRect } from "../types.ts";
import { MAX_QUOTE_CHARS, surroundingText } from "./threadModel.ts";

/** The range over characters `start`–`end` of `root`'s text, counted as `textContent` counts. */
export function textRange(root: Node, start: number, end: number): Range | null {
  const walker = root.ownerDocument!.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const range = root.ownerDocument!.createRange();
  let offset = 0;
  let started = false;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const text = node as Text;
    const next = offset + text.length;
    if (!started && start < next) {
      range.setStart(text, start - offset);
      started = true;
    }
    if (started && end <= next) {
      range.setEnd(text, end - offset);
      return range;
    }
    offset = next;
  }
  return null;
}

/** Where `node`'s text begins within `root`'s text. */
function textOffset(root: Node, node: Node, offset: number): number {
  const before = root.ownerDocument!.createRange();
  before.setStart(root, 0);
  before.setEnd(node, offset);
  return before.toString().length;
}

/** The blocks whose own text frames a quote, so its context never runs into a neighbour. */
const CONTEXT_BLOCKS = "p, li, td, th, h1, h2, h3, h4, h5, h6, blockquote, pre";

/** The closest block under `root` that holds the range's start, else `root`. */
function contextBlock(root: Node, range: Range): Node {
  const start = range.startContainer;
  const block = (start instanceof Element ? start : start.parentElement)?.closest(CONTEXT_BLOCKS);
  return block && root.contains(block) ? block : root;
}

export function textAnchor(
  root: Node,
  range: Range,
): Extract<CommentAnchor, { kind: "text" }> | null {
  const quote = range.toString().trim().slice(0, MAX_QUOTE_CHARS);
  if (!quote) return null;
  const block = contextBlock(root, range);
  const text = block.textContent ?? "";
  const at = text.indexOf(
    quote,
    Math.max(0, textOffset(block, range.startContainer, range.startOffset) - 1),
  );
  return {
    kind: "text",
    text: quote,
    surrounding_text: at < 0 ? quote : surroundingText(text, at, at + quote.length),
    comment: "",
  };
}

export function toRect(
  rect: DOMRect | { left: number; top: number; width: number; height: number },
) {
  return { x: rect.left, y: rect.top, width: rect.width, height: rect.height };
}

/** A margin pin's width, which the right window edge must leave room for. */
const MARGIN_PIN_WIDTH = 22;

/** A pin's place in the right margin of a text container, level with the range's last line. */
export interface MarginPoint extends Point {
  margin: true;
}

/**
 * Where a text anchor's pin sits: just past `container`'s text column, vertically
 * centred on the range's last line, kept inside the window's right edge.
 */
export function marginPoint(range: Range, container: Element): MarginPoint | null {
  const rects = [...range.getClientRects()].filter((rect) => rect.width || rect.height);
  const last = rects.at(-1);
  if (!last) return null;
  const box = container.getBoundingClientRect();
  const textRight = box.right - parseFloat(getComputedStyle(container).paddingRight || "0");
  const x = Math.min(textRight + 4, window.innerWidth - MARGIN_PIN_WIDTH - 2);
  return { x, y: last.top + last.height / 2, margin: true };
}

/** A rect's end, for pins on boxes and pages: its top-right corner. */
export function rectEnd(rect: CommentRect): Point {
  return { x: rect.x + rect.width, y: rect.y };
}

/** Whether a point shows inside an element's visible box (a hidden pane has none). */
export function insideElement(point: Point, element: Element | null | undefined): boolean {
  const box = element?.getBoundingClientRect();
  return Boolean(
    box?.width &&
    box.height &&
    point.x >= box.left - 1 &&
    point.x <= box.right + 1 &&
    point.y >= box.top &&
    point.y <= box.bottom,
  );
}

/** Flashes a rect in the window, the shared locate mark. */
export function flashRect(rect: CommentRect) {
  const mark = document.createElement("div");
  mark.className = "rcp-comment-flash";
  Object.assign(mark.style, {
    left: `${rect.x}px`,
    top: `${rect.y}px`,
    width: `${rect.width}px`,
    height: `${rect.height}px`,
  });
  document.body.append(mark);
  mark.addEventListener("animationend", () => mark.remove(), { once: true });
  setTimeout(() => mark.remove(), 1200);
}
