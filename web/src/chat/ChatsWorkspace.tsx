import { AgentRename } from "./AgentRename";
import {
  sinceLabel,
  threadIsActive,
  threadIsLive,
  threadShowsUnread,
  threadTimeLabel,
} from "../agents/agentThreadModel";
import type { VoiceAgent } from "../voice/useVoiceAgent";
import type { AgentThread } from "../core/types";
import { ChatOriginLink } from "./ChatOriginLink";
import { renameThread, setThreadArchived } from "../agents/agentThreadsApi";
import { errorMessage } from "../core/errors";
import {
  Circle,
  Ellipsis,
  Eye,
  GitBranch,
  Kanban,
  LoaderCircle,
  MessageCircle,
  PanelLeft,
  Pause,
  Pin,
  Search,
} from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { readPref, writePref } from "../core/prefStorage";
import { ResizeHandle } from "../ui/ResizeHandle";
import { useStoredSplit } from "../ui/useStoredSplit";
import {
  AGENT_LIST_SECTIONS,
  CONVERSATION_AGENT_GROUPS,
  conversationAgentConfig,
  conversationAgentStatus,
  listedAgentConversations,
  groupConversationAgents,
  type ChatConversation,
  type AgentListSection,
  type ConversationAgentRow,
  type ConversationAgentStatus,
  orchestratorCanUnlock,
  orchestratorChatTurns,
  type StartConversationTask,
  chainEpisode,
  runnerEpisode,
  withEpisodeAttention,
} from "./chatWorkspace";
import { nextTaskAction } from "./agentStatusModel";
import { OrchestratorComposer, type SendOrchestratorMessage } from "./OrchestratorComposer";
import {
  AGENT_BOARD_COLUMNS,
  agentBoardColumn,
  orderAgentBoardCards,
  readAgentBoardOrder,
  saveAgentBoardColumn,
  writeAgentBoardOrder,
  type AgentBoardColumn,
  type AgentBoardDrop,
} from "./agentBoardModel";
import { buildGlossaryIndex, type GlossaryIndex } from "../graph/glossary";
import {
  CHAT_LIST_DEFAULT_WIDTH,
  CHAT_LIST_COLLAPSED_WIDTH,
  CHAT_LIST_DIVIDER_WIDTH,
  chatListWidthBounds,
  isChatListToggleShortcut,
  type ChatListWidthBounds,
} from "./chatLayout";
import type {
  AgentRunConfig,
  AgentTask,
  ChatDisplay,
  ChatTranscript,
  Episode,
  GraphNode,
  GraphTargetRef,
  GraphUpdateRecovery,
  ProjectSnapshot,
  WatcherRecord,
} from "../core/types";
import { AgentBoard, type AgentBoardCard } from "./AgentBoard";
import { BulletinPanel } from "./BulletinPanel";
import { ProviderMark, hasProviderLogo } from "../projects/ProviderMark";
import { takesNoEffort } from "../projects/providers";
import { EpisodeAuthor } from "../experiments/EpisodeRunControls";
import { loadChatDisplay, setChatArchived, setChatPinned, setChatTitle } from "../core/api";
import { AgentChatView } from "./AgentChatView";
import { profileRunConfig, providerModels } from "../core/AgentConfigControls";
import { sameGraphTarget, MAIN_GRAPH, projectViewHash } from "../core/graphTarget";
import { useNarrowViewport } from "../ui/useNarrowViewport";
import { useResource } from "../core/useResource";
import { watchersProfile } from "../experiments/episodeResources";
import {
  externalWatcherLabel,
  graphConditionLabel,
  isExternalWatcherRecord,
} from "../experiments/runProjection";

interface Props {
  project: ProjectSnapshot;
  /** The signed-in member whose persisted chat drafts this workspace shows. */
  actorId: string | null;
  conversations: ChatConversation[];
  selectedChatId: string | null;
  /** The board of every agent, shown on entry from the Agents tab; a card opens its chat. */
  board: boolean;
  onBoardChange: (board: boolean) => void;
  nodes: Record<string, GraphNode>;
  graphTarget: GraphTargetRef;
  glossaryIndex: GlossaryIndex;
  tasks: AgentTask[];
  watchers: WatcherRecord[];
  graphChangesDisabled: boolean;
  unreadChatIds: ReadonlySet<string>;
  chatTranscripts: ReadonlyMap<string, ChatTranscript>;
  onSelect: (chatId: string) => void;
  onStartTask: StartConversationTask;
  onResumeTask: (task: AgentTask) => void;
  onRetryTask: (task: AgentTask) => void;
  onRefreshTask: (taskId: string) => Promise<AgentTask>;
  composerRetry: AgentTask | null;
  onComposerRetryTaken: () => void;
  onInspectTask: (taskId: string) => void;
  onOpenInbox: () => void;
  onOpenNode?: (nodeId: string) => void;
  onRepairGraphUpdate: (taskId: string, action?: GraphUpdateRecovery) => Promise<void>;
  onStopWatcher?: (watcherId: string) => void;
  onNewSession: (conversation: ChatConversation) => void;
  onRemoveDraft: (chatId: string) => void;
  /** Archive moves a chat in or out of the unread count, which the server derives. */
  onArchiveChange?: () => void;
  /** The project's archived chat ids as the refreshing chat reads last saw them. */
  archivedRevision?: string;
  /** The newest Auto-research episode owning the viewed branch, for its orchestrator card. */
  /** Each branch's current Auto-research episode, so every listed orchestrator keeps its attention. */
  orchestratorEpisodes?: readonly Episode[];
  /** Every episode, so a runner whose episode needs action or still runs is never Done. */
  episodes?: readonly Episode[];
  episodeAction?: string | null;
  onSendOrchestratorMessage?: SendOrchestratorMessage;
  /** The member's own private thread for this project, which leads the list. */
  ownThread?: OwnThread | null;
}

export interface OwnThread {
  thread: AgentThread;
  /** The member's other threads here, each branched from a turn; listed under the original. */
  branches: readonly AgentThread[];
  /** The member's agent-thread watermark, which reloads the open thread. */
  revision: string | null;
  voice: VoiceAgent | null;
  onThreadChanged: (thread: AgentThread) => void;
  reload: () => Promise<unknown>;
}

const chatListCollapsedStorageKey = (projectId: string) => `rcp:chat-list-collapsed:${projectId}`;

const readChatListCollapsed = (projectId: string) =>
  readPref(chatListCollapsedStorageKey(projectId)) === "true";

const listCollapsedThisSession = new Map<string, boolean>();

function ownThreadNamed(ownThread: OwnThread | null, chatId: string | null): AgentThread | null {
  if (!ownThread || chatId === null) return null;
  return (
    [ownThread.thread, ...ownThread.branches].find((thread) => thread.thread_id === chatId) ?? null
  );
}

