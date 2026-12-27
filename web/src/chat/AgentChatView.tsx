import { useAgentUpcoming } from "../agents/useAgentUpcoming";
import {
  queueThreadTurn,
  removeQueuedTurn,
  sendWaitingMail,
  setThreadArchived,
  threadPath,
} from "../agents/agentThreadsApi";
import {
  AgentWindowTranscript,
  InlineTaskProgress,
  questionsInWindow,
  TurnProgress,
} from "../agentWindow/AgentWindowTranscript";
import {
  isRecoveringTask,
  useAgentWindowLines,
  type PendingAgentWindowTurn,
  type PendingSteer,
} from "../agentWindow/useAgentWindowLines";
import { useAgentWindowArtifacts } from "../agentWindow/useAgentWindowArtifacts";
import { AgentWindowLines } from "../agentWindow/AgentWindowLines";
import { useRequestedTurn } from "../agentWindow/useAgentWindowScroll";
import type { AgentWindowScroll } from "../agentWindow/useAgentWindowScroll";
import { projectAgentWindowEndpoints } from "../agentWindow/agentWindowEndpoints";
import { ProviderSwitchHint } from "./ProviderSwitchHint";
import { ChatOriginLink } from "./ChatOriginLink";
import { OpenCardsPill } from "./OpenCardsPill";
import { PendingChangeLine } from "./PendingChangeLine";
import { ChatComposer, ComposerField } from "./ChatComposer";
import { AgentPane, useAgentPaneLayout, useChatArtifacts } from "./AgentPane";
import { ChatHeaderMenu, type ChatHeaderAction } from "./ChatHeaderMenu";
import { LimitTaskRow } from "../agents/LimitTaskRow";
import { TaskActionButton } from "../agents/taskActions";
import { LimitResumeToggle } from "./LimitResumeToggle";
import { AgentHeader, AgentPickRow } from "./AgentHeader";
import type { ChatAgentSetup, ChatOrigin, Episode } from "../core/types";
import {
  graphTargetKey,
  hashWithTurn,
  MAIN_GRAPH,
  projectViewHash,
  sameGraphTarget,
} from "../core/graphTarget";
import { TerminalButton } from "../terminals/TerminalButton";
import { useSidePane, type SidePaneKind } from "./useSidePane";
import { useCommentThreadRequest } from "../comments/commentThreadRequest";
import { EpisodePlanDraftProvider, nodeLink } from "../agents/EpisodePlanCard";
import { CardReveal, type CardReveals } from "./CardReveal";
import { isPlanCardQuestion, planCardAction, planGraphTarget } from "../agents/experimentPlanModel";
import { TaskCard, TaskCardRow } from "../agents/TaskCard";
import {
  agentPaneContent,
  agentPaneCount,
  cardAwaitsRun,
  cardRun,
  runCard,
  taskCardView,
} from "../agents/taskCardModel";
import { flyToPane } from "./paneFlight";
import {
  AgentCardsUnavailable,
  askedChatCard,
  ChatCardView,
  proposalChatCard,
  relayedChatCards,
} from "../agents/ApprovalCardStack";
import type { ChatCard } from "../agents/ApprovalCardStack";
import { proposalCardKey, useAgentCards } from "../agents/useAgentCards";
import { AskedApprovalCard, ProposalPaneRow } from "../agents/ApprovalCard";
import { useComposerAttachments } from "./composerAttachments";
import { referenceDraftKey } from "../core/projectReferences";
import { QuestionCard } from "./QuestionCard";
import { EpisodeNotice } from "./EpisodeNotice";
import { useQuestions } from "./useQuestions";
import { ExternalJobRow } from "../experiments/ExternalJobRow";
import { WatcherCheckIns } from "../experiments/WatcherCheckIns";
import {
  CalendarClock,
  CloudOff,
  GitPullRequestArrow,
  ListPlus,
  LoaderCircle,
  Mic,
  MicOff,
  CodeXml,
  PanelRight,
  RadioTower,
  RotateCcw,
  Send,
  Square,
  X,
  Zap,
} from "lucide-react";
import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
  type RefObject,
} from "react";
import {
  api,
  ApiError,
  branchChat,
  loadServiceConnections,
  loadConnectionModels,
  setChatTitle,
  transcribeAudio,
} from "../core/api";
import {
  type TaskTranscriptLine,
  isActiveTask,
  pausedTaskText,
  resolvedChatSessionId,
  relatedChatTasks,
  resumablePausedChatTask,
} from "../agents/agentTasks";
import { agentThreadHash, handoffReport, localClock } from "../agents/agentThreadModel";
import { useAgentThread } from "../agents/useAgentThread";
import { AgentThreadWelcome } from "../agents/AgentThreadWelcome";
import {
  FreshSessionMarker,
  HandoffResult,
  RunChip,
  SchedulesPopover,
  ThreadQueue,
  WaitingSendNote,
  type QueuedMessage,
} from "./agentViewPieces";
import { AgentRename } from "./AgentRename";
import type { VoiceAgent } from "../voice/useVoiceAgent";
import {
  chatDraftStorageKey,
  chatIdForTask,
  latestPersistedChatConfig,
  originRunConfig,
  providerSwitchStartsFreshSession,
  retryRefillsComposer,
  startConversationTurn,
  type ConversationTurnSubmission,
  type StartConversationTask,
} from "./chatWorkspace";
import { Banner } from "../ui/Banner";
import { arrowScrollsTranscript, returnSends } from "../ui/composerKeys";
import { replaceTextSpan } from "./chatInput";
import { useReplyComments } from "./ReplyComments";
import { sentCommentsAtSend } from "./ArtifactCommentQuotes";
import {
  chatDockScope,
  type DockedThread,
  dockedThread,
  useCommentDock,
} from "../comments/react/CommentDock";
import { sendKeys } from "../comments/react/threadModel";
import { useInlineArtifactComments } from "./inlineArtifactComments";
import type { DockThreads } from "../comments/react/useComments";
import { createScopedCommentsClient, type CommentScope } from "../comments/api.ts";
import { createComposerDraft, useComposerDraft, type ComposerDraft } from "./composerDraft";
import { compactOffer, compactionUnsent, type CompactOffer } from "./compactOffer";
import { CompactOfferDialog } from "./CompactOfferDialog";
import {
  chooseRecordingFormat,
  liveDictationSpan,
  serviceConnectionFailure,
  type DictationSpan,
} from "../voice/dictation";
import { errorMessage } from "../core/errors";
import type { GlossaryIndex } from "../graph/glossary";
import { claimMicrophone, type MicrophoneClaim } from "../voice/microphone";
import {
  createQuietMeter,
  joinDictatedText,
  addKeptSpeech,
  keptSpeech,
  keptSpeechNeedsService,
  NetworkDictationSession,
  resolveKeptPieces,
  setKeptSpeech,
  useKeptSpeech,
  type KeptPiece,
  type KeptSpeech,
} from "../voice/networkDictation";
import {
  graphConditionLabel,
  isExternalWatcherRecord,
  visibleChatWatchers,
  watcherLastObservedAt,
} from "../experiments/runProjection";
import {
  type DictationResultEvent,
  type DictationStateEvent,
  isDesktopRuntime,
  listenDesktopEvent,
  startDesktopDictation,
  stopDesktopDictation,
} from "../core/desktopRuntime";
import type {
  AgentExecutionProfile,
  AgentQuestion,
  AgentRunConfig,
  AgentTask,
  AgentThread,
  ChatMessage,
  SteerRequest,
  GraphNode,
  GraphTargetRef,
  GraphUpdateRecovery,
  ProjectSnapshot,
  ServiceConnection,
  WatcherRecord,
  WorktreeIntegrationOption,
} from "../core/types";
import { launchProviderReady, profileRunConfig } from "../core/AgentConfigControls";
import { FastToggle, runnableConfig } from "./fastToggle";
import { useSkillPicker } from "../core/SkillPicker";
import { EMPTY_SKILL_SELECTION, skillInvocationFields } from "../core/skillPickerModel";
import { AgentStatusStrip } from "./AgentStatusStrip";
import { BrowserToggle, ChatBrowserControl } from "../core/BrowserControls";
import { WorktreeChooser, WorktreeControls, useConversationWorktree } from "./WorktreeControls";
import { worktreeRepositoryChoices } from "./worktreeRepositories";

interface Props {
  /** A shared chat's project; a member thread's own project when the host has it loaded. */
  project?: ProjectSnapshot | null;
  /** The signed-in member whose persisted drafts this chat restores and saves. */
  actorId: string | null;
  graphTarget?: GraphTargetRef;
  node?: GraphNode | null;
  nodes?: Readonly<Record<string, GraphNode>>;
  glossaryIndex?: GlossaryIndex;
  conversationTitle?: string;
  /** Workspace title and status; shares one row with the chat controls. */
  header?: ReactNode;
  /** Chat actions the host adds to the header menu, before New session. */
  headerActions?: readonly ChatHeaderAction[];
  headerState?: string;
  tasks?: AgentTask[];
  watchers?: WatcherRecord[];
  historyMessages?: ChatMessage[];
  origin?: ChatOrigin | null;
  /** The chat summary's newest turn, which the loaded history may not reach yet. */
  agentSetup?: ChatAgentSetup | null;
  chatId: string;
  presentation?: "floating" | "workspace";
  fixedConversation?: boolean;
  readOnly?: boolean;
  /** A surface whose files have their own editor beside it. */
  withoutCode?: boolean;
  archived?: boolean;
  onRestore?: () => void;
  readOnlyNotice?: ReactNode;
  /** Questions belong to this episode rather than the chat, as an orchestrator's do. */
  questionEpisodeId?: string;
  /** The run this chat's agent works in, when the host holds it, as an orchestrator's chain. */
  runEpisode?: Episode | null;
  allowArtifactComments?: boolean;
  reviewPending?: boolean;
  graphChangesDisabled?: boolean;
  onStartTask?: StartConversationTask;
  onInspectTask?: (taskId: string) => void;
  onOpenInbox?: () => void;
  onRepairGraphUpdate?: (taskId: string, action?: GraphUpdateRecovery) => Promise<void>;
  onOpenNode?: (nodeId: string) => void;
  onStopWatcher?: (watcherId: string) => void;
  onNewSession?: () => void;
  onClose?: () => void;
  onResumeTask?: (task: AgentTask) => void;
  onRetryTask?: (task: AgentTask) => void;
  onRefreshTask?: (taskId: string) => Promise<AgentTask>;
  composerRetry?: AgentTask | null;
  onComposerRetryTaken?: () => void;
  /** The Settings profile a turn starts from; a chat's own surface by default. */
  profileName?: AgentExecutionProfile;
  /** What follows a turn's last line, such as a Paper turn's changed files. */
  turnTrail?: (taskId: string) => ReactNode;
  /** Set to this composer's thread sender, which the host's own comment threads ride. */
  threadSender?: RefObject<DockThreads | null>;
  /** Set to a sender that sends text as if typed here; a typed draft returns after it. */
  messageSender?: RefObject<((text: string) => Promise<boolean>) | null>;
  /** A member's own agent thread, which loads its own transcript and turns. */
  thread?: AgentThread | null;
  /** The member's threads, which name the agent a handoff came from. */
  threads?: readonly AgentThread[];
  /** The member's agent-thread watermark; a change reloads the thread. */
  revision?: string | null;
  onThreadChanged?: (thread: AgentThread) => void;
  /** The rail's fold or the phone's back control, at the header's start. */
  leading?: ReactNode;
  /** Controls the host adds before the header's own. */
  headerTools?: ReactNode;
  /** The space voice agent; it takes the mic in place of dictation. */
  voice?: VoiceAgent | null;
  /** Reloads the member's thread list, so a new branch is listed before it opens. */
  reloadThreads?: () => Promise<unknown>;
  /** Archives or restores this branch thread; the host's list owns where the view goes. */
  onArchive?: (archived: boolean) => Promise<void>;
}

export { pendingTurnShownByHistory } from "../agentWindow/useAgentWindowLines";

/** How a Send goes out: always as a new turn, or with the compaction offer answered. */
interface SendVia {
  newTurn?: boolean;
  compactFirst?: boolean;
}

/** A Send waiting for its docked comments to save; `saved` is set once they settle. */
interface HeldSend {
  queueing: boolean;
  via: SendVia;
  saved?: boolean;
}

/** Comment threads a Send carries: their ids, the send key, and what their chips show. */
interface CommentSend {
  ids: readonly string[];
  key: string;
  items: readonly DockedThread[];
}

interface PendingChatTurn extends PendingAgentWindowTurn {
  /** The start's Idempotency-Key, kept across a Resend. */
  requestId: string;
  /** The composer text it was sent from, which a failed send puts back. */
  draft: string;
  submission: ConversationTurnSubmission;
  submittedOverride: { chatId: string; config: AgentRunConfig } | null;
  /** Waits in the thread's queue instead of starting; it never shows as a transcript line. */
  queue?: true;
  /** The queued request's content, which a retry after a refusal sends under the same key. */
  queued?: string;
  held?: true;
  /** Admitted; its line stays until the transcript shows the turn's own line. */
  sent?: true;
}

type WaitingSend = PendingAgentWindowTurn & { queueId: string };

const waitingSends = new Map<string, WaitingSend>();

interface HeldMessage {
  id: string;
  draft: string;
  timestamp: string;
  submitted?: true;
}

/** What a Send addresses: the exact running attempt it steers, a new turn with
 *  its launch settings, or nothing while an unsteerable turn runs. */
function sendTarget(task: AgentTask | undefined, launch: string, active: boolean): string {
  if (task) return `steer:${task.operation_id}:${task.attempt}:${task.steer_turn_id}`;
  return active ? "busy" : `new:${launch}`;
}

/** A network dictation session; `session` is null until the microphone opens. */
interface NetworkDictation {
  sessionId: string;
  session: NetworkDictationSession | null;
  /** Where a detached session's kept speech continues, while the draft is unchanged. */
  resume?: { draft: string; at: number } | null;
}

const EMPTY_WATCHERS: WatcherRecord[] = [];
/** A turn whose start failed after its view closed, kept for that view's Resend. */
const unsentTurns = new Map<string, PendingChatTurn>();
const STEER_HOLD_MS = 30_000;
const STARTED_SEND_GRACE_MS = 60_000;
const openPaneChatIds = new Set<string>();
/** Each chat's drawn cards, so reopening it never plays a card's arrival again. */
const chatCardReveals = new Map<string, CardReveals>();
const EMPTY_HISTORY: ChatMessage[] = [];
const transcriptLoads = new WeakMap<readonly ChatMessage[], number>();
let transcriptLoadCount = 0;

