import { TURN_REFUSAL_REASONS } from "../core/api.ts";
import { chatIdForTask } from "../chat/chatWorkspace.ts";
import { ARTIFACT_VIEWS } from "../core/types.ts";
import type {
  AgentArtifactDescriptor,
  ArtifactEditOutcome,
  ArtifactOmissions,
  AgentTask,
  ChatArtifactComments,
  ChatSentComments,
  AgentTaskKind,
  ChatMessage,
  ChatEpisodeNotice,
  MailboxWake,
  BrowserTurnStatus,
  ChatAttachmentDescriptor,
  ChatTrigger,
  ConversationMode,
  GraphUpdateResult,
  TaskTrigger,
  SteerReceipt,
  TurnOutcome,
} from "../core/types";

export interface TaskTranscriptLine {
  source?: ChatMessage["source"];
  senderName?: string | null;
  episode?: ChatEpisodeNotice | null;
  mailboxWake?: MailboxWake | null;
  questionId?: string | null;
  browserStatus?: BrowserTurnStatus | null;
  lineId: string;
  /** A `wake` is the prompt RCP wrote for its agent; its text is never shown as is. */
  role: "human" | "wake" | "agent" | "error" | "meta";
  text: string;
  taskId: string;
  timestamp: string;
  /** When the line happened; absent means its timestamp, null a reply still running. */
  shownAt?: string | null;
  artifacts?: AgentArtifactDescriptor[];
  artifactOmissions?: ArtifactOmissions;
  artifactEditOutcomes?: ArtifactEditOutcome[];
  attachments?: ChatAttachmentDescriptor[];
  artifactComments?: ChatArtifactComments | null;
  sentComments?: ChatSentComments | null;
  mode?: ConversationMode | null;
  trigger?: ChatTrigger;
  graphUpdate?: GraphUpdateResult | null;
  turnOutcome?: TurnOutcome | null;
  steering?: SteerReceipt | null;
  /** A steer into its turn whose receipt has not come back. */
  steerSending?: boolean;
  /** Holds the live progress of a running turn the human did not type. */
  running?: boolean;
}

/** A turn's own input, from a member or from RCP, rather than what its agent did. */
export function isPromptLine(line: TaskTranscriptLine): boolean {
  return line.role === "human" || line.role === "wake";
}

export const MAILBOX_WAKE_LABEL: Record<MailboxWake, string> = {
  episode_mail: "Episode mail",
  bulletin_mention: "Bulletin mention",
};

export function isActiveTask(task: AgentTask): boolean {
  return task.active;
}

/** Style follows the answers the projection published, never a status of its own. */
export function agentTaskTone(task: AgentTask): "running" | "failed" | "paused" | "succeeded" {
  if (task.failed) return "failed";
  if (task.awaiting_human) return "paused";
  if (task.active) return "running";
  return "succeeded";
}

export function taskStatusLabel(task: AgentTask): string {
  return task.status_label;
}

export function projectActivityTask(
  tasks: AgentTask[],
  observedTaskId: string | null,
): AgentTask | null {
  const active = tasks.find(isActiveTask);
  if (active) return active;
  const continuedTaskIds = new Set(
    tasks.flatMap((task) => (task.parent_operation_id ? [task.parent_operation_id] : [])),
  );
  const paused = tasks.find((task) => task.paused && !continuedTaskIds.has(task.operation_id));
  if (paused) return paused;
  if (!observedTaskId) return null;
  const observed = tasks.find((task) => task.operation_id === observedTaskId);
  if (!observed) return null;
  const byId = new Map(tasks.map((task) => [task.operation_id, task]));
  const descendants = tasks
    .filter((task) => task.operation_id !== observed.operation_id)
    .filter((task) => hasAncestor(task, observed.operation_id, byId))
    .sort(compareTaskTime);
  const latestDescendant = descendants.at(-1);
  if (latestDescendant) {
    if (latestDescendant.settled) return null;
    return latestDescendant;
  }
  return observed;
}

