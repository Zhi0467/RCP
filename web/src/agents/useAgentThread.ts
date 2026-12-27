import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
} from "react";
import {
  profileRunConfig,
  providerModels,
  type AgentConfigSource,
} from "../core/AgentConfigControls";
import { ApiError, loadSpaceMachines, loadSpaceSkills } from "../core/api";
import { resourceKeyId } from "../core/resourceStore";
import { readinessProfile } from "../projects/projectResources";
import type { SkillSource } from "../core/SkillPicker";
import { memberDraftKey } from "../core/draftStorage";
import { errorMessage } from "../core/errors";
import { EMPTY_SKILL_SELECTION, skillInvocationFields } from "../core/skillPickerModel";
import { CHAT_PREFETCH_TRANSCRIPTS } from "../core/uiConstants";
import { useRefreshRuntime, useResource } from "../core/useResource";
import { graphProfile } from "../graph/graphResources";
import { providerChange } from "../projects/providers";
import type { CommentScope } from "../comments/api.ts";
import type { ConversationTurnSubmission } from "../chat/chatWorkspace";
import {
  threadAgentWindowEndpoints,
  type AgentWindowEndpoints,
} from "../agentWindow/agentWindowEndpoints";
import type {
  AgentQuestion,
  AgentRunConfig,
  AgentSchedule,
  AgentTask,
  AgentThread,
  AgentThreadQueueItem,
  AgentThreadTurnRequest,
  ChatMessage,
  ChatOrigin,
  ChatTranscript,
  ProjectSnapshot,
  ProviderReadiness,
  WatcherRecord,
  QueuedSend,
} from "../core/types";
import type { PendingAgentWindowTurn } from "../agentWindow/useAgentWindowLines";
import type { CardSource } from "./useAgentCards";
import { browserTimezone, joinTail, latestTurnId } from "./agentThreadModel";
import {
  loadThreadQueue,
  loadThreadQuestions,
  loadThreadSchedules,
  loadThreadTranscript,
  loadThreadWatchers,
  markThreadRead,
  queueThreadTurn,
  removeQueuedTurn,
  renameThread,
  sendThreadTurn,
  setThreadAgent,
  setThreadBrowser,
  stopThreadWatcher,
} from "./agentThreadsApi";
import { threadWelcome, type ThreadWelcome } from "./threadWelcome";

/** A live turn's task is read this often while the page shows; the rest follows the watermark. */
const LIVE_POLL_MS = 2_000;
/** A turn's detail loads once its row comes this close to the view. */
const TURN_DETAIL_MARGIN = "1200px 0px";
/** Turn detail reads in flight at once. */
const TURN_DETAIL_READS = 2;
/** A first open waits this long at most for its newest turns' detail before it shows. */
const FIRST_DETAIL_WAIT_MS = 1_500;
/** The newest turns a first open reads before it shows, so the rows in view never grow. */
const FIRST_DETAIL_TURNS = 6;
/** Failed reloads in a row before the window says it cannot refresh. */
const REFRESH_FAILURES_SHOWN = 3;
const NO_QUESTIONS: AgentQuestion[] = [];
const NO_SCHEDULES: AgentSchedule[] = [];
const NO_WATCHERS: WatcherRecord[] = [];
const NO_QUEUE: AgentThreadQueueItem[] = [];

/** A transcript as loaded for one thread. */
type LoadedThread = {
  messages: ChatMessage[];
  /** The turn a branch was cut from; null for an original. */
  origin: ChatOrigin | null;
  questions: AgentQuestion[];
  latest: AgentTask | null;
  queue: AgentThreadQueueItem[];
  /** The finish of the thread's newest turn when this transcript was read. */
  finishedAt: string | null;
  /** The thread row this view was read for; a row past it has turns the view lacks. */
  row: string;
  /** Earlier turns exist that `messages` does not hold yet. */
  older: boolean;
};

/** Each thread's last view, so reopening one shows it at once while it reloads. */
const lastViews = new Map<string, LoadedThread>();
/** Each thread's turn details read so far; a row once given its detail keeps it. */
const turnTaskCache = new Map<string, Map<string, AgentTask>>();

function cachedTurnTasks(threadId: string): Map<string, AgentTask> {
  let known = turnTaskCache.get(threadId);
  if (!known) {
    known = new Map();
    turnTaskCache.set(threadId, known);
  }
  return known;
}

/** Runs `read` over `ids`, at most `limit` at a time, in order. */
async function readEach(
  ids: readonly string[],
  limit: number,
  read: (id: string) => Promise<void>,
) {
  let next = 0;
  const worker = async () => {
    while (next < ids.length) await read(ids[next++]);
  };
  await Promise.all(Array.from({ length: Math.min(limit, ids.length) }, worker));
}

type QueuedMessage = Extract<AgentThreadQueueItem, { kind: "message" }>;

export type AgentPicker = { source: AgentConfigSource; value: AgentRunConfig } | null;

