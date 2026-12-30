import { ChevronDown, GitBranch, LoaderCircle } from "lucide-react";
import { useRef, useState } from "react";
import { AgentRename } from "../chat/AgentRename";
import { branchChat } from "../core/api";
import type { AgentTask, AgentThread } from "../core/types";
import { OverflowMenu, type OverflowMenuItem } from "../ui/OverflowMenu";
import { AgentMark } from "./AgentMark";
import {
  agentThreadHash,
  foldedSignal,
  threadIsLive,
  threadShowsUnread,
  threadSignal,
  threadTimeLabel,
} from "./agentThreadModel";
import {
  controlThreadTask,
  loadThreadTask,
  markThreadRead,
  renameThread,
  setThreadArchived,
} from "./agentThreadsApi";

export type RailActions = {
  /** Shows a changed thread at once. */
  patch: (thread: AgentThread) => void;
  reload: () => Promise<unknown>;
  /** Runs one action; its failure shows at the head of the list. */
  run: (action: () => Promise<unknown>) => void;
};

/** One thread of the rail: its face, name and time, and the ⋯ menu of what it supports. */
export function AgentRailRow({
  thread,
  branch,
  openThreadId,
  now,
  fold,
  actions,
}: {
  thread: AgentThread;
  branch: boolean;
  openThreadId: string | null;
  now: number;
  /** The original's branches and whether they are folded away. */
  fold?: { branches: AgentThread[]; folded: boolean; listId: string; onToggle: () => void };
  actions: RailActions;
}) {
  const [renaming, setRenaming] = useState(false);
  const [latest, setLatest] = useState<AgentTask | null>(null);
  const branchRequest = useRef<{ operationId: string; requestId: string } | null>(null);
  const active = thread.thread_id === openThreadId;
  const live = threadIsLive(thread);
  const unread = threadShowsUnread(thread, openThreadId);
  const signal = threadSignal(thread, openThreadId);
  const place = thread.kind === "space" ? "Space" : (thread.project_name ?? "");
  const latestId = thread.latest_operation_id;
  const task = latest?.operation_id === latestId ? latest : null;

  const optimistic = (changed: Partial<AgentThread>, save: () => Promise<unknown>) =>
    actions.run(async () => {
      actions.patch({ ...thread, ...changed });
      try {
        await save();
      } catch (failure) {
        actions.patch(thread);
        throw failure;
      }
    });
  const rename = (title: string | null) => {
    setRenaming(false);
    if (title === null || title === thread.agent_name) return;
    optimistic({ agent_name: title }, () => renameThread(thread.thread_id, title));
  };
  const branchLatest = async (operationId: string) => {
    if (branchRequest.current?.operationId !== operationId)
      branchRequest.current = { operationId, requestId: crypto.randomUUID() };
    const made = await branchChat(thread.thread_id, operationId, branchRequest.current.requestId);
    branchRequest.current = null;
    await actions.reload();
    window.location.hash = agentThreadHash(made.chat_id);
  };

  const items: OverflowMenuItem[] = [{ label: "Rename", onSelect: () => setRenaming(true) }];
  const readThrough = thread.last_finished_at;
  if (unread && readThrough)
    items.push({
      label: "Mark as read",
      onSelect: () =>
        optimistic({ unread: false }, () => markThreadRead(thread.thread_id, readThrough)),
    });
  if (latestId && live)
    items.push({
      label: "Stop",
      disabled: !task?.can_pause,
      onSelect: () =>
        actions.run(async () => {
          await controlThreadTask(thread, latestId, "pause", crypto.randomUUID());
          await actions.reload();
        }),
    });
  if (latestId && !live && !thread.archived)
    items.push({
      label: "Branch from latest turn",
      disabled: !task?.can_branch,
      onSelect: () => actions.run(() => branchLatest(latestId)),
    });
  if (thread.project_id) {
    const projectHash = `#/projects/${encodeURIComponent(thread.project_id)}`;
    items.push({ label: "Open project", onSelect: () => (window.location.hash = projectHash) });
  }
  if (!thread.is_default)
    items.push({
      label: thread.archived ? "Restore" : "Archive",
      disabled: live && !thread.archived,
      title: live && !thread.archived ? "Archive after this agent finishes" : undefined,
      onSelect: () =>
        optimistic({ archived: !thread.archived }, () =>
          setThreadArchived(thread.thread_id, !thread.archived),
        ),
    });

  const foldSignal = fold?.folded ? foldedSignal(fold.branches, openThreadId) : null;
  const holdsOpen = fold?.folded && fold.branches.some((item) => item.thread_id === openThreadId);
  const foldCount = fold
    ? `${fold.branches.length} branch${fold.branches.length === 1 ? "" : "es"}`
    : "";
  const foldNote = { needs_you: ", needs you", live: ", working", unread: ", unread" };
  const foldLabel = fold
    ? `${fold.folded ? "Show" : "Hide"} ${foldCount} of ${thread.agent_name}${foldSignal ? foldNote[foldSignal] : ""}`
    : "";

  return (
    <div className={`thread-row${branch ? " is-branch" : ""}${fold ? " has-branches" : ""}`}>
      {renaming ? (
        <div className="thread-row-rename">
          <AgentMark thread={thread} signal={signal} />
          <AgentRename title={thread.agent_name} onDone={rename} />
        </div>
      ) : (
        <>
          <button
            type="button"
            role="option"
            aria-selected={active}
            aria-current={active ? "page" : undefined}
            aria-label={`${thread.agent_name}, ${place}${unread ? ", unread" : ""}${thread.chat_state === "needs_you" ? ", needs you" : ""}`}
            className={`${active ? "active" : ""}${unread ? " has-unread" : ""}`}
            data-state={thread.live_state}
            onClick={() => (window.location.hash = agentThreadHash(thread.thread_id))}
          >
            <AgentMark thread={thread} signal={signal} />
            <span className="agent-row-body">
              <span className="agent-row-title">{thread.agent_name}</span>
              {!branch && <span className="agent-row-meta">{place}</span>}
            </span>
            <time className={live ? "live" : undefined}>{threadTimeLabel(thread, now)}</time>
          </button>
          <OverflowMenu
            label={`More actions for ${thread.agent_name}`}
            items={items}
            className="thread-row-menu"
            triggerClassName="thread-row-menu-button"
            portal
            onOpen={() => {
              if (!latestId) return;
              loadThreadTask(thread, latestId).then(setLatest, () => undefined);
            }}
          />
          {fold && (
            <button
              type="button"
              className={`thread-fold${holdsOpen ? " holds-open" : ""}`}
              aria-expanded={!fold.folded}
              aria-controls={fold.listId}
              aria-label={foldLabel}
              title={foldLabel}
              data-signal={foldSignal ?? undefined}
              onClick={fold.onToggle}
            >
              {foldSignal === "live" ? (
                <LoaderCircle className="spin" size={11} aria-hidden="true" />
              ) : foldSignal ? (
                <span className="thread-fold-dot" aria-hidden="true" />
              ) : (
                <GitBranch size={11} aria-hidden="true" />
              )}
              {fold.branches.length}
              <ChevronDown className="thread-fold-chevron" size={11} aria-hidden="true" />
            </button>
          )}
        </>
      )}
    </div>
  );
}