export function taskKindLabel(kind: AgentTaskKind): string {
  if (kind === "artifact_edit") return "Artifact edit";
  switch (kind) {
    case "seed":
      return "Seed project graph";
    case "refresh":
      return "Refresh project graph";
    case "node_chat":
      return "Node conversation";
    case "project_chat":
      return "Project conversation";
    case "paper_coach":
      return "Writing coach";
    case "auto_research":
      return "Auto-research";
    case "branch_merge":
      return "Branch merge";
  }
}

/** The turn as a member reads it: their first line, else what woke it or its kind of run. */
export function turnTitle(task: AgentTask): string {
  if (task.request.chat_wake) return MAILBOX_WAKE_LABEL[task.request.chat_wake.kind];
  if (task.request.trigger === "watcher")
    return task.request.source === "handoff_report" ? "Handoff" : "Watcher";
  const message = textValue(task.request.message);
  return message ? message.trim().split("\n", 1)[0] : taskKindLabel(task.kind);
}

/** Every attempt of `task`'s turn, its Retry and Resume lineage, newest first. */
export function turnAttempts(task: AgentTask, tasks: readonly AgentTask[]): AgentTask[] {
  const byId = new Map(tasks.map((item) => [item.operation_id, item]));
  byId.set(task.operation_id, task);
  const root = lineageRoot(task, byId);
  return [...byId.values()]
    .filter((item) => lineageRoot(item, byId) === root)
    .sort((left, right) => compareTaskTime(right, left));
}

export interface TaskOwnerRow {
  key: string;
  /** An agent opens its conversation; the others open their newest turn's audit. */
  kind: "agent" | "episode" | "run";
  chatId: string | null;
  label: string;
  latest: AgentTask;
}

/**
 * One row per listed agent, per episode, and per remaining run, newest activity first.
 * A chat the member's list has is an agent row, whatever started its turns.
 */
export function taskOwnerRows(
  tasks: readonly AgentTask[],
  chatTitles: ReadonlyMap<string, string>,
): TaskOwnerRow[] {
  const byId = new Map(tasks.map((item) => [item.operation_id, item]));
  const rows = new Map<string, TaskOwnerRow>();
  for (const task of tasks) {
    const row = taskOwner(task, tasks, chatTitles, byId);
    const previous = rows.get(row.key);
    if (!previous || compareActivity(task, previous.latest) > 0) rows.set(row.key, row);
  }
  return [...rows.values()].sort((left, right) => compareActivity(right.latest, left.latest));
}

/** The name of whoever ran `task`, as its Project history row shows it. */
export function taskOwnerLabel(
  task: AgentTask,
  tasks: readonly AgentTask[],
  chatTitles: ReadonlyMap<string, string>,
): string {
  return taskOwner(task, tasks, chatTitles, new Map(tasks.map((item) => [item.operation_id, item])))
    .label;
}

function taskOwner(
  task: AgentTask,
  tasks: readonly AgentTask[],
  chatTitles: ReadonlyMap<string, string>,
  byId: ReadonlyMap<string, AgentTask>,
): TaskOwnerRow {
  const chatId = chatIdForTask(task);
  const title = chatId ? chatTitles.get(chatId) : undefined;
  if (chatId && title !== undefined) {
    return { key: `agent:${chatId}`, kind: "agent", chatId, label: title, latest: task };
  }
  if (task.episode_id) {
    return {
      key: `episode:${task.episode_id}`,
      kind: "episode",
      chatId: null,
      label: tasks.some(
        (item) => item.episode_id === task.episode_id && item.request.role === "orchestrator",
      )
        ? "Auto-research"
        : "Experiment",
      latest: task,
    };
  }
  if (chatId) {
    return {
      key: `agent:${chatId}`,
      kind: "run",
      chatId: null,
      label: taskKindLabel(task.kind),
      latest: task,
    };
  }
  return {
    key: `run:${lineageRoot(task, byId)}`,
    kind: "run",
    chatId: null,
    label: taskKindLabel(task.kind),
    latest: task,
  };
}

