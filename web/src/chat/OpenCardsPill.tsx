import { Inbox } from "lucide-react";
import { useEffect, useState, type RefObject } from "react";
import "./openCardsPill.css";

const OPEN_CARD = "[data-needs-you]";

/** The open card to visit next: the nearest one above the view, else the nearest below. */
export function nextOffscreenCard(
  cards: readonly HTMLElement[],
  view: { top: number; bottom: number },
): HTMLElement | null {
  let above: { card: HTMLElement; edge: number } | null = null;
  let below: { card: HTMLElement; edge: number } | null = null;
  for (const card of cards) {
    const rect = card.getBoundingClientRect();
    if (rect.bottom <= view.top && (!above || rect.bottom > above.edge))
      above = { card, edge: rect.bottom };
    else if (rect.top >= view.bottom && (!below || rect.top < below.edge))
      below = { card, edge: rect.top };
  }
  return above?.card ?? below?.card ?? null;
}

/**
 * Counts the transcript's open cards while any of them sits outside the view,
 * and visits the next one on a tap. Cards mark themselves with `data-needs-you`.
 * While any card is open it holds its own height at the transcript's end, so the
 * last card scrolls clear of it whether it shows or not.
 */
export function OpenCardsPill({
  linesRef,
  onJump,
}: {
  linesRef: RefObject<HTMLDivElement | null>;
  onJump: (card: HTMLElement) => void;
}) {
  const [open, setOpen] = useState<HTMLElement[]>([]);
  const [hidden, setHidden] = useState<ReadonlySet<HTMLElement>>(() => new Set());
  useEffect(() => {
    const lines = linesRef.current;
    if (!lines) return;
    const outside = new Set<HTMLElement>();
    let watched: HTMLElement[] = [];
    const visibility = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const card = entry.target as HTMLElement;
          if (entry.isIntersecting) outside.delete(card);
          else outside.add(card);
        }
        setHidden(new Set(outside));
      },
      { root: lines },
    );
    const collect = () => {
      const now = [...lines.querySelectorAll<HTMLElement>(OPEN_CARD)];
      if (now.length === watched.length && now.every((card, index) => card === watched[index]))
        return;
      for (const card of watched)
        if (!now.includes(card)) {
          visibility.unobserve(card);
          outside.delete(card);
        }
      for (const card of now) if (!watched.includes(card)) visibility.observe(card);
      watched = now;
      setOpen(now);
      setHidden(new Set(outside));
    };
    const changes = new MutationObserver(collect);
    changes.observe(lines, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["data-needs-you"],
    });
    collect();
    return () => {
      changes.disconnect();
      visibility.disconnect();
    };
  }, [linesRef]);
  const shown = open.some((card) => hidden.has(card));
  const jump = () => {
    const lines = linesRef.current;
    if (!lines) return;
    const view = lines.getBoundingClientRect();
    const next = nextOffscreenCard(
      open.filter((card) => hidden.has(card)),
      view,
    );
    if (next) onJump(next);
  };
  return (
    <div
      className="open-cards-pill"
      data-shown={shown || undefined}
      data-reserve={open.length > 0 || undefined}
    >
      <button
        type="button"
        className="button secondary"
        aria-label={`Open cards: ${open.length}`}
        title="Go to the next open card"
        tabIndex={shown ? undefined : -1}
        onClick={jump}
      >
        <Inbox size={14} aria-hidden="true" />
        {open.length}
      </button>
    </div>
  );
}
