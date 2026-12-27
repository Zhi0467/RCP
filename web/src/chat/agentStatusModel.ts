import type {
  AgentCompaction,
  AgentStatus,
  AgentSubagent,
  AgentTask,
  AgentTaskRequest,
  ChatMessage,
  ProviderLimitReading,
  ProviderLimitWindow,
} from "../core/types";
import type { TaskTranscriptLine } from "../agents/agentTasks";
import { retryRefillsComposer, type ConversationAgentStatus } from "./chatWorkspace.ts";

export type NextTaskAction = "resume" | "retry";

/**
 * What an agent's card can do for its latest turn in one press. A Retry that
 * refills the composer is the open chat's to offer, and a chat that refuses
 * human turns offers nothing.
 */
export function nextTaskAction(
  status: Pick<ConversationAgentStatus, "state" | "latest">,
  refusesHumanTurns: boolean,
): NextTaskAction | null {
  const latest = status.latest;
  if (!latest || refusesHumanTurns) return null;
  if (status.state !== "failed" && status.state !== "stopped") return null;
  if (latest.can_resume) return "resume";
  return latest.can_retry && !retryRefillsComposer(latest) ? "retry" : null;
}

/** The task fields the status strip reads; a task or an older turn known only from history. */
export type StatusTask = Pick<
  AgentTask,
  | "operation_id"
  | "active"
  | "finished"
  | "native_session_id"
  | "runtime_id"
  | "runtime_label"
  | "agent_status"
  | "parent_operation_id"
  | "provider_limits"
  | "chat_session_resolution"
> & { request: Pick<AgentTaskRequest, "provider" | "model" | "session_id"> };

/** The chat's tasks and the turns that fell outside the bounded task list, known
 *  only from the transcript the chat route joined status into, in time order.
 *  A turn without status stays, so a later status-less turn is still the latest. */
export function chatStatusTasks(tasks: AgentTask[], messages: ChatMessage[]): StatusTask[] {
  const known = new Set(tasks.map((task) => task.operation_id));
  const history: { at: string; task: StatusTask }[] = [];
  for (const message of messages) {
    const operationId = message.operation_id;
    if (message.role !== "assistant" || !operationId || known.has(operationId)) continue;
    known.add(operationId);
    history.push({
      at: message.timestamp,
      task: {
        operation_id: operationId,
        active: false,
        finished: true,
        native_session_id: message.native_session_id,
        runtime_id: "",
        runtime_label: "",
        parent_operation_id: null,
        agent_status: message.agent_status ?? null,
        request: {
          provider: (message.provider as AgentTaskRequest["provider"]) ?? null,
          // The transcript names an unset model "provider-default"; a task leaves it null.
          model: message.model === "provider-default" ? null : message.model,
        },
      },
    });
  }
  return [...history, ...tasks.map((task) => ({ at: task.created_at, task }))]
    .sort((left, right) => Date.parse(left.at) - Date.parse(right.at))
    .map((entry) => entry.task);
}

export interface ChatCompaction extends AgentCompaction {
  operationId: string;
  /** 1-based position of the turn among the chat's tasks. */
  turn: number;
}

export interface AgentStatusView {
  task: StatusTask | null;
  contextTokens: number | null;
  contextWindow: number | null;
  autocompactTokens: number | null;
  compacting: boolean;
  subagents: AgentSubagent[];
  runningSubagents: number;
  compactions: ChatCompaction[];
  limits: ProviderLimitReading | null;
  /** The runtime the turn's session started on; a task names a placeholder before that. */
  runtime: string | null;
}

/** The chat's running or queued turn, else its newest turn; a paused turn leads only while newest. */
export function agentStatusTask(tasks: StatusTask[]): StatusTask | null {
  // A retry is a child attempt; its paused parent is no longer the current turn.
  const retried = new Set(tasks.map((task) => task.parent_operation_id).filter(Boolean));
  const current = tasks.filter((task) => !retried.has(task.operation_id));
  return lastWhere(current, (task) => task.active) ?? current.at(-1) ?? null;
}