/** A Retry or Resume continues its parent as the next attempt of the same kind. */
function lineageRoot(task: AgentTask, byId: ReadonlyMap<string, AgentTask>): string {
  const seen = new Set<string>();
  let current = task;
  for (
    let parent = current.parent_operation_id ? byId.get(current.parent_operation_id) : undefined;
    parent &&
    !seen.has(parent.operation_id) &&
    parent.kind === current.kind &&
    current.attempt === parent.attempt + 1;
    parent = current.parent_operation_id ? byId.get(current.parent_operation_id) : undefined
  ) {
    seen.add(current.operation_id);
    current = parent;
  }
  return current.operation_id;
}

function compareActivity(left: AgentTask, right: AgentTask): number {
  return (
    comparableTime(left.updated_at) - comparableTime(right.updated_at) ||
    compareTaskTime(left, right)
  );
}

export function relatedChatTasks(
  tasks: AgentTask[],
  kind: "node_chat" | "project_chat",
  nodeId?: string | null,
  requestedChatId?: string | null,
): AgentTask[] {
  if (requestedChatId)
    return tasks
      .filter(
        (task) =>
          task.request.chat_id === requestedChatId &&
          (task.kind === kind ||
            task.request.chat_scope === "node" ||
            task.request.chat_scope === "project"),
      )
      .sort(compareTaskTime);
  const candidates = tasks
    .filter(
      (task) =>
        (task.kind === kind ||
          (task.kind === "artifact_edit" &&
            Boolean(task.request.chat_id) &&
            task.request.chat_scope === (kind === "project_chat" ? "project" : "node"))) &&
        (kind === "project_chat" || task.request.node_id === nodeId),
    )
    .sort(compareTaskTime);
  const latest = candidates.at(-1);
  if (!latest) return [];
  const chatId = textValue(latest.request.chat_id);
  return chatId ? candidates.filter((task) => task.request.chat_id === chatId) : [latest];
}

/**
 * Whether `task` is the newest of its class in a chat's `tasks`, so its failure
 * takes Retry. Artifact edits do not advance the conversation, so turns and edits
 * are compared only among themselves.
 */
export function isNewestOfTurnClass(task: AgentTask, tasks: readonly AgentTask[]): boolean {
  const edit = task.kind === "artifact_edit";
  const newest = tasks.filter((item) => (item.kind === "artifact_edit") === edit).at(-1);
  return newest?.operation_id === task.operation_id;
}

export function resumablePausedChatTask(tasks: AgentTask[]): AgentTask | null {
  const latest = tasks.at(-1);
  return latest?.paused && latest.can_resume ? latest : null;
}

export function chatTasksMissingFromHistory(
  tasks: AgentTask[],
  messages: ChatMessage[],
): AgentTask[] {
  const persistedOperationIds = new Set(
    messages.flatMap((message) =>
      message.operation_id && !message.steering ? [message.operation_id] : [],
    ),
  );
  // Operation id is the turn identity. Matching by prompt text loses one of
  // two legitimate turns when the human sends the same message twice.
  return tasks.filter((task) => !persistedOperationIds.has(task.operation_id));
}

export function chatMessageTranscriptLine(message: ChatMessage): TaskTranscriptLine {
  return {
    lineId: `message:${message.message_id}`,
    source: message.source,
    senderName: message.sender_name,
    episode: message.episode,
    mailboxWake: message.mailbox_wake,
    questionId: message.question_id,
    role:
      message.role !== "user" || message.trigger === "agent"
        ? "agent"
        : message.trigger === "watcher" || message.mailbox_wake
          ? "wake"
          : "human",
    text: message.text,
    taskId: message.operation_id ?? message.message_id,
    timestamp: message.timestamp,
    shownAt: message.shown_at ?? message.timestamp,
    mode: message.mode,
    trigger: message.trigger,
    graphUpdate: message.graph_update,
    turnOutcome: message.turn_outcome,
    attachments: message.attachments,
    artifactComments: message.artifact_comments,
    sentComments: message.sent_comments,
    steering: message.steering,
    browserStatus: message.steering ? null : message.browser_status,
  };
}