/** Numbers each accepted transcript read, so a read that changes no line still moves the strip. */
function transcriptLoad(messages: readonly ChatMessage[]): number {
  const known = transcriptLoads.get(messages);
  if (known !== undefined) return known;
  transcriptLoadCount += 1;
  transcriptLoads.set(messages, transcriptLoadCount);
  return transcriptLoadCount;
}
const NO_HEADER_ACTIONS: readonly ChatHeaderAction[] = [];

// macOS dictation stops at 55 s, counting down the last 10; network dictation
// has no limit (see networkDictation.ts).
const DICTATION_SEGMENT_MS = 55_000;
const DICTATION_COUNTDOWN_MS = 10_000;
const SYSTEM_DICTATION_ELSEWHERE =
  "Your dictation service is macOS, which works only in the desktop app. Choose a connection in Space settings, under Dictation and voice.";

// One empty map, so a chat without graph nodes keeps its answers' parse memoized.
const NO_NODES: Readonly<Record<string, GraphNode>> = {};

const NO_TASKS: AgentTask[] = [];
const Terminals = lazy(() =>
  import("../terminals/Terminals").then((module) => ({ default: module.Terminals })),
);
const CodePane = lazy(() =>
  import("../code/CodePane").then((module) => ({ default: module.CodePane })),
);
const BLANK_CONFIG: AgentRunConfig = {
  provider: "",
  model: "",
  reasoning: "",
  fast: false,
  run_on: "",
};

