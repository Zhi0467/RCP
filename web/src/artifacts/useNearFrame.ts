import { useEffect, useRef, useState, type RefObject } from "react";

/** Embedded pages kept loaded at once across every mounted chat, beyond those near a reader. */
export const LOADED_FRAME_LIMIT = 8;
/** How far past the chat's scroll box an embed loads. */
const NEAR_MARGIN = "800px 0px";

/**
 * Remembers which embeds hold a loaded page. An embed near the reader always keeps its
 * page; past `limit`, the embeds the reader left longest ago unload theirs.
 */
export function createFrameBudget(limit: number) {
  const loaded = new Map<object, { near: boolean; unload: () => void }>();
  const trim = () => {
    for (const [owner, entry] of loaded) {
      if (loaded.size <= limit) return;
      if (entry.near) continue;
      loaded.delete(owner);
      entry.unload();
    }
  };
  return {
    enter(owner: object, unload: () => void) {
      loaded.delete(owner);
      loaded.set(owner, { near: true, unload });
      trim();
    },
    leave(owner: object) {
      const entry = loaded.get(owner);
      if (!entry?.near) return;
      loaded.delete(owner);
      loaded.set(owner, { ...entry, near: false });
      trim();
    },
  };
}

const budget = createFrameBudget(LOADED_FRAME_LIMIT);

/**
 * Whether the embed in `host` should hold its page. A long chat loads only the pages a
 * reader is about to reach and unloads the ones left behind; `pinned` keeps one loaded
 * while the reader works in it.
 */
export function useNearFrame(host: RefObject<HTMLElement | null>, pinned = false): boolean {
  const [loaded, setLoaded] = useState(false);
  const [inReach, setInReach] = useState(false);
  const owner = useRef({}).current;
  useEffect(() => {
    const element = host.current;
    if (!element) return;
    if (typeof IntersectionObserver === "undefined") {
      setInReach(true);
      return;
    }
    let root = element.parentElement;
    while (root && !/auto|scroll/.test(getComputedStyle(root).overflowY)) root = root.parentElement;
    const observer = new IntersectionObserver(
      (entries) => setInReach(entries.at(-1)?.isIntersecting ?? false),
      { root, rootMargin: NEAR_MARGIN },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [host]);
  const held = inReach || (pinned && loaded);
  useEffect(() => {
    if (!held) return;
    setLoaded(true);
    budget.enter(owner, () => setLoaded(false));
    return () => budget.leave(owner);
  }, [held, owner]);
  return loaded;
}