export function reconcileChatHistoryArtifacts(
  messages: ChatMessage[],
  tasks: AgentTask[],
): TaskTranscriptLine[] {
  const lines = messages.map(chatMessageTranscriptLine);
  // Prefer the answer; a failed turn may only have its human request in history.
  const browserLineByOperation = new Map<string, TaskTranscriptLine>();
  for (const line of lines) {
    if (!line.browserStatus) continue;
    const previous = browserLineByOperation.get(line.taskId);
    if (!previous || (previous.role !== "agent" && line.role === "agent")) {
      if (previous) previous.browserStatus = null;
      browserLineByOperation.set(line.taskId, line);
    } else line.browserStatus = null;
  }
  const answerLineByOperationId = new Map<string, number>();
  messages.forEach((message, index) => {
    if (
      message.role === "assistant" &&
      message.operation_id &&
      !answerLineByOperationId.has(message.operation_id)
    ) {
      answerLineByOperationId.set(message.operation_id, index);
    }
  });
  tasks.forEach((task) => {
    const artifacts = taskArtifacts(task);
    const artifactOmissions = taskArtifactOmissions(task);
    const artifactEditOutcomes = taskArtifactEditOutcomes(task);
    const lineIndex = answerLineByOperationId.get(task.operation_id);
    if (lineIndex !== undefined) {
      lines[lineIndex] = {
        ...lines[lineIndex],
        ...(artifacts.length ? { artifacts } : {}),
        ...(artifactOmissions ? { artifactOmissions } : {}),
        ...(artifactEditOutcomes.length ? { artifactEditOutcomes } : {}),
      };
      return;
    }
    // A steer can persist the human message before its answer. Preserve that
    // attempt, and any deliverables from a turn with no persisted answer.
    const operationMessages = messages.filter(
      (message) => message.operation_id === task.operation_id,
    );
    if (
      operationMessages.some((message) => message.role === "user" && !message.steering) &&
      (operationMessages.some((message) => message.steering) ||
        artifacts.length > 0 ||
        artifactOmissions !== undefined ||
        artifactEditOutcomes.length > 0 ||
        task.result?.turn_outcome ||
        (task.settled && taskResultMessages(task).length > 0) ||
        // A failed turn keeps its error row, which carries its Retry.
        (task.failed && task.error))
    ) {
      lines.push(...reconstructTaskTranscript([task]).filter((line) => !isPromptLine(line)));
    }
  });
  return lines;
}