/** What a member's agent thread feeds the agent view: its data, its pieces, and its actions. */
/** How a message goes out: as the next turn, handed to a busy chat, or after its turn. */
export type SendDelivery = "start" | "send" | "queue";

export interface AgentThreadFeed {
  thread: AgentThread;
  endpoints: AgentWindowEndpoints;
  /** The thread's project, when it has one. */
  project: ProjectSnapshot | null;
  messages: ChatMessage[] | null;
  /** The kept view shows while newer turns, or a running turn's newer text, are being read. */
  catchingUp: boolean;
  /** Earlier turns exist that `messages` does not hold yet. */
  older: boolean;
  /** Reads the turns before the oldest shown one; `since` reads back to that turn or message. */
  loadOlder: (since?: string) => Promise<boolean>;
  origin: ChatOrigin | null;
  questions: AgentQuestion[];
  tasks: AgentTask[];
  latest: AgentTask | null;
  parents: ReadonlyMap<string, string | null>;
  loadError: string | null;
  /** Waiting sends, when the thread queues them; null when it does not. */
  queue: AgentThreadQueueItem[] | null;
  /** The queued message predicted to start now that the turn before it ended. */
  startingTurn: PendingAgentWindowTurn | null;
  schedules: AgentSchedule[];
  watchers: WatcherRecord[];
  config: AgentRunConfig | null;
  picker: AgentPicker;
  skillSource: SkillSource | null;
  cardSource: CardSource;
  /** Cards from other projects name their project. */
  cardsRelayed: boolean;
  commentScope: CommentScope;
  draftKey: string | null;
  referencesKey: string | null;
  welcome: ThreadWelcome;
  /** The agent that ran a handed-off turn. */
  handoffAgentName: (threadId: string | null) => string;
  refresh: () => Promise<void>;
  refreshUpcoming: () => Promise<void>;
  reloadPicker: () => void;
  pickAgent: (agent: AgentRunConfig) => Promise<void>;
  start: (
    submission: ConversationTurnSubmission,
    requestId: string,
    delivery: SendDelivery,
  ) => Promise<string | QueuedSend | null>;
  control: (action: "pause" | "resume" | "retry", task: AgentTask) => Promise<void>;
  removeQueued: (item: QueuedMessage) => Promise<void>;
  rename: (title: string) => Promise<void>;
  setBrowser: (requested: boolean) => Promise<void>;
  stopWatcher: (watcherId: string) => Promise<void>;
}

/** Reloads that changed nothing keep their old value, so the transcript does not re-render. */
function unchanged<T>(previous: T | undefined, next: T): T {
  return previous !== undefined && JSON.stringify(previous) === JSON.stringify(next)
    ? previous
    : next;
}

const VIEW_PARTS = [
  "messages",
  "older",
  "origin",
  "questions",
  "latest",
  "queue",
  "finishedAt",
  "row",
] as const;

/**
 * A view with one reload's part laid over it; the same view when nothing changed.
 * A part without the transcript waits until a view exists.
 */
function withPart(previous: LoadedThread | null, part: Partial<LoadedThread>): LoadedThread | null {
  if (!previous && !part.messages) return previous;
  const next: LoadedThread = previous
    ? { ...previous }
    : {
        messages: [],
        older: false,
        origin: null,
        questions: [],
        latest: null,
        queue: [],
        finishedAt: null,
        row: "",
      };
  let moved = !previous;
  for (const key of VIEW_PARTS) {
    if (!(key in part)) continue;
    const value = unchanged(previous?.[key] ?? undefined, part[key]);
    if (value === next[key]) continue;
    (next as Record<(typeof VIEW_PARTS)[number], unknown>)[key] = value;
    moved = true;
  }
  return moved ? next : previous;
}

function rowToken(row: Pick<AgentThread, "latest_operation_id" | "last_finished_at">): string {
  return `${row.latest_operation_id ?? ""}|${row.last_finished_at ?? ""}`;
}

/** The newest turns of a read whose detail is not read yet, newest first. */
function undetailedTurns(
  threadId: string,
  transcript: ChatTranscript,
  latestId: string | null,
): string[] {
  const known = cachedTurnTasks(threadId);
  return [...new Set(transcript.messages.flatMap((item) => item.operation_id ?? []))]
    .filter((id) => id !== latestId && !known.has(id))
    .slice(-FIRST_DETAIL_TURNS)
    .reverse();
}

/** Reads a thread that is not open into its kept view, unless opening it read it first. */
async function readAhead(thread: AgentThread): Promise<void> {
  const id = thread.thread_id;
  const before = lastViews.get(id) ?? null;
  const owner = threadAgentWindowEndpoints(thread);
  const [transcript, questions, waiting] = await Promise.all([
    loadThreadTranscript(thread),
    loadThreadQuestions(thread),
    loadThreadQueue(thread),
  ]);
  const latestId = thread.latest_operation_id ?? latestTurnId(transcript.messages);
  const latest = latestId ? await owner.loadTask(latestId) : null;
  await readEach(undetailedTurns(id, transcript, latestId), TURN_DETAIL_READS, async (turnId) => {
    const task = await owner.loadTask(turnId).catch(() => null);
    if (task?.settled) cachedTurnTasks(id).set(turnId, task);
  });
  if ((lastViews.get(id) ?? null) !== before) return;
  const next = withPart(before, {
    origin: transcript.origin ?? null,
    questions,
    latest,
    queue: waiting.items,
    finishedAt: thread.last_finished_at,
    row: rowToken(thread),
    ...joinTail(before, transcript),
  });
  if (next) lastViews.set(id, next);
}

