import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { CommentsClient } from "../api.ts";
import type {
  CommentAnchor,
  CommentMember,
  CommentPost,
  CommentTarget,
  CommentThread,
} from "../types.ts";
import type { DockThreads } from "./CommentDock.tsx";
import { errorText } from "./threadModel.ts";

export interface CommentsController {
  threads: CommentThread[];
  loaded: boolean;
  members: CommentMember[];
  busy: boolean;
  error: string | null;
  showError(cause: unknown): void;
  clearError(): void;
  canPost: boolean;
  create(
    target: CommentTarget,
    anchor: CommentAnchor,
    text: string,
    drawnVersion: string | null,
  ): Promise<CommentThread | null>;
  reply(threadId: string, text: string): Promise<boolean>;
  setResolved(threadId: string, resolved: boolean): Promise<void>;
}

interface PendingThread {
  id: string;
  thread: CommentThread;
}

/** A shown thread the server's list now carries: its state and every one of its posts. */
function confirmed(shown: CommentThread, threads: readonly CommentThread[]): boolean {
  const incoming = threads.find((thread) => thread.thread_id === shown.thread_id);
  return (
    incoming !== undefined &&
    incoming.state === shown.state &&
    shown.posts.every((post) => incoming.posts.some((known) => known.post_id === post.post_id))
  );
}

function withPending(
  threads: readonly CommentThread[],
  pending: readonly PendingThread[],
): CommentThread[] {
  const shown = [...threads];
  for (const { thread } of pending) {
    const index = shown.findIndex((known) => known.thread_id === thread.thread_id);
    if (index === -1) shown.push(thread);
    else shown[index] = thread;
  }
  return shown;
}

function pendingPost(threadId: string, text: string): CommentPost {
  return {
    post_id: `pending:${crypto.randomUUID()}`,
    thread_id: threadId,
    author: { user_id: "", display_name: "" },
    text,
    created_at: new Date().toISOString(),
  };
}

/** The actions every comment surface shares over its own thread source: one action
 *  at a time, a refusal shown in the rail, `reload` after each, and every saved
 *  thread handed to `dock`, which carries it with the surface's next message. Each
 *  action shows its thread at once and keeps the server's answer over the list until
 *  a read carries it; a refused action takes its thread back out. */
export function useCommentActions({
  client,
  threads,
  loaded,
  members,
  canPost,
  dock,
  reload,
}: {
  client: CommentsClient;
  threads: CommentThread[];
  loaded: boolean;
  members: CommentMember[];
  canPost: boolean;
  dock: DockThreads | null;
  reload: () => void;
}): CommentsController {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<readonly PendingThread[]>([]);
  const busyRef = useRef(false);
  const dockRef = useRef(dock);
  dockRef.current = dock;
  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  useEffect(() => {
    setPending((list) => {
      const next = list.filter((entry) => !confirmed(entry.thread, threads));
      return next.length === list.length ? list : next;
    });
  }, [threads, pending]);
  const shown = useMemo(
    () => (pending.length ? withPending(threads, pending) : threads),
    [threads, pending],
  );
  const shownRef = useRef(shown);
  shownRef.current = shown;
  const run = useCallback(
    async (optimistic: CommentThread | null, action: () => Promise<CommentThread>) => {
      if (busyRef.current) return null;
      busyRef.current = true;
      setBusy(true);
      setError(null);
      const id = crypto.randomUUID();
      if (optimistic) setPending((list) => [...list, { id, thread: optimistic }]);
      try {
        const thread = await action();
        setPending((list) => [...list.filter((entry) => entry.id !== id), { id, thread }]);
        return thread;
      } catch (cause) {
        setPending((list) => list.filter((entry) => entry.id !== id));
        setError(errorText(cause));
        return null;
      } finally {
        busyRef.current = false;
        setBusy(false);
        reloadRef.current();
      }
    },
    [],
  );
  const showError = useCallback((cause: unknown) => setError(errorText(cause)), []);
  const clearError = useCallback(() => setError(null), []);
  const handOff = useCallback((thread: CommentThread) => {
    if (thread.can_send) dockRef.current?.([thread]);
  }, []);
  const current = useCallback(
    (threadId: string) => shownRef.current.find((thread) => thread.thread_id === threadId) ?? null,
    [],
  );
  return useMemo(
    () => ({
      threads: shown,
      loaded,
      members,
      busy,
      error,
      showError,
      clearError,
      canPost,
      create: async (target, anchor, text, drawnVersion) => {
        const threadId = `pending:${crypto.randomUUID()}`;
        const thread = await run(
          {
            thread_id: threadId,
            project_id: "",
            target_kind: target.kind,
            target_id: target.id,
            graph_target: "",
            drawn_version: drawnVersion,
            anchor,
            state: "open",
            created_by: "",
            created_at: new Date().toISOString(),
            closed_by: null,
            closed_at: null,
            sent_operation_id: null,
            can_send: false,
            posts: [pendingPost(threadId, text)],
          },
          () => client.create(target, anchor, text, drawnVersion),
        );
        if (thread) handOff(thread);
        return thread;
      },
      reply: async (threadId, text) => {
        const known = current(threadId);
        const thread = await run(
          known && { ...known, posts: [...known.posts, pendingPost(threadId, text)] },
          () => client.reply(threadId, text),
        );
        if (thread) handOff(thread);
        return thread !== null;
      },
      setResolved: async (threadId, resolved) => {
        const known = current(threadId);
        await run(known && { ...known, state: resolved ? "resolved" : "open" }, () =>
          resolved ? client.resolve(threadId) : client.reopen(threadId),
        );
      },
    }),
    [
      shown,
      loaded,
      members,
      busy,
      error,
      showError,
      clearError,
      canPost,
      client,
      run,
      handOff,
      current,
    ],
  );
}