function entryListCollapsed(
  projectId: string,
  ownThread: OwnThread | null,
  selectedChatId: string | null,
): boolean {
  return (
    listCollapsedThisSession.get(projectId) ??
    (ownThreadNamed(ownThread, selectedChatId) !== null || readChatListCollapsed(projectId))
  );
}

function ThreadStateIcon({ thread, unread }: { thread: AgentThread; unread: boolean }) {
  return (
    <span className="thread-row-icon" aria-hidden="true">
      {threadIsLive(thread) ? (
        <LoaderCircle className="spin" size={12} />
      ) : unread ? (
        <span className="unread-dot" />
      ) : (
        <MessageCircle size={12} />
      )}
    </span>
  );
}

type AgentFilter = "all" | "working" | "archived";

const EMPTY_CHAT_DISPLAY: ChatDisplay = { archived: [], titles: {}, pinned: [] };
// The last display set per project survives tab switches, so archived chats
// never flash back into the list while a revisit reloads it.
const cachedDisplays = new Map<string, ChatDisplay>();

const GROUP_LABELS: Record<AgentListSection, string> = {
  pinned: "Pinned",
  needs_you: "Needs you",
  working: "Working",
  waiting: "Waiting",
  done: "Done",
};

function AgentGroupIcon({ group }: { group: AgentListSection }) {
  const Icon = {
    pinned: Pin,
    needs_you: Pause,
    working: Circle,
    waiting: Eye,
    done: null,
  }[group];
  return Icon ? <Icon className="agent-group-icon" size={14} aria-hidden="true" /> : null;
}

function watcherLabel(watcher: WatcherRecord): string {
  return isExternalWatcherRecord(watcher)
    ? externalWatcherLabel(watcher)
    : graphConditionLabel(watcher.condition);
}

/** Where a row's time sits, a waiting agent shows the watchers this view holds for it. */
function WaitingMark({ watchers }: { watchers: readonly WatcherRecord[] }) {
  return (
    <span
      className="agent-row-waiting"
      title={watchers.length ? watchers.map(watcherLabel).join("\n") : "Waiting"}
      aria-label="Waiting"
    >
      <Eye size={12} aria-hidden="true" />
      {watchers.length > 0 && watchers.length}
    </span>
  );
}