/**
 * Reads the most recently active threads before the member opens them, one at a time:
 * those opened before or unread whose row moved past the kept view. A failed read waits
 * for the next move; opening the thread reads it anyway.
 */
export function useThreadReadAhead(threads: AgentThread[] | null, openId: string | null) {
  const current = useRef({ threads, openId });
  current.current = { threads, openId };
  const tried = useRef(new Map<string, string>());
  const reading = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useEffect(() => {
    if (reading.current) return;
    const next = () =>
      [...(current.current.threads ?? [])]
        .filter((thread) => !thread.archived && thread.thread_id !== current.current.openId)
        .sort((left, right) =>
          (right.last_activity_at ?? "").localeCompare(left.last_activity_at ?? ""),
        )
        .slice(0, CHAT_PREFETCH_TRANSCRIPTS)
        .find((thread) => {
          const kept = lastViews.get(thread.thread_id);
          const row = rowToken(thread);
          return (
            (kept || thread.unread) &&
            kept?.row !== row &&
            tried.current.get(thread.thread_id) !== row
          );
        });
    const run = async () => {
      for (let thread = next(); thread && mounted.current; thread = next()) {
        tried.current.set(thread.thread_id, rowToken(thread));
        await readAhead(thread).catch(() => undefined);
      }
    };
    reading.current = true;
    void run().finally(() => {
      reading.current = false;
    });
  }, [threads, openId]);
}

/** A thread turn's request from the composer's submission; the thread stores its own session. */
function threadTurnRequest(submission: ConversationTurnSubmission): AgentThreadTurnRequest {
  const { config } = submission;
  return {
    message: submission.message.trim(),
    ...submission.attachments,
    ...(submission.compactFirst ? { compact_first: true } : {}),
    ...(submission.commentThreadIds?.length
      ? { comment_thread_ids: [...submission.commentThreadIds] }
      : {}),
    ...(submission.worktree
      ? {
          worktree: true,
          ...(submission.worktreeRepository
            ? { run_truth_scope: [submission.worktreeRepository] }
            : {}),
        }
      : {}),
    ...(submission.worktreeIntegration
      ? { worktree_integration: submission.worktreeIntegration }
      : {}),
    ...skillInvocationFields(
      submission.skills ?? EMPTY_SKILL_SELECTION,
      submission.providerSkillNames ?? [],
    ),
    ...(config.provider ? { provider: config.provider } : {}),
    ...(config.model ? { model: config.model } : {}),
    ...(config.reasoning ? { reasoning: config.reasoning } : {}),
    fast: config.fast,
    timezone: browserTimezone(),
  } as AgentThreadTurnRequest;
}

/**
 * What the agent pick reads, the project's readiness or the backend machine's,
 * and its default: the project's Settings profile, or the Space machine's first
 * signed-in provider with that provider's first model.
 */
function useThreadPicker(thread: AgentThread | null): { picker: AgentPicker; reload: () => void } {
  const projectId = thread?.project_id ?? null;
  const { store } = useRefreshRuntime();
  const readinessResource = projectId ? readinessProfile(projectId) : null;
  const readiness = useResource(`thread-picker:${projectId ?? ""}`, readinessResource);
  const [space, setSpace] = useState<AgentPicker>(null);
  /** A sign-in from Settings changes readiness after mount; opening the pick reads it again. */
  const [reads, setReads] = useState(0);
  const readinessId = readinessResource ? resourceKeyId(readinessResource.key) : null;
  const reload = useCallback(() => {
    if (readinessId) store.invalidate(readinessId);
    else setReads((count) => count + 1);
  }, [readinessId, store]);
  const spaceThread = thread !== null && !projectId;
  useEffect(() => {
    if (!spaceThread) return;
    let current = true;
    const load = async (): Promise<AgentPicker> => {
      /** The Space thread runs on the backend's own machine, the one with no host. */
      const machine = (await loadSpaceMachines()).find((item) => !item.host);
      if (!machine) return null;
      /** Every registered provider is offered; a probe only annotates it. */
      const ready = Object.values(machine.provider_readiness) as ProviderReadiness[];
      const first =
        ready.find((item) => item.authenticated)?.provider ?? machine.providers[0]?.provider;
      if (!first) return null;
      const source = {
        provider_readiness: {
          [machine.machine_id]: machine.provider_readiness as Record<string, ProviderReadiness>,
        },
        registry: machine.providers,
      };
      const { model, reasoning = "" } = providerChange(
        providerModels(source, machine.machine_id, first),
        first,
        "",
      );
      return {
        source,
        value: { provider: first, model, reasoning, fast: false, run_on: machine.machine_id },
      };
    };
    /** Without readiness the pick stays away and the backend picks the provider. */
    load()
      .then((loaded) => current && setSpace(loaded))
      .catch(() => current && setSpace(null));
    return () => {
      current = false;
    };
  }, [spaceThread, reads]);
  const loaded = readiness.value;
  const projectPicker = useMemo<AgentPicker>(
    () =>
      loaded
        ? {
            source: { provider_readiness: loaded.provider_readiness },
            value: profileRunConfig(loaded.agent_profiles.project_chat, loaded.run_on),
          }
        : null,
    [loaded],
  );
  return { picker: projectId ? projectPicker : thread ? space : null, reload };
}

