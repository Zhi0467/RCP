import {
  ArrowLeft,
  LayoutGrid,
  LoaderCircle,
  MessageCircle,
  PanelLeft,
  TriangleAlert,
} from "lucide-react";
import { useEffect, useState } from "react";
import { useMinuteClock } from "../core/useMinuteClock";
import { isChatListToggleShortcut } from "../chat/chatLayout";
import { readPref, writePref } from "../core/prefStorage";
import type { AgentThread } from "../core/types";
import { useThreadReadAhead } from "./useAgentThread";
import { useAgentThreads } from "./useAgentThreads";
import { useNarrowViewport } from "../ui/useNarrowViewport";
import type { VoiceAgent } from "../voice/useVoiceAgent";
import { AgentChatView } from "../chat/AgentChatView";
import { RunningPopover } from "./RunningPopover";
import {
  agentThreadHash,
  chosenThread,
  railThreads,
  threadIsLive,
  threadShowsUnread,
  threadTimeLabel,
} from "./agentThreadModel";

const RAIL_FOLDED_KEY = "rcp:agent-rail-collapsed";
const isSpace = (thread: AgentThread) => thread.kind === "space";

function RailRow({
  thread,
  branch,
  active,
  now,
  onOpen,
}: {
  thread: AgentThread;
  branch: boolean;
  active: boolean;
  now: number;
  onOpen: () => void;
}) {
  const space = isSpace(thread);
  const subtitle = space ? "Space" : (thread.project_name ?? "");
  const unread = threadShowsUnread(thread, active ? thread.thread_id : null);
  return (
    <div className={`agent-row thread-row${branch ? " is-branch" : ""}`}>
      <button
        type="button"
        role="option"
        aria-selected={active}
        aria-current={active ? "page" : undefined}
        aria-label={`${thread.agent_name}, ${subtitle}${unread ? ", unread" : ""}${thread.chat_state === "needs_you" ? ", needs you" : ""}`}
        className={`${active ? "active" : ""}${unread ? " has-unread" : ""}`}
        data-state={thread.live_state}
        onClick={onOpen}
      >
        <span className="thread-row-icon" aria-hidden="true">
          {space && !branch ? (
            <LayoutGrid size={15} />
          ) : threadIsLive(thread) ? (
            <LoaderCircle className="spin" size={14} />
          ) : thread.chat_state === "needs_you" ? (
            <span className="needs-you-dot" />
          ) : unread ? (
            <span className="unread-dot" />
          ) : (
            <MessageCircle size={14} />
          )}
        </span>
        <span className="agent-row-body">
          <span className="agent-row-title">{thread.agent_name}</span>
          {!branch && <span className="agent-row-meta">{subtitle}</span>}
        </span>
        <time className={threadIsLive(thread) ? "live" : undefined}>
          {threadTimeLabel(thread, now)}
        </time>
      </button>
    </div>
  );
}

/**
 * The space home's Agent view: a foldable rail with the Space thread and each
 * project thread, and the open thread beside it. A phone shows one at a time.
 */