/** A task phase id as words: `awaiting_remote_result` reads "Awaiting remote result". */
function phaseText(phase: string): string {
  const words = (phase ?? "").replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const NEXT_TASK_ACTION_LABEL = { resume: "Resume", retry: "Retry" } as const;

/** Everything after the provider, which renders as its own mark: model, effort,
 *  task type, then what the latest turn needs. */
function agentMeta(
  status: ConversationAgentStatus,
  conversation: ChatConversation,
  config: AgentRunConfig,
): string {
  const latest = status.latest;
  const parts: (string | null | undefined)[] = [
    config.model,
    config.reasoning,
    agentTypeLabel(conversation),
  ];
  if (latest && status.state === "working")
    parts.push(phaseText(latest.phase), `${Math.max(1, Math.round(latest.elapsed_seconds / 60))}m`);
  const next = nextTaskAction(status, Boolean(conversation.humanTurnRefusal));
  if (next) parts.push(NEXT_TASK_ACTION_LABEL[next]);
  return parts.filter(Boolean).join(" · ");
}

const NO_EPISODES: readonly Episode[] = [];
const NO_RUN_CONFIG: AgentRunConfig = {
  provider: "",
  model: "",
  reasoning: "",
  fast: false,
  run_on: "",
};
const NO_NODES: Record<string, GraphNode> = {};
const NO_WATCHERS: WatcherRecord[] = [];
const NO_GLOSSARY = buildGlossaryIndex({});

/** The orchestrator card's episode comes from the server's projection, not its tasks. */
function agentTypeLabel(conversation: ChatConversation): string {
  if (conversation.conversationKind === "auto_research") return "Orchestrator";
  // The node tells apart agents that share a name pattern.
  return conversation.kind === "project_chat"
    ? "Project chat"
    : (conversation.nodeId ?? "Node chat");
}

/** A board card's provider line: provider, model, effort, task type. */
function agentCardMeta(
  conversation: ChatConversation,
  config: AgentRunConfig,
  providerLabel: string,
): string {
  return [providerLabel, config.model, config.reasoning, agentTypeLabel(conversation)]
    .filter(Boolean)
    .join(" · ");
}

/** A board card's state line: what the agent is doing, or since when it is idle. */
function agentCardState(status: ConversationAgentStatus, since: string): string {
  const latest = status.latest;
  if (status.state === "draft") return "Draft";
  if (status.state === "working" && latest)
    return [phaseText(latest.phase), `${Math.max(1, Math.round(latest.elapsed_seconds / 60))}m`]
      .filter(Boolean)
      .join(" · ");
  if (status.state === "failed") return "Failed";
  if (status.state === "stopped") return "Stopped";
  if (status.unread) return "New reply";
  return since;
}

interface AgentMenuProps {
  title: string;
  open: boolean;
  draft: boolean;
  archived: boolean;
  pinned: boolean;
  working: boolean;
  onToggle: () => void;
  onRemove: () => void;
  /** Absent for a row its run names. */
  onRename?: () => void;
  /** Absent for a row that cannot be pinned, such as the member's own branch. */
  onPin?: () => void;
  onArchive: () => void;
}

function AgentMenu({
  title,
  open,
  draft,
  archived,
  pinned,
  working,
  onToggle,
  onRemove,
  onRename,
  onPin,
  onArchive,
}: AgentMenuProps) {
  return (
    <div className="agent-row-menu">
      <button
        type="button"
        className="agent-row-menu-button"
        aria-label={`More actions for ${title}`}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={onToggle}
      >
        <Ellipsis size={14} />
      </button>
      {open && (
        <div className="agent-row-menu-list" role="menu">
          {draft ? (
            <button type="button" role="menuitem" onClick={onRemove}>
              Remove
            </button>
          ) : (
            <>
              {onRename && (
                <button type="button" role="menuitem" onClick={onRename}>
                  Rename
                </button>
              )}
              {!archived && onPin && (
                <button type="button" role="menuitem" onClick={onPin}>
                  {pinned ? "Unpin" : "Pin"}
                </button>
              )}
              <button
                type="button"
                role="menuitem"
                disabled={!archived && working}
                title={!archived && working ? "Archive after this agent finishes" : undefined}
                onClick={onArchive}
              >
                {archived ? "Restore" : "Archive"}
              </button>
            </>
          )}
        </div>
      )}
    </div>
  );
}

type BoardCard = AgentBoardCard & {
  conversation: ChatConversation;
  status: ConversationAgentStatus;
};

const BOARD_LABELS: Record<AgentBoardColumn, string> = {
  needs_you: "Needs you",
  working: "Working",
  waiting: "Waiting",
  done: "Done",
  archived: "Archived",
};

export function ChatsWorkspace({
  project,
  actorId,
  conversations: storedConversations,
  selectedChatId,
  board,
  onBoardChange,
  nodes,
  graphTarget,
  glossaryIndex,
  tasks,
  watchers,
  graphChangesDisabled,
  unreadChatIds,
  chatTranscripts,
  onArchiveChange,
  archivedRevision = "",
  onSelect,
  onStartTask,
  onResumeTask,
  onRetryTask,
  onRefreshTask,
  composerRetry,
  onComposerRetryTaken,
  onInspectTask,
  onOpenInbox,
  onOpenNode,
  onRepairGraphUpdate,
  onStopWatcher,
  onNewSession,
  onRemoveDraft,
  orchestratorEpisodes = NO_EPISODES,
  episodes = NO_EPISODES,
  episodeAction = null,
  onSendOrchestratorMessage,
  ownThread = null,
}: Props) {
  const narrow = useNarrowViewport();
  const panelIds = useId();
  const listPanelId = `${panelIds}-list`;
  const surfacePanelId = `${panelIds}-surface`;
  const [mobileListOpen, setMobileListOpen] = useState(false);
  const [filter, setFilter] = useState<AgentFilter>("all");
  const [query, setQuery] = useState("");
  // The member's own thread opens full width; the team's list is one press away.
  const [listCollapsed, setListCollapsed] = useState(() =>
    entryListCollapsed(project.id, ownThread, selectedChatId),
  );
  const [widthBounds, setWidthBounds] = useState<ChatListWidthBounds>(() =>
    chatListWidthBounds(typeof window === "undefined" ? 1200 : window.innerWidth),
  );
  const listWidth = useStoredSplit(
    `rcp:chat-list-width:${project.id}`,
    widthBounds,
    CHAT_LIST_DEFAULT_WIDTH,
  );
  const workspace = useRef<HTMLElement>(null);
  const apiBase = `/api/projects/${encodeURIComponent(project.id)}`;
  const [display, setDisplayState] = useState<ChatDisplay>(
    () => cachedDisplays.get(apiBase) ?? EMPTY_CHAT_DISPLAY,
  );
  const setDisplay = (next: ChatDisplay) => {
    cachedDisplays.set(apiBase, next);
    setDisplayState(next);
  };
  const archivedChatIds = useMemo(() => new Set(display.archived), [display.archived]);
  // Summaries carry each agent's stored name, self-names included. A rename made
  // here shows at once, until the summaries' names next change to whatever name won.
  const [renamed, setRenamed] = useState<Record<string, string>>({});
  const summaryNames = storedConversations
    .map((conversation) => `${conversation.chatId}\u0000${conversation.title}`)
    .join("\u0001");
  useEffect(() => setRenamed({}), [summaryNames]);
  const shownOwnThread = ownThreadNamed(ownThread, selectedChatId);
  const showingOwnThread = shownOwnThread !== null;
  const ownThreadKey = ownThread
    ? [ownThread.thread, ...ownThread.branches].map((thread) => thread.thread_id).join("\n")
    : "";
  const ownThreadUnread =
    ownThread !== null && threadShowsUnread(ownThread.thread, shownOwnThread?.thread_id ?? null);
  const conversations = useMemo(
    () =>
      withEpisodeAttention(
        storedConversations
          // The member's own threads lead the list on their own rows, never in a group.
          .filter((conversation) => !ownThreadKey.split("\n").includes(conversation.chatId))
          .map((conversation) =>
            renamed[conversation.chatId]
              ? { ...conversation, title: renamed[conversation.chatId] }
              : conversation,
          ),
        orchestratorEpisodes,
        episodes,
      ),
    [storedConversations, renamed, orchestratorEpisodes, episodes, ownThreadKey],
  );
  const filteredConversations = listedAgentConversations(
    conversations,
    graphTarget,
    new Set(orchestratorEpisodes.map((episode) => episode.graph_target.branch_id ?? "")),
  );
  const [menuChatId, setMenuChatId] = useState<string | null>(null);
  const [renamingInHeader, setRenamingInHeader] = useState(false);
  useEffect(() => setRenamingInHeader(false), [selectedChatId]);
  const [renamingChatId, setRenamingChatId] = useState<string | null>(null);
  const [archiveError, setArchiveError] = useState<string | null>(null);
  const showingArchived = filter === "archived";
  const listed = filteredConversations.filter(
    (conversation) => archivedChatIds.has(conversation.chatId) === showingArchived,
  );
  const activeBranches = ownThread?.branches.filter((thread) => !thread.archived) ?? [];
  const archivedBranches = ownThread?.branches.filter((thread) => thread.archived) ?? [];
  const liveBranches = activeBranches.filter(threadIsActive);
  const archivedCount =
    filteredConversations.filter((conversation) => archivedChatIds.has(conversation.chatId))
      .length + archivedBranches.length;
  const liveWatchers = useMemo(() => {
    const byChat = new Map<string, WatcherRecord[]>();
    for (const watcher of watchers)
      if (watcher.status === "active" || watcher.status === "degraded")
        byChat.set(watcher.chat_id, [...(byChat.get(watcher.chat_id) ?? []), watcher]);
    return byChat;
  }, [watchers]);
  // Pins lead only the All view; a filter shows each pinned chat in its status group.
  const groups = groupConversationAgents(
    listed,
    unreadChatIds,
    query,
    filter === "all" ? display.pinned : [],
  );
  const activeGroups = groupConversationAgents(
    filteredConversations.filter((conversation) => !archivedChatIds.has(conversation.chatId)),
    unreadChatIds,
    query,
    [],
  );
  const allCount =
    Object.values(activeGroups).reduce((total, rows) => total + rows.length, 0) +
    (ownThread ? 1 : 0) +
    activeBranches.length;
  // The member's own thread counts in All, and in Working while its turn runs.
  const ownThreadLive = ownThread !== null && threadIsActive(ownThread.thread);
  const ownThreadListed =
    ownThread !== null && (filter === "all" || (filter === "working" && ownThreadLive));
  const listedBranches = showingArchived
    ? archivedBranches
    : filter === "working"
      ? liveBranches
      : activeBranches;
  const pinnedChatIds = new Set(display.pinned);
  const visibleGroups = AGENT_LIST_SECTIONS.filter(
    (group) => filter === "all" || showingArchived || (filter === "working" && group === "working"),
  );
  const now = Date.now();
  const selected =
    conversations.find((conversation) => conversation.chatId === selectedChatId) ?? null;

  // Every read or edit of the display set returns the whole set, so only the
  // latest request's answer may apply; a project switch starts a new request.
  const displayRequest = useRef(0);
  const displayEdits = useRef({ started: 0, pending: 0 });
  const shownBase = useRef(apiBase);
  shownBase.current = apiBase;
  useEffect(() => {
    let current = true;
    const request = ++displayRequest.current;
    const editsBefore = displayEdits.current.started;
    setDisplayState(cachedDisplays.get(apiBase) ?? EMPTY_CHAT_DISPLAY);
    loadChatDisplay(apiBase)
      .then((response) => {
        const edits = displayEdits.current;
        if (
          current &&
          displayRequest.current === request &&
          edits.pending === 0 &&
          edits.started === editsBefore
        )
          setDisplay(response);
      })
      .catch(() => {
        // Archive and names are display choices; an unreadable set shows every
        // conversation under its derived name.
      });
    return () => {
      current = false;
    };
    // Another tab's archive reaches this one through the chat reads' archived
    // list, which refreshes with the chats watermark; the display set follows it.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- setDisplay is recreated every render and only closes over apiBase
  }, [apiBase, archivedRevision]);

  useEffect(() => {
    if (menuChatId === null) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent && event.key !== "Escape") return;
      if (event.target instanceof Element && event.target.closest(".agent-row-menu")) return;
      setMenuChatId(null);
    };
    window.addEventListener("pointerdown", close);
    window.addEventListener("keydown", close);
    return () => {
      window.removeEventListener("pointerdown", close);
      window.removeEventListener("keydown", close);
    };
  }, [menuChatId]);

  const updateDisplay = async (
    expected: (current: ChatDisplay) => ChatDisplay,
    change: () => Promise<ChatDisplay>,
  ) => {
    const base = apiBase;
    const edits = displayEdits.current;
    const mine = ++edits.started;
    const before = display;
    setMenuChatId(null);
    setArchiveError(null);
    setDisplay(expected(before));
    edits.pending += 1;
    try {
      const response = await change();
      if (shownBase.current === base && edits.started === mine) setDisplay(response);
    } catch (failure) {
      if (shownBase.current !== base) return;
      if (edits.started === mine) setDisplay(before);
      setArchiveError(errorMessage(failure));
      throw failure;
    } finally {
      edits.pending -= 1;
    }
  };
  const withChat = (ids: string[], chatId: string, included: boolean, first = false) => {
    const others = ids.filter((id) => id !== chatId);
    if (!included) return others;
    return first ? [chatId, ...others] : [...others, chatId];
  };
  // The chat that takes over a selection leaving the list, from the viewed graph,
  // since selecting a chat on another graph switches the page's graph target.
  const nextOnGraph = (chatId: string) =>
    filteredConversations.find(
      (item) =>
        item.chatId !== chatId &&
        !archivedChatIds.has(item.chatId) &&
        sameGraphTarget(item.graphTarget ?? MAIN_GRAPH, graphTarget),
    );
  const archive = (chatId: string, archived: boolean) => {
    // An archived chat leaves the open list, so it must not stay selected there
    // where a new turn would run out of sight.
    const next = nextOnGraph(chatId);
    if (archived && !showingArchived && selected?.chatId === chatId && next) onSelect(next.chatId);
    return updateDisplay(
      (current) => ({ ...current, archived: withChat(current.archived, chatId, archived) }),
      () => setChatArchived(apiBase, chatId, archived),
    ).then(
      () => onArchiveChange?.(),
      () => undefined,
    );
  };
  const archiveBranch = async (branch: AgentThread, archived: boolean) => {
    ownThread?.onThreadChanged({ ...branch, archived });
    const leaving = archived && ownThread && shownOwnThread?.thread_id === branch.thread_id;
    if (leaving) onSelect(ownThread.thread.thread_id);
    try {
      setDisplay(await setThreadArchived(branch.thread_id, archived));
    } catch (failure) {
      ownThread?.onThreadChanged(branch);
      if (leaving) onSelect(branch.thread_id);
      throw failure;
    }
  };
  const archiveBranchRow = async (branch: AgentThread, archived: boolean) => {
    setMenuChatId(null);
    setArchiveError(null);
    try {
      await archiveBranch(branch, archived);
    } catch (failure) {
      setArchiveError(errorMessage(failure));
    }
  };
  const renameBranch = async (branch: AgentThread, title: string | null) => {
    setRenamingChatId(null);
    if (title === null || title === branch.agent_name) return;
    setArchiveError(null);
    ownThread?.onThreadChanged({ ...branch, agent_name: title });
    try {
      ownThread?.onThreadChanged(await renameThread(branch.thread_id, title));
    } catch (failure) {
      ownThread?.onThreadChanged(branch);
      setArchiveError(errorMessage(failure));
    }
  };
  const pin = (chatId: string, pinned: boolean) =>
    updateDisplay(
      (current) => ({ ...current, pinned: withChat(current.pinned, chatId, pinned, true) }),
      () => setChatPinned(apiBase, chatId, pinned),
    ).catch(() => undefined);
  const rename = (chatId: string, title: string) => {
    setRenamingChatId(null);
    const previous = renamed[chatId];
    setRenamed((current) => ({ ...current, [chatId]: title }));
    return updateDisplay(
      (current) => ({ ...current, titles: { ...current.titles, [chatId]: title } }),
      async () => {
        const response = await setChatTitle(apiBase, chatId, title);
        setRenamed((current) => ({ ...current, [chatId]: response.titles[chatId] ?? title }));
        return response;
      },
    ).catch(() =>
      setRenamed((current) => {
        const { [chatId]: _shown, ...others } = current;
        return previous === undefined ? others : { ...others, [chatId]: previous };
      }),
    );
  };
  const finishRename = (conversation: ChatConversation, title: string | null) => {
    if (title === null || title === conversation.title) setRenamingChatId(null);
    else void rename(conversation.chatId, title);
  };
  const removeDraft = (chatId: string) => {
    setMenuChatId(null);
    onRemoveDraft(chatId);
    // Move the selection off the removed draft so the shown chat is the one that loads.
    const next = nextOnGraph(chatId);
    if (selected?.chatId === chatId && next) onSelect(next.chatId);
  };
  const agentMenu = (
    conversation: ChatConversation,
    status: ConversationAgentStatus,
    archived: boolean,
  ) => (
    <AgentMenu
      title={conversation.title}
      open={menuChatId === conversation.chatId}
      draft={conversation.tasks.length === 0 && !conversation.updatedAt}
      archived={archived}
      pinned={pinnedChatIds.has(conversation.chatId)}
      working={status.state === "working"}
      onToggle={() =>
        setMenuChatId(menuChatId === conversation.chatId ? null : conversation.chatId)
      }
      onRemove={() => removeDraft(conversation.chatId)}
      onRename={
        runnerEpisode(conversation, episodes)
          ? undefined
          : () => {
              setMenuChatId(null);
              setRenamingChatId(conversation.chatId);
            }
      }
      onPin={() => void pin(conversation.chatId, !pinnedChatIds.has(conversation.chatId))}
      onArchive={() => void archive(conversation.chatId, !archived)}
    />
  );

  const [boardOrder, setBoardOrder] = useState(() => readAgentBoardOrder(project.id));
  useEffect(() => setBoardOrder(readAgentBoardOrder(project.id)), [project.id]);
  // Built only while the board shows; the list view never reads it.
  const boardColumns = !board
    ? null
    : (() => {
        const columns: Record<AgentBoardColumn, BoardCard[]> = {
          needs_you: [],
          working: [],
          waiting: [],
          done: [],
          archived: [],
        };
        const chatCard = (row: ConversationAgentRow, column: AgentBoardColumn): BoardCard => ({
          id: row.conversation.chatId,
          title: row.conversation.title,
          column,
          working: row.status.state === "working",
          draft: !row.conversation.updatedAt && row.conversation.tasks.length === 0,
          conversation: row.conversation,
          status: row.status,
        });
        for (const group of CONVERSATION_AGENT_GROUPS) {
          const column = agentBoardColumn(group);
          for (const row of activeGroups[group]) columns[column].push(chatCard(row, column));
        }
        const archivedGroups = groupConversationAgents(
          filteredConversations.filter((conversation) => archivedChatIds.has(conversation.chatId)),
          unreadChatIds,
          query,
          [],
        );
        for (const group of CONVERSATION_AGENT_GROUPS)
          for (const row of archivedGroups[group]) columns.archived.push(chatCard(row, "archived"));
        for (const column of AGENT_BOARD_COLUMNS)
          columns[column] = orderAgentBoardCards(
            columns[column],
            (card) => card.id,
            boardOrder,
            column === "archived" ? [] : display.pinned,
          );
        return columns;
      })();
  const focusComposer = useRef(false);
  const openCard = (card: BoardCard) => {
    onSelect(card.id);
    // The board already did the list's job, so the chat opens with the list folded.
    setListCollapsed(true);
    focusComposer.current = true;
    onBoardChange(false);
  };
  useEffect(() => {
    if (board || !focusComposer.current) return;
    focusComposer.current = false;
    const frame = window.requestAnimationFrame(() =>
      workspace.current
        ?.querySelector<HTMLTextAreaElement>('.conversation-surface textarea[aria-label="Message"]')
        ?.focus(),
    );
    return () => window.cancelAnimationFrame(frame);
  }, [board, selected?.chatId]);
  const dropCard = (card: BoardCard, drop: AgentBoardDrop, columnIds: string[]) => {
    const ordered = saveAgentBoardColumn(boardOrder, columnIds);
    setBoardOrder(ordered);
    writeAgentBoardOrder(project.id, ordered);
    if (drop === "remove") removeDraft(card.id);
    if (drop === "archive") void archive(card.id, true);
    if (drop === "restore") void archive(card.id, false);
  };

  const entryProjectId = useRef(project.id);
  useEffect(() => {
    if (entryProjectId.current === project.id) return;
    entryProjectId.current = project.id;
    setListCollapsed(entryListCollapsed(project.id, ownThread, selectedChatId));
    setQuery("");
    setFilter("all");
    // A project switch starts from its own entry; a later selection keeps the list as it is.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- read once per project
  }, [project.id]);

  useEffect(() => {
    if (!project.id) return;
    listCollapsedThisSession.set(project.id, listCollapsed);
    writePref(chatListCollapsedStorageKey(project.id), String(listCollapsed));
  }, [listCollapsed, project.id]);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (!isChatListToggleShortcut(event)) return;
      event.preventDefault();
      if (narrow) setMobileListOpen((current) => !current);
      else setListCollapsed((current) => !current);
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [narrow]);

  useEffect(() => {
    const element = workspace.current;
    if (!element || narrow) return;

    const updateBounds = (width: number) => setWidthBounds(chatListWidthBounds(width));
    updateBounds(element.getBoundingClientRect().width);
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (entry) updateBounds(entry.contentRect.width);
    });
    observer.observe(element);
    return () => observer.disconnect();
    // The board and the chat view are different elements behind one ref.
  }, [project.id, narrow, board]);

  const selectedStatus = selected ? conversationAgentStatus(selected, unreadChatIds) : null;
  const selectedChainEpisode = selected ? chainEpisode(selected, orchestratorEpisodes) : null;
  const selectedHistory = selected ? chatTranscripts.get(selected.chatId)?.messages : undefined;
  const selectedOffGraph =
    selected !== null && !sameGraphTarget(selected.graphTarget ?? MAIN_GRAPH, graphTarget);
  // The view's watchers cover its own graph; an orchestrator listed from another
  // graph reads its branch's, so its turns' watchers still show.
  const offGraphOrchestrator =
    selected?.conversationKind === "auto_research" && selectedOffGraph ? selected : null;
  const offGraphWatcherView = useResource(
    `${project.id}:orchestrator-watcher-view`,
    offGraphOrchestrator
      ? watchersProfile(project.id, offGraphOrchestrator.graphTarget ?? MAIN_GRAPH, {
          ownTargetOnly: true,
        })
      : null,
  );
  const orchestratorWatchers = offGraphOrchestrator
    ? (offGraphWatcherView.value ?? NO_WATCHERS)
    : watchers;
  const selectedOrchestratorTurns = useMemo(
    () =>
      selected?.conversationKind === "auto_research"
        ? orchestratorChatTurns(selected, selectedHistory ?? [])
        : null,
    [selected, selectedHistory],
  );
  // An Auto-research child lives on its orchestrator's branch; its links stay there.
  const orchestratorHref = projectViewHash(
    project.id,
    selected?.graphTarget ?? MAIN_GRAPH,
    "execution",
    selected?.orchestratorEpisodeId
      ? { autoResearchEpisodeId: selected.orchestratorEpisodeId }
      : {},
  );
  const selectedArchived = selected !== null && archivedChatIds.has(selected.chatId);
  const selectedWorking = selectedStatus?.state === "working";
  const headerActions =
    selected && (selected.tasks.length > 0 || selected.updatedAt)
      ? [
          ...(runnerEpisode(selected, episodes)
            ? []
            : [{ label: "Rename", onSelect: () => setRenamingInHeader(true) }]),
          {
            label: selectedArchived ? "Restore" : "Archive",
            disabled: !selectedArchived && selectedWorking,
            onSelect: () => void archive(selected.chatId, !selectedArchived),
          },
        ]
      : [];
  const conversationHeading =
    selected && selectedStatus ? (
      <>
        {renamingInHeader ? (
          <AgentRename
            title={selected.title}
            onDone={(title) => {
              // A rename ended from its field (Enter or Escape), not by leaving it,
              // hands focus back to the menu it was opened from.
              const fromField = document.activeElement?.closest(".agent-row-rename");
              setRenamingInHeader(false);
              finishRename(selected, title);
              if (fromField)
                requestAnimationFrame(() =>
                  workspace.current
                    ?.querySelector<HTMLButtonElement>(".chat-header-menu > button")
                    ?.focus(),
                );
            }}
          />
        ) : (
          <strong>{selected.title}</strong>
        )}
        {selected.conversationKind === "auto_research_child" && (
          <a className="button compact conversation-header-orchestrator" href={orchestratorHref}>
            Orchestrator
          </a>
        )}
      </>
    ) : null;

  // One reading of what an agent runs on, for both its card and its list row.
  const agentSetup = (conversation: ChatConversation, latest: AgentTask | null) => {
    const profile = project.agent_profiles?.[conversation.kind];
    const chosen = conversationAgentConfig(
      conversation,
      profile ? profileRunConfig(profile, project.run_on) : NO_RUN_CONFIG,
    );
    const models = providerModels(project, chosen.run_on, chosen.provider);
    const config = takesNoEffort(models, chosen.model) ? { ...chosen, reasoning: "" } : chosen;
    const label =
      (latest?.request.provider === config.provider ? latest.provider_label : null) ||
      project.providers?.[config.provider]?.label ||
      config.provider;
    return { config, label };
  };

  const renderBoardCard = (card: BoardCard) => {
    const { conversation, status } = card;
    const latest = status.latest;
    const { config, label: providerLabel } = agentSetup(conversation, latest);
    const provider = config.provider;
    const renaming = renamingChatId === conversation.chatId;
    const next = nextTaskAction(status, Boolean(conversation.humanTurnRefusal));
    const action =
      next && latest
        ? {
            label: NEXT_TASK_ACTION_LABEL[next],
            run: () => (next === "resume" ? onResumeTask(latest) : onRetryTask(latest)),
          }
        : null;
    return (
      <>
        <div className="agent-card-top">
          <span
            className="agent-card-avatar"
            data-working={card.working || undefined}
            aria-hidden="true"
          >
            {hasProviderLogo(provider) ? (
              <ProviderMark provider={provider} label={providerLabel} />
            ) : (
              providerLabel.slice(0, 1).toUpperCase()
            )}
          </span>
          {renaming ? (
            <AgentRename
              title={conversation.title}
              onDone={(title) => finishRename(conversation, title)}
            />
          ) : (
            <strong className="agent-card-title">
              {pinnedChatIds.has(conversation.chatId) && card.column !== "archived" && (
                <Pin className="agent-group-icon" size={12} aria-label="Pinned" />
              )}
              {status.unread && <span className="agent-new-pill">New</span>}
              {conversation.title}
            </strong>
          )}
          {!renaming && agentMenu(conversation, status, card.column === "archived")}
        </div>
        <span className="agent-card-meta">
          {agentCardMeta(conversation, config, providerLabel)}
        </span>
        {conversation.origin && (
          <span className="agent-card-origin">
            <ChatOriginLink projectId={project.id} origin={conversation.origin} />
          </span>
        )}
        <div className="agent-card-foot">
          <span className="agent-card-state" data-state={status.state}>
            {agentCardState(
              status,
              sinceLabel(latest?.last_activity_at ?? conversation.updatedAt ?? null, now),
            )}
          </span>
          <EpisodeAuthor author={latest?.authorized_by ?? null} />
          {action && (
            <button className="button compact" type="button" onClick={action.run}>
              {action.label}
            </button>
          )}
        </div>
      </>
    );
  };

  if (boardColumns)
    return (
      <section className="agents-board-view" ref={workspace} aria-label="Agents board">
        <header className="agents-board-head">
          <h2>Agents</h2>
          <label className="agent-list-search">
            <Search size={14} aria-hidden="true" />
            <input
              type="search"
              aria-label="Search agents"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </label>
        </header>
        {archiveError && (
          <p className="agent-list-error" role="alert">
            {archiveError}
          </p>
        )}
        <AgentBoard
          columns={boardColumns}
          labels={BOARD_LABELS}
          renderCard={renderBoardCard}
          onOpen={openCard}
          onDrop={dropCard}
        />
        <BulletinPanel
          key={`${project.id}:${graphTarget.kind === "branch" ? graphTarget.branch_id : "main"}`}
          projectId={project.id}
          target={graphTarget}
          actorId={actorId}
          nodes={nodes}
          onOpenNode={onOpenNode}
        />
      </section>
    );

  return (
    <section
      className="chats-workspace"
      ref={workspace}
      style={{
        gridTemplateColumns: narrow
          ? undefined
          : listCollapsed
            ? `${CHAT_LIST_COLLAPSED_WIDTH}px 0px minmax(0, 1fr)`
            : `${listWidth.width}px ${CHAT_LIST_DIVIDER_WIDTH}px minmax(0, 1fr)`,
      }}
    >
      <aside
        className="conversation-list"
        aria-label="Project conversations"
        hidden={narrow ? !mobileListOpen && (selected !== null || showingOwnThread) : listCollapsed}
        id={listPanelId}
      >
        <div className="agent-list-tools">
          <div className="agent-list-top">
            <button
              aria-controls={listPanelId}
              aria-expanded
              aria-keyshortcuts="Meta+B"
              aria-label="Collapse conversation list"
              className="conversation-list-fold"
              onClick={() => setListCollapsed(true)}
              title="Collapse conversation list"
              type="button"
            >
              <PanelLeft size={16} />
            </button>
            <button
              aria-label="Show the agents board"
              className="conversation-list-fold"
              onClick={() => onBoardChange(true)}
              title="Show the agents board"
              type="button"
            >
              <Kanban size={16} />
            </button>
            <label className="agent-list-search">
              <Search size={14} aria-hidden="true" />
              <input
                type="search"
                aria-label="Search agents"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </label>
          </div>
          <div className="agent-list-filters" role="group" aria-label="Filter agents">
            {(archivedCount > 0 || showingArchived
              ? (["all", "working", "archived"] as const)
              : (["all", "working"] as const)
            ).map((value) => {
              const count =
                value === "archived"
                  ? archivedCount
                  : value === "all"
                    ? allCount
                    : activeGroups.working.length + (ownThreadLive ? 1 : 0) + liveBranches.length;
              return (
                <button
                  type="button"
                  key={value}
                  data-filter={value}
                  aria-pressed={filter === value}
                  onClick={() => setFilter(value)}
                >
                  {value === "all"
                    ? "All"
                    : value === "archived"
                      ? "Archived"
                      : GROUP_LABELS[value]}{" "}
                  <span>{count}</span>
                </button>
              );
            })}
          </div>
        </div>
        {archiveError && (
          <p className="agent-list-error" role="alert">
            {archiveError}
          </p>
        )}
        <div role="listbox" aria-label="Conversations">
          {ownThread && ownThreadListed && (
            <div className="agent-row thread-row your-thread-row">
              <button
                type="button"
                role="option"
                aria-selected={showingOwnThread}
                aria-current={showingOwnThread ? "page" : undefined}
                aria-label={`${ownThread.thread.agent_name}, your agent${ownThreadUnread ? ", unread" : ""}`}
                className={`${showingOwnThread ? "active" : ""}${ownThreadUnread ? " has-unread" : ""}`}
                onClick={() => {
                  onSelect(ownThread.thread.thread_id);
                  if (narrow) setMobileListOpen(false);
                }}
              >
                <span className="agent-row-body">
                  <span className="agent-row-title">{ownThread.thread.agent_name}</span>
                  {/* The state mark leads the meta line, where team rows show their provider. */}
                  <span className="agent-row-meta">
                    <ThreadStateIcon thread={ownThread.thread} unread={ownThreadUnread} />
                    You
                  </span>
                </span>
                <time className={threadIsLive(ownThread.thread) ? "live" : undefined}>
                  {threadTimeLabel(ownThread.thread, now)}
                </time>
              </button>
            </div>
          )}
          {listedBranches.map((branch) => {
            const shown = branch.thread_id === shownOwnThread?.thread_id;
            const unread = threadShowsUnread(branch, shownOwnThread?.thread_id ?? null);
            const summary = storedConversations.find((item) => item.chatId === branch.thread_id);
            const graphName = summary?.graphTarget?.kind === "branch" ? summary.graphTitle : null;
            const menuOpen = menuChatId === branch.thread_id;
            return (
              <div
                className={`agent-row thread-row your-thread-row is-branch${menuOpen ? " menu-open" : ""}`}
                key={branch.thread_id}
              >
                {renamingChatId === branch.thread_id ? (
                  <AgentRename
                    title={branch.agent_name}
                    onDone={(title) => void renameBranch(branch, title)}
                  />
                ) : (
                  <button
                    type="button"
                    role="option"
                    aria-selected={shown}
                    aria-current={shown ? "page" : undefined}
                    aria-label={`${branch.agent_name}, your agent${unread ? ", unread" : ""}`}
                    className={`${shown ? "active" : ""}${unread ? " has-unread" : ""}`}
                    onClick={() => {
                      onSelect(branch.thread_id);
                      if (narrow) setMobileListOpen(false);
                    }}
                  >
                    <span className="agent-row-body">
                      <span className="agent-row-title">{branch.agent_name}</span>
                      <span className="agent-row-meta">
                        <ThreadStateIcon thread={branch} unread={unread} />
                        {graphName ? (
                          <span className="graph-branch">
                            <GitBranch size={11} aria-hidden="true" />
                            {graphName}
                          </span>
                        ) : (
                          "You"
                        )}
                      </span>
                    </span>
                    <time className={threadIsLive(branch) ? "live" : undefined}>
                      {threadTimeLabel(branch, now)}
                    </time>
                  </button>
                )}
                {renamingChatId !== branch.thread_id && (
                  <AgentMenu
                    title={branch.agent_name}
                    open={menuOpen}
                    draft={false}
                    archived={branch.archived}
                    pinned={false}
                    working={threadIsLive(branch)}
                    onToggle={() => setMenuChatId(menuOpen ? null : branch.thread_id)}
                    onRemove={() => undefined}
                    onRename={() => {
                      setMenuChatId(null);
                      setRenamingChatId(branch.thread_id);
                    }}
                    onArchive={() => void archiveBranchRow(branch, !branch.archived)}
                  />
                )}
              </div>
            );
          })}
          {visibleGroups.map((group) =>
            groups[group].length === 0 ? null : (
              <div
                className="agent-group"
                role="group"
                aria-label={GROUP_LABELS[group]}
                data-group={group}
                key={group}
              >
                <div className="agent-group-heading" aria-hidden="true">
                  <span className="agent-group-label">
                    <AgentGroupIcon group={group} />
                    {GROUP_LABELS[group]}
                  </span>
                  <span>{groups[group].length}</span>
                </div>
                {groups[group].map(({ conversation, status }) => {
                  const selectedConversation = conversation.chatId === selected?.chatId;
                  const unread = status.unread;
                  const latest = status.latest;
                  const setup = agentSetup(conversation, latest);
                  const meta = agentMeta(status, conversation, setup.config);
                  const archived = archivedChatIds.has(conversation.chatId);
                  const menuOpen = menuChatId === conversation.chatId;
                  return (
                    <div
                      className={`agent-row${menuOpen ? " menu-open" : ""}`}
                      key={conversation.chatId}
                    >
                      {renamingChatId === conversation.chatId ? (
                        <AgentRename
                          title={conversation.title}
                          onDone={(title) => finishRename(conversation, title)}
                        />
                      ) : (
                        <button
                          type="button"
                          role="option"
                          aria-selected={selectedConversation}
                          aria-current={selectedConversation ? "page" : undefined}
                          aria-label={`${conversation.title}, ${conversation.kind === "project_chat" ? "project" : "node"} conversation${unread ? ", unread result" : ""}`}
                          className={`${selectedConversation ? "active" : ""}${unread ? " unread" : ""}`}
                          data-state={status.state}
                          title={conversation.title}
                          onClick={() => {
                            onSelect(conversation.chatId);
                            if (narrow) setMobileListOpen(false);
                          }}
                        >
                          <span className="agent-row-body">
                            <span className="agent-row-title">
                              {/* A pinned row sits outside its status group, so it carries the mark. */}
                              {group === "pinned" && <AgentGroupIcon group={status.group} />}
                              {unread && <span className="agent-new-pill">New</span>}
                              {conversation.title}
                            </span>
                            <span className="agent-row-meta">
                              {setup.config.provider ? (
                                <>
                                  <ProviderMark
                                    provider={setup.config.provider}
                                    label={setup.label}
                                  />
                                  {meta && ` · ${meta}`}
                                </>
                              ) : (
                                meta || "\u00a0"
                              )}
                            </span>
                          </span>
                          {status.group === "waiting" ? (
                            <WaitingMark
                              watchers={liveWatchers.get(conversation.chatId) ?? NO_WATCHERS}
                            />
                          ) : (
                            <time>
                              {status.state === "working"
                                ? "live"
                                : sinceLabel(
                                    latest?.last_activity_at ?? conversation.updatedAt ?? null,
                                    now,
                                  )}
                            </time>
                          )}
                        </button>
                      )}
                      {renamingChatId !== conversation.chatId &&
                        agentMenu(conversation, status, archived)}
                    </div>
                  );
                })}
              </div>
            ),
          )}
        </div>
      </aside>
      <div className="conversation-divider" hidden={listCollapsed}>
        <ResizeHandle
          label="Resize conversation list"
          controls={`${listPanelId} ${surfacePanelId}`}
          className="conversation-resize-handle"
          width={listWidth.width}
          minimum={widthBounds.minimum}
          maximum={widthBounds.maximum}
          widthAt={(clientX) => {
            const bounds = workspace.current?.getBoundingClientRect();
            return bounds ? clientX - bounds.left : null;
          }}
          onResize={listWidth.resize}
        />
      </div>
      <div className="conversation-surface" id={surfacePanelId}>
        {shownOwnThread && ownThread ? (
          <AgentChatView
            key={shownOwnThread.thread_id}
            thread={shownOwnThread}
            chatId={shownOwnThread.thread_id}
            presentation="workspace"
            actorId={actorId}
            project={project}
            revision={ownThread.revision}
            voice={ownThread.voice}
            onThreadChanged={ownThread.onThreadChanged}
            reloadThreads={ownThread.reload}
            nodes={sameGraphTarget(graphTarget, MAIN_GRAPH) ? nodes : NO_NODES}
            onOpenNode={onOpenNode}
            onArchive={(archived) => archiveBranch(shownOwnThread, archived)}
            leading={
              narrow ? (
                <button
                  aria-controls={listPanelId}
                  aria-expanded={mobileListOpen}
                  aria-label="Team agents"
                  className="icon-button"
                  onClick={() => setMobileListOpen(!mobileListOpen)}
                  type="button"
                >
                  <PanelLeft size={16} />
                </button>
              ) : (
                listCollapsed && (
                  <>
                    <button
                      aria-controls={listPanelId}
                      aria-expanded={false}
                      aria-keyshortcuts="Meta+B"
                      aria-label="Expand conversation list"
                      className="conversation-list-fold with-count"
                      onClick={() => setListCollapsed(false)}
                      title="Team agents"
                      type="button"
                    >
                      <PanelLeft size={16} />
                      <span className="team-count">{allCount}</span>
                    </button>
                    <button
                      aria-label="Show the agents board"
                      className="conversation-list-fold"
                      onClick={() => onBoardChange(true)}
                      title="Show the agents board"
                      type="button"
                    >
                      <Kanban size={16} />
                    </button>
                  </>
                )
              )
            }
          />
        ) : null}
        {!showingOwnThread && !narrow && listCollapsed && (
          <button
            aria-controls={listPanelId}
            aria-expanded={false}
            aria-keyshortcuts="Meta+B"
            aria-label="Expand conversation list"
            className="conversation-list-fold is-floating"
            onClick={() => setListCollapsed(false)}
            title="Expand conversation list"
            type="button"
          >
            <PanelLeft size={16} />
          </button>
        )}
        {showingOwnThread ? null : selected && selected.conversationKind === "auto_research" ? (
          <AgentChatView
            key={selected.chatId}
            project={project}
            actorId={actorId}
            graphTarget={selected.graphTarget ?? graphTarget}
            node={null}
            // From another graph, main's nodes would link the wrong version.
            nodes={selectedOffGraph ? NO_NODES : nodes}
            glossaryIndex={selectedOffGraph ? NO_GLOSSARY : glossaryIndex}
            header={conversationHeading}
            headerActions={headerActions}
            headerState={selectedStatus?.state}
            tasks={selectedOrchestratorTurns?.tasks ?? []}
            historyMessages={selectedOrchestratorTurns?.history}
            watchers={orchestratorWatchers}
            agentSetup={selected.agentSetup}
            chatId={selected.chatId}
            archived={selectedArchived}
            onRestore={() => void archive(selected.chatId, false)}
            presentation="workspace"
            // While the chain runs its turns are the orchestrator's; once it ends,
            // the card takes ordinary chat turns on the chain's branch.
            readOnly={!selectedChainEpisode || Boolean(selected.humanTurnRefusal)}
            questionEpisodeId={selectedChainEpisode?.episode_id}
            runEpisode={selectedChainEpisode}
            readOnlyNotice={
              selectedChainEpisode && selected.humanTurnRefusal && onSendOrchestratorMessage ? (
                <OrchestratorComposer
                  episode={selectedChainEpisode}
                  busyAction={episodeAction}
                  onSendMessage={onSendOrchestratorMessage}
                />
              ) : undefined
            }
            graphChangesDisabled={graphChangesDisabled}
            onStartTask={(kind, request, requestId) =>
              onStartTask(kind, request, requestId, selected.graphTarget ?? graphTarget)
            }
            onResumeTask={onResumeTask}
            onRetryTask={onRetryTask}
            composerRetry={composerRetry}
            onComposerRetryTaken={onComposerRetryTaken}
            onRefreshTask={onRefreshTask}
            onInspectTask={onInspectTask}
            onOpenInbox={onOpenInbox}
            onRepairGraphUpdate={onRepairGraphUpdate}
            onOpenNode={onOpenNode}
            onStopWatcher={onStopWatcher}
            onNewSession={() => undefined}
            onClose={() => undefined}
          />
        ) : selected && sameGraphTarget(selected.graphTarget ?? MAIN_GRAPH, graphTarget) ? (
          <AgentChatView
            key={selected.chatId}
            project={project}
            actorId={actorId}
            graphTarget={graphTarget}
            node={selected.nodeId ? (nodes[selected.nodeId] ?? null) : null}
            nodes={nodes}
            glossaryIndex={glossaryIndex}
            conversationTitle={selected.kind === "node_chat" ? selected.title : undefined}
            header={conversationHeading}
            headerActions={headerActions}
            headerState={selectedStatus?.state}
            tasks={tasks}
            watchers={watchers}
            historyMessages={chatTranscripts.get(selected.chatId)?.messages}
            origin={selected.origin}
            agentSetup={selected.agentSetup}
            chatId={selected.chatId}
            archived={selectedArchived}
            onRestore={() => void archive(selected.chatId, false)}
            presentation="workspace"
            readOnly={Boolean(selected.humanTurnRefusal)}
            allowArtifactComments={selected.conversationKind === "auto_research_child"}
            readOnlyNotice={
              selected.humanTurnRefusal ? (
                <div className="chat-composer" role="status">
                  <p>{selected.humanTurnRefusal.detail}</p>
                  {orchestratorCanUnlock(selected.humanTurnRefusal) && (
                    <a className="button compact" href={orchestratorHref}>
                      Message orchestrator
                    </a>
                  )}
                </div>
              ) : undefined
            }
            graphChangesDisabled={graphChangesDisabled}
            onStartTask={onStartTask}
            onResumeTask={onResumeTask}
            onRetryTask={onRetryTask}
            composerRetry={composerRetry}
            onComposerRetryTaken={onComposerRetryTaken}
            onRefreshTask={onRefreshTask}
            onInspectTask={onInspectTask}
            onOpenInbox={onOpenInbox}
            onRepairGraphUpdate={onRepairGraphUpdate}
            onOpenNode={onOpenNode}
            onStopWatcher={onStopWatcher}
            onNewSession={() => onNewSession(selected)}
            onClose={() => undefined}
          />
        ) : null}
      </div>
    </section>
  );
}