/** The task's own window, else the newest one an earlier task of the chat
 *  learned for the same provider and model (Claude reports it at turn end). */
export function agentContextWindow(task: StatusTask, tasks: StatusTask[]): number | null {
  const own = task.agent_status?.context_window;
  if (own) return own;
  const match = lastEarlier(
    task,
    tasks,
    (candidate) =>
      Boolean(candidate.agent_status?.context_window) &&
      (candidate.request.provider ?? null) === (task.request.provider ?? null) &&
      (candidate.request.model ?? null) === (task.request.model ?? null),
  );
  return match?.agent_status?.context_window ?? null;
}

/** The task's own context, else the newest one an earlier turn of the same session
 *  reported, so the ring stays while a turn waits, starts, or ends without one. */
export function agentContextTokens(task: StatusTask, tasks: StatusTask[]): number | null {
  const own = task.agent_status?.context_tokens;
  if (own != null) return own;
  const match = lastEarlier(
    task,
    sessionTasks(task, tasks),
    (candidate) => candidate.agent_status?.context_tokens != null,
  );
  return match?.agent_status?.context_tokens ?? null;
}

/** The reading's windows whose reset is still ahead or unknown; null when none is left. */
function openWindows(reading: ProviderLimitReading | null | undefined, now = Date.now()) {
  const windows = (reading?.windows ?? []).filter(
    (window) => !window.resets_at || new Date(window.resets_at).getTime() > now,
  );
  return reading && windows.length ? { ...reading, windows } : null;
}

/** The task's sign-in reading, else the newest one an earlier turn on the same
 *  provider carried; a queued turn has no sign-in yet. */
export function agentProviderLimits(
  task: StatusTask,
  tasks: StatusTask[],
): ProviderLimitReading | null {
  const known = (candidate: StatusTask) => Boolean(candidate.provider_limits?.windows.length);
  if (known(task)) return openWindows(task.provider_limits);
  const provider = task.request.provider ?? null;
  const match = lastEarlier(
    task,
    tasks,
    (candidate) =>
      known(candidate) && (provider === null || candidate.request.provider === provider),
  );
  return openWindows(match?.provider_limits);
}

/** The turns up to this one that share its session: none before a fresh start, and
 *  none on another provider, which a turn still waiting for its session already shows. */
function sessionTasks(task: StatusTask, tasks: StatusTask[]): StatusTask[] {
  const provider = task.request.provider;
  const end = tasks.indexOf(task);
  let start = end;
  while (start > 0 && tasks[start].chat_session_resolution?.outcome !== "fresh") {
    const earlier = tasks[start - 1].request.provider;
    if (provider && earlier && earlier !== provider) break;
    start -= 1;
  }
  return tasks.slice(start, end + 1);
}

function lastEarlier(
  task: StatusTask,
  tasks: StatusTask[],
  predicate: (candidate: StatusTask) => boolean,
): StatusTask | null {
  const index = tasks.indexOf(task);
  return lastWhere(index < 0 ? tasks : tasks.slice(0, index), predicate);
}

function lastWhere<T>(items: T[], predicate: (item: T) => boolean): T | null {
  for (let index = items.length - 1; index >= 0; index -= 1)
    if (predicate(items[index])) return items[index];
  return null;
}

export function chatCompactions(tasks: StatusTask[]): ChatCompaction[] {
  return tasks.flatMap((task, index) =>
    (task.agent_status?.compactions ?? []).map((compaction) => ({
      ...compaction,
      operationId: task.operation_id,
      turn: index + 1,
    })),
  );
}

export function runningSubagentCount(status: AgentStatus | null | undefined): number {
  return (status?.subagents ?? []).filter((subagent) => subagent.state === "running").length;
}