export function AgentHome({
  threadId,
  actorId,
  voice,
}: {
  /** The thread the address names, or null for the default. */
  threadId: string | null;
  actorId: string | null;
  voice: VoiceAgent;
}) {
  const narrow = useNarrowViewport();
  const { threads, revision, error, reload, patch } = useAgentThreads();
  const [folded, setFolded] = useState(() => readPref(RAIL_FOLDED_KEY) === "true");
  useEffect(() => writePref(RAIL_FOLDED_KEY, String(folded)), [folded]);
  useEffect(() => {
    const toggle = (event: KeyboardEvent) => {
      if (narrow || !isChatListToggleShortcut(event)) return;
      event.preventDefault();
      setFolded((current) => !current);
    };
    window.addEventListener("keydown", toggle);
    return () => window.removeEventListener("keydown", toggle);
  }, [narrow]);
  const rows = threads ? railThreads(threads) : [];
  // A phone opens a thread only when the address names one; a desktop always shows one.
  const open =
    narrow && !threadId
      ? null
      : chosenThread(
          rows.map((row) => row.thread),
          threadId,
        );
  useThreadReadAhead(threads, open?.thread_id ?? null);
  const [showArchived, setShowArchived] = useState(false);
  const archivedCount = rows.filter((row) => row.branch && row.thread.archived).length;
  const filtered = archivedCount > 0 || showArchived;
  const rail = rows.filter((row) =>
    showArchived
      ? row.branch && row.thread.archived
      : !row.branch || !row.thread.archived || row.thread.thread_id === open?.thread_id,
  );
  const now = useMinuteClock();
  const showRail = narrow ? open === null : !folded;
  return (
    <section
      className={`space-agent${showRail ? "" : " rail-folded"}${open ? " has-thread" : ""}`}
      aria-label="Agent"
    >
      <aside
        className="conversation-list"
        aria-label="Agent threads"
        id="agent-rail-panel"
        hidden={!showRail}
      >
        {(!narrow || filtered) && (
          <div className="agent-list-tools">
            {!narrow && (
              <div className="agent-list-top">
                <button
                  aria-controls="agent-rail-panel"
                  aria-expanded
                  aria-keyshortcuts="Meta+B"
                  aria-label="Collapse agent list"
                  className="conversation-list-fold"
                  onClick={() => setFolded(true)}
                  title="Collapse agent list"
                  type="button"
                >
                  <PanelLeft size={16} />
                </button>
              </div>
            )}
            {filtered && (
              <div className="agent-list-filters" role="group" aria-label="Filter threads">
                {([false, true] as const).map((archived) => (
                  <button
                    type="button"
                    key={String(archived)}
                    data-filter={archived ? "archived" : "all"}
                    aria-pressed={showArchived === archived}
                    onClick={() => setShowArchived(archived)}
                  >
                    {archived ? "Archived" : "All"}{" "}
                    <span>{archived ? archivedCount : rows.length - archivedCount}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
        {error && !threads && (
          <p className="agent-list-error" role="alert">
            <TriangleAlert size={14} /> {error}
          </p>
        )}
        {!threads && !error && (
          <p className="agent-rail-loading" role="status">
            <LoaderCircle className="spin" size={14} />
          </p>
        )}
        <div role="listbox" aria-label="Threads">
          {rail.map(({ thread, branch }, index) => (
            <div key={thread.thread_id}>
              <RailRow
                thread={thread}
                branch={branch}
                active={thread.thread_id === open?.thread_id}
                now={now}
                onOpen={() => (window.location.hash = agentThreadHash(thread.thread_id))}
              />
              {isSpace(thread) && index < rail.length - 1 && !isSpace(rail[index + 1].thread) && (
                <div className="thread-rail-divider" aria-hidden="true" />
              )}
            </div>
          ))}
        </div>
      </aside>
      {open && (
        <div className="conversation-surface">
          <AgentChatView
            key={open.thread_id}
            thread={open}
            chatId={open.thread_id}
            presentation="workspace"
            threads={threads ?? undefined}
            actorId={actorId}
            revision={revision}
            voice={voice}
            onThreadChanged={patch}
            headerTools={isSpace(open) && open.is_default && <RunningPopover />}
            reloadThreads={reload}
            leading={
              narrow ? (
                <button
                  className="icon-button thread-back"
                  type="button"
                  aria-label="Threads"
                  onClick={() => (window.location.hash = agentThreadHash(null))}
                >
                  <ArrowLeft size={18} />
                </button>
              ) : folded ? (
                <button
                  aria-controls="agent-rail-panel"
                  aria-expanded={false}
                  aria-keyshortcuts="Meta+B"
                  aria-label="Expand agent list"
                  className="conversation-list-fold"
                  onClick={() => setFolded(false)}
                  title="Expand agent list"
                  type="button"
                >
                  <PanelLeft size={16} />
                </button>
              ) : null
            }
          />
        </div>
      )}
    </section>
  );
}
