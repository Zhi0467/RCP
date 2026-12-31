import { Inbox } from "lucide-react";
import { useEffect, useState, type RefObject } from "react";
import "./openCardsPill.css";

const OPEN_CARD = "[data-needs-you]";

type CardPlace = "shown" | "outside" | "unlaid";

/** The open card to visit next: the nearest one above the view, else the nearest below, else the first. */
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
  return above?.card ?? below?.card ?? cards[0] ?? null;
}

/**
 * Counts the transcript's laid-out open cards while any of them sits outside the view,
 * and visits the next one on a tap. Cards mark themselves with `data-needs-you`.
 * While any card is open it holds its own height at the transcript's end, so the
 * last card scrolls clear of it whether it shows or not, and Jump to latest sits above
 * its place, so neither button ever takes the other's spot under the pointer.
 */
export function OpenCardsPill({
  linesRef,
  onJump,
  covered,
}: {
  linesRef: RefObject<HTMLDivElement | null>;
  onJump: (card: HTMLElement) => void;
  covered: boolean;
}) {
  const [open, setOpen] = useState<HTMLElement[]>([]);
  const [places, setPlaces] = useState<ReadonlyMap<HTMLElement, CardPlace>>(() => new Map());
  useEffect(() => {
    const lines = linesRef.current;
    if (!lines) return;
    const known = new Map<HTMLElement, CardPlace>();
    let watched: HTMLElement[] = [];
    const visibility = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const box = entry.boundingClientRect;
          known.set(
            entry.target as HTMLElement,
            box.width === 0 && box.height === 0
              ? "unlaid"
              : entry.isIntersecting
                ? "shown"
                : "outside",
          );
        }
        setPlaces(new Map(known));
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
          known.delete(card);
        }
      for (const card of now) if (!watched.includes(card)) visibility.observe(card);
      watched = now;
      setOpen(now);
      setPlaces(new Map(known));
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
  const counted = open.filter((card) => places.has(card) && places.get(card) !== "unlaid");
  const outside = counted.filter((card) => places.get(card) === "outside");
  const shown = !covered && outside.length > 0;
  const jump = () => {
    const lines = linesRef.current;
    if (!lines) return;
    const next = nextOffscreenCard(outside, lines.getBoundingClientRect());
    if (next) onJump(next);
  };
  return (
    <div
      className="open-cards-pill"
      data-open={counted.length > 0 || undefined}
      data-shown={shown || undefined}
    >
      <button
        type="button"
        className="button secondary"
        aria-label={`Open cards: ${counted.length}`}
        title="Go to the next open card"
        tabIndex={shown ? undefined : -1}
        onClick={jump}
      >
        <Inbox size={14} aria-hidden="true" />
        {counted.length}
      </button>
    </div>
  );
}
