import { useLayoutEffect, useRef, type ReactNode } from "react";

const DURATION_MS = 220;
/** Smaller changes, such as a field growing a line, follow at once. */
const MIN_ANIMATED_PX = 32;
/** How long a press inside the box holds it for the resize it causes, through a slow reply. */
const HELD_MS = 15_000;

/**
 * Keeps one stable box around content that may change size or be replaced, and
 * moves the box's height to the content's new height instead of jumping.
 *
 * A press or key inside the box holds its height, so the resize the member
 * caused moves from there, and no layout read before it (React's focus restore,
 * an enclosing chat keeping its bottom in view) sees the new height first. The
 * hold ends with that motion. A resize the data causes on its own, such as a
 * first read filling the content, follows at once.
 */
export function SmoothHeight({ className, children }: { className?: string; children: ReactNode }) {
  const frameRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const releaseRef = useRef<number | undefined>(undefined);
  const hold = () => {
    const frame = frameRef.current;
    if (!frame) return;
    window.clearTimeout(releaseRef.current);
    releaseRef.current = window.setTimeout(() => release(frame), HELD_MS);
    if (!frame.style.height) frame.style.height = `${frame.getBoundingClientRect().height}px`;
  };
  useLayoutEffect(() => {
    const frame = frameRef.current;
    const content = contentRef.current;
    if (!frame || !content) return;
    const follow = () => {
      if (!frame.style.height) return;
      const from = frame.getBoundingClientRect().height;
      const next = content.getBoundingClientRect().height;
      const moving = frame.style.transition !== "";
      if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return release(frame);
      if (Math.abs(next - from) < 1) return;
      if (!moving && Math.abs(next - from) < MIN_ANIMATED_PX) {
        frame.style.height = `${next}px`;
        return;
      }
      frame.style.transition = "none";
      frame.style.overflow = "hidden";
      frame.style.height = `${from}px`;
      void frame.offsetHeight;
      frame.style.transition = `height ${DURATION_MS}ms ease`;
      frame.style.height = `${next}px`;
    };
    const onEnd = (event: TransitionEvent) => {
      if (event.target !== frame || event.propertyName !== "height") return;
      window.clearTimeout(releaseRef.current);
      release(frame);
    };
    const observer = new ResizeObserver(follow);
    frame.addEventListener("transitionend", onEnd);
    observer.observe(content);
    return () => {
      observer.disconnect();
      frame.removeEventListener("transitionend", onEnd);
      window.clearTimeout(releaseRef.current);
      release(frame);
    };
  }, []);
  return (
    <div
      ref={frameRef}
      className={`smooth-height${className ? ` ${className}` : ""}`}
      onPointerDownCapture={hold}
      onKeyDownCapture={hold}
    >
      <div ref={contentRef} className="smooth-height-content">
        {children}
      </div>
    </div>
  );
}

function release(frame: HTMLElement) {
  frame.style.removeProperty("height");
  frame.style.removeProperty("overflow");
  frame.style.removeProperty("transition");
}
