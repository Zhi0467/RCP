import { useSyncExternalStore } from "react";
import type { CommentTarget } from "../types.ts";
import type { CommentOffer } from "./CommentComposer";

/** A comment the server did not save, with everything its composer needs to offer it again. */
export interface FailedComment {
  id: string;
  owner: string;
  offer: CommentOffer;
  error: string;
}

let failed: readonly FailedComment[] = [];
const listeners = new Set<() => void>();

function write(next: readonly FailedComment[]) {
  failed = next;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

const snapshot = () => failed;

/** Kept outside the surface, so leaving the chat before the refusal loses no text. */
export function keepFailedComment(owner: string, offer: CommentOffer, error: string) {
  write([...failed, { id: crypto.randomUUID(), owner, offer, error }]);
}

export function dropFailedComment(id: string) {
  write(failed.filter((item) => item.id !== id));
}

/** The oldest failed comment this surface can show. */
export function useFailedComment(
  owner: string,
  kind: CommentTarget["kind"],
  ids: readonly string[],
): FailedComment | null {
  const items = useSyncExternalStore(subscribe, snapshot, snapshot);
  return (
    items.find(
      ({ owner: from, offer: { target } }) =>
        from === owner && target.kind === kind && ids.includes(target.id),
    ) ?? null
  );
}
