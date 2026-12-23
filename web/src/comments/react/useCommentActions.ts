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
import { useFailedComment, type FailedComment } from "./failedComments.ts";
import { anchorQuote } from "../model.ts";
import { errorText, isPlaceholder, placeholderId } from "./threadModel.ts";

export interface CommentsController {
  threads: CommentThread[];
  loaded: boolean;
  members: CommentMember[];
  busy: boolean;
  /** Whether a new comment is shown but not saved yet. */
  saving: boolean;
  /** Names this surface's client, which a failed comment goes back to. */
  owner: string;
  /** The refused comment this surface offers again. */
  failed: FailedComment | null;
  /** The id a thread has now: a comment's placeholder id becomes its saved id. */
  currentId(threadId: string | null): string | null;
  /** The id a thread was first shown under, which keeps its card mounted once saved. */
  firstId(threadId: string): string;
  error: string | null;
  showError(cause: unknown): void;
  clearError(): void;
  canPost: boolean;
  create(
    target: CommentTarget,
    anchor: CommentAnchor,
    text: string,
    drawnVersion: string | null,
  ): CreatedComment;
  reply(threadId: string, text: string): Promise<boolean>;
  setResolved(threadId: string, resolved: boolean): Promise<void>;
}

/** A comment shown at once: `failure` resolves to the refusal, or null once saved. */
export interface CreatedComment {
  threadId: string;
  failure: Promise<string | null>;
}

interface PendingThread {
  id: string;
  thread: CommentThread;
  /** Whether the action set the thread's state; a post is confirmed by its posts alone,
   *  because a send may resolve the thread before any read shows it open. */
  setsState: boolean;
  /** The threads listed when an unsaved comment was made. */
  listed?: ReadonlySet<string>;
}

/** A shown thread the server's list now carries: every one of its posts, and its state
 *  when the action set it. */
function confirmed(entry: PendingThread, threads: readonly CommentThread[]): boolean {
  const incoming = threads.find((thread) => thread.thread_id === entry.thread.thread_id);
  return (
    incoming !== undefined &&
    (!entry.setsState || incoming.state === entry.thread.state) &&
    entry.thread.posts.every((post) =>
      incoming.posts.some((known) => known.post_id === post.post_id),
    )
  );
}

/** A read can carry a new comment before its save answers; then the read's copy shows. */
function alreadyListed({ thread, listed }: PendingThread, threads: readonly CommentThread[]) {
  return (
    listed !== undefined &&
    threads.some(
      (known) =>
        !listed.has(known.thread_id) &&
        known.target_id === thread.target_id &&
        known.posts[0]?.text === thread.posts[0].text &&
        anchorQuote(known.anchor) === anchorQuote(thread.anchor),
    )
  );
}