export function reconstructTaskTranscript(tasks: AgentTask[]): TaskTranscriptLine[] {
  return [...tasks].sort(compareTaskTime).flatMap((task) => {
    const lines: TaskTranscriptLine[] = [];
    const legacy = task.kind === "paper_coach" ? textValue(task.result?.transcript) : null;
    if (legacy) {
      return [
        {
          lineId: `task:${task.operation_id}:transcript`,
          role: "agent",
          text: legacy,
          taskId: task.operation_id,
          timestamp: task.created_at,
          shownAt: task.finished_at ?? null,
        },
      ];
    }
    const message = textValue(task.request.message);
    const mode = conversationMode(task.request.mode);
    const trigger = taskTrigger(task.request.trigger);
    const source =
      task.request.source === "voice" ||
      task.request.source === "handoff" ||
      task.request.source === "slack"
        ? task.request.source
        : undefined;
    const graphUpdate = task.result?.graph_update ?? null;
    const turnOutcome = task.result?.turn_outcome ?? null;
    // A Paper refresh carries its source request but is not a new human message.
    if (
      message &&
      (trigger === "human" || trigger === "schedule") &&
      !task.request.refresh_source_task_id
    ) {
      const attachments = taskAttachments(task.request.attachments);
      lines.push({
        lineId: `task:${task.operation_id}:human`,
        source,
        questionId: task.question_id,
        role: task.request.chat_wake ? "wake" : "human",
        mailboxWake: task.request.chat_wake?.kind,
        text: message,
        taskId: task.operation_id,
        timestamp: task.created_at,
        shownAt: task.created_at,
        mode,
        trigger,
        ...(attachments.length ? { attachments } : {}),
        artifactComments: task.artifact_comments,
        sentComments: task.request.sent_comments,
      });
    }
    const messages = taskResultMessages(task);
    const artifacts = taskArtifacts(task);
    const artifactOmissions = taskArtifactOmissions(task);
    const artifactEditOutcomes = taskArtifactEditOutcomes(task);
    messages.forEach((text, index) =>
      lines.push({
        lineId: `task:${task.operation_id}:answer:${index}`,
        role: "agent",
        text,
        taskId: task.operation_id,
        timestamp: task.created_at,
        shownAt: task.finished_at ?? null,
        mode,
        trigger,
        ...(index === messages.length - 1 && artifacts.length ? { artifacts } : {}),
        ...(index === messages.length - 1 && artifactOmissions ? { artifactOmissions } : {}),
        ...(index === messages.length - 1 && artifactEditOutcomes.length
          ? { artifactEditOutcomes }
          : {}),
        ...(index === messages.length - 1 && graphUpdate ? { graphUpdate } : {}),
        ...(index === messages.length - 1 && turnOutcome ? { turnOutcome } : {}),
      }),
    );
    if (
      !messages.length &&
      (artifacts.length ||
        artifactOmissions ||
        artifactEditOutcomes.length ||
        turnOutcome ||
        (graphUpdate && graphUpdate.status !== "none"))
    ) {
      lines.push({
        lineId: `task:${task.operation_id}:deliverables`,
        role: "agent",
        text: "",
        taskId: task.operation_id,
        timestamp: task.created_at,
        shownAt: task.finished_at ?? null,
        mode,
        trigger,
        ...(artifacts.length ? { artifacts } : {}),
        ...(artifactOmissions ? { artifactOmissions } : {}),
        ...(artifactEditOutcomes.length ? { artifactEditOutcomes } : {}),
        ...(graphUpdate ? { graphUpdate } : {}),
        ...(turnOutcome ? { turnOutcome } : {}),
      });
    }
    const graphOnlyRejection = task.settled && graphUpdate?.status === "rejected";
    if (task.error && !graphOnlyRejection) {
      lines.push({
        lineId: `task:${task.operation_id}:error`,
        role: "error",
        // A refusal recorded as a stable code reads as the composer's own text.
        text: Object.hasOwn(TURN_REFUSAL_REASONS, task.error)
          ? TURN_REFUSAL_REASONS[task.error]
          : task.error,
        taskId: task.operation_id,
        timestamp: task.created_at,
        shownAt: task.finished_at ?? task.created_at,
        trigger,
      });
    } else if (task.awaiting_human) {
      lines.push({
        lineId: `task:${task.operation_id}:status`,
        role: task.failed ? "error" : "meta",
        text: task.status_message,
        taskId: task.operation_id,
        timestamp: task.created_at,
        shownAt: task.finished_at ?? task.created_at,
        trigger,
      });
    }
    // A watcher wake or episode turn has no human line to carry its progress,
    // so until it produces output the chat would show nothing at all.
    if (!lines.length && trigger !== "human" && task.active) {
      lines.push({
        lineId: `task:${task.operation_id}:running`,
        role: "agent",
        text: "",
        taskId: task.operation_id,
        timestamp: task.created_at,
        mode,
        trigger,
        running: true,
      });
    }
    return lines;
  });
}

function taskResultMessages(task: AgentTask): string[] {
  return Array.isArray(task.result?.messages)
    ? task.result.messages.filter(
        (item): item is string => typeof item === "string" && item.trim().length > 0,
      )
    : [];
}

