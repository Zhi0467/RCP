import { ArrowLeft, LoaderCircle, PanelLeft, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";
import { errorMessage } from "../core/errors";
import { useMinuteClock } from "../core/useMinuteClock";
import { isChatListToggleShortcut } from "../chat/chatLayout";
import { readPref, writePref } from "../core/prefStorage";
import type { AgentThread } from "../core/types";
import { useThreadReadAhead } from "./useAgentThread";
import { useAgentThreads } from "./useAgentThreads";
import { useNarrowViewport } from "../ui/useNarrowViewport";
import type { VoiceAgent } from "../voice/useVoiceAgent";
import { AgentChatView } from "../chat/AgentChatView";
import { AgentRailRow, type RailActions } from "./AgentRailRow";
import { RunningPopover } from "./RunningPopover";
import {
  agentThreadHash,
  chosenThread,
  railThreads,
  threadFamilies,
  threadPlace,
} from "./agentThreadModel";

const RAIL_FOLDED_KEY = "rcp:agent-rail-collapsed";
const FOLDED_BRANCHES_KEY = "rcp:agent-rail-folded-branches";
const isSpace = (thread: AgentThread) => thread.kind === "space";

/** The places whose branches this device keeps folded. */
function readFoldedPlaces(): string[] {
  try {
    const stored: unknown = JSON.parse(readPref(FOLDED_BRANCHES_KEY) ?? "[]");
    return Array.isArray(stored) ? stored.filter((place) => typeof place === "string") : [];
  } catch {
    return [];
  }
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
  const [foldedPlaces, setFoldedPlaces] = useState(readFoldedPlaces);
  useEffect(() => writePref(FOLDED_BRANCHES_KEY, JSON.stringify(foldedPlaces)), [foldedPlaces]);
  const openBranch = open && !open.is_default ? open : null;
  const [revealedBranch, setRevealedBranch] = useState<string | null>(null);
  if ((openBranch?.thread_id ?? null) !== revealedBranch) {
    setRevealedBranch(openBranch?.thread_id ?? null);
    if (openBranch)
      setFoldedPlaces((places) => places.filter((place) => place !== threadPlace(openBranch)));
  }
  const toggleBranches = (place: string) =>
    setFoldedPlaces((places) =>
      places.includes(place) ? places.filter((item) => item !== place) : [...places, place],
    );
  const [actionError, setActionError] = useState<string | null>(null);
  const actions: RailActions = {
    patch,
    reload,
    run: (action) => {
      setActionError(null);
      action().catch((failure: unknown) => setActionError(errorMessage(failure)));
    },
  };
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
        {actionError && (
          <p className="agent-list-error" role="alert">
            {actionError}
          </p>
        )}
        {!threads && !error && (
          <p className="agent-rail-loading" role="status">
            <LoaderCircle className="spin" size={14} />
          </p>
        )}
        <div role="listbox" aria-label="Threads">
          {threadFamilies(rail).map(({ original, branches }) => {
            const place = threadPlace(original ?? branches[0]);
            const folded = original !== null && foldedPlaces.includes(place);
            const listId = `agent-branches-${place}`;
            const row = { openThreadId: open?.thread_id ?? null, now, actions };
            return (
              <div
                className="thread-family"
                data-space={original && isSpace(original) ? "" : undefined}
                key={original?.thread_id ?? `branches:${place}`}
              >
                {original && (
                  <AgentRailRow
                    {...row}
                    thread={original}
                    branch={false}
                    fold={
                      branches.length > 0
                        ? { branches, folded, listId, onToggle: () => toggleBranches(place) }
                        : undefined
                    }
                  />
                )}
                {branches.length > 0 && (
                  <div
                    className={`thread-branches${folded ? " is-folded" : ""}${original ? "" : " is-loose"}`}
                    id={listId}
                    role="group"
                    aria-label={original ? `Branches of ${original.agent_name}` : "Branches"}
                  >
                    <div>
                      {branches.map((branch) => (
                        <AgentRailRow {...row} key={branch.thread_id} thread={branch} branch />
                      ))}
                    </div>
                  </div>
                )}
              </div>
            );
          })}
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
