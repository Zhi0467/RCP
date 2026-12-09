/**
 * Parses deferred transcript answers: at once when one nears its scroller's view,
 * otherwise one per idle moment, newest first.
 */
const NEAR_VIEW_MARGIN = "100% 0px";
const IDLE_FALLBACK_MS = 50;

interface PendingAnswer {
  element: Element;
  parse: () => void;
}

const pending: PendingAnswer[] = [];
const observers = new WeakMap<Element, IntersectionObserver>();
let idleHandle: number | null = null;

function settle(entry: PendingAnswer) {
  const index = pending.indexOf(entry);
  if (index < 0) return;
  pending.splice(index, 1);
  entry.parse();
}

function observerFor(root: Element): IntersectionObserver {
  let observer = observers.get(root);
  if (!observer) {
    observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          const found = pending.find((item) => item.element === entry.target);
          if (found) settle(found);
        }
      },
      { root, rootMargin: NEAR_VIEW_MARGIN },
    );
    observers.set(root, observer);
  }
  return observer;
}

function whenIdle(run: () => void): number {
  return typeof window.requestIdleCallback === "function"
    ? window.requestIdleCallback(run)
    : window.setTimeout(run, IDLE_FALLBACK_MS);
}

function cancelIdle(handle: number) {
  if (typeof window.cancelIdleCallback === "function") window.cancelIdleCallback(handle);
  else window.clearTimeout(handle);
}

function scheduleIdle() {
  if (idleHandle !== null || !pending.length) return;
  idleHandle = whenIdle(() => {
    idleHandle = null;
    const newest = pending.at(-1);
    if (newest) settle(newest);
    scheduleIdle();
  });
}

/** Queues `parse` for the answer shown by `element`; the returned call withdraws it. */
export function deferAnswer(element: Element, parse: () => void): () => void {
  const entry = { element, parse };
  pending.push(entry);
  const root = element.closest(".agent-chat-view-lines");
  const observer = root ? observerFor(root) : null;
  observer?.observe(element);
  scheduleIdle();
  return () => {
    observer?.unobserve(element);
    const index = pending.indexOf(entry);
    if (index >= 0) pending.splice(index, 1);
    if (!pending.length && idleHandle !== null) {
      cancelIdle(idleHandle);
      idleHandle = null;
    }
  };
}