function withPending(
  threads: readonly CommentThread[],
  pending: readonly PendingThread[],
): CommentThread[] {
  const shown = [...threads];
  for (const entry of pending) {
    if (alreadyListed(entry, threads)) continue;
    const { thread } = entry;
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

/** The actions every comment surface shares over its own thread source: new comments
 *  save side by side, other actions one at a time, `reload` runs after each, and every
 *  thread is handed to `dock`, which carries it with the surface's next message. A
 *  refused comment is the composer's to offer again; other refusals show in the rail. Each
 *  action shows its thread at once and keeps the server's answer over the list until
 *  a read carries it; a refused action takes its thread back out. */
export function useCommentActions({
  client,
  owner,
  kind,
  ids,
  threads,
  loaded,
  members,
  canPost,
  dock,
  reload,
}: {
  client: CommentsClient;
  owner: string;
  /** The targets this surface shows: one kind, and which of it. */
  kind: CommentTarget["kind"];
  ids: readonly string[];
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
  const [savedIds, setSavedIds] = useState<ReadonlyMap<string, string>>(() => new Map());
  const busyRef = useRef(false);
  const dockRef = useRef(dock);
  dockRef.current = dock;
  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  useEffect(() => {
    setPending((list) => {
      const next = list.filter((entry) => !confirmed(entry, threads));
      return next.length === list.length ? list : next;
    });
  }, [threads, pending]);
  const idKey = ids.join(",");
  const failed = useFailedComment(owner, kind, ids);
  const shown = useMemo(() => {
    const here = pending.filter(
      ({ thread }) => thread.target_kind === kind && ids.includes(thread.target_id),
    );
    return here.length ? withPending(threads, here) : threads;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the targets are named by their key
  }, [threads, pending, kind, idKey]);
  const saving = shown.some((thread) => isPlaceholder(thread.thread_id));
  const currentId = useCallback(
    (threadId: string | null) => (threadId && savedIds.get(threadId)) ?? threadId,
    [savedIds],
  );
  const firstId = useCallback(
    (threadId: string) => [...savedIds].find(([, saved]) => saved === threadId)?.[0] ?? threadId,
    [savedIds],
  );
  const shownRef = useRef(shown);
  shownRef.current = shown;
  const run = useCallback(
    async (
      optimistic: CommentThread | null,
      setsState: boolean,
      action: () => Promise<CommentThread>,
    ) => {
      if (busyRef.current) return null;
      busyRef.current = true;
      setBusy(true);
      setError(null);
      const id = crypto.randomUUID();
      if (optimistic) setPending((list) => [...list, { id, thread: optimistic, setsState }]);
      try {
        const thread = await action();
        setPending((list) => [
          ...list.filter((entry) => entry.id !== id),
          { id, thread, setsState },
        ]);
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
  const create = useCallback(
    (
      target: CommentTarget,
      anchor: CommentAnchor,
      text: string,
      drawnVersion: string | null,
    ): CreatedComment => {
      const threadId = placeholderId();
      const thread: CommentThread = {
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
      };
      const listed = new Set(shownRef.current.map((known) => known.thread_id));
      const reloadTarget = reloadRef.current;
      setPending((list) => [...list, { id: threadId, thread, setsState: false, listed }]);
      const request = client.create(target, anchor, text, drawnVersion);
      const settled = request.then(
        (saved) => {
          setPending((list) =>
            list.map((entry) =>
              entry.id === threadId ? { id: threadId, thread: saved, setsState: false } : entry,
            ),
          );
          setSavedIds((known) => new Map(known).set(threadId, saved.thread_id));
          reloadTarget();
          return { saved, failure: null };
        },
        (cause: unknown) => {
          setPending((list) => list.filter((entry) => entry.id !== threadId));
          reloadTarget();
          return { saved: null, failure: errorText(cause) };
        },
      );
      dockRef.current?.(
        [thread],
        settled.then(({ saved }) => (saved?.can_send ? saved : null)),
      );
      return { threadId, failure: settled.then(({ failure }) => failure) };
    },
    [client],
  );
  return useMemo(
    () => ({
      threads: shown,
      loaded,
      members,
      busy,
      saving,
      owner,
      failed,
      currentId,
      firstId,
      error,
      showError,
      clearError,
      canPost,
      create,
      reply: async (threadId, text) => {
        const known = current(threadId);
        const thread = await run(
          known && { ...known, posts: [...known.posts, pendingPost(threadId, text)] },
          false,
          () => client.reply(threadId, text),
        );
        if (thread) handOff(thread);
        return thread !== null;
      },
      setResolved: async (threadId, resolved) => {
        const known = current(threadId);
        await run(known && { ...known, state: resolved ? "resolved" : "open" }, true, () =>
          resolved ? client.resolve(threadId) : client.reopen(threadId),
        );
      },
    }),
    [
      shown,
      loaded,
      members,
      busy,
      saving,
      owner,
      failed,
      currentId,
      firstId,
      error,
      showError,
      clearError,
      canPost,
      create,
      client,
      run,
      handOff,
      current,
    ],
  );
}