function taskAttachments(value: unknown): ChatAttachmentDescriptor[] {
  if (!Array.isArray(value)) return [];
  return value.filter(
    (item): item is ChatAttachmentDescriptor =>
      typeof item === "object" &&
      item !== null &&
      typeof item.attachment_id === "string" &&
      typeof item.name === "string" &&
      typeof item.media_type === "string" &&
      typeof item.size === "number" &&
      typeof item.expires_at === "string",
  );
}

/** The provider's notice for a pause RCP asked for: a person pressed Stop. */
const REQUESTED_PAUSE_NOTICE = "Provider process paused.";

/** A paused turn's line, in a person's words when they stopped it. */
export function stoppedByMember(task: AgentTask): boolean {
  return task.status_message === REQUESTED_PAUSE_NOTICE;
}

export function pausedTaskText(task: AgentTask): string {
  return stoppedByMember(task) ? "Stopped." : task.status_message;
}

/**
 * A Resume or Retry continues its turn: when an earlier attempt already shows the
 * member's message, the continuation's own copy of it is left out.
 */
export function withoutRepeatedTurnPrompts(
  lines: TaskTranscriptLine[],
  parentOf: ReadonlyMap<string, string | null>,
): TaskTranscriptLine[] {
  const prompted = new Set(
    lines.flatMap((line) =>
      isPromptLine(line) && !line.steering && !line.steerSending && !line.questionId
        ? [line.taskId]
        : [],
    ),
  );
  return lines.filter((line) => {
    if (!isPromptLine(line) || !line.lineId.startsWith("task:")) return true;
    const seen = new Set<string>();
    for (let id = parentOf.get(line.taskId); id && !seen.has(id); id = parentOf.get(id)) {
      if (prompted.has(id)) return false;
      seen.add(id);
    }
    return true;
  });
}

/**
 * Each line's row identity: a turn's request and answers keep one key whether they
 * come from the send, the task or the transcript, so a row is never drawn twice.
 * Steers, question answers and status lines keep their own ids.
 */
export function transcriptRowKeys(
  lines: readonly TaskTranscriptLine[],
  pending: { clientId: string; operationId?: string } | null = null,
): Map<string, string> {
  const keys = new Map<string, string>();
  const counts = new Map<string, number>();
  for (const line of lines) {
    if (
      line.steering ||
      line.steerSending ||
      line.questionId ||
      (line.role !== "human" && line.role !== "agent")
    ) {
      keys.set(line.lineId, line.lineId);
      continue;
    }
    const turn =
      pending?.operationId && line.taskId === pending.clientId ? pending.operationId : line.taskId;
    const slot = `turn:${turn}:${line.role}`;
    const index = counts.get(slot) ?? 0;
    counts.set(slot, index + 1);
    keys.set(line.lineId, `${slot}:${index}`);
  }
  return keys;
}

/** Each turn's last line from its agent's side, which carries the turn's details link. */
export function turnEndLineIds(lines: readonly TaskTranscriptLine[]): Set<string> {
  const last = new Map<string, string>();
  for (const line of lines) if (line.role !== "human") last.set(line.taskId, line.lineId);
  return new Set(last.values());
}

/** Chronological, except a turn's own output follows every steer of that turn: a
 *  reply is stamped with its turn's start but answers what was steered into it. */
export function orderTranscriptLines(lines: TaskTranscriptLine[]): TaskTranscriptLine[] {
  const lastSteer = new Map<string, number>();
  for (const line of lines)
    if (line.steering || line.steerSending)
      lastSteer.set(
        line.taskId,
        Math.max(lastSteer.get(line.taskId) ?? 0, comparableTime(line.timestamp)),
      );
  const at = (line: TaskTranscriptLine): [number, number] => {
    const time = comparableTime(line.timestamp);
    if (line.steering || line.steerSending || isPromptLine(line)) return [time, 0];
    return [Math.max(time, lastSteer.get(line.taskId) ?? time), 1];
  };
  return [...lines].sort((left, right) => {
    const [leftTime, leftAfter] = at(left);
    const [rightTime, rightAfter] = at(right);
    return leftTime - rightTime || (left.taskId === right.taskId ? leftAfter - rightAfter : 0);
  });
}