/**
 * One member agent thread's data and actions for the agent view. The thread's
 * routes, Space or project, are the API module's choice; the view stays the same.
 * The view mounts one per thread, so nothing here answers for another thread.
 */
export function useAgentThread({
  thread,
  threads,
  project,
  actorId,
  revision,
  onThreadChanged,
  linesRef,
}: {
  thread: AgentThread | null;
  threads?: readonly AgentThread[];
  project?: ProjectSnapshot | null;
  actorId: string | null;
  revision: string | null;
  onThreadChanged?: (thread: AgentThread) => void;
  linesRef: RefObject<HTMLDivElement | null>;
}): AgentThreadFeed | null {
  const threadId = thread?.thread_id ?? null;
  const projectId = thread?.project_id ?? null;
  const threadRef = useRef(thread);
  threadRef.current = thread;
  const changed = useRef(onThreadChanged);
  changed.current = onThreadChanged;
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const [view, setView] = useState<LoadedThread | null>(() =>
    threadId ? (lastViews.get(threadId) ?? null) : null,
  );
  const [fresh, setFresh] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [schedules, setSchedules] = useState<AgentSchedule[]>(NO_SCHEDULES);
  const [watchers, setWatchers] = useState<WatcherRecord[]>(NO_WATCHERS);
  const [turnTasks, setTurnTasks] = useState<ReadonlyMap<string, AgentTask>>(
    () => new Map(threadId ? turnTaskCache.get(threadId) : undefined),
  );
  const [lineage, setLineage] = useState<ReadonlyMap<string, string | null>>(() => new Map());
  const [spaceSkills, setSpaceSkills] = useState<SkillSource | null>(null);
  const { picker, reload: reloadPicker } = useThreadPicker(thread);
  const { scheduler } = useRefreshRuntime();
  const [starting, setStarting] = useState<{
    item: QueuedMessage;
    after: string;
    revision: string | null;
  } | null>(null);
  const [recovering, setRecovering] = useState<{
    operationId: string;
    action: "resume" | "retry";
  } | null>(null);
  const recoveryInFlight = useRef(false);
  /** An unanswered recovery keeps its request id, so asking again cannot start a second one. */
  const recoveryRequestIds = useRef(new Map<string, string>());
  /** The revision current when the shown transcript's read began. */
  const [readRevision, setReadRevision] = useState<string | null | undefined>(undefined);
  const revisionRef = useRef(revision);
  revisionRef.current = revision;
  const endpoints = useMemo(
    () => (thread ? threadAgentWindowEndpoints(thread) : null),
    /** The routes follow the thread's identity, not its changing row. */
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed by id and project
    [threadId, projectId],
  );
  const endpointsRef = useRef(endpoints);
  endpointsRef.current = endpoints;
  const graph = useResource(
    `agent-window:${threadId ?? ""}:references`,
    projectId && !project ? graphProfile(projectId) : null,
  );
  const snapshot = project ?? graph.value ?? null;

  const messages = view?.messages ?? null;
  const readLatest = view?.latest ?? null;
  const latest = useMemo(
    () =>
      readLatest && recovering?.operationId === readLatest.operation_id
        ? { ...readLatest, action_pending: recovering.action }
        : readLatest,
    [readLatest, recovering],
  );
  const viewRef = useRef(view);
  viewRef.current = view;

  /** A newer turn can end an older turn's branchability, so each read names the latest it saw. */
  const readAtLatest = useRef(new Map<string, string | null>());
  const readTurnDetail = useCallback(async (operationId: string) => {
    const owner = endpointsRef.current;
    const current = threadRef.current;
    if (!owner || !current) return;
    const task = await owner.loadTask(operationId).catch(() => null);
    if (!task?.settled) return;
    cachedTurnTasks(current.thread_id).set(operationId, task);
    if (alive.current) setTurnTasks((known) => new Map(known).set(operationId, task));
  }, []);
  const failures = useRef(0);
  /** A reload of this mount has answered, so the view is no longer only the kept one. */
  const opened = useRef(false);
  /** The thread row a reload last read, so the row's own change does not read it twice. */
  const readRow = useRef<string | null>(null);

  /** Every answer older than one already shown is dropped. */
  const seq = useRef({ started: 0, shown: 0 });
  /** A send's own turn leads until the thread row reports a newer latest turn. */
  const sentTurn = useRef<{ operationId: string; after: string | null } | null>(null);
  const refresh = useCallback(async () => {
    const current = threadRef.current;
    const owner = endpointsRef.current;
    if (!current || !owner) return;
    const mine = ++seq.current.started;
    const readingRevision = revisionRef.current;
    readRow.current = rowToken(current);
    const publish = (
      part: Partial<LoadedThread>,
      sameTurnOnly = false,
      tail: ChatTranscript | null = null,
    ) => {
      if (!alive.current || mine < seq.current.shown) return;
      seq.current.shown = mine;
      setView((previous) => {
        if (sameTurnOnly && previous?.latest?.operation_id !== part.latest?.operation_id)
          return previous;
        const next = withPart(previous, tail ? { ...part, ...joinTail(previous, tail) } : part);
        if (next && next !== previous) lastViews.set(current.thread_id, next);
        return next;
      });
    };
    const sent = sentTurn.current;
    /** A running project turn writes its member message only when it settles. */
    const knownTurn =
      sent && sent.after === current.latest_operation_id
        ? sent.operationId
        : current.latest_operation_id;
    try {
      const transcriptRead = loadThreadTranscript(current);
      const readTask = async (turnId: string | null) => {
        const task = turnId ? await owner.loadTask(turnId) : null;
        publish({ latest: task }, true);
        return task;
      };
      const latestRead = knownTurn
        ? readTask(knownTurn)
        : transcriptRead.then((transcript) => readTask(latestTurnId(transcript.messages)));
      const [transcript, asked, waiting, latestTask] = await Promise.all([
        transcriptRead,
        loadThreadQuestions(current),
        loadThreadQueue(current),
        latestRead,
      ]);
      if (!alive.current || mine < seq.current.shown) return;
      if (!viewRef.current) {
        const latestId = latestTask?.operation_id ?? null;
        const newest = undetailedTurns(current.thread_id, transcript, latestId);
        for (const id of newest) readAtLatest.current.set(id, latestId);
        await Promise.race([
          readEach(newest, TURN_DETAIL_READS, readTurnDetail),
          new Promise((resolve) => window.setTimeout(resolve, FIRST_DETAIL_WAIT_MS)),
        ]);
        if (!alive.current || mine < seq.current.shown) return;
      }
      publish(
        {
          origin: transcript.origin ?? null,
          questions: asked,
          latest: latestTask,
          queue: waiting.items,
          finishedAt: current.last_finished_at,
          row: rowToken(current),
        },
        false,
        transcript,
      );
      setFresh(true);
      opened.current = true;
      setReadRevision(readingRevision);
      failures.current = 0;
      setLoadError(null);
    } catch (failure) {
      if (!alive.current || mine < seq.current.shown) return;
      failures.current += 1;
      const behind = !opened.current && viewRef.current?.row !== rowToken(current);
      if (!viewRef.current || behind || failures.current >= REFRESH_FAILURES_SHOWN)
        setLoadError(errorMessage(failure));
    }
  }, [readTurnDetail]);
  /** The oldest shown line an older read is in flight for. */
  const olderRead = useRef<string | null>(null);
  const loadOlder = useCallback(async (since?: string) => {
    const current = threadRef.current;
    const first = viewRef.current?.older ? viewRef.current.messages[0]?.message_id : undefined;
    if (!current || !first || olderRead.current === first) return false;
    olderRead.current = first;
    try {
      const page = await loadThreadTranscript(current, undefined, first, since);
      if (!alive.current) return true;
      setView((previous) => {
        if (previous?.messages[0]?.message_id !== first || !page.messages.length) return previous;
        const next = {
          ...previous,
          messages: [...page.messages, ...previous.messages],
          older: page.older ?? false,
        };
        lastViews.set(current.thread_id, next);
        return next;
      });
    } catch (failure) {
      if (alive.current) setLoadError(errorMessage(failure));
    } finally {
      if (olderRead.current === first) olderRead.current = null;
    }
    return true;
  }, []);
  /** Watermark moves reload one at a time; a move during a reload runs it once more after. */
  const reloading = useRef<{ again: boolean } | null>(null);
  const reloadOnce = useCallback(async () => {
    if (reloading.current) {
      reloading.current.again = true;
      return;
    }
    const entry = { again: false };
    reloading.current = entry;
    do {
      entry.again = false;
      await refresh();
    } while (entry.again && alive.current);
    reloading.current = null;
  }, [refresh]);

  /** A hidden view shown again takes what was read ahead while it was away, before it paints. */
  useLayoutEffect(() => {
    if (!threadId) return;
    opened.current = false;
    setFresh(false);
    const kept = lastViews.get(threadId);
    if (!kept || kept === viewRef.current) return;
    seq.current.shown = ++seq.current.started;
    setView(kept);
    setTurnTasks(new Map(turnTaskCache.get(threadId)));
  }, [threadId]);

  const refreshUpcoming = useCallback(async () => {
    const current = threadRef.current;
    if (!current) return;
    const [list, watching] = await Promise.allSettled([
      loadThreadSchedules(current.thread_id),
      loadThreadWatchers(current),
    ]);
    if (!alive.current) return;
    if (list.status === "fulfilled") setSchedules(list.value.schedules);
    if (watching.status === "fulfilled") setWatchers(watching.value);
  }, []);

  useEffect(() => {
    if (!threadId) return;
    void reloadOnce();
    void refreshUpcoming();
  }, [reloadOnce, refreshUpcoming, threadId, revision]);

  /** The view reads start with the watermark move; the list's newer row reads the view again. */
  const rowLatest = thread?.latest_operation_id ?? null;
  const rowFinishedAt = thread?.last_finished_at ?? null;
  const shownRow = useRef({ threadId, rowLatest, rowFinishedAt });
  useEffect(() => {
    const before = shownRow.current;
    shownRow.current = { threadId, rowLatest, rowFinishedAt };
    if (
      threadId &&
      before.threadId === threadId &&
      (before.rowLatest !== rowLatest || before.rowFinishedAt !== rowFinishedAt) &&
      readRow.current !==
        rowToken({ latest_operation_id: rowLatest, last_finished_at: rowFinishedAt })
    )
      void reloadOnce();
  }, [reloadOnce, threadId, rowLatest, rowFinishedAt]);

  /**
   * While a turn runs, only its task is read, one read at a time and never while the
   * page is hidden; its settling reloads the thread for the outcome.
   */
  const liveTaskId = latest?.active ? latest.operation_id : null;
  useEffect(() => (liveTaskId ? scheduler.quicken() : undefined), [liveTaskId, scheduler]);
  useEffect(() => {
    const owner = endpointsRef.current;
    if (!liveTaskId || !owner || !threadId) return;
    let stopped = false;
    let reading = false;
    let timer: number | undefined;
    const beat = async () => {
      window.clearTimeout(timer);
      if (stopped || reading || document.visibilityState === "hidden") return;
      reading = true;
      try {
        const task = await owner.loadTask(liveTaskId);
        if (stopped) return;
        setView((known) => {
          if (known?.latest?.operation_id !== liveTaskId) return known;
          const next = withPart(known, { latest: task });
          if (next && next !== known) lastViews.set(threadId, next);
          return next;
        });
        if (!task.active) {
          const next = viewRef.current?.queue[0];
          if (
            next?.kind === "message" &&
            !next.sent &&
            !next.refusal_reason &&
            !task.paused &&
            !task.failed &&
            !task.limit_reset
          )
            setStarting({ item: next, after: liveTaskId, revision: revisionRef.current });
          void refresh();
        }
      } catch {
        /** The next beat reads it again. */
      } finally {
        reading = false;
      }
      if (!stopped) timer = window.setTimeout(() => void beat(), LIVE_POLL_MS);
    };
    const onVisibility = () => void beat();
    document.addEventListener("visibilitychange", onVisibility);
    void beat();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [liveTaskId, refresh, threadId]);

  const queued = starting
    ? view?.queue.find(
        (item) => item.kind === "message" && item.queue_id === starting.item.queue_id,
      )
    : undefined;
  const startEnded =
    starting !== null &&
    ((latest?.operation_id ?? null) !== starting.after ||
      (queued?.kind === "message" &&
        (Boolean(queued.refusal_reason) ||
          (readRevision !== undefined && readRevision !== starting.revision))));
  useEffect(() => {
    if (startEnded) setStarting(null);
  }, [startEnded]);
  const startingItem = starting && !startEnded ? starting.item : null;
  const startingTurn = useMemo<PendingAgentWindowTurn | null>(
    () =>
      startingItem && {
        clientId: `queued:${startingItem.queue_id}`,
        operationId: startingItem.turn_id,
        text: startingItem.message,
        timestamp: startingItem.created_at,
        mode: "work",
        attachments: [],
      },
    [startingItem],
  );

  const knownTasks = useMemo(() => (threadId ? cachedTurnTasks(threadId) : null), [threadId]);
  if (readLatest?.settled) knownTasks?.set(readLatest.operation_id, readLatest);
  const tasks = useMemo(() => {
    const ids = new Set(messages?.map((message) => message.operation_id) ?? []);
    const result = [...ids].flatMap((id) => {
      const task =
        id && id !== latest?.operation_id ? (turnTasks.get(id) ?? knownTasks?.get(id)) : undefined;
      return task ? [task] : [];
    });
    if (latest) result.push(latest);
    return result;
  }, [latest, messages, knownTasks, turnTasks]);

  /** A Resume or Retry names only its parent; the chain tells which turn it continues. */
  let unlinked = latest?.parent_operation_id ?? null;
  while (unlinked && lineage.has(unlinked)) unlinked = lineage.get(unlinked) ?? null;
  useEffect(() => {
    const owner = endpointsRef.current;
    if (!unlinked || !owner) return;
    let current = true;
    owner.loadTask(unlinked).then(
      (task) =>
        current &&
        setLineage((known) =>
          new Map(known).set(task.operation_id, task.parent_operation_id ?? null),
        ),
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [unlinked]);

  /**
   * A turn's detail loads once, when its row nears the view. A failed or unsettled
   * read is tried again only after the watermark moves.
   */
  const historyTurnIds = useMemo(
    () => new Set(messages?.flatMap((message) => message.operation_id ?? []) ?? []),
    [messages],
  );
  const nearTurns = useRef(new Set<string>());
  const [nearTurnArrived, setNearTurnArrived] = useState(0);
  useEffect(() => {
    for (const id of readAtLatest.current.keys())
      if (!knownTasks?.has(id)) readAtLatest.current.delete(id);
  }, [knownTasks, revision]);
  const latestId = latest?.operation_id ?? null;
  const latestIdRef = useRef(latestId);
  latestIdRef.current = latestId;
  useEffect(() => {
    const root = linesRef.current;
    if (!root || !threadId) return;
    const observer = new IntersectionObserver(
      (entries) => {
        let unread = false;
        for (const entry of entries) {
          const id = (entry.target as HTMLElement).dataset.taskId!;
          if (!entry.isIntersecting) nearTurns.current.delete(id);
          else if (!nearTurns.current.has(id)) {
            nearTurns.current.add(id);
            unread ||= readAtLatest.current.get(id) !== latestIdRef.current;
          }
        }
        if (unread) setNearTurnArrived((count) => count + 1);
      },
      { root, rootMargin: TURN_DETAIL_MARGIN },
    );
    for (const row of root.querySelectorAll<HTMLElement>(".agent-chat-view-line[data-task-id]"))
      observer.observe(row);
    return () => observer.disconnect();
  }, [linesRef, threadId, messages, tasks]);
  useEffect(() => {
    const order = [...historyTurnIds];
    const wanted = [...nearTurns.current]
      .filter(
        (id) =>
          historyTurnIds.has(id) && id !== latestId && readAtLatest.current.get(id) !== latestId,
      )
      .sort((left, right) => order.indexOf(right) - order.indexOf(left));
    if (!wanted.length) return;
    for (const id of wanted) readAtLatest.current.set(id, latestId);
    void readEach(wanted, TURN_DETAIL_READS, readTurnDetail);
  }, [nearTurnArrived, historyTurnIds, latestId, readTurnDetail]);

  /** Reading marks the thread read through the turn its reloaded transcript shows. */
  const newest = view?.finishedAt ?? null;
  const unread = thread?.unread ?? false;
  useEffect(() => {
    if (!threadId || !unread || !newest || !fresh) return;
    markThreadRead(threadId, newest).then(
      (row) => changed.current?.(row),
      () => undefined,
    );
  }, [unread, threadId, fresh, newest]);

  useEffect(() => {
    if (!threadId || projectId || spaceSkills) return;
    loadSpaceSkills().then(
      (skills) => alive.current && setSpaceSkills(skills),
      () => undefined,
    );
  }, [threadId, projectId, spaceSkills]);

  const commentScope = useMemo<CommentScope>(
    () =>
      projectId
        ? { kind: "project", projectId, threadId: threadId ?? undefined }
        : { kind: "space", threadId: threadId ?? "" },
    [projectId, threadId],
  );
  const original = thread?.is_default ?? true;
  const cardSource = useMemo<CardSource>(
    () => ({ threadId: projectId || !original ? threadId : null }),
    [projectId, original, threadId],
  );

  if (!thread || !endpoints) return null;
  /**
   * The thread stores its pick and every turn runs it, retries and wakes included;
   * until the member picks, the default shows and the next send stores it. A send
   * stores no machine, so that pick runs on, and reads readiness from, the default's.
   */
  const config = thread.agent
    ? {
        ...thread.agent,
        fast: thread.agent.fast ?? false,
        run_on: thread.agent.run_on || picker?.value.run_on || "",
      }
    : (picker?.value ?? null);
  const showQueue = (edit: (items: AgentThreadQueueItem[]) => AgentThreadQueueItem[]) =>
    setView((known) => {
      if (!known) return known;
      const next = { ...known, queue: edit(known.queue) };
      lastViews.set(thread.thread_id, next);
      return next;
    });
  const after = async () => {
    if (alive.current) await refresh();
  };
  return {
    thread,
    endpoints,
    project: snapshot,
    messages,
    catchingUp:
      view !== null &&
      !fresh &&
      !loadError &&
      (view.row !== rowToken(thread) || Boolean(view.latest?.active)),
    older: view?.older ?? false,
    loadOlder,
    origin: view?.origin ?? null,
    questions: view?.questions ?? NO_QUESTIONS,
    tasks,
    latest,
    parents: lineage,
    loadError,
    queue: startingItem
      ? (view?.queue ?? NO_QUEUE).filter(
          (item) => item.kind !== "message" || item.queue_id !== startingItem.queue_id,
        )
      : (view?.queue ?? NO_QUEUE),
    startingTurn,
    schedules,
    watchers,
    config,
    picker,
    skillSource: projectId ? snapshot : spaceSkills,
    cardSource,
    cardsRelayed: !projectId && original,
    commentScope,
    draftKey: memberDraftKey(actorId, `agent-window:${endpoints.scopeKey}`),
    referencesKey: memberDraftKey(actorId, `agent-window-references:${endpoints.scopeKey}`),
    welcome: threadWelcome(
      thread,
      threads?.find((item) => item.project_id && item.live_state !== "closed")?.project_name ??
        null,
    ),
    handoffAgentName: (id) => {
      const target = threads?.find((item) => item.thread_id === id);
      return target?.agent_name ?? target?.project_name ?? "Project agent";
    },
    refresh,
    refreshUpcoming,
    reloadPicker,
    pickAgent: async (agent) => {
      const target = thread;
      changed.current?.({ ...target, agent });
      try {
        changed.current?.(await setThreadAgent(target.thread_id, agent));
      } catch (failure) {
        changed.current?.(target);
        throw failure;
      }
    },
    start: async (submission, requestId, delivery) => {
      const queue = delivery === "queue";
      const request = threadTurnRequest(submission);
      const target = thread;
      const at = new Date().toISOString();
      const isMine = (item: AgentThreadQueueItem) =>
        item.kind === "message" && item.queue_id === requestId;
      if (queue) {
        seq.current.shown = ++seq.current.started;
        showQueue((items) => [
          ...items,
          {
            kind: "message",
            queue_id: requestId,
            message: request.message,
            created_at: at,
            refusal_reason: null,
          },
        ]);
      } else if (delivery === "start")
        changed.current?.({
          ...target,
          live_state: "queued",
          chat_state: "working",
          last_activity_at: at,
        });
      let operationId: string | null = null;
      try {
        const sent =
          delivery === "start"
            ? await sendThreadTurn(target, request, requestId)
            : await queueThreadTurn(
                target,
                { ...request, ...(queue ? {} : { sent: true as const }) },
                requestId,
              );
        if (!queue && "queue_id" in sent) {
          void after();
          return sent;
        }
        if ("queue_id" in sent)
          showQueue((items) =>
            items.map((item) => (isMine(item) ? { ...item, queue_id: sent.queue_id } : item)),
          );
        operationId = sent.operation_id;
        if (operationId) sentTurn.current = { operationId, after: target.latest_operation_id };
      } catch (failure) {
        if (queue) showQueue((items) => items.filter((item) => !isMine(item)));
        else if (delivery === "start") changed.current?.(target);
        throw failure;
      }
      void after();
      return operationId;
    },
    control: async (action, task) => {
      if (action === "pause") {
        try {
          await endpoints.control(task.operation_id, action, crypto.randomUUID());
        } finally {
          void after();
        }
        return;
      }
      if (recoveryInFlight.current) return;
      recoveryInFlight.current = true;
      const key = `${task.operation_id}:${action}`;
      const requestId = recoveryRequestIds.current.get(key) ?? crypto.randomUUID();
      recoveryRequestIds.current.set(key, requestId);
      setRecovering({ operationId: task.operation_id, action });
      try {
        const next = await endpoints.control(task.operation_id, action, requestId);
        recoveryRequestIds.current.delete(key);
        sentTurn.current = {
          operationId: next.operation_id,
          after: thread.latest_operation_id,
        };
        seq.current.shown = ++seq.current.started;
        if (alive.current)
          setView((known) => {
            if (known?.latest?.operation_id !== task.operation_id) return known;
            const shown = { ...known, latest: next };
            lastViews.set(thread.thread_id, shown);
            return shown;
          });
      } catch (failure) {
        if (failure instanceof ApiError && failure.status < 500)
          recoveryRequestIds.current.delete(key);
        throw failure;
      } finally {
        recoveryInFlight.current = false;
        setRecovering(null);
        void after();
      }
    },
    removeQueued: async (item) => {
      try {
        await removeQueuedTurn(thread, item.queue_id);
      } finally {
        void after();
      }
    },
    rename: async (title) => {
      const target = thread;
      changed.current?.({ ...target, agent_name: title });
      try {
        changed.current?.(await renameThread(target.thread_id, title));
      } catch (failure) {
        changed.current?.(target);
        throw failure;
      }
    },
    setBrowser: async (requested) => {
      const target = thread;
      changed.current?.({ ...target, browser_requested: requested });
      try {
        changed.current?.({ ...target, ...(await setThreadBrowser(target.thread_id, requested)) });
      } catch (failure) {
        changed.current?.(target);
        throw failure;
      }
    },
    stopWatcher: async (watcherId) => {
      await stopThreadWatcher(thread, watcherId);
      await refreshUpcoming();
    },
  };
}