export function agentStatusView(tasks: StatusTask[]): AgentStatusView | null {
  const task = agentStatusTask(tasks);
  if (!task) return null;
  const status = task.agent_status;
  return {
    task,
    contextTokens: agentContextTokens(task, tasks),
    contextWindow: agentContextWindow(task, tasks),
    autocompactTokens: status?.autocompact_tokens ?? null,
    compacting: Boolean(status?.compacting),
    subagents: status?.subagents ?? [],
    runningSubagents: runningSubagentCount(status),
    compactions: chatCompactions(tasks),
    limits: agentProviderLimits(task, tasks),
    runtime: (task.native_session_id && task.runtime_label) || null,
  };
}

/** Fraction of the window in use, clamped to [0, 1]; null when either side is unknown. */
/** The window the provider reported, else the machine's auto-compact threshold. */
export function contextScale(view: AgentStatusView): number | null {
  return view.contextWindow || view.autocompactTokens || null;
}

export function contextFraction(view: AgentStatusView): number | null {
  const scale = contextScale(view);
  if (view.contextTokens == null || !scale) return null;
  return Math.min(1, Math.max(0, view.contextTokens / scale));
}

/** 119k, 1.2M, 850. */
export function formatTokens(value: number): string {
  if (value < 1000) return String(Math.round(value));
  if (value < 1_000_000) return `${Math.round(value / 1000)}k`;
  const millions = value / 1_000_000;
  return `${Number.isInteger(millions) ? millions : millions.toFixed(1)}M`;
}

export interface CompactionAnchor {
  placement: "before" | "after";
  compactions: AgentCompaction[];
}

/**
 * Where each compacted turn's divider goes: before the turn's first agent-side
 * line, or after its last line when the turn has only its prompt so far.
 */
export function compactionAnchors(
  lines: TaskTranscriptLine[],
  tasks: StatusTask[],
): Map<string, CompactionAnchor> {
  const anchors = new Map<string, CompactionAnchor>();
  for (const task of tasks) {
    const compactions = task.agent_status?.compactions ?? [];
    if (!compactions.length) continue;
    const own = lines.filter((line) => line.taskId === task.operation_id);
    const reply = own.find((line) => line.role !== "human" && line.role !== "wake");
    if (reply) anchors.set(reply.lineId, { placement: "before", compactions });
    else if (own.length) anchors.set(own.at(-1)!.lineId, { placement: "after", compactions });
  }
  return anchors;
}

/** A window this far used turns the context chip amber. */
export const NEAR_LIMIT = 0.9;
/** Within this many days a reset names its weekday; later ones name the date. */
const LIMIT_RESET_WEEKDAY_DAYS = 6;

/** The most-used window, or null. */
export function mostUsedWindow(view: AgentStatusView): ProviderLimitWindow | null {
  return (view.limits?.windows ?? []).reduce<ProviderLimitWindow | null>(
    (most, window) => (most && most.used >= window.used ? most : window),
    null,
  );
}

/** The most-used window past NEAR_LIMIT, or null. */
export function nearLimitWindow(view: AgentStatusView): ProviderLimitWindow | null {
  const most = mostUsedWindow(view);
  return most && most.used > NEAR_LIMIT ? most : null;
}

/** "2:10 PM" within a day, else the weekday. */
export function formatLimitReset(resetsAt: string, now = Date.now()): string {
  const at = new Date(resetsAt);
  const time = at.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (at.toDateString() === new Date(now).toDateString()) return time;
  if (at.getTime() - now < LIMIT_RESET_WEEKDAY_DAYS * 24 * 60 * 60 * 1000)
    return `${at.toLocaleDateString([], { weekday: "short" })} ${time}`;
  return at.toLocaleDateString([], { month: "short", day: "numeric" });
}

export function limitTitle(window: ProviderLimitWindow, now = Date.now()): string {
  const used = `${window.label} ${Math.round(window.used * 100)}% used`;
  return window.resets_at ? `${used} · resets ${formatLimitReset(window.resets_at, now)}` : used;
}