export function artifactUrl(
  projectId: string,
  taskId: string,
  artifactId: string,
  action: "content" | "preview" | "viewer" | "download" | "keep",
): string {
  return `/api/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/artifacts/${encodeURIComponent(artifactId)}/${action}`;
}

export function versionedArtifactContentUrl(
  projectId: string,
  taskId: string,
  artifactId: string,
  taskUpdatedAt: string,
): string {
  return `${artifactUrl(projectId, taskId, artifactId, "content")}?task_updated_at=${encodeURIComponent(taskUpdatedAt)}`;
}

/** The server resolves the chat binding; task or transcript session ids are history. */
export function resolvedChatSessionId(tasks: AgentTask[]): string | null {
  return [...tasks].sort(compareTaskTime).at(-1)?.current_chat_session_id ?? null;
}

function compareTaskTime(left: AgentTask, right: AgentTask): number {
  return (
    Date.parse(left.created_at) - Date.parse(right.created_at) ||
    left.operation_id.localeCompare(right.operation_id)
  );
}

function comparableTime(value: string): number {
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? 0 : parsed;
}

function hasAncestor(
  task: AgentTask,
  ancestorId: string,
  byId: ReadonlyMap<string, AgentTask>,
): boolean {
  const seen = new Set<string>();
  let parentId = task.parent_operation_id;
  while (parentId && !seen.has(parentId)) {
    if (parentId === ancestorId) return true;
    seen.add(parentId);
    parentId = byId.get(parentId)?.parent_operation_id ?? null;
  }
  return false;
}

function textValue(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value : null;
}

function conversationMode(value: unknown): ConversationMode | null {
  return value === "discuss" || value === "work" ? value : null;
}

function taskTrigger(value: unknown): TaskTrigger {
  return value === "experiment_run" ||
    value === "watcher" ||
    value === "orchestrator" ||
    value === "schedule"
    ? value
    : "human";
}

export function taskArtifacts(task: AgentTask): AgentArtifactDescriptor[] {
  if (!Array.isArray(task.result?.artifacts)) return [];
  return task.result.artifacts.filter(
    (item): item is AgentArtifactDescriptor =>
      typeof item === "object" &&
      item !== null &&
      typeof item.artifact_id === "string" &&
      typeof item.name === "string" &&
      typeof item.media_type === "string" &&
      (ARTIFACT_VIEWS as readonly string[]).includes(item.view) &&
      typeof item.available === "boolean" &&
      (item.unavailable_reason === null || typeof item.unavailable_reason === "string") &&
      typeof item.can_open === "boolean" &&
      typeof item.can_download === "boolean" &&
      typeof item.can_keep === "boolean" &&
      typeof item.can_discuss === "boolean",
  );
}

/** Only outcomes the reader would otherwise miss; a published version shows itself. */
export function taskArtifactEditOutcomes(task: AgentTask): ArtifactEditOutcome[] {
  const values = task.result?.artifact_edit_outcomes;
  return Array.isArray(values)
    ? values.filter(
        (value) =>
          !!value &&
          typeof value === "object" &&
          ["published", "unchanged", "failed", "forked"].includes(value.status),
      )
    : [];
}

export function taskArtifactOmissions(task: AgentTask): ArtifactOmissions | undefined {
  const value = task.result?.artifact_omissions;
  if (!value || typeof value !== "object" || typeof value.discovery_failed !== "boolean") {
    return undefined;
  }
  const omissions: ArtifactOmissions = { discovery_failed: value.discovery_failed };
  for (const reason of [
    "count_limit",
    "file_size_limit",
    "total_size_limit",
    "empty",
    "invalid_or_unavailable",
  ] as const) {
    const count = value[reason];
    if (typeof count === "number" && Number.isSafeInteger(count) && count >= 0) {
      omissions[reason] = count;
    }
  }
  return omissions.discovery_failed ||
    Object.values(omissions).some((count) => typeof count === "number" && count > 0)
    ? omissions
    : undefined;
}
