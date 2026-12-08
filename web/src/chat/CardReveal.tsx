import { useLayoutEffect, useRef, useState, type ReactNode } from "react";

/** The cards one transcript has drawn, and whether it has painted its first card read. */
export interface CardReveals {
  armed: boolean;
  seen: Set<string>;
}

/**
 * A transcript card that arrives after the view's first card read opens out
 * from no height, once it has content to show. A card the view already drew,
 * moved to another turn or redrawn, appears without motion, and so does one
 * that lands above the reader, whose place the transcript holds in one step.
 */
export function CardReveal({
  id,
  reveals,
  children,
}: {
  id: string;
  reveals: CardReveals;
  children: ReactNode;
}) {
  const bodyRef = useRef<HTMLDivElement>(null);
  const [phase, setPhase] = useState<"wait" | "in" | null>(() =>
    reveals.armed &&
    !reveals.seen.has(id) &&
    !window.matchMedia("(prefers-reduced-motion: reduce)").matches
      ? "wait"
      : null,
  );
  useLayoutEffect(() => {
    reveals.seen.add(id);
  }, [id, reveals]);
  useLayoutEffect(() => {
    const body = bodyRef.current;
    if (phase !== "wait" || !body) return;
    const start = () => {
      const box = body.getBoundingClientRect();
      if (box.height === 0) return false;
      const scroller = body.closest(".agent-chat-view-lines");
      const above = scroller !== null && box.top < scroller.getBoundingClientRect().top;
      setPhase(above ? null : "in");
      return true;
    };
    if (start()) return;
    const observer = new ResizeObserver(() => {
      if (start()) observer.disconnect();
    });
    observer.observe(body);
    return () => observer.disconnect();
  }, [phase]);
  return (
    <div
      className="card-reveal"
      data-reveal={phase ?? undefined}
      onAnimationEnd={(event) => {
        if (event.target === event.currentTarget) setPhase(null);
      }}
    >
      <div className="card-reveal-clip">
        <div ref={bodyRef} className="card-reveal-body">
          {children}
        </div>
      </div>
    </div>
  );
}
