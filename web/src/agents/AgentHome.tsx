import { ArrowLeft, LoaderCircle, PanelLeft, TriangleAlert } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { errorMessage } from "../core/errors";
import { useMinuteClock } from "../core/useMinuteClock";
import { isChatListToggleShortcut } from "../chat/chatLayout";
import { readPref, writePref } from "../core/prefStorage";
import type { AgentThread } from "../core/types";
import { useThreadReadAhead } from "./useAgentThread";
import { useAgentThreads } from "./useAgentThreads";
import { useRunningList } from "./useRunningList";
import { useNarrowViewport } from "../ui/useNarrowViewport";
import type { VoiceAgent } from "../voice/useVoiceAgent";
import { AgentChatView } from "../chat/AgentChatView";
import { AgentRailFamily } from "./AgentRailFamily";
import { AgentRunView } from "./AgentRunView";
import { SpaceAgentPageContext } from "./spaceAgentLinks";
import { useCachedThreadRuns } from "./useAgentCards";
import { useOpenRun } from "./useOpenRun";
import type { RailActions } from "./AgentRailRow";
import { RunningPopover } from "./RunningPopover";
import {
  agentThreadHash,
  chosenThread,
  episodeRunRow,
  openChatRow,
  projectRuns,
  railThreads,
  threadFamilies,
  threadPlace,
  withDockRuns,
  type AgentRunRoute,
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
 * project thread, and the open thread or run beside it. A phone shows one at a time.
 */
export function AgentHome({
  threadId,
  run: runRoute = null,
  actorId,
  voice,
}: {
  /** The thread the address names, or null for the default. */
  threadId: string | null;
  /** The run the address names, which shows in place of a thread. */
  run?: AgentRunRoute | null;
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
    runRoute || (narrow && !threadId)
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
  const openRun = useOpenRun(runRoute);
  const openBranch = open && !open.is_default ? open : null;
  const revealing = runRoute
    ? { id: JSON.stringify(runRoute), place: runRoute.projectId }
    : openBranch
      ? { id: openBranch.thread_id, place: threadPlace(openBranch) }
      : null;
  const [revealed, setRevealed] = useState<string | null>(null);
  if ((revealing?.id ?? null) !== revealed) {
    setRevealed(revealing?.id ?? null);
    if (revealing) setFoldedPlaces((places) => places.filter((place) => place !== revealing.place));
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
  const running = useRunningList();
  const dockRuns = useCachedThreadRuns(open?.thread_id ?? null);
  const shownRuns = withDockRuns(running.list?.rows ?? [], dockRuns, open?.project_name ?? "");
  const openEpisode = openRun?.episode ?? null;
  const routedRunId = runRoute && "episodeId" in runRoute ? runRoute.episodeId : null;
  const openRow = openEpisode
    ? episodeRunRow(openEpisode, "")
    : openRun?.summary
      ? openChatRow(openRun.route.projectId, openRun.summary, window.location.hash)
      : null;
  const runRows =
    openRow && !shownRuns.some((row) => row.id === openRow.id)
      ? [...shownRuns, openRow]
      : shownRuns;
  const threadIds = useMemo(
    () => new Set(threads?.map((thread) => thread.thread_id) ?? []),
    [threads],
  );
  const now = useMinuteClock();
  const showRail = narrow ? open === null && !openRun : !folded;
  const leading = narrow ? (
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
  ) : null;
  return (
    <SpaceAgentPageContext.Provider value={threadIds}>
      <section
        className={`space-agent${showRail ? "" : " rail-folded"}${open || openRun ? " has-thread" : ""}`}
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
            {threadFamilies(rail).map((family) => {
              const { original, branches } = family;
              const place = threadPlace(original ?? branches[0]);
              return (
                <AgentRailFamily
                  key={original?.thread_id ?? `branches:${place}`}
                  family={family}
                  runs={original?.project_id ? projectRuns(runRows, original.project_id) : []}
                  folded={original !== null && foldedPlaces.includes(place)}
                  onToggle={() => toggleBranches(place)}
                  openThreadId={open?.thread_id ?? null}
                  openRunId={openRow?.id ?? routedRunId}
                  now={now}
                  actions={actions}
                />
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
              headerTools={isSpace(open) && open.is_default && <RunningPopover {...running} />}
              reloadThreads={reload}
              leading={leading}
            />
          </div>
        )}
        {openRun && (
          <div className="conversation-surface">
            <AgentRunView
              key={`${openRun.route.projectId}/${openRun.chat?.chatId ?? ""}`}
              run={openRun}
              actorId={actorId}
              leading={leading}
            />
          </div>
        )}
      </section>
    </SpaceAgentPageContext.Provider>
  );
}