export function AgentChatView({
  project: requestedProject = null,
  actorId,
  graphTarget = MAIN_GRAPH,
  node,
  nodes = NO_NODES,
  glossaryIndex,
  conversationTitle,
  header,
  headerActions = NO_HEADER_ACTIONS,
  headerState,
  tasks = NO_TASKS,
  watchers: hostWatchers = EMPTY_WATCHERS,
  historyMessages = EMPTY_HISTORY,
  origin,
  agentSetup,
  chatId,
  presentation = "floating",
  fixedConversation = false,
  readOnly: requestedReadOnly = false,
  withoutCode = false,
  archived = false,
  onRestore,
  allowArtifactComments: requestedArtifactComments = false,
  readOnlyNotice,
  questionEpisodeId,
  runEpisode,
  reviewPending = false,
  graphChangesDisabled = false,
  onStartTask,
  onInspectTask,
  onOpenInbox,
  onRepairGraphUpdate,
  onOpenNode,
  onStopWatcher: hostStopWatcher,
  onNewSession,
  onClose,
  onResumeTask: hostResumeTask,
  onRetryTask: hostRetryTask,
  onRefreshTask: hostRefreshTask,
  composerRetry = null,
  onComposerRetryTaken,
  turnTrail,
  threadSender,
  messageSender,
  profileName,
  thread = null,
  threads,
  revision = null,
  onThreadChanged,
  leading,
  headerTools,
  voice = null,
  reloadThreads,
  onArchive,
}: Props) {
  const chatLinesRef = useRef<HTMLDivElement | null>(null);
  const scroll = useRef<AgentWindowScroll>(null);
  const feed = useAgentThread({
    thread,
    threads,
    project: requestedProject,
    actorId,
    revision,
    onThreadChanged,
    linesRef: chatLinesRef,
  });
  const requestedTurn = useRequestedTurn();
  const commentRequest = useCommentThreadRequest();
  const revealTarget =
    requestedTurn ?? (commentRequest?.targetKind === "reply" ? commentRequest.targetId : null);
  const revealTried = useRef(new Set<string>());
  const loadOlder = feed?.loadOlder;
  const revealUnread = Boolean(
    revealTarget &&
    feed?.older &&
    feed.messages &&
    !feed.messages.some((line) => revealTarget === line.operation_id),
  );
  useEffect(() => {
    if (!revealUnread || !revealTarget || !loadOlder || revealTried.current.has(revealTarget))
      return;
    revealTried.current.add(revealTarget);
    void loadOlder(revealTarget).then((read) => {
      if (!read) revealTried.current.delete(revealTarget);
    });
  }, [revealUnread, revealTarget, loadOlder, feed?.messages]);
  const project = feed ? feed.project : requestedProject;
  const isArchived = archived || Boolean(feed?.thread.archived);
  const readOnly = isArchived || requestedReadOnly;
  const allowArtifactComments = !isArchived && requestedArtifactComments;
  const surface = node ? "node_chat" : "project_chat";
  const [admitted, setAdmitted] = useState<{ chatId: string; task: AgentTask } | null>(null);
  const relatedTasks = useMemo(() => {
    const listed = feed?.tasks ?? relatedChatTasks(tasks, surface, node?.id, chatId);
    return admitted?.chatId === chatId &&
      !listed.some((task) => task.operation_id === admitted.task.operation_id)
      ? [...listed, admitted.task]
      : listed;
  }, [feed?.tasks, chatId, node?.id, surface, tasks, admitted]);
  const newestTask = relatedTasks.at(-1);
  const newestTurnState = newestTask ? `${newestTask.operation_id}:${newestTask.status}` : "";
  const upcoming = useAgentUpcoming(
    !feed && (relatedTasks.length > 0 || historyMessages?.length) ? chatId : null,
    `${transcriptLoad(historyMessages)}:${revision ?? newestTurnState}`,
  );
  const projectId = project?.id ?? null;
  const chatEndpoints = useMemo(
    () => (projectId ? projectAgentWindowEndpoints(projectId, chatId) : null),
    [projectId, chatId],
  );
  const endpoints = feed?.endpoints ?? chatEndpoints!;
  const hasTurns = Boolean(feed) || relatedTasks.length > 0 || Boolean(historyMessages?.length);
  const { artifacts: chatArtifacts, refresh: refreshChatArtifacts } = useChatArtifacts(
    hasTurns ? (feed?.thread.thread_id ?? chatId) : null,
    projectId,
    revision ?? relatedTasks.at(-1)?.updated_at ?? null,
  );
  const [paneWanted, setPaneOpenState] = useState(() => openPaneChatIds.has(chatId));
  const setPaneOpen = (open: boolean) => {
    if (open) side.setOpen(null);
    if (open) openPaneChatIds.add(chatId);
    else openPaneChatIds.delete(chatId);
    setPaneOpenState(open);
  };
  const paneButtonRef = useRef<HTMLButtonElement>(null);
  const questionApiBase = endpoints.questionsApiBase;
  const chatQuestions = useQuestions(
    questionApiBase ?? "",
    questionEpisodeId ? "episode" : "chat",
    feed ? undefined : (questionEpisodeId ?? chatId),
  );
  const feedQuestions = feed?.questions;
  const firstLine = feed?.messages?.[0];
  const feedOlder = feed?.older ?? false;
  const windowQuestions = useMemo(
    () => feedQuestions && questionsInWindow(feedQuestions, firstLine, feedOlder),
    [feedQuestions, firstLine, feedOlder],
  );
  const questionState = feed
    ? {
        questions: windowQuestions ?? feed.questions,
        error: null,
        refresh: () => feed.refresh(),
      }
    : chatQuestions;
  const [pendingSteers, setPendingSteers] = useState<readonly PendingSteer[]>([]);
  const [steeringMessages, setSteeringMessages] = useState<{
    chatId: string;
    messages: ChatMessage[];
  }>({ chatId, messages: [] });
  useEffect(() => {
    setSteeringMessages({ chatId, messages: [] });
    setPendingSteers([]);
  }, [chatId]);
  const loadedMessages = feed ? (feed.messages ?? EMPTY_HISTORY) : historyMessages;
  const displayedMessages = useMemo(() => {
    const messages = new Map(loadedMessages.map((message) => [message.message_id, message]));
    if (steeringMessages.chatId === chatId) {
      steeringMessages.messages.forEach((message) => {
        const loaded = messages.get(message.message_id);
        messages.set(
          message.message_id,
          loaded ? { ...loaded, steering: message.steering ?? loaded.steering } : message,
        );
      });
    }
    return [...messages.values()];
  }, [chatId, loadedMessages, steeringMessages]);
  const [pendingTurn, setPendingTurn] = useState<PendingChatTurn | null>(
    () => unsentTurns.get(endpoints.scopeKey) ?? null,
  );
  const [heldStart, setHeldStart] = useState<{
    chatId: string;
    turn: PendingAgentWindowTurn;
  } | null>(null);
  const feedStart = feed?.startingTurn ?? null;
  if (feedStart && heldStart?.turn !== feedStart) setHeldStart({ chatId, turn: feedStart });
  const startRequeued =
    heldStart !== null &&
    !feedStart &&
    Boolean(
      feed?.queue?.some(
        (item) => item.kind === "message" && `queued:${item.queue_id}` === heldStart.turn.clientId,
      ),
    );
  if (startRequeued) setHeldStart(null);
  const startingTurn =
    pendingTurn || heldStart?.chatId !== chatId ? null : (feedStart ?? heldStart.turn);
  const [waitingSend, setWaitingSendState] = useState<WaitingSend | null>(
    () => waitingSends.get(endpoints.scopeKey) ?? null,
  );
  const setWaitingSend = (next: WaitingSend | null) => {
    if (next) waitingSends.set(endpoints.scopeKey, next);
    else waitingSends.delete(endpoints.scopeKey);
    setWaitingSendState(next);
  };
  const shownPending = pendingTurn ?? waitingSend ?? startingTurn;
  const { transcript, statusTasks, compactionByLine, continuedTaskIds, latestGraphReceiptLineIds } =
    useAgentWindowLines({
      messages: displayedMessages,
      tasks: relatedTasks,
      pendingTurn: shownPending,
      pendingSteers,
      parents: feed?.parents,
    });
  const pendingShown =
    shownPending !== null &&
    transcript.some((line) => line.lineId === `pending:${shownPending.clientId}`);
  useEffect(() => {
    if (!shownPending || pendingShown) return;
    if (shownPending === startingTurn) setHeldStart(null);
    else if (shownPending === waitingSend) setWaitingSend(null);
    else if (pendingTurn?.sent) setPendingTurn(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the setter only names this window
  }, [shownPending, pendingShown, startingTurn, pendingTurn, waitingSend]);
  const shownLines = useMemo(() => transcript.filter((line) => !line.running), [transcript]);
  const liveLine = transcript.find((line) => line.running);
  const watcherTrigger = (line: TaskTranscriptLine) =>
    line.trigger !== "watcher" || handoffReport(line) ? null : (
      <span className="chat-turn-trigger watcher">Watcher</span>
    );
  const profile = project?.agent_profiles[profileName ?? surface] ?? null;
  const derivedConfig = useMemo(
    () =>
      feed
        ? (feed.config ?? BLANK_CONFIG)
        : latestPersistedChatConfig(
            historyMessages,
            relatedTasks,
            originRunConfig(
              origin,
              profile ? profileRunConfig(profile, project!.run_on) : BLANK_CONFIG,
            ),
            agentSetup,
          ),
    [feed, agentSetup, historyMessages, origin, profile, project, relatedTasks],
  );
  const configSource = feed ? (feed.picker?.source ?? null) : project;
  const [configOverride, setConfigOverride] = useState<{
    chatId: string;
    config: AgentRunConfig;
  } | null>(null);
  const shownOrigin = origin ?? feed?.origin ?? null;
  const pendingFork = Boolean(
    shownOrigin?.pending &&
    !relatedTasks.some((task) => task.native_session_id) &&
    !historyMessages.some((message) => message.native_session_id),
  );
  const picked = useMemo(
    () =>
      configOverride?.chatId === chatId
        ? { ...configOverride.config, run_on: derivedConfig.run_on }
        : derivedConfig,
    [chatId, configOverride, derivedConfig],
  );
  const effectiveModel =
    profile && picked.provider === profile.provider ? profile.effective_model : "";
  const config = useMemo(
    () => runnableConfig(configSource, picked, effectiveModel),
    [configSource, picked, effectiveModel],
  );
  const worktreeRepositories = project ? worktreeRepositoryChoices(project, config.run_on) : [];
  const [worktreeRepositoryPick, setWorktreeRepositoryPick] = useState<{
    chatId: string;
    alias: string;
  } | null>(null);
  const worktreeRepository =
    worktreeRepositoryPick?.chatId === chatId &&
    worktreeRepositories.includes(worktreeRepositoryPick.alias)
      ? worktreeRepositoryPick.alias
      : (worktreeRepositories[0] ?? null);
  const worktree = useConversationWorktree(
    project?.id ?? "",
    chatId,
    node ? "node" : "project",
    node?.id ?? null,
    config.run_on,
    worktreeRepository ? [worktreeRepository] : [],
    newestTurnState,
    Boolean(project && config.run_on && feed?.messages !== null) && !readOnly,
    graphTarget,
  );
  const draftKey = feed ? feed.draftKey : chatDraftStorageKey(actorId, project!.id, chatId);
  const [draft] = useState(() => createComposerDraft(readStorage(draftKey) ?? ""));
  const [submitting, setSubmitting] = useState(false);
  const [submitNotice, setSubmitNotice] = useState<{ text: string; passing?: true } | null>(null);
  const setSubmitError = useCallback(
    (text: string | null) => setSubmitNotice(text === null ? null : { text }),
    [],
  );
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const canSendThreads = !readOnly || allowArtifactComments;
  const commentDock = useCommentDock(chatDockScope(project?.id ?? "space", chatId));
  const [sendingCommentIds, setSendingCommentIds] = useState<ReadonlySet<string>>(() => new Set());
  const shownDock = useMemo(
    () =>
      sendingCommentIds.size
        ? {
            ...commentDock,
            items: commentDock.items.filter((item) => !sendingCommentIds.has(item.thread_id)),
          }
        : commentDock,
    [commentDock, sendingCommentIds],
  );
  const dockKeys = useRef(sendKeys());
  const [heldSend, setHeldSend] = useState<HeldSend | null>(null);
  const [supersedes, setSupersedes] = useState<{ chatId: string; operationId: string } | null>(
    null,
  );
  const supersededId = supersedes?.chatId === chatId ? supersedes.operationId : null;
  const optionCount = Number(worktree.chosen);
  const referencesKey = feed
    ? feed.referencesKey
    : referenceDraftKey(actorId, project!.id, project!.graph_target ?? MAIN_GRAPH, chatId);
  const composer = useComposerAttachments({
    project,
    attachmentsUrl: endpoints.attachmentsUrl,
    scopeId: chatId,
    referencesKey,
    input: textareaRef,
    message: {
      get: () => draft.get(),
      set: (next) => {
        if (dictating) stopDictation(true);
        updateMessage(next);
      },
    },
    filesDisabled: readOnly,
    referencesDisabled: submitting,
    onError: setSubmitError,
  });
  const [dictationState, setDictationState] = useState<
    "idle" | "starting" | "preparing" | "recording" | "stopping" | "transcribing" | "error"
  >("idle");
  const [dictationError, setDictationError] = useState<string | null>(null);
  const [dictationEngine, setDictationEngine] = useState<DictationStateEvent["engine"] | null>(
    null,
  );
  const [dictationService, setDictationService] = useState<string | null>(null);
  const [dictationUnavailable, setDictationUnavailable] = useState<string | null>(null);
  const [dictationNote, setDictationNote] = useState<string | null>(null);
  const [dictationStartedAt, setDictationStartedAt] = useState<number | null>(null);
  const [dictationPiecesBusy, setDictationPiecesBusy] = useState(0);
  const [discardPrompt, setDiscardPrompt] = useState<"dictate" | "send" | null>(null);
  const [compactAsk, setCompactAsk] = useState<CompactOffer | null>(null);
  const [dictationDeadline, setDictationDeadline] = useState<number | null>(null);
  const [dictationClock, setDictationClock] = useState(() => Date.now());
  const [sendAfterDictation, setSendAfterDictation] = useState<{
    target: string;
  } | null>(null);
  const [stop, setStop] = useState<{
    scope: string;
    operationId: string;
    attempt: number;
    sends: boolean;
    message: string;
    sessionId: string | null;
    result?: true | Error;
  } | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [renamedTitle, setRenamedTitle] = useState<string | null>(null);
  const dockRef = useRef<HTMLDivElement>(null);
  const sideProjectId = feed?.thread.project_id ?? projectId;
  const side = useSidePane({
    projectId: sideProjectId,
    chatId,
    dock: dockRef,
    enabled: presentation === "workspace" && !withoutCode,
  });
  const toggleSide = (kind: SidePaneKind) => {
    if (side.open !== kind) setPaneOpen(false);
    side.setOpen(side.open === kind ? null : kind);
  };
  const paneOpen = paneWanted && !side.open;
  const paneLayout = useAgentPaneLayout(dockRef, paneOpen);
  const dictationSpanRef = useRef<DictationSpan | null>(null);
  const dictationTimerRef = useRef<number | null>(null);
  const microphoneRef = useRef<{ sessionId: string; claim: MicrophoneClaim } | null>(null);
  const networkDictationRef = useRef<NetworkDictation | null>(null);
  const [repairingTaskId, setRepairingTaskId] = useState<string | null>(null);
  const [repairErrors, setRepairErrors] = useState<Map<string, string>>(() => new Map());
  const [watchersOpen, setWatchersOpen] = useState(false);
  const [queueFailure, setQueueFailure] = useState<{
    requestId: string;
    request: string;
    reason: string;
  } | null>(null);
  const skills = useSkillPicker({
    source: feed ? feed.skillSource : project,
    target: config,
    message: draft,
    input: textareaRef,
    onComplete: () => setSubmitError(null),
  });
  const desktop = useMemo(() => isDesktopRuntime(), []);
  const cards = useAgentCards(
    feed ? feed.cardSource : questionEpisodeId ? null : { projectId: project!.id, chatId },
    feed ? revision : null,
  );
  const [cardReveals] = useState<CardReveals>(() => {
    const known = chatCardReveals.get(endpoints.scopeKey) ?? { armed: false, seen: new Set() };
    chatCardReveals.set(endpoints.scopeKey, known);
    return known;
  });
  const cardsShown =
    !cards.unread && (feed ? feed.messages !== null : !questionApiBase || chatQuestions.loaded);
  useEffect(() => {
    if (cardsShown) cardReveals.armed = true;
  }, [cardsShown, cardReveals]);
  const cardsChanged = async () => {
    await Promise.all([cards.refetch(), questionState.refresh()]);
  };
  /** An own question answered to continue shows its follow-up turn starting until a turn appears. */
  const [followUp, setFollowUp] = useState<{
    chatId: string;
    known: ReadonlySet<string>;
  } | null>(null);
  const followUpStarted =
    followUp !== null &&
    (followUp.chatId !== chatId ||
      relatedTasks.some((task) => !followUp.known.has(task.operation_id)));
  useEffect(() => {
    if (followUpStarted) setFollowUp(null);
  }, [followUpStarted]);
  const awaitingFollowUp = followUp !== null && !followUpStarted;
  const newestAttempt = relatedTasks.at(-1);
  const recoveringTask = newestAttempt && isRecoveringTask(newestAttempt) ? newestAttempt : null;
  const relatedActive =
    relatedTasks.some(isActiveTask) || awaitingFollowUp || recoveringTask !== null;
  const continuesChat = (question: AgentQuestion) =>
    !readOnly &&
    !questionEpisodeId &&
    question.owner_kind === "chat" &&
    question.state === "parked" &&
    !relatedActive;
  const ownQuestionIds = new Set(questionState.questions.map((question) => question.question_id));
  const relayedPlans = cards.plans.filter(
    (question) => !ownQuestionIds.has(question.question_id) && question.owner_id !== chatId,
  );
  const openPlanIds = [...questionState.questions, ...relayedPlans].flatMap((question) =>
    isPlanCardQuestion(question) && taskCardView(question.card).open ? [question.question_id] : [],
  );
  const relayed = feed?.cardsRelayed ?? false;
  const readsOwnQuestions = !feed || Boolean(feed.thread.project_id);
  const chatCards = [
    ...cards.proposals.map((view) => proposalChatCard(view, relayed, graphTarget)),
    ...cards.asked
      .filter((question) => !readsOwnQuestions || question.owner_id !== chatId)
      .map((question) => askedChatCard(question, relayed ? question.project_name : null)),
    ...relayedChatCards(relayedPlans, cards.episodes, cards.questions),
    ...ownRunCards(runEpisode ?? cards.run, cards.episodes),
  ];
  const cardsShape = [
    cards.unread,
    ...chatCards.map(
      (card) =>
        `${card.key}:${card.kind === "proposal" ? `${card.view.stale}:${card.view.parked}` : card.kind === "run" ? card.run.episode.presentation.phase : card.question.state}`,
    ),
  ].join("\n");
  const pane = agentPaneContent(
    cards.episodes,
    [...questionState.questions, ...relayedPlans],
    cards.proposals,
    chatArtifacts,
  );
  const prefersReducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const scrollToCard = (selector: string): boolean => {
    const target = dockRef.current?.querySelector<HTMLElement>(
      `.agent-chat-view-lines ${selector}`,
    );
    if (!target) return false;
    showCard(target);
    return true;
  };
  const showCard = (target: HTMLElement) => {
    if (!paneLayout.beside) setPaneOpen(false);
    scroll.current?.reveal(target);
    target.focus({ preventScroll: true });
  };
  const showTaskCard = (id: string | undefined) =>
    Boolean(id) && scrollToCard(`[data-task-card="${CSS.escape(id!)}"]`);
  const nodeOpener = (projectId: string, target: GraphTargetRef) => (nodeId: string) => {
    if (
      onOpenNode &&
      project?.id === projectId &&
      sameGraphTarget(target, graphTarget) &&
      nodes[nodeId]
    )
      onOpenNode(nodeId);
    else window.open(nodeLink(projectId, target, nodeId), "_blank", "noopener");
  };
  const renderPlanCard = (question: AgentQuestion) => {
    if (cardAwaitsRun(question.card, cards.unread)) return null;
    const action = planCardAction(question.card)!;
    return (
      <CardReveal id={question.question_id} reveals={cardReveals}>
        <TaskCard
          question={question}
          run={cardRun(question.card, cards.episodes)}
          actorId={actorId}
          glossaryIndex={glossaryIndex}
          onOpenNode={nodeOpener(action.project_id, planGraphTarget(action))}
          onOpenTurn={(operationId) => {
            if (!scrollToCard(`[data-task-id="${CSS.escape(operationId)}"]`))
              window.location.hash = hashWithTurn(window.location.hash, operationId);
          }}
          onChanged={cardsChanged}
        />
      </CardReveal>
    );
  };
  const steeringTask = [...relatedTasks]
    .reverse()
    .find((task) => task.active && task.steer_visible && task.can_steer && task.steer_turn_id);
  const startingSteerTask = [...relatedTasks]
    .reverse()
    .find((task) => task.active && task.steer_opening && !task.pausing);
  const startingSteer = !steeringTask && (awaitingFollowUp || Boolean(startingSteerTask));
  const steerWaiters = useRef<((task: AgentTask | null) => void)[]>([]);
  const [holdingSteer, setHoldingSteer] = useState(false);
  const stoppingTurn = Boolean(stop) || relatedTasks.some((task) => task.active && task.pausing);
  const releaseHeld = useCallback((task: AgentTask | null) => {
    const waiters = steerWaiters.current;
    steerWaiters.current = [];
    for (const resolve of waiters) resolve(task);
  }, []);
  useEffect(() => {
    if (steeringTask) releaseHeld(steeringTask);
    else if (!startingSteer && !stoppingTurn) releaseHeld(null);
  }, [steeringTask, startingSteer, stoppingTurn, releaseHeld]);
  useEffect(() => {
    if (!holdingSteer || stoppingTurn) return;
    const timer = window.setTimeout(() => releaseHeld(null), STEER_HOLD_MS);
    return () => window.clearTimeout(timer);
  }, [holdingSteer, stoppingTurn, releaseHeld]);
  useEffect(() => () => releaseHeld(null), [releaseHeld]);
  const awaitingSteerReceipt = (Boolean(steeringTask) && submitting) || Boolean(stop);
  const queue = feed ? feed.queue : (upcoming.state?.queue ?? null);
  const queueHolds = Boolean(
    queue?.some(
      (item) => item.kind === "handoff" || (item.kind === "message" && !item.refusal_reason),
    ),
  );
  const queueable = Boolean(queue && (relatedActive || queueHolds));
  const waitingRow = queue?.find(
    (item): item is QueuedMessage =>
      item.kind === "message" && item.queue_id === waitingSend?.queueId,
  );
  const waitingRefused = Boolean(waitingRow?.refusal_reason);
  const waitingGone = waitingSend !== null && queue !== null && !waitingRow;
  useEffect(() => {
    if (waitingRefused) return setWaitingSend(null);
    if (!waitingGone) return;
    const timer = window.setTimeout(() => setWaitingSend(null), STARTED_SEND_GRACE_MS);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the setter only names this window
  }, [waitingRefused, waitingGone]);
  const apiBase = project ? `/api/projects/${encodeURIComponent(project.id)}` : "";
  const inboxProjectId = feed ? feed.thread.project_id : (project?.id ?? null);
  const openInboxHere = inboxProjectId
    ? () => {
        window.location.hash = projectViewHash(inboxProjectId, MAIN_GRAPH, "attention");
      }
    : undefined;
  const watchers = feed ? feed.watchers : hostWatchers;
  const onStopWatcher = feed
    ? (watcherId: string) =>
        void feed
          .stopWatcher(watcherId)
          .catch((error: unknown) => setSubmitError(errorMessage(error)))
    : hostStopWatcher;
  const watcherRows = useMemo(
    () => visibleChatWatchers(watchers, chatId, node, graphTarget),
    [chatId, node, watchers, graphTarget],
  );
  const pausedAttempt = resumablePausedChatTask(relatedTasks);
  const sessionId = resolvedChatSessionId(relatedTasks);
  const providerReady =
    feed || !project ? true : launchProviderReady(project, config, true, Boolean(sessionId));
  const chatTitle = feed?.thread.agent_name ?? (node?.title || conversationTitle || project!.name);
  const reportFailure = (run: () => Promise<unknown>) => {
    setSubmitError(null);
    run().catch((error: unknown) => setSubmitError(errorMessage(error)));
  };
  const onResumeTask = feed
    ? (task: AgentTask) => reportFailure(() => feed.control("resume", task))
    : hostResumeTask;
  const onRetryTask = feed
    ? (task: AgentTask) => reportFailure(() => feed.control("retry", task))
    : hostRetryTask;
  const onRefreshTask = async (taskId: string) => {
    if (hostRefreshTask) return hostRefreshTask(taskId);
    const task = await endpoints.loadTask(taskId);
    void feed?.refresh();
    return task;
  };
  const declineLimitResume = async (task: AgentTask) => {
    setSubmitError(null);
    try {
      await endpoints.declineLimitResume(task.operation_id);
      await onRefreshTask(task.operation_id);
    } catch (error) {
      setSubmitError(errorMessage(error));
    }
  };
  const attachDisabled =
    composer.full || composer.preparing || submitting || holdingSteer || awaitingSteerReceipt;
  const attachmentsUnready = composer.unready;
  const dictating = dictationState !== "idle" && dictationState !== "error";
  const kept = useKeptSpeech(draftKey);
  // The chat re-renders when the draft becomes sendable or empty, not per keystroke.
  const draftSendable = useComposerDraft(draft, (text) => Boolean(text.trim()));
  // macOS: the ring drains over the whole cap; the last 10 s also show the seconds.
  const dictationMsLeft =
    dictationState === "recording" && dictationDeadline !== null
      ? Math.max(0, dictationDeadline - dictationClock)
      : null;
  const dictationSecondsLeft =
    dictationMsLeft !== null && dictationMsLeft <= DICTATION_COUNTDOWN_MS
      ? Math.ceil(dictationMsLeft / 1000)
      : null;
  const dictationElapsed =
    dictationState === "recording" && dictationStartedAt !== null
      ? formatDictationElapsed(dictationClock - dictationStartedAt)
      : null;
  const dictationStatus =
    dictationElapsed !== null
      ? `Recording ${dictationElapsed}${dictationPiecesBusy ? " · transcribing…" : ""}`
      : dictationState === "preparing"
        ? "Downloading the macOS speech model…"
        : dictationState === "transcribing"
          ? `Transcribing with ${dictationService ?? "your service"}…`
          : dictationState === "recording" && dictationEngine === "apple_server"
            ? "Dictating with Apple's server recognizer"
            : null;
  useEffect(() => {
    skills.reset();
    // Settings supplies fresh conversation defaults; an open turn keeps its own.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset only when the chat changes, not when the picker object does
  }, [chatId, projectId]);

  useEffect(() => {
    const persist = () => {
      const text = draft.get();
      if (text) writeStorage(draftKey, text);
      else removeStorage(draftKey);
    };
    persist();
    return draft.subscribe(persist);
  }, [draft, draftKey]);

  useEffect(() => {
    if (!desktop) return;
    let disposed = false;
    const unlisten: Array<() => void> = [];
    void listenDesktopEvent<DictationResultEvent>("rcp://dictation-result", (payload) => {
      const span = liveDictationSpan(dictationSpanRef.current, payload.session_id);
      if (!span) return;
      draft.set((current) => {
        const next = replaceTextSpan(current, span, payload.text);
        span.end = next.end;
        skills.readMessage(next.value);
        return next.value;
      });
      window.requestAnimationFrame(() => {
        const active = dictationSpanRef.current;
        if (!active || active.sessionId !== payload.session_id) return;
        textareaRef.current?.setSelectionRange(active.end, active.end);
      });
    }).then((dispose) => (disposed ? dispose() : unlisten.push(dispose)));
    void listenDesktopEvent<DictationStateEvent>("rcp://dictation-state", (payload) => {
      // The recognizer holds the microphone until it reports the end, even after typing.
      if (payload.state === "stopped" || payload.state === "error")
        releaseMicrophone(payload.session_id);
      if (!liveDictationSpan(dictationSpanRef.current, payload.session_id)) return;
      if (payload.state === "preparing") setDictationState("preparing");
      if (payload.state === "recording") {
        setDictationState("recording");
        setDictationEngine(payload.engine ?? null);
        // The cap counts recording, not a first-use model download.
        if (dictationTimerRef.current === null) {
          dictationTimerRef.current = window.setTimeout(
            () => stopDictation(),
            DICTATION_SEGMENT_MS,
          );
          setDictationDeadline(Date.now() + DICTATION_SEGMENT_MS);
        }
      }
      if (payload.state === "error") {
        clearDictationTimer(dictationTimerRef);
        dictationSpanRef.current = null;
        setDictationState("error");
        setDictationError(payload.error || "Dictation stopped unexpectedly.");
      }
      if (payload.state === "stopped") {
        clearDictationTimer(dictationTimerRef);
        dictationSpanRef.current = null;
        setDictationState("idle");
      }
    }).then((dispose) => (disposed ? dispose() : unlisten.push(dispose)));
    return () => {
      disposed = true;
      unlisten.forEach((dispose) => dispose());
    };
    // The event bridge belongs to the native shell lifetime, not each draft render.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- subscribe once per native shell; handlers read refs
  }, [desktop]);

  useEffect(() => {
    if (dictationState !== "recording" || (dictationDeadline ?? dictationStartedAt) === null)
      return;
    setDictationClock(Date.now());
    const timer = window.setInterval(() => setDictationClock(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [dictationDeadline, dictationStartedAt, dictationState]);

  useEffect(() => {
    // A phone cuts the microphone when the app leaves the screen; treat that as Stop.
    const onVisibility = () => {
      if (document.visibilityState !== "hidden" || !networkDictationRef.current?.session?.recording)
        return;
      stopDictation();
      setDictationNote("Recording ended when the app went to the background.");
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => document.removeEventListener("visibilitychange", onVisibility);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- stopDictation reads refs
  }, []);

  useEffect(
    () => () => {
      stopDictation(true);
      releaseMicrophone();
    },
    // Dictation ends with the composer; both helpers read refs only.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- unmount-only cleanup
    [],
  );

  useEffect(() => {
    // Off the desktop only a connection can dictate; a macOS choice points to Settings.
    if (desktop) return;
    let cancelled = false;
    void loadServiceConnections().then(
      (settings) => {
        if (!cancelled)
          setDictationUnavailable(
            settings.dictation === "system" ? SYSTEM_DICTATION_ELSEWHERE : null,
          );
      },
      // Starting dictation reloads the choice and reports a failure there.
      () => {},
    );
    return () => {
      cancelled = true;
    };
  }, [desktop]);

  useEffect(() => {
    if (!sendAfterDictation || dictating) return;
    setSendAfterDictation(null);
    // A failed or kept transcription stays in the composer for the human to review.
    if (dictationState !== "idle" || keptSpeech(draftKey)) return;
    if (sendAfterDictation.target !== sendTarget(steeringTask, launchSettings(), relatedActive)) {
      setSubmitError(
        "The turn or its settings changed before dictation finished; nothing was sent.",
      );
      return;
    }
    void sendMessage();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires on dictation end only
  }, [sendAfterDictation, dictating]);

  const updateMessage = (next: string) => {
    if (readOnly) return;
    if (!next) setSupersedes(null);
    draft.set(next);
    skills.readMessage(next);
    setSubmitError(null);
  };

  const retryTask = (task: AgentTask) => {
    if (!retryRefillsComposer(task)) return onRetryTask?.(task);
    if (dictating) stopDictation(true);
    updateMessage(typeof task.request.message === "string" ? task.request.message : "");
    setSupersedes({ chatId, operationId: task.operation_id });
    textareaRef.current?.focus();
  };

  const compactingTurns = useRef(new Set<string>());
  const refillUnsent = useEffectEvent((task: AgentTask) => {
    if (draft.get().trim() || typeof task.request.message !== "string") return;
    updateMessage(task.request.message);
    textareaRef.current?.focus();
  });
  useEffect(() => {
    for (const task of relatedTasks) {
      if (!task.request.compact_first) continue;
      if (!task.finished) compactingTurns.current.add(task.operation_id);
      else if (compactingTurns.current.delete(task.operation_id) && compactionUnsent(task))
        refillUnsent(task);
    }
  }, [relatedTasks]);

  const takeComposerRetry = useEffectEvent((task: AgentTask) => {
    onComposerRetryTaken?.();
    retryTask(task);
  });
  useEffect(() => {
    if (composerRetry && chatIdForTask(composerRetry) === chatId) takeComposerRetry(composerRetry);
  }, [composerRetry, chatId]);

  const releaseMicrophone = (sessionId?: string) => {
    const held = microphoneRef.current;
    if (!held || (sessionId !== undefined && held.sessionId !== sessionId)) return;
    microphoneRef.current = null;
    held.claim.release();
  };

  const failDictation = (sessionId: string, error: unknown) => {
    if (!liveDictationSpan(dictationSpanRef.current, sessionId)) return;
    clearDictationTimer(dictationTimerRef);
    dictationSpanRef.current = null;
    setDictationState("error");
    setDictationError(serviceConnectionFailure(error) ?? errorMessage(error));
  };

  /** Stop finishes the dictation; `detach` (typing, sending, leaving) keeps what is unwritten. */
  const stopDictation = (detach = false) => {
    const sessionId = dictationSpanRef.current?.sessionId;
    if (!sessionId) return;
    clearDictationTimer(dictationTimerRef);
    const network =
      networkDictationRef.current?.sessionId === sessionId ? networkDictationRef.current : null;
    const native =
      microphoneRef.current?.sessionId === sessionId &&
      microphoneRef.current.claim.holder === "native_dictation";
    if (network?.session) {
      if (detach) {
        // Nothing may land in the draft any more; the session keeps it for Insert,
        // which continues here if the draft is unchanged by then.
        const span = dictationSpanRef.current;
        network.resume = span ? { draft: draft.get(), at: span.end } : null;
        dictationSpanRef.current = null;
        setDictationState("idle");
        network.session.detach();
        return;
      }
      setDictationState("transcribing");
      network.session.finish();
      return;
    }
    if (detach || !native) {
      // Nothing from this session may land any more, including a late result.
      dictationSpanRef.current = null;
      setDictationState("idle");
    }
    if (network) {
      // The microphone was still opening; nothing was recorded.
      networkDictationRef.current = null;
      releaseMicrophone(sessionId);
      return;
    }
    if (!native) return;
    if (!detach) setDictationState("stopping");
    void stopDesktopDictation(sessionId, { finish: !detach }).catch((error) => {
      releaseMicrophone(sessionId);
      failDictation(sessionId, error);
    });
  };

  /** Insert dictated text at `at`, joined with one space; returns the new end. */
  /** Insert kept text at `at`; returns where the rest of that speech continues. */
  const insertDictatedText = (at: number, text: string) => {
    const current = draft.get();
    const addition = joinDictatedText(current.slice(0, at), text);
    const next = replaceTextSpan(current, { start: at, end: at }, addition);
    draft.set(next.value);
    skills.readMessage(next.value);
    window.requestAnimationFrame(() => textareaRef.current?.setSelectionRange(next.end, next.end));
    return { draft: next.value, at: next.end };
  };

  /** Append one piece's text to the live span; typing detached the span first. */
  const appendDictatedText = (sessionId: string, text: string) => {
    const span = liveDictationSpan(dictationSpanRef.current, sessionId);
    if (!span) return;
    // Read once: an updater may run twice, and must append once.
    const { end } = span;
    draft.set((current) => {
      const addition = joinDictatedText(current.slice(0, end), text);
      const next = replaceTextSpan(current, { start: end, end }, addition);
      span.end = next.end;
      skills.readMessage(next.value);
      return next.value;
    });
    window.requestAnimationFrame(() => {
      const active = liveDictationSpan(dictationSpanRef.current, sessionId);
      if (active) textareaRef.current?.setSelectionRange(active.end, active.end);
    });
  };

  const finishDictatedSpan = (sessionId: string) => {
    if (!liveDictationSpan(dictationSpanRef.current, sessionId)) return;
    dictationSpanRef.current = null;
    setDictationState("idle");
  };

  /** Keep speech that could not reach the draft; a live span is where it continues. */
  const keepSpeech = (
    sessionId: string,
    pieces: KeptPiece[],
    error: unknown,
    detachedResume: NetworkDictation["resume"] = null,
  ) => {
    const span = liveDictationSpan(dictationSpanRef.current, sessionId);
    addKeptSpeech(draftKey, {
      pieces,
      error,
      resume: span ? { draft: draft.get(), at: span.end } : (detachedResume ?? null),
    });
    if (!span) return;
    dictationSpanRef.current = null;
    setDictationState("idle");
  };

  const startNetworkDictation = async (sessionId: string, connection: ServiceConnection) => {
    const mimeType = chooseRecordingFormat(
      connection.formats,
      (type) => typeof MediaRecorder !== "undefined" && MediaRecorder.isTypeSupported(type),
    );
    if (!mimeType)
      throw new Error(
        `${connection.label} accepts ${connection.formats.join(" or ")}, and this browser records neither.`,
      );
    const dictation: NetworkDictation = { sessionId, session: null };
    networkDictationRef.current = dictation;
    setDictationService(connection.label);
    microphoneRef.current = { sessionId, claim: claimMicrophone("network_dictation") };
    // The key check runs beside the permission prompt and ends before recording,
    // so it never takes a transcription slot an upload needs. A refused key would
    // fail every upload; any other listing failure says nothing and is ignored.
    const keyCheck = loadConnectionModels(connection.id).then(
      () => null,
      (error: unknown) => (serviceFailureCode(error) === "service_access_denied" ? error : null),
    );
    // A Stop or typing while permission is pending releases the claim, and this throws.
    const stream = await microphoneRef.current.claim.open();
    const refusal = await keyCheck;
    if (refusal) throw refusal;
    if (networkDictationRef.current !== dictation) return;
    // Leaving the screen while startup waited fired no Stop, since nothing was
    // recording yet; stop here rather than record in the background.
    if (document.visibilityState === "hidden") {
      stopDictation();
      setDictationNote("Recording ended when the app went to the background.");
      return;
    }
    const meter = createQuietMeter(stream);
    const session = new NetworkDictationSession({
      mimeType,
      createRecorder: () => new MediaRecorder(stream, { mimeType }),
      transcribe: async (audio) => (await transcribeAudio(connection.id, audio, mimeType)).text,
      isTransient: transientTranscriptionFailure,
      onText: (text) => appendDictatedText(sessionId, text),
      onBusy: setDictationPiecesBusy,
      onRecordingStopped: () => {
        if (networkDictationRef.current === dictation) clearDictationTimer(dictationTimerRef);
        meter.close();
        releaseMicrophone(sessionId);
      },
      // The session stays reachable until it settles, so typing after Stop still keeps speech.
      onSettled: () => {
        if (networkDictationRef.current === dictation) networkDictationRef.current = null;
        finishDictatedSpan(sessionId);
      },
      // Leaving the chat detached the session; its speech stays with this chat.
      onKept: (pieces, error) => {
        if (networkDictationRef.current === dictation) networkDictationRef.current = null;
        keepSpeech(sessionId, pieces, error, dictation.resume);
      },
    });
    dictation.session = session;
    try {
      session.start(Date.now());
    } catch (error) {
      meter.close();
      throw error;
    }
    setDictationStartedAt(Date.now());
    setDictationState("recording");
    dictationTimerRef.current = window.setInterval(() => {
      const now = Date.now();
      session.tick(now, meter.quietMs(now));
    }, 100);
  };

  /** Bring kept speech into the draft, transcribing kept audio with the current choice. */
  const insertKeptSpeech = async () => {
    const kept = keptSpeech(draftKey);
    if (!kept || readOnly || dictating) return;
    const at =
      kept.resume && kept.resume.draft === draft.get()
        ? kept.resume.at
        : (textareaRef.current?.selectionStart ?? draft.get().length);
    // A span like dictation's: typing, sending, or leaving detaches it, and the
    // result is kept again instead of landing at a stale offset.
    const sessionId = crypto.randomUUID();
    dictationSpanRef.current = { sessionId, start: at, end: at };
    setKeptSpeech(draftKey, null);
    setDictationError(null);
    setDictationNote(null);
    let result: Awaited<ReturnType<typeof resolveKeptPieces>>;
    try {
      let transcribe = async (_audio: Blob): Promise<string> => "";
      if (keptSpeechNeedsService(kept)) {
        setDictationState("transcribing");
        const settings = await loadServiceConnections();
        const connection = settings.connections.find((item) => item.id === settings.dictation);
        if (!connection)
          throw new Error("Choose a dictation connection in Space settings to retry.");
        setDictationService(connection.label);
        transcribe = async (audio) => {
          if (!connection.formats.includes(audio.type))
            throw new Error(`${connection.label} does not accept this recording's format.`);
          return (await transcribeAudio(connection.id, audio, audio.type)).text;
        };
      }
      result = await resolveKeptPieces(kept.pieces, transcribe);
    } catch (error) {
      result = { text: "", failure: { error, pending: kept.pieces } };
    }
    const resolved: KeptPiece[] = result.text
      ? [{ text: result.text, order: kept.pieces[0]?.order ?? 0 }]
      : [];
    const span = liveDictationSpan(dictationSpanRef.current, sessionId);
    let resume: KeptSpeech["resume"] = null;
    if (span) {
      dictationSpanRef.current = null;
      setDictationState("idle");
      resume = insertDictatedText(span.end, result.text);
    }
    const remaining = [...(span ? [] : resolved), ...(result.failure?.pending ?? [])];
    if (remaining.length)
      addKeptSpeech(draftKey, {
        pieces: remaining,
        error: result.failure?.error ?? null,
        // A tail left by a partial Retry continues after the text it inserted.
        resume,
      });
  };

  /** A new dictation or a send asks before kept speech is dropped. */
  const confirmDiscardKeptSpeech = (action: "dictate" | "send"): boolean => {
    if (!keptSpeech(draftKey)) return true;
    setDiscardPrompt(action);
    return false;
  };

  const toggleDictation = async () => {
    if (readOnly) return;
    if (dictating) {
      stopDictation();
      return;
    }
    if (!confirmDiscardKeptSpeech("dictate")) return;
    const textarea = textareaRef.current;
    const start = textarea?.selectionStart ?? draft.get().length;
    const sessionId = crypto.randomUUID();
    dictationSpanRef.current = { sessionId, start, end: start };
    setSubmitError(null);
    setDictationError(null);
    setDictationEngine(null);
    setDictationService(null);
    setDictationNote(null);
    setDictationDeadline(null);
    setDictationStartedAt(null);
    setDictationState("starting");
    try {
      // The choice is read now and kept, so a Settings change elsewhere cannot redirect this audio.
      const settings = await loadServiceConnections();
      if (!liveDictationSpan(dictationSpanRef.current, sessionId)) return;
      if (settings.dictation !== "system") {
        setDictationUnavailable(null);
        const connection = settings.connections.find((item) => item.id === settings.dictation);
        if (!connection) throw new Error("Your dictation service is no longer connected.");
        await startNetworkDictation(sessionId, connection);
        return;
      }
      if (!desktop) {
        setDictationUnavailable(SYSTEM_DICTATION_ELSEWHERE);
        throw new Error(SYSTEM_DICTATION_ELSEWHERE);
      }
      microphoneRef.current = { sessionId, claim: claimMicrophone("native_dictation") };
      await startDesktopDictation(sessionId);
      if (!liveDictationSpan(dictationSpanRef.current, sessionId)) return;
      setDictationState((current) => (current === "starting" ? "recording" : current));
    } catch (error) {
      if (networkDictationRef.current?.sessionId === sessionId) networkDictationRef.current = null;
      releaseMicrophone(sessionId);
      failDictation(sessionId, error);
    }
  };

  /** Steers the running turn with the composer's text and any comment threads, whose
   *  send key is the steer's message id. Resolves whether a receipt came back. */
  const steer = async (
    task: AgentTask,
    threads: CommentSend | null = null,
    held: HeldMessage | null = null,
  ): Promise<boolean> => {
    const draftMessage = held?.draft ?? draft.get();
    const text = draftMessage.trim();
    // Files are staged for a new turn; a steer carries text only.
    if (!(text || threads)) return false;
    if ((composer.staged && !held) || submitting || !task.steer_turn_id) {
      if (threads)
        setSubmitError(
          composer.staged
            ? "Remove the attached files to steer the running turn."
            : "Wait for the running turn to take a steer.",
        );
      return false;
    }
    if (dictating) stopDictation(true);
    scroll.current?.follow();
    const request: SteerRequest = {
      message_id: held?.id ?? threads?.key ?? crypto.randomUUID(),
      attempt: task.attempt,
      expected_turn_id: task.steer_turn_id,
      message: text,
      ...(threads ? { comment_thread_ids: [...threads.ids] } : {}),
    };
    const pending: PendingSteer = {
      messageId: request.message_id,
      taskId: task.operation_id,
      text,
      timestamp: held?.timestamp ?? new Date().toISOString(),
      ...(threads ? { sentComments: sentCommentsAtSend(text, threads.items) } : {}),
    };
    setPendingSteers((current) => [
      ...current.filter((entry) => entry.messageId !== pending.messageId),
      pending,
    ]);
    const settled = (receipt: ChatMessage | null) => {
      if (receipt?.queued) {
        if (receipt.queued_turn && !waitingSend)
          setWaitingSend({
            clientId: `pending-${pending.messageId}`,
            text,
            timestamp: pending.timestamp,
            mode: "work",
            attachments: [],
            sentComments: pending.sentComments,
            queueId: receipt.queued_turn.queue_id,
            operationId: receipt.queued_turn.turn_id,
          });
        void (feed ? feed.refresh() : upcoming.refresh());
      } else if (receipt)
        setSteeringMessages((current) => ({
          chatId,
          messages: [
            ...(current.chatId === chatId ? current.messages : []).filter(
              (entry) => entry.message_id !== receipt.message_id,
            ),
            receipt,
          ],
        }));
      setPendingSteers((current) => current.filter((entry) => entry !== pending));
    };
    // Typing and skill selection are fenced while the receipt is awaited, so
    // the delivered draft is exactly what is consumed.
    if (!held) draft.set((current) => (current === draftMessage ? "" : current));
    setSubmitError(null);
    setSubmitting(true);
    try {
      settled(await endpoints.steer(task.operation_id, request));
      if (!held) skills.reset();
      void feed?.refresh();
      return true;
    } catch (error) {
      settled(null);
      draft.set((current) =>
        held ? [draftMessage, current].filter(Boolean).join("\n\n") : current || draftMessage,
      );
      setSubmitError(
        `Steering receipt could not be read. Nothing was resent. ${error instanceof Error ? error.message : String(error)}`,
      );
      return false;
    } finally {
      setSubmitting(false);
    }
  };

  /** Everything a new turn launches with besides its text, for a dictated Send. */
  const launchSettings = () =>
    JSON.stringify([
      config,
      worktreeRepository,
      composer.turnFields(),
      skills.selection,
      worktree.chosen,
    ]);

  /** Sends the composer's text, with any comment threads under their send key: a steer
   *  while the turn takes one, else a new turn. Resolves whether it was sent. */
  const send = async (
    threads: CommentSend | null = null,
    queueing = false,
    compactFirst?: boolean,
  ): Promise<boolean> => {
    const refuse = (reason: string) => {
      if (threads || queueing) setSubmitError(reason);
      return false;
    };
    if (stop) return refuse("The running turn is stopping.");
    if (threads ? !canSendThreads : readOnly) return refuse("This chat cannot send comments.");
    if (dictating) {
      if (threads) return refuse("Finish dictating before sending comments.");
      setSendAfterDictation({ target: sendTarget(steeringTask, launchSettings(), relatedActive) });
      if (dictationState !== "stopping" && dictationState !== "transcribing") stopDictation();
      return false;
    }
    if (steeringTask && !queueing) return steer(steeringTask, threads);
    if (startingSteer && !queueing) {
      return holdSend(startingSteerTask?.operation_id ?? chatId, threads);
    }
    return sendNewTurn(threads, queueing, compactFirst);
  };

  const holdSend = async (taskId: string, threads: CommentSend | null): Promise<boolean> => {
    const draftMessage = readOnly ? "" : draft.get();
    const text = draftMessage.trim();
    if (!(text || threads) || steerWaiters.current.length) return false;
    const held: HeldMessage = {
      id: threads?.key ?? crypto.randomUUID(),
      draft: draftMessage,
      timestamp: new Date().toISOString(),
    };
    scroll.current?.follow();
    setSubmitError(null);
    setPendingSteers((current) => [
      ...current,
      {
        messageId: held.id,
        taskId,
        text,
        timestamp: held.timestamp,
        ...(threads ? { sentComments: sentCommentsAtSend(text, threads.items) } : {}),
      },
    ]);
    draft.set("");
    if (text) writeStorage(draftKey, draftMessage);
    setHoldingSteer(true);
    const ready = await new Promise<AgentTask | null>((resolve) =>
      steerWaiters.current.push(resolve),
    );
    setHoldingSteer(false);
    if (readStorage(draftKey) === draftMessage && !draft.get()) removeStorage(draftKey);
    if (ready) return latestHeldSend.current.steer(ready, threads, held);
    const sending = latestHeldSend.current.next(threads, held);
    setPendingSteers((current) => current.filter((entry) => entry.messageId !== held.id));
    const sent = await sending;
    if (!sent && !held.submitted)
      draft.set((current) => [draftMessage, current].filter(Boolean).join("\n\n"));
    return sent;
  };

  const latestHeldSend = useRef<{
    steer: typeof steer;
    next: (threads: CommentSend | null, held: HeldMessage) => Promise<boolean>;
  }>(null!);
  useLayoutEffect(() => {
    latestHeldSend.current = {
      steer,
      next: (threads, held) => sendNewTurn(threads, queueHolds, false, held),
    };
  });

  /** `compactFirst` is the human's answer to the compaction offer; undefined asks when due. */
  const sendNewTurn = async (
    threads: CommentSend | null = null,
    queueing = false,
    compactFirst?: boolean,
    held: HeldMessage | null = null,
  ): Promise<boolean> => {
    const refuse = (reason: string) => {
      if (threads || queueing || held) setSubmitError(reason);
      return false;
    };
    if ((relatedActive && !queueing && !held) || submitting || repairingTaskId || reviewPending) {
      if (threads || held) setSubmitError("Wait for the running turn to finish.");
      return false;
    }
    if (worktree.chosen && !queueing && !worktree.state?.can_choose) {
      setSubmitError(
        worktree.error ??
          worktree.state?.unavailable_reason ??
          "Worktree eligibility has not been confirmed.",
      );
      return false;
    }
    const draftMessage = held?.draft ?? (readOnly ? "" : draft.get());
    const text = draftMessage.trim();
    if (!(text || threads)) return false;
    if (attachmentsUnready && !held) return refuse("Wait for the attachments to finish.");
    // Enter reaches here without the button, so a new turn checks readiness itself.
    if (!providerReady) return refuse("The agent is not ready to start a turn.");
    if (!held && !confirmDiscardKeptSpeech("send")) return refuse("Sending was cancelled.");
    if (!queueing && compactFirst === undefined) {
      const offer = compactOffer({
        tasks: relatedTasks,
        statusTasks,
        messages: displayedMessages,
        sessionId: providerSwitchStartsFreshSession(relatedTasks, sessionId, config.provider)
          ? null
          : sessionId,
        now: Date.now(),
      });
      if (offer) {
        setCompactAsk(offer);
        return false;
      }
    }
    const turnFields = held ? {} : composer.turnFields();
    const selection = held ? EMPTY_SKILL_SELECTION : skills.selection;
    const queued = queueing
      ? JSON.stringify([
          text,
          turnFields,
          selection,
          skills.providerSkillNames,
          [config.provider, config.model, config.reasoning],
        ])
      : null;
    const requestId =
      held?.id ??
      threads?.key ??
      (queued && queueFailure?.request === queued ? queueFailure.requestId : crypto.randomUUID());
    if (held) held.submitted = true;
    else {
      draft.set("");
      composer.closeMenu();
    }
    return submitTurn({
      clientId: `pending-${requestId}`,
      requestId,
      text,
      draft: draftMessage,
      timestamp: held?.timestamp ?? new Date().toISOString(),
      mode: "work",
      attachments: held ? [] : composer.sent,
      ...(held ? { held: true as const } : {}),
      ...(threads ? { sentComments: sentCommentsAtSend(text, threads.items) } : {}),
      submission: {
        kind: surface,
        config,
        nodeId: node?.id ?? null,
        message: text,
        chatId,
        sessionId,
        supersedes: supersededId,
        attachments: turnFields,
        skills: selection,
        providerSkillNames: held ? [] : skills.providerSkillNames,
        worktree: worktree.chosen && !queueing,
        worktreeRepository,
        ...(threads ? { commentThreadIds: threads.ids } : {}),
        ...(compactFirst ? { compactFirst } : {}),
      },
      submittedOverride: configOverride,
      ...(queued ? { queue: true as const, queued } : {}),
    });
  };

  const startTurn = (
    submission: ConversationTurnSubmission,
    requestId: string = crypto.randomUUID(),
    queueing = false,
  ) =>
    feed
      ? feed.start(submission, requestId, queueing)
      : queueing
        ? queueThreadTurn(
            { thread_id: chatId },
            {
              message: submission.message.trim(),
              ...submission.attachments,
              ...(submission.commentThreadIds?.length
                ? { comment_thread_ids: [...submission.commentThreadIds] }
                : {}),
              ...skillInvocationFields(
                submission.skills ?? EMPTY_SKILL_SELECTION,
                submission.providerSkillNames ?? [],
              ),
              ...(configOverride?.chatId === chatId
                ? {
                    provider: submission.config.provider,
                    ...(submission.config.model ? { model: submission.config.model } : {}),
                    fast: submission.config.fast,
                    ...(submission.config.reasoning
                      ? { reasoning: submission.config.reasoning }
                      : {}),
                  }
                : {}),
            },
            requestId,
          ).then(() => upcoming.refresh())
        : startConversationTurn(onStartTask!, submission, requestId);

  /** Start a turn, or start it again after a failed send under the same key.
   *  Resolves whether it was admitted. */
  const submitTurn = async (turn: PendingChatTurn): Promise<boolean> => {
    if (turn.submission.commentThreadIds ? !canSendThreads : readOnly) return false;
    const pending = { ...turn, error: undefined };
    scroll.current?.follow();
    if (!turn.queue) setPendingTurn(pending);
    setSubmitError(null);
    setSubmitting(true);
    try {
      const started = await startTurn(turn.submission, turn.requestId, Boolean(turn.queue));
      if (started && typeof started === "object" && "queue_id" in started) {
        setPendingTurn((current) => (current?.clientId === turn.clientId ? null : current));
        if (started.turn_id && !waitingSend) {
          const { clientId, text, timestamp, mode, attachments, sentComments } = turn;
          setWaitingSend({
            clientId,
            text,
            timestamp,
            mode,
            attachments,
            sentComments,
            queueId: started.queue_id,
            operationId: started.turn_id,
          });
        }
        if (!feed) void upcoming.refresh();
      }
      if (
        started &&
        typeof started === "object" &&
        "operation_id" in started &&
        "request" in started
      )
        setAdmitted({ chatId, task: started });
      // The admitted turn now carries the pick, so the chat follows its history
      // again; a newer pick made while submitting stays.
      unsentTurns.delete(endpoints.scopeKey);
      setQueueFailure(null);
      setConfigOverride((current) => (current === turn.submittedOverride ? null : current));
      worktree.refresh();
      const operationId =
        typeof started === "string"
          ? started
          : started && typeof started === "object" && "operation_id" in started
            ? started.operation_id
            : undefined;
      setPendingTurn((current) =>
        current?.clientId === turn.clientId
          ? { ...current, sent: true, ...(operationId ? { operationId } : {}) }
          : current,
      );
      if (!turn.held) {
        draft.set((current) => (current === turn.draft ? "" : current));
        skills.reset();
        composer.clear();
      }
      if (turn.submission.supersedes)
        setSupersedes((current) =>
          current?.operationId === turn.submission.supersedes ? null : current,
        );
      return true;
    } catch (error) {
      // A replaced backend admitted nothing and Reconnect is already offered, so
      // the text returns to the composer with no failed turn to resend. The
      // changed backend may already have unmounted this chat, so the stored draft
      // carries the text to the composer Reconnect reopens.
      if (error instanceof ApiError && error.code === "backend_instance_replaced") {
        if (!readStorage(draftKey)) writeStorage(draftKey, turn.draft);
        setPendingTurn((current) => (current?.clientId === turn.clientId ? null : current));
        draft.set((current) => (current ? current : turn.draft));
        return false;
      }
      // The request may never have reached the server, so the turn stays where it
      // was sent, with Resend under the same key: at most one turn is admitted.
      // The composer gets the text back too, so it survives leaving this chat.
      // fetch rejects a lost connection with a TypeError and the start timeout
      // with a TimeoutError; neither message tells the reader anything.
      const lost =
        error instanceof TypeError ||
        (error instanceof DOMException && error.name === "TimeoutError");
      const reason = lost ? "Not sent: the connection to RCP dropped." : errorMessage(error);
      if (turn.queued) setQueueFailure({ requestId: turn.requestId, request: turn.queued, reason });
      else unsentTurns.set(endpoints.scopeKey, { ...pending, error: reason });
      setPendingTurn((current) =>
        current?.clientId === turn.clientId ? { ...pending, error: reason } : current,
      );
      draft.set((current) =>
        turn.held && turn.queued
          ? [turn.draft, current].filter(Boolean).join("\n\n")
          : current || turn.draft,
      );
      if (!readStorage(draftKey)) writeStorage(draftKey, turn.draft);
      return false;
    } finally {
      setSubmitting(false);
    }
  };

  const sendMessage = async (
    queueing = action === "Queue",
    via: SendVia = {},
  ): Promise<boolean> => {
    const deliver = (threads: CommentSend | null, queue: boolean) =>
      (via.newTurn ? sendNewTurn : send)(threads, queue, via.compactFirst);
    const saving = dictating ? [] : shownDock.items.flatMap((item) => item.saving ?? []);
    if (saving.length) {
      const held: HeldSend = { queueing, via };
      setSubmitError(null);
      setHeldSend(held);
      const saved = (await Promise.all(saving)).every(Boolean);
      setHeldSend((current) => (current === held ? { ...held, saved } : current));
      return false;
    }
    const ids = dictating ? [] : shownDock.items.map((item) => item.thread_id);
    if (!ids.length) return deliver(null, queueing);
    const sending = (hide: boolean) =>
      setSendingCommentIds((current) => {
        const next = new Set(current);
        for (const id of ids)
          if (hide) next.add(id);
          else next.delete(id);
        return next;
      });
    sending(true);
    try {
      const sent = await deliver(
        { ids, key: dockKeys.current.key(ids), items: shownDock.items },
        queueing,
      );
      if (sent) {
        dockKeys.current.done();
        commentDock.clear(ids);
      }
      return sent;
    } finally {
      sending(false);
    }
  };
  const finishHeldSend = useEffectEvent(() => {
    if (heldSend?.saved === undefined) return;
    setHeldSend(null);
    if (heldSend.saved) void sendMessage(heldSend.queueing, heldSend.via);
    else setSubmitError("A comment could not be attached, so the message was not sent.");
  });
  useEffect(() => {
    finishHeldSend();
  }, [heldSend]);
  const replyIds = useMemo(
    () => [
      ...new Set(
        transcript
          .filter((line) => line.role === "agent" && line.text && !line.running)
          .map((line) => line.taskId),
      ),
    ],
    [transcript],
  );
  const sendText = async (text: string) => {
    const typed = draft.get();
    draft.set(text);
    const sent = await send(null, action === "Queue");
    if (typed) draft.set(typed);
    return sent;
  };
  useLayoutEffect(() => {
    if (threadSender) threadSender.current = readOnly ? null : commentDock.dock;
    if (messageSender) messageSender.current = readOnly ? null : sendText;
  });
  useLayoutEffect(
    () => () => {
      if (threadSender) threadSender.current = null;
      if (messageSender) messageSender.current = null;
    },
    [threadSender, messageSender],
  );
  const lastTurnLines = useMemo(
    () => new Map(transcript.map((line) => [line.taskId, line.lineId])),
    [transcript],
  );
  const sendSaved: DockThreads = (threads, saved) => {
    if (saved) {
      void saved.then((thread) => thread && latestSendSaved.current?.([thread]));
      return;
    }
    const ids = threads.map((thread) => thread.thread_id);
    void send({ ids, key: dockKeys.current.key(ids), items: threads.map(dockedThread) }).then(
      (sent) => {
        if (sent) dockKeys.current.done();
      },
    );
  };
  const latestSendSaved = useRef<DockThreads | null>(null);
  useLayoutEffect(() => {
    latestSendSaved.current = sendSaved;
    return () => {
      latestSendSaved.current = null;
    };
  });
  const chatCommentScope = useMemo<CommentScope>(
    () => ({ kind: "project", projectId: projectId ?? "", threadId: chatId }),
    [projectId, chatId],
  );
  const commentScope = feed?.commentScope ?? chatCommentScope;
  const inlineArtifactComments = useInlineArtifactComments({
    scope: commentScope,
    canPost: canSendThreads,
    dock: readOnly ? (allowArtifactComments ? sendSaved : null) : commentDock.dock,
  });
  const replyComments = useReplyComments({
    scope: commentScope,
    chatId,
    replyIds,
    linesRef: chatLinesRef,
    canPost: !readOnly,
    dock: readOnly ? null : commentDock.dock,
    artifacts: inlineArtifactComments.artifacts,
  });

  const integrateWorktree = async (option: WorktreeIntegrationOption) => {
    if (
      readOnly ||
      relatedActive ||
      pausedAttempt ||
      submitting ||
      reviewPending ||
      repairingTaskId
    )
      return;
    setSubmitting(true);
    setSubmitError(null);
    try {
      await startTurn({
        kind: surface,
        config,
        nodeId: node?.id ?? null,
        message: option.label,
        chatId,
        sessionId,
        worktreeIntegration: option.id,
      });
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : String(error));
    } finally {
      setSubmitting(false);
      worktree.refresh();
    }
  };

  const repairGraphUpdate = async (taskId: string, action: GraphUpdateRecovery = "repair") => {
    if (readOnly || repairingTaskId) return;
    setRepairingTaskId(taskId);
    setRepairErrors((current) => withoutMapKey(current, taskId));
    try {
      await onRepairGraphUpdate?.(taskId, action);
    } catch (error) {
      setRepairErrors((current) =>
        withMapValue(current, taskId, error instanceof Error ? error.message : String(error)),
      );
    } finally {
      setRepairingTaskId(null);
    }
  };

  const artifacts = useAgentWindowArtifacts({
    endpoints,
    chatId,
    relatedTasks,
    transcript,
    inlineComments: inlineArtifactComments.handlers,
    onRefreshTask,
    readOnly,
    allowArtifactComments,
    repositories: project?.repositories ?? [],
    chatArtifacts,
    openCode: async (target) => {
      const opened = await side.openLink(target);
      if (opened) setPaneOpen(false);
      return opened;
    },
  });

  const watcherToggle = watcherRows.length > 0 && (
    <button
      className={`chat-watcher-count${watchersOpen ? " is-open" : ""}`}
      type="button"
      aria-expanded={watchersOpen}
      aria-label={`${watcherRows.length} active watcher${watcherRows.length === 1 ? "" : "s"}`}
      onClick={() => setWatchersOpen((open) => !open)}
    >
      <RadioTower size={12} /> {watcherRows.length}
    </button>
  );

  const hasHistory = relatedTasks.length > 0 || Boolean(historyMessages?.length);
  const renameTitle = feed
    ? feed.rename
    : header === undefined && project && !node && !fixedConversation && !readOnly && hasHistory
      ? (title: string) => setChatTitle(apiBase, chatId, title).then(() => setRenamedTitle(title))
      : null;
  const pickConfig = (next: AgentRunConfig) => {
    if (feed) reportFailure(() => feed.pickAgent(next));
    else setConfigOverride({ chatId, config: next });
  };

  const archiveThread =
    onArchive ??
    (async (value: boolean) => {
      await setThreadArchived(chatId, value);
      if (feed) onThreadChanged?.({ ...feed.thread, archived: value });
    });
  const branchTurn = async (operationId: string, requestId: string) => {
    const branched = await branchChat(chatId, operationId, requestId);
    await reloadThreads?.();
    window.location.hash = project
      ? projectViewHash(project.id, branched.graph_target, "chats", {
          chatId: branched.chat_id,
        })
      : agentThreadHash(branched.chat_id);
  };

  const ownRun = runEpisode ?? cards.run;
  const refreshTrouble = feed
    ? feed.messages !== null && feed.loadError
      ? `This chat couldn't refresh: ${feed.loadError}`
      : null
    : questionState.error;
  const headerChips = (
    <>
      {headerTools}
      {(feed || upcoming.state) && (
        <SchedulesPopover
          threadId={chatId}
          schedules={feed?.schedules ?? upcoming.state?.schedules ?? []}
          onChanged={() => void (feed ? feed.refreshUpcoming() : upcoming.refresh())}
        />
      )}
      {ownRun && (
        <RunChip
          episode={ownRun}
          nodes={nodes}
          onOpenNode={nodeOpener(ownRun.project_id, ownRun.graph_target)}
        />
      )}
      <AgentStatusStrip tasks={statusTasks} />
      {refreshTrouble && (
        <button
          type="button"
          className="icon-button agent-refresh-trouble"
          aria-label={`${refreshTrouble} Retry`}
          title={refreshTrouble}
          onClick={() => void questionState.refresh()}
        >
          <CloudOff size={14} />
        </button>
      )}
      {cards.unavailable && <AgentCardsUnavailable />}
      {watcherToggle}
      {replyComments.headerButton}
      {side.base && (
        <>
          <button
            className={`agent-pane-button code-pane-button${side.open === "code" ? " is-open" : ""}`}
            type="button"
            aria-expanded={side.open === "code"}
            aria-label="Code"
            title="Code"
            onClick={() => toggleSide("code")}
          >
            <CodeXml size={14} />
          </button>
          <TerminalButton
            projectId={sideProjectId!}
            open={side.open === "terminal"}
            onClick={() => toggleSide("terminal")}
          />
        </>
      )}
      <button
        ref={paneButtonRef}
        className={`agent-pane-button${paneOpen ? " is-open" : ""}`}
        type="button"
        aria-expanded={paneOpen}
        aria-label="Tasks and artifacts"
        title="Tasks and artifacts"
        onClick={() => setPaneOpen(!paneOpen)}
      >
        <PanelRight size={12} /> {agentPaneCount(pane)}
      </button>
    </>
  );
  const headerMenu = (
    <ChatHeaderMenu
      link={feed || !project ? undefined : { projectId: project.id, chatId, graphTarget }}
      actions={[
        ...(renameTitle ? [{ label: "Rename", onSelect: () => setRenaming(true) }] : []),
        ...headerActions,
        ...(feed && !feed.thread.is_default
          ? [
              {
                label: isArchived ? "Restore" : "Archive",
                disabled: !isArchived && relatedActive,
                onSelect: () => reportFailure(() => archiveThread(!isArchived)),
              },
            ]
          : []),
        ...(!fixedConversation && !readOnly && onNewSession
          ? [{ label: "New session", onSelect: onNewSession }]
          : []),
      ]}
    >
      <FastToggle
        source={configSource}
        config={config}
        effectiveModel={effectiveModel}
        disabled={readOnly || pendingFork}
        pick={pickConfig}
      />
      {feed ? (
        <div className="chat-browser-control">
          <BrowserToggle
            checked={feed.thread.browser_requested}
            disabled={readOnly}
            onChange={(value) => reportFailure(() => feed.setBrowser(value))}
          />
        </div>
      ) : (
        project && (
          <ChatBrowserControl
            key={`${project.id}:${chatId}`}
            apiBase={apiBase}
            chatId={chatId}
            machine={config.run_on}
            disabled={readOnly}
          />
        )
      )}
      <LimitResumeToggle
        onChanged={async () => {
          for (const task of relatedTasks.filter((item) => item.limit_reset))
            await onRefreshTask(task.operation_id).catch((error: unknown) =>
              setSubmitError(errorMessage(error)),
            );
        }}
      />
      {configSource && (
        <AgentPickRow
          source={configSource}
          value={config}
          effectiveModel={effectiveModel}
          workLikeCapable={profile?.work_like_capable}
          disabled={readOnly || pendingFork}
          onChange={pickConfig}
          onShown={feed?.reloadPicker}
        />
      )}
    </ChatHeaderMenu>
  );

  const latest = relatedTasks.at(-1) ?? null;
  const liveTask =
    [...relatedTasks]
      .reverse()
      .find(
        (task) =>
          isActiveTask(task) && !(pendingTurn?.error && pendingTurn.clientId === task.operation_id),
      ) ?? null;
  const limitTask =
    latest &&
    !recoveringTask &&
    !latest.active &&
    latest.limit_reset &&
    !transcript.some((line) => line.role === "error" && line.taskId === latest.operation_id)
      ? latest
      : null;
  const bannerTask =
    latest &&
    !recoveringTask &&
    !latest.active &&
    !latest.limit_reset &&
    (latest.can_resume || latest.can_retry || latest.paused || latest.failed)
      ? latest
      : null;
  const bannerFailed = Boolean(bannerTask && !bannerTask.can_resume && !bannerTask.paused);
  const runTurnActions =
    bannerTask && ownRun?.tasks.some((task) => task.operation_id === bannerTask.operation_id)
      ? ownRun.presentation.actions
          .filter((action) => action.operation_id === bannerTask.operation_id)
          .map((action) => action.kind)
      : null;
  const bannerAction = !bannerTask
    ? null
    : (runTurnActions ? runTurnActions.includes("resume") : bannerTask.can_resume)
      ? "resume"
      : (runTurnActions ? runTurnActions.includes("retry") : bannerTask.can_retry)
        ? "retry"
        : null;
  const bannerText = !bannerTask
    ? ""
    : (bannerTask.action_error ??
      (bannerFailed
        ? ([...transcript]
            .reverse()
            .find((line) => line.role === "error" && line.taskId === bannerTask.operation_id)
            ?.text ??
          (bannerTask.status_message || bannerTask.status_label))
        : pausedTaskText(bannerTask) || bannerTask.status_label));
  const dockedCount = shownDock.items.length;
  const skillPicked = Object.values(skills.fields).some((names) => names.length > 0);
  const steerable =
    steeringTask && !((composer.staged || skillPicked) && queue) ? steeringTask : null;
  const action: "Steer" | "Queue" | "Send" =
    steerable || (startingSteer && !((composer.staged || skillPicked) && queue))
      ? "Steer"
      : queueable
        ? "Queue"
        : "Send";
  const sendBlocked =
    action !== "Queue" &&
    (steerable || startingSteer
      ? Boolean(composer.staged)
      : attachmentsUnready ||
        relatedActive ||
        Boolean(repairingTaskId) ||
        reviewPending ||
        !providerReady);
  const sendReason = submitting
    ? "Sending"
    : sendBlocked
      ? steerable
        ? "Attachments wait until this turn ends"
        : relatedActive
          ? "Wait until this turn ends"
          : attachmentsUnready
            ? "Attachments are still uploading"
            : undefined
      : !(draftSendable || dictating || dockedCount)
        ? "Write a message"
        : undefined;
  const holdingSend = holdingSteer || heldSend !== null;
  const sendDisabled =
    submitting ||
    holdingSend ||
    Boolean(stop) ||
    sendBlocked ||
    !(draftSendable || dictating || dockedCount);
  const stopSends =
    !submitting &&
    !queue?.some((item) => item.kind !== "mail") &&
    !attachmentsUnready &&
    providerReady &&
    !dictating &&
    !reviewPending &&
    (draftSendable || dockedCount > 0);
  const stopTurn = async (task: AgentTask) => {
    const request = {
      scope: endpoints.scopeKey,
      operationId: task.operation_id,
      attempt: task.attempt,
      sends: stopSends && !holdingSteer,
      message: draft.get(),
      sessionId,
    };
    setStop(request);
    setHeldSend(null);
    setSubmitError(null);
    try {
      if (feed) await feed.control("pause", task);
      else {
        await endpoints.control(task.operation_id, "pause", crypto.randomUUID());
        await onRefreshTask(task.operation_id);
      }
      setStop((current) => (current === request ? { ...request, result: true } : current));
    } catch (error) {
      setStop((current) =>
        current === request ? { ...request, result: new Error(errorMessage(error)) } : current,
      );
    }
  };
  const finishStop = useEffectEvent(() => {
    if (!stop) return;
    const same =
      stop.scope === endpoints.scopeKey &&
      stop.operationId === latest?.operation_id &&
      stop.attempt === latest.attempt;
    if (same && (!stop.result || (stop.result === true && latest.active))) return;
    setStop(null);
    if (same && stop.result instanceof Error) setSubmitError(stop.result.message);
    if (
      same &&
      stop.result === true &&
      latest.paused &&
      (!stop.sessionId || stop.sessionId === sessionId) &&
      !readOnly &&
      stop.sends &&
      draft.get() === stop.message
    )
      void sendMessage(false, { newTurn: true });
  });
  useEffect(() => {
    finishStop();
  }, [stop, latest, endpoints.scopeKey]);
  const sendMail = async () => {
    setSubmitError(null);
    try {
      const { read_at } = await sendWaitingMail({ thread_id: chatId });
      await (feed ? feed.refreshUpcoming() : upcoming.refresh());
      return read_at;
    } catch (error) {
      setSubmitError(errorMessage(error));
      throw error;
    }
  };
  const removeQueued = async (item: QueuedMessage, dismissed: boolean): Promise<boolean> => {
    setSubmitError(null);
    try {
      if (feed) await feed.removeQueued(item);
      else {
        try {
          await removeQueuedTurn({ thread_id: chatId }, item.queue_id);
        } finally {
          await upcoming.refresh();
        }
      }
    } catch (error) {
      if (error instanceof ApiError && error.code === "queued_message_started") {
        setSubmitNotice({ text: error.message, passing: true });
        return false;
      }
      setSubmitError(errorMessage(error));
      throw error;
    }
    if (!dismissed) return true;
    draft.set((current) => [item.message, current].filter(Boolean).join("\n\n"));
    const ids = item.comment_thread_ids ?? [];
    if (!ids.length) return true;
    const client = createScopedCommentsClient(commentScope, api);
    const loaded = await Promise.allSettled(ids.map((id) => client.get(id)));
    commentDock.dock(
      loaded.flatMap((result) => (result.status === "fulfilled" ? result.value : [])),
    );
    const failed = loaded.find((result) => result.status === "rejected");
    if (failed) setSubmitError(errorMessage(failed.reason));
    return true;
  };
  const removeWaiting = async (item: QueuedMessage, edit: boolean) => {
    if (await removeQueued(item, edit).catch(() => false)) setWaitingSend(null);
  };
  const waitingStarted = relatedTasks.some(
    (task) => task.operation_id === waitingSend?.operationId,
  );
  const queueWait = waitingStarted
    ? null
    : relatedActive
      ? "After this turn"
      : pausedAttempt
        ? "After the paused turn"
        : null;
  const firstLineOfTurn = new Map<string, string>();
  for (const line of shownLines)
    if (!firstLineOfTurn.has(line.taskId)) firstLineOfTurn.set(line.taskId, line.lineId);
  const firstTurnId = firstLineOfTurn.keys().next().value;
  const welcome =
    feed &&
    feed.messages !== null &&
    !feed.loadError &&
    !transcript.length &&
    !questionState.questions.length &&
    !pendingTurn &&
    !latest
      ? feed.welcome
      : null;
  const voiceHere = voice !== null && voice.phase !== "idle" && voice.thread?.thread_id === chatId;
  const voiceBusy = voice !== null && voice.phase !== "idle";
  const shownTitle = feed ? feed.thread.agent_name : (renamedTitle ?? chatTitle);
  const heading =
    header ??
    (renaming && renameTitle ? (
      <AgentRename
        title={shownTitle}
        onDone={(title) => {
          const fromField = document.activeElement?.closest(".agent-row-rename");
          setRenaming(false);
          if (fromField)
            requestAnimationFrame(() =>
              dockRef.current
                ?.querySelector<HTMLButtonElement>(".chat-header-menu > button")
                ?.focus(),
            );
          if (title && title !== shownTitle) reportFailure(() => renameTitle(title));
        }}
      />
    ) : (
      <strong title={feed?.thread.project_name ?? undefined}>{shownTitle}</strong>
    ));

  const dock = (
    <div
      ref={dockRef}
      className={`chat-dock ${presentation}${paneOpen && paneLayout.beside ? " pane-beside" : ""}${side.beside ? " side-beside" : ""}`}
      style={
        side.beside ? ({ "--side-width": `${side.layout.width}px` } as CSSProperties) : undefined
      }
      role={presentation === "floating" ? "dialog" : "region"}
      aria-modal="false"
      aria-label={
        feed
          ? feed.thread.agent_name
          : node || conversationTitle
            ? `Chat about ${chatTitle}`
            : "Project chat"
      }
    >
      <AgentHeader
        leading={leading}
        title={heading}
        chips={headerChips}
        menu={headerMenu}
        state={headerState}
        dragHandle={presentation === "floating"}
        trailing={
          presentation === "floating" && (
            <button
              className="icon-button"
              type="button"
              onClick={onClose}
              aria-label="Minimize chat; background work will continue"
            >
              <X size={16} />
            </button>
          )
        }
      />
      {side.open && side.base && (
        <Suspense fallback={null}>
          {side.open === "code" ? (
            <CodePane
              key={side.base}
              projectId={sideProjectId!}
              chatId={chatId}
              base={side.base}
              asked={side.asked}
              revision={newestTurnState}
              layout={side.layout}
              beside={side.beside}
              dock={readOnly ? null : commentDock.dock}
              canPost={!readOnly}
              onClose={() => side.setOpen(null)}
            />
          ) : (
            <Terminals
              key={sideProjectId!}
              projectId={sideProjectId!}
              chatId={chatId}
              codeBase={side.base}
              revision={newestTurnState}
              layout={side.layout}
              beside={side.beside}
              onClose={() => side.setOpen(null)}
            />
          )}
        </Suspense>
      )}
      {paneOpen && (
        <AgentPane
          title={shownTitle}
          endpoints={endpoints}
          graphTarget={graphTarget}
          content={pane}
          top={paneLayout.top}
          renderTask={(section, index) => {
            if (section === "artifacts") return null;
            const parked = section === "parked" ? pane.parked[index] : null;
            if (parked?.kind === "proposal")
              return (
                <ProposalPaneRow
                  key={proposalCardKey(parked.view)}
                  view={parked.view}
                  onShow={() => void showTaskCard(proposalCardKey(parked.view))}
                />
              );
            const run = section === "parked" ? null : pane[section][index];
            const question = run ? runCard(run, questionState.questions) : parked?.question;
            return (
              <TaskCardRow
                key={run?.episode.episode_id ?? question?.question_id}
                question={question}
                run={run}
                actorId={actorId}
                glossaryIndex={glossaryIndex}
                onShow={() => showTaskCard(question?.question_id)}
                onChanged={cardsChanged}
              />
            );
          }}
          onOpened={() => {
            if (!paneLayout.beside) setPaneOpen(false);
          }}
          onArtifactsChanged={refreshChatArtifacts}
        />
      )}
      {watcherRows.length > 0 && watchersOpen && (
        <section className="chat-watchers" aria-label="Watchers">
          {watcherRows.map((watcher) => {
            const external = isExternalWatcherRecord(watcher);
            const observedAt = watcherLastObservedAt(watcher);
            return (
              <div className={`chat-watcher-row ${watcher.status}`} key={watcher.watcher_id}>
                {external ? (
                  <ExternalJobRow
                    apiBase={feed ? threadPath(feed.thread.thread_id) : apiBase}
                    watcher={watcher}
                  />
                ) : (
                  <>
                    <strong>{graphConditionLabel(watcher.condition)}</strong>
                    <time dateTime={observedAt ?? undefined}>
                      {observedAt
                        ? `Evaluated ${new Date(observedAt).toLocaleString()}`
                        : "Not evaluated yet"}
                    </time>
                  </>
                )}
                <WatcherCheckIns watcher={watcher} />
                {!readOnly && onStopWatcher && watcher.can_stop_watching && (
                  <button
                    className="button compact"
                    type="button"
                    onClick={() => onStopWatcher(watcher.watcher_id)}
                  >
                    Stop watching
                  </button>
                )}
              </div>
            );
          })}
        </section>
      )}
      <AgentWindowLines
        scrollKey={endpoints.scopeKey}
        linesRef={chatLinesRef}
        transcript={transcript}
        questions={questionState.questions}
        cards={cardsShape}
        scroll={scroll}
        onNearTop={feed?.older ? feed.loadOlder : undefined}
        notice={
          submitNotice && (
            <Banner
              className={`agent-chat-view-line ${submitNotice.passing ? "meta passing" : "error"}`}
              role={submitNotice.passing ? "status" : "alert"}
              onDismiss={() => setSubmitNotice(null)}
              onAnimationEnd={(event) => {
                if (event.animationName === "chat-notice-pass") setSubmitNotice(null);
              }}
            >
              {submitNotice.text}
            </Banner>
          )
        }
      >
        {feed && feed.messages === null && !feed.loadError && (
          <div className="agent-chat-view-line meta" role="status">
            <LoaderCircle className="spin" size={14} />
          </div>
        )}
        {feed?.loadError && feed.messages === null && (
          <div className="agent-chat-view-line error" role="alert">
            {feed.loadError}
            <button
              type="button"
              className="icon-button chat-error-retry"
              aria-label="Retry"
              title="Retry"
              onClick={() => void feed.refresh()}
            >
              <RotateCcw size={14} />
            </button>
          </div>
        )}
        {welcome && (
          <AgentThreadWelcome
            welcome={welcome}
            onPrompt={(text) => {
              updateMessage(text);
              textareaRef.current?.focus();
            }}
          />
        )}
        {shownOrigin && (project || feed) && (
          <ChatOriginLink projectId={project?.id ?? null} origin={shownOrigin} />
        )}
        <AgentWindowTranscript
          transcript={shownLines}
          replyLinkGraphTarget={
            feed
              ? undefined
              : graphTarget.kind === "branch"
                ? `branch:${graphTarget.branch_id}`
                : "main"
          }
          tasks={relatedTasks}
          questions={questionState.questions}
          endpoints={endpoints}
          artifacts={artifacts}
          lineTrail={
            waitingSend || turnTrail
              ? (line) =>
                  waitingSend && line.lineId === `pending:${waitingSend.clientId}` ? (
                    <WaitingSendNote
                      wait={queueWait}
                      onRemove={
                        waitingRow && !readOnly
                          ? (edit) => void removeWaiting(waitingRow, edit)
                          : undefined
                      }
                    />
                  ) : (
                    turnTrail &&
                    lastTurnLines.get(line.taskId) === line.lineId &&
                    turnTrail(line.taskId)
                  )
              : undefined
          }
          compactionByLine={compactionByLine}
          continuedTaskIds={continuedTaskIds}
          bannerTaskId={bannerTask?.operation_id ?? null}
          latestGraphReceiptLineIds={latestGraphReceiptLineIds}
          renderQuestion={(question) => (
            <CardReveal id={question.question_id} reveals={cardReveals}>
              {question.card ? (
                <AskedApprovalCard
                  question={question}
                  card={question.card}
                  projectName={feed?.thread.project_name ?? null}
                  onResolved={cardsChanged}
                />
              ) : questionApiBase ? (
                <QuestionCard
                  question={question}
                  apiBase={questionApiBase}
                  continueChat={continuesChat(question)}
                  onSettle={(action) => {
                    if (action === "answer" && continuesChat(question))
                      setFollowUp({
                        chatId,
                        known: new Set(relatedTasks.map((task) => task.operation_id)),
                      });
                  }}
                  onRollback={() => setFollowUp(null)}
                  onResolved={() => {
                    void cardsChanged();
                    void feed?.refresh();
                  }}
                />
              ) : null}
            </CardReveal>
          )}
          renderPlanCard={renderPlanCard}
          cards={chatCards.map((card) => ({
            key: card.key,
            turnId: card.turnId,
            at: card.at,
            node:
              card.kind === "plan" ? (
                renderPlanCard(card.question)
              ) : (
                <CardReveal id={card.key} reveals={cardReveals}>
                  <ChatCardView
                    card={card}
                    onSettled={cards.settle}
                    onChanged={cardsChanged}
                    nodeOpener={nodeOpener}
                  />
                </CardReveal>
              ),
          }))}
          lineClassName={(line) =>
            line.episode
              ? "agent episode-notice"
              : line.trigger === "schedule" && line.role === "human"
                ? "agent schedule-wake"
                : line.role
          }
          humanBody={(line) =>
            line.episode ? (
              <EpisodeNotice notice={line.episode} />
            ) : line.trigger === "schedule" ? (
              <></>
            ) : undefined
          }
          agentBody={(line) => {
            const report = handoffReport(line);
            if (!report) return undefined;
            return (
              <HandoffResult
                report={report}
                agentName={feed?.handoffAgentName(report.threadId) ?? "Project agent"}
              />
            );
          }}
          triggerChip={watcherTrigger}
          lineLead={(line, task) => {
            const fresh =
              firstLineOfTurn.get(line.taskId) === line.lineId &&
              line.taskId !== firstTurnId &&
              task?.chat_session_resolution?.outcome === "fresh";
            const scheduled = line.trigger === "schedule" && line.role === "human";
            if (!fresh && !scheduled) return null;
            return (
              <>
                {fresh && <FreshSessionMarker task={task} hasEarlierTurn />}
                {scheduled && (
                  <span className="chat-turn-trigger schedule" title={line.text}>
                    <CalendarClock size={11} aria-hidden="true" />
                    {localClock(new Date(line.timestamp))}
                  </span>
                )}
              </>
            );
          }}
          humanLead={(line) =>
            line.source === "voice" ? (
              <Mic className="chat-message-source" size={12} aria-label="Said by voice" />
            ) : line.source === "mail" ? (
              <span className="chat-mail-lead">
                <span className="chat-turn-trigger mail">Message</span>
                <strong>{line.senderName}</strong>
              </span>
            ) : line.source === "handoff" ? (
              <GitPullRequestArrow
                className="chat-message-source"
                size={12}
                aria-label="Handed over from your Space thread"
              />
            ) : null
          }
          agentProgress={finishedTurnProgress}
          nodes={nodes}
          glossaryIndex={glossaryIndex}
          onOpenNode={onOpenNode}
          pendingTurn={pendingTurn}
          onResend={() => pendingTurn && void submitTurn(pendingTurn)}
          submitting={submitting}
          readOnly={readOnly}
          graphChangesDisabled={graphChangesDisabled}
          reviewPending={reviewPending}
          repairingTaskId={repairingTaskId}
          repairErrors={repairErrors}
          onResumeTask={onResumeTask}
          onRetryTask={retryTask}
          onDeclineLimitResume={declineLimitResume}
          onInspectTask={onInspectTask}
          onBranchTurn={branchTurn}
          onOpenInbox={onOpenInbox ?? openInboxHere}
          onRepairGraphUpdate={repairGraphUpdate}
        />
        {(liveTask ||
          (pendingTurn && !pendingTurn.error && !pendingTurn.queue) ||
          startingTurn ||
          recoveringTask ||
          (waitingSend && queueWait === null) ||
          awaitingFollowUp) && (
          <div className="agent-chat-view-line agent">
            {liveTask && !feed && liveLine && watcherTrigger(liveLine)}
            <InlineTaskProgress
              task={liveTask}
              control={
                liveTask?.can_pause &&
                !readOnly && (
                  <button
                    type="button"
                    className="button compact secondary"
                    disabled={submitting || Boolean(stop) || liveTask.pausing}
                    onClick={() => void stopTurn(liveTask)}
                  >
                    <Square size={11} /> {stopSends || holdingSteer ? "Stop and send" : "Stop"}
                  </button>
                )
              }
            />
            {liveTask && <PendingChangeLine task={liveTask} />}
          </div>
        )}
        {limitTask?.limit_reset ? (
          <LimitTaskRow
            task={limitTask}
            limit={limitTask.limit_reset}
            disabled={readOnly}
            onResume={() => onResumeTask?.(limitTask)}
            onRetry={() => retryTask(limitTask)}
            onDecline={() => declineLimitResume(limitTask)}
          />
        ) : (
          bannerTask && (
            <div
              className={`chat-task-inline paused${bannerFailed ? " failed" : ""}`}
              role="status"
            >
              <span>{bannerText}</span>
              {!readOnly && bannerAction && (
                <TaskActionButton
                  action={bannerAction}
                  className="button compact primary"
                  onClick={() =>
                    bannerAction === "resume" ? onResumeTask?.(bannerTask) : retryTask(bannerTask)
                  }
                />
              )}
            </div>
          )
        )}
        {feed?.catchingUp && (
          <div className="catching-up-pill" role="status">
            <span>
              <LoaderCircle className="spin" size={14} aria-hidden="true" />
              Loading new messages
            </span>
          </div>
        )}
        <OpenCardsPill
          linesRef={chatLinesRef}
          onJump={showCard}
          covered={(paneOpen && !paneLayout.beside) || (side.open !== null && !side.beside)}
        />
      </AgentWindowLines>
      {queue && (
        <ThreadQueue
          items={waitingRow ? queue.filter((item) => item !== waitingRow) : queue}
          wait={waitingRow ? null : (queueWait ?? "Next up")}
          onRemove={removeQueued}
          onSendMail={sendMail}
        />
      )}
      {isArchived ? (
        <div className="chat-composer" role="status">
          <button
            className="button compact"
            type="button"
            onClick={feed ? () => reportFailure(() => archiveThread(false)) : onRestore}
          >
            Restore
          </button>
        </div>
      ) : (
        readOnly && readOnlyNotice
      )}
      {!readOnly && (
        <ChatComposer
          hint={
            !feed &&
            project && (
              <ProviderSwitchHint
                project={project}
                config={config}
                tasks={relatedTasks}
                sessionId={sessionId}
              />
            )
          }
          composer={composer}
          docked={shownDock}
          skills={skills.props}
          addDisabled={attachDisabled}
          addOptionCount={optionCount}
          addOptions={
            project && (
              <WorktreeChooser
                state={worktree.state}
                chosen={worktree.chosen}
                disabled={Boolean(
                  relatedActive || pausedAttempt || submitting || reviewPending || repairingTaskId,
                )}
                onChoose={worktree.choose}
                repositories={worktreeRepositories}
                repository={worktreeRepository}
                onRepository={(alias) => setWorktreeRepositoryPick({ chatId, alias })}
              />
            )
          }
          field={
            <ComposerTextarea
              draft={draft}
              ref={textareaRef}
              aria-label="Message"
              disabled={awaitingSteerReceipt}
              onChange={(event) => {
                setSendAfterDictation(null);
                if (dictating) stopDictation(true);
                updateMessage(event.target.value);
              }}
              onPaste={composer.paste}
              onKeyDown={(event) => {
                if (skills.handleKeyDown(event)) return;
                if (arrowScrollsTranscript(event, chatLinesRef.current)) return;
                if (returnSends(event) && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  if (!sendDisabled || dictating) void sendMessage();
                }
              }}
            />
          }
          tools={
            project && (
              <WorktreeControls
                key={`${project.id}:${chatId}`}
                state={worktree.state}
                error={worktree.error}
                disabled={Boolean(
                  relatedActive || pausedAttempt || submitting || reviewPending || repairingTaskId,
                )}
                onIntegrate={integrateWorktree}
                onRemove={worktree.remove}
                onPreviewRemove={worktree.previewRemoval}
                onRefresh={worktree.refresh}
              />
            )
          }
          actions={
            <>
              {voice ? (
                <button
                  className={`icon-button chat-voice-button${voiceHere ? " active" : ""}`}
                  type="button"
                  aria-label={voiceBusy ? "End voice" : "Talk"}
                  aria-pressed={voiceHere}
                  title={
                    voiceBusy && !voiceHere
                      ? `End voice in ${voice.thread?.agent_name ?? "another thread"}`
                      : voiceBusy
                        ? "End voice"
                        : "Talk"
                  }
                  onClick={() => (voiceBusy ? voice.end() : feed && void voice.open(feed.thread))}
                >
                  {voice.phase === "starting" && voiceHere ? (
                    <LoaderCircle className="spin" size={16} />
                  ) : voiceBusy ? (
                    <MicOff size={16} />
                  ) : (
                    <Mic size={16} />
                  )}
                </button>
              ) : (
                <button
                  className={`icon-button chat-dictation-button${
                    dictating && dictationState !== "transcribing" ? " recording" : ""
                  }${dictationMsLeft !== null ? " counting" : ""}${
                    dictationSecondsLeft !== null ? " ending" : ""
                  }`}
                  style={
                    dictationMsLeft !== null
                      ? ({
                          "--dictation-left": dictationMsLeft / DICTATION_SEGMENT_MS,
                        } as React.CSSProperties)
                      : undefined
                  }
                  type="button"
                  aria-label={dictating ? "Stop dictation" : "Start dictation"}
                  aria-pressed={dictating}
                  aria-disabled={dictationUnavailable ? true : undefined}
                  title={
                    dictationUnavailable ||
                    dictationError ||
                    (dictating ? "Stop dictation" : "Dictate")
                  }
                  disabled={submitting || Boolean(stop) || dictationState === "transcribing"}
                  onClick={() => void toggleDictation()}
                >
                  {dictationState === "transcribing" ? (
                    <LoaderCircle className="spin" size={16} />
                  ) : dictating ? (
                    <MicOff size={16} />
                  ) : (
                    <Mic size={16} />
                  )}
                </button>
              )}
              {dictationSecondsLeft !== null && (
                <span className="chat-dictation-countdown" aria-live="polite">
                  {dictationSecondsLeft}s
                </span>
              )}
              {queue && action === "Steer" && (
                <button
                  className="icon-button chat-queue-button"
                  type="button"
                  aria-label="Queue"
                  title={draftSendable || dockedCount ? "Queue" : "Write a message"}
                  disabled={submitting || holdingSend || !(draftSendable || dockedCount)}
                  onClick={() => void sendMessage(true)}
                >
                  <ListPlus size={16} />
                </button>
              )}
              <button
                className="icon-button primary chat-send-button"
                type="button"
                disabled={sendDisabled}
                title={sendReason ?? (action === "Send" ? undefined : action)}
                onClick={() => void sendMessage()}
                aria-label={
                  action === "Steer"
                    ? ((steeringTask ?? startingSteerTask)?.steer_action_label ?? "Steer")
                    : action
                }
              >
                {submitting || holdingSend ? (
                  <LoaderCircle className="spin" size={16} />
                ) : action === "Queue" ? (
                  <ListPlus size={16} />
                ) : config.fast ? (
                  <Zap size={16} data-fast-mode="on" />
                ) : (
                  <Send size={16} />
                )}
              </button>
            </>
          }
          notice={
            queueFailure ? (
              <span role="alert">{queueFailure.reason}</span>
            ) : discardPrompt ? (
              <span className="chat-dictation-error" role="alert">
                Discard the kept dictation?
                <button
                  className="button compact secondary"
                  type="button"
                  onClick={() => {
                    const action = discardPrompt;
                    setDiscardPrompt(null);
                    setKeptSpeech(draftKey, null);
                    void (action === "send" ? sendMessage() : toggleDictation());
                  }}
                >
                  Discard
                </button>
                <button
                  className="button compact secondary"
                  type="button"
                  onClick={() => setDiscardPrompt(null)}
                >
                  Keep
                </button>
              </span>
            ) : kept && !dictating ? (
              <span className="chat-dictation-error" role="alert">
                {kept.error
                  ? (serviceConnectionFailure(kept.error) ?? errorMessage(kept.error))
                  : "Dictation stopped when you typed; its text is kept."}
                <button
                  className="button compact secondary"
                  type="button"
                  onClick={() => void insertKeptSpeech()}
                >
                  {keptSpeechNeedsService(kept) ? "Retry" : "Insert"}
                </button>
                <button
                  className="button compact secondary"
                  type="button"
                  onClick={() => setKeptSpeech(draftKey, null)}
                >
                  Discard
                </button>
              </span>
            ) : dictationError ? (
              <span className="chat-dictation-error" role="alert">
                {dictationError}
              </span>
            ) : dictationStatus || dictationNote ? (
              <span className="chat-dictation-status" role="status">
                {dictationStatus ?? dictationNote}
              </span>
            ) : null
          }
        />
      )}
      {compactAsk && (
        <CompactOfferDialog
          offer={compactAsk}
          onCancel={() => setCompactAsk(null)}
          onChoose={(choice) => {
            setCompactAsk(null);
            void sendMessage(false, { compactFirst: choice });
          }}
        />
      )}
      {replyComments.layers}
      {inlineArtifactComments.layer}
    </div>
  );
  return (
    <EpisodePlanDraftProvider
      questionIds={openPlanIds}
      onParked={(questionId) =>
        flyToPane(
          dockRef.current?.querySelector(`[data-task-card="${CSS.escape(questionId)}"]`) ?? null,
          paneButtonRef.current,
          prefersReducedMotion(),
        )
      }
    >
      {dock}
    </EpisodePlanDraftProvider>
  );
}

/** The composer's text field: the only part of the chat a keystroke re-renders. */
function ComposerTextarea({
  draft,
  ...props
}: { draft: ComposerDraft } & Omit<React.ComponentProps<"textarea">, "value">) {
  const value = useComposerDraft(draft);
  return <ComposerField {...props} value={value} />;
}

function clearDictationTimer(ref: React.MutableRefObject<number | null>): void {
  // One ref holds the macOS stop timeout or the network piece interval.
  if (ref.current !== null) {
    window.clearTimeout(ref.current);
    window.clearInterval(ref.current);
  }
  ref.current = null;
}

function formatDictationElapsed(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

/** A server error, timeout, or lost connection; a refusal or rejection never retries. */
function transientTranscriptionFailure(error: unknown): boolean {
  const code = serviceFailureCode(error);
  if (code) return code === "transcription_upstream_failed" || code === "transcription_busy";
  return !(error instanceof ApiError) || error.status >= 500;
}

function serviceFailureCode(error: unknown): string | null {
  const code = (error as { detail?: { code?: unknown } } | null)?.detail?.code;
  return typeof code === "string" ? code : null;
}

function readStorage(key: string | null): string | null {
  if (!key) return null;
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string | null, value: string): void {
  if (!key) return;
  try {
    localStorage.setItem(key, value);
  } catch {}
}

function removeStorage(key: string | null): void {
  if (!key) return;
  try {
    localStorage.removeItem(key);
  } catch {}
}

function withMapValue(map: Map<string, string>, key: string, value: string): Map<string, string> {
  const next = new Map(map);
  next.set(key, value);
  return next;
}

function withoutMapKey(map: Map<string, string>, key: string): Map<string, string> {
  if (!map.has(key)) return map;
  const next = new Map(map);
  next.delete(key);
  return next;
}

function finishedTurnProgress(line: TaskTranscriptLine, task: AgentTask | undefined) {
  return task && line.role === "agent" && line.source !== "voice" && !task.active ? (
    <TurnProgress task={task} />
  ) : null;
}

function ownRunCards(
  run: Episode | null | undefined,
  listed: readonly { episode: Episode }[],
): ChatCard[] {
  if (!run?.presentation.needs_you) return [];
  if (listed.some((item) => item.episode.episode_id === run.episode_id)) return [];
  return [
    {
      kind: "run",
      key: `run:${run.episode_id}`,
      turnId: null,
      at: run.ended_at ?? run.created_at,
      run: {
        episode: run,
        title: run.presentation.title,
        source: "chat",
        link: `#/projects/${encodeURIComponent(run.project_id)}/targets/${encodeURIComponent(graphTargetKey(run.graph_target))}/episode/${encodeURIComponent(run.episode_id)}`,
        questions: [],
      },
    },
  ];
}
