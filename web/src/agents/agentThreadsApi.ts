import { threadPath } from "./agentRoutes.ts";
export { threadPath } from "./agentRoutes.ts";
import { api, ApiError } from "../core/api.ts";
import { DISPLAY_READ_TIMEOUT_MS, TRANSCRIPT_WINDOW_TURNS } from "../core/uiConstants.ts";
import type {
  ChatDisplay,
  AgentCardList,
  AgentQuestion,
  AgentRunConfig,
  AgentSchedule,
  AgentScheduleList,
  AgentTask,
  AgentThread,
  AgentThreadList,
  AgentThreadMemory,
  AgentThreadQueue,
  AgentThreadTurnRequest,
  AgentThreadVoiceEntry,
  ApprovalCardDecision,
  ApprovalCardResult,
  ChatMessage,
  ChatTranscript,
  GraphTargetRef,
  ProjectCardList,
  ProposalCardDecisionResult,
  ProposalParkRequest,
  RunningList,
  SteerRequest,
  WatcherRecord,
  QueuedSend,
} from "../core/types";

type Request = typeof api;
type ThreadTaskOwner = Pick<AgentThread, "kind" | "project_id" | "thread_id">;

const THREADS = "/api/agent-threads";

export function threadProjectPath(thread: ThreadTaskOwner): string {
  if (!thread.project_id) throw new Error("This thread has no project.");
  return `/api/projects/${encodeURIComponent(thread.project_id)}`;
}

/** Where a thread's turns are read and controlled. */
export function threadTasksPath(thread: ThreadTaskOwner): string {
  return `${threadPath(thread.thread_id)}/tasks`;
}

/** Lists every thread, creating any that are missing. */
export function loadAgentThreads(request: Request = api): Promise<AgentThreadList> {
  return request(THREADS);
}

const KEPT_LIMIT = 32;
type KeptReads = Map<string, { etag: string; body: unknown }>;
const keptReads: KeptReads = new Map();
const keptTasks: KeptReads = new Map();
const runningTasks = new Map<string, AgentTask>();

function keep<V>(entries: Map<string, V>, key: string, value: V | null): void {
  entries.delete(key);
  if (value === null) return;
  entries.set(key, value);
  if (entries.size > KEPT_LIMIT) entries.delete(entries.keys().next().value as string);
}

/** A read the server answers 304 while unchanged; the kept body comes back instead. */
async function revalidatedRead<T>(
  path: string,
  request: Request,
  reads: KeptReads = keptReads,
): Promise<T> {
  const kept = reads.get(path);
  let etag = null as string | null;
  const body = await request<T>(path, undefined, {
    kept,
    onEtag: (tag) => {
      etag = tag;
    },
  });
  etag ??= body === kept?.body ? kept.etag : null;
  keep(reads, path, etag === null ? null : { etag, body });
  return body;
}

/**
 * The thread's newest turns, or the turns just before message `before`; `since`
 * reads from that turn or message up to `before` in one page.
 */
export function loadThreadTranscript(
  thread: AgentThread,
  request: Request = api,
  before?: string,
  since?: string,
): Promise<ChatTranscript> {
  const query = new URLSearchParams({ turns: String(TRANSCRIPT_WINDOW_TURNS) });
  if (before) query.set("before", before);
  if (since) query.set("since", since);
  return revalidatedRead(`${threadPath(thread.thread_id)}/transcript?${query}`, request);
}

/** The fields a Space turn takes; it has no project references, worktree or provider skills. */
function spaceTurn({
  message,
  provider,
  model,
  reasoning,
  fast,
  timezone,
  attachment_set_id,
  attachment_client_id,
  comment_thread_ids,
  invoked_workflow_ids,
  invoked_skill_ids,
}: AgentThreadTurnRequest): AgentThreadTurnRequest {
  return Object.fromEntries(
    Object.entries({
      message,
      provider,
      model,
      reasoning,
      fast,
      timezone,
      attachment_set_id,
      attachment_client_id,
      comment_thread_ids,
      invoked_workflow_ids,
      invoked_skill_ids,
    }).filter(([, value]) => value !== undefined),
  ) as unknown as AgentThreadTurnRequest;
}

/** Starts one Work turn, or queues it as the next turn when one is running; the
 *  request id makes a resend safe. */
export async function sendThreadTurn(
  thread: AgentThread,
  turn: AgentThreadTurnRequest,
  requestId: string,
  request: Request = api,
): Promise<{ operation_id: string } | QueuedSend> {
  const body = thread.project_id
    ? { chat_scope: "project", chat_id: thread.thread_id, mode: "work", ...turn }
    : spaceTurn(turn);
  return request<{ operation_id: string } | QueuedSend>(
    `${threadPath(thread.thread_id)}/turns`,
    {
      method: "POST",
      body: JSON.stringify(body),
      headers: { "Idempotency-Key": requestId },
    },
    { retryIdentity: false },
  );
}

export async function loadThreadQueue(
  thread: Pick<AgentThread, "thread_id">,
  request: Request = api,
): Promise<AgentThreadQueue> {
  return revalidatedRead(`${threadPath(thread.thread_id)}/queue`, request);
}

/** Hands over a message with its files, references, agent pick and skills: queued for after the
 *  turn, or `sent` to join it. The request id makes a resend safe. */
export function queueThreadTurn(
  thread: Pick<AgentThread, "thread_id">,
  {
    message,
    attachment_set_id,
    attachment_client_id,
    references,
    provider,
    model,
    reasoning,
    fast,
    invoked_workflow_ids,
    invoked_skill_ids,
    invoked_provider_skill_names,
    comment_thread_ids,
    sent,
  }: Pick<
    AgentThreadTurnRequest,
    | "message"
    | "attachment_set_id"
    | "attachment_client_id"
    | "references"
    | "provider"
    | "model"
    | "reasoning"
    | "fast"
    | "invoked_workflow_ids"
    | "invoked_skill_ids"
    | "invoked_provider_skill_names"
    | "comment_thread_ids"
  > & { sent?: true },
  requestId: string,
  request: Request = api,
): Promise<QueuedSend> {
  return request(
    `${threadPath(thread.thread_id)}/queue`,
    {
      method: "POST",
      body: JSON.stringify({
        message,
        attachment_set_id,
        attachment_client_id,
        references,
        provider,
        model,
        reasoning,
        fast,
        invoked_workflow_ids,
        invoked_skill_ids,
        invoked_provider_skill_names,
        comment_thread_ids,
        sent,
      }),
      headers: { "Idempotency-Key": requestId },
    },
    { retryIdentity: false },
  );
}

export function removeQueuedTurn(
  thread: Pick<AgentThread, "thread_id">,
  queueId: string,
  request: Request = api,
): Promise<void> {
  return request(`${threadPath(thread.thread_id)}/queue/${encodeURIComponent(queueId)}`, {
    method: "DELETE",
  });
}

export function sendWaitingMail(
  thread: Pick<AgentThread, "thread_id">,
  request: Request = api,
): Promise<{ read_at: "now" | "steered" | "next_turn" }> {
  return request(
    `${threadPath(thread.thread_id)}/mail/send`,
    { method: "POST", body: JSON.stringify({}) },
    { retryIdentity: false },
  );
}

/**
 * A running turn's later reads ask only for newer events and keep the receipts and
 * contracts already read; the read that finds it settled carries them whole again. A
 * settled turn already held is not sent again while unchanged.
 */
export async function loadThreadTask(
  thread: ThreadTaskOwner,
  operationId: string,
  request: Request = api,
): Promise<AgentTask> {
  const path = `${threadTasksPath(thread)}/${encodeURIComponent(operationId)}`;
  const running = runningTasks.get(path);
  if (!running) return keepRunning(path, await revalidatedRead(path, request, keptTasks));
  const after = running.events?.at(-1)?.event_id ?? 0;
  const delta = await request<AgentTask>(path, { headers: { "X-RCP-After-Event": String(after) } });
  return keepRunning(path, {
    ...delta,
    events: [
      ...(running.events ?? []),
      ...(delta.events ?? []).filter((event) => event.event_id > after),
    ],
    debug_receipts: delta.debug_receipts ?? running.debug_receipts,
    contracts: delta.contracts ?? running.contracts,
  });
}

function keepRunning(path: string, task: AgentTask): AgentTask {
  keep(runningTasks, path, task.settled ? null : task);
  return task;
}

export function steerThreadTurn(
  thread: ThreadTaskOwner,
  operationId: string,
  steer: SteerRequest,
  request: Request = api,
): Promise<ChatMessage> {
  return request(
    `${threadTasksPath(thread)}/${encodeURIComponent(operationId)}/steer`,
    { method: "POST", body: JSON.stringify(steer) },
    { retryIdentity: false },
  );
}

/** Pause stores nothing and repeats as a no-op, so its route takes no Idempotency-Key. */
export function taskControlHeaders(
  action: "pause" | "resume" | "retry",
  requestId: string,
): Record<string, string> {
  return action === "pause" ? {} : { "Idempotency-Key": requestId };
}

export function controlThreadTask(
  thread: ThreadTaskOwner,
  operationId: string,
  action: "pause" | "resume" | "retry",
  requestId: string,
  request: Request = api,
): Promise<AgentTask> {
  return request(`${threadTasksPath(thread)}/${encodeURIComponent(operationId)}/${action}`, {
    method: "POST",
    headers: taskControlHeaders(action, requestId),
  });
}

/** Keeps a usage-limited turn from resuming by itself when the limit ends. */
export function declineLimitResume(
  thread: ThreadTaskOwner,
  operationId: string,
  request: Request = api,
): Promise<{ ok: boolean }> {
  return request(
    `${threadTasksPath(thread)}/${encodeURIComponent(operationId)}/limit-resume/decline`,
    { method: "POST" },
  );
}

/** A Space thread never asks plainly and its cards come with the dock's card list, so it has no question route. */
export async function loadThreadQuestions(
  thread: AgentThread,
  request: Request = api,
): Promise<AgentQuestion[]> {
  if (thread.kind === "space") return [];
  return revalidatedRead(
    `${threadProjectPath(thread)}/chats/${encodeURIComponent(thread.thread_id)}/questions`,
    request,
  );
}

export function renameThread(
  threadId: string,
  title: string,
  request: Request = api,
): Promise<AgentThread> {
  return request(`${threadPath(threadId)}/title`, {
    method: "POST",
    body: JSON.stringify({ title }),
  });
}

/** A branch archives; the place's original thread refuses. */
export function setThreadArchived(
  threadId: string,
  archived: boolean,
  request: Request = api,
): Promise<ChatDisplay> {
  return request(`${threadPath(threadId)}/archive`, {
    method: "POST",
    body: JSON.stringify({ archived }),
  });
}

export function markThreadRead(
  threadId: string,
  readThrough: string,
  request: Request = api,
): Promise<AgentThread> {
  return request(`${threadPath(threadId)}/read`, {
    method: "POST",
    body: JSON.stringify({ read_through: readThrough }),
  });
}

/** Stores the thread's agent pick; every later turn of the thread runs it. */
export function setThreadAgent(
  threadId: string,
  agent: AgentRunConfig,
  request: Request = api,
): Promise<AgentThread> {
  // An empty field means "the provider's default", which the route expresses by omission.
  const pick = Object.fromEntries(Object.entries(agent).filter(([, value]) => value));
  return request(`${threadPath(threadId)}/agent`, {
    method: "POST",
    body: JSON.stringify(pick),
  });
}

export function setThreadBrowser(
  threadId: string,
  browserRequested: boolean,
  request: Request = api,
): Promise<{ browser_requested: boolean }> {
  return request(`${threadPath(threadId)}/browser`, {
    method: "PUT",
    body: JSON.stringify({ browser_requested: browserRequested }),
  });
}

export function loadThreadSchedules(
  threadId: string,
  request: Request = api,
): Promise<AgentScheduleList> {
  return request(`${threadPath(threadId)}/schedules`);
}

/** The live watchers this thread's agent armed, loop-armed ones included. */
export async function loadThreadWatchers(
  thread: ThreadTaskOwner,
  request: Request = api,
): Promise<WatcherRecord[]> {
  const watchers: WatcherRecord[] = await request(`${threadPath(thread.thread_id)}/watchers`);
  return watchers.filter((watcher) => watcher.status === "active" || watcher.status === "degraded");
}

export function stopThreadWatcher(
  thread: ThreadTaskOwner,
  watcherId: string,
  request: Request = api,
): Promise<WatcherRecord> {
  return request(`${threadProjectPath(thread)}/watchers/${encodeURIComponent(watcherId)}/stop`, {
    method: "POST",
  });
}

export function cancelThreadSchedule(
  threadId: string,
  scheduleId: string,
  request: Request = api,
): Promise<void> {
  return request(`${threadPath(threadId)}/schedules/${encodeURIComponent(scheduleId)}`, {
    method: "DELETE",
  });
}

export function enableThreadSchedule(
  threadId: string,
  scheduleId: string,
  request: Request = api,
): Promise<AgentSchedule> {
  return request(`${threadPath(threadId)}/schedules/${encodeURIComponent(scheduleId)}/enable`, {
    method: "POST",
  });
}

/** Pause keeps the schedule's limits; resume skips the fires it missed. */
export function setThreadSchedulePaused(
  threadId: string,
  scheduleId: string,
  paused: boolean,
  request: Request = api,
): Promise<AgentSchedule> {
  const action = paused ? "pause" : "resume";
  return request(`${threadPath(threadId)}/schedules/${encodeURIComponent(scheduleId)}/${action}`, {
    method: "POST",
  });
}

/** Display-only voice lines; each `entry_id` is appended once. */
export function appendVoiceEntries(
  threadId: string,
  entries: AgentThreadVoiceEntry[],
  request: Request = api,
): Promise<{ appended: number }> {
  return request(`${threadPath(threadId)}/voice-entries`, {
    method: "POST",
    body: JSON.stringify({ entries }),
  });
}

export function loadThreadMemory(
  threadId: string,
  request: Request = api,
): Promise<AgentThreadMemory> {
  return request(`${threadPath(threadId)}/memory`);
}

/** Only the member's own tap reaches this; no page or voice tool calls it. */
export function resolveApprovalCard(
  questionId: string,
  decision: ApprovalCardDecision,
  request: Request = api,
): Promise<ApprovalCardResult> {
  return request(`/api/approval-cards/${encodeURIComponent(questionId)}`, {
    method: "POST",
    body: JSON.stringify(decision),
  });
}

/** The member's open cards: one project thread's, or every thread's for Pip's dock. */
export function loadAgentCards(threadId?: string, request: Request = api): Promise<AgentCardList> {
  return request(
    `${THREADS}/cards${threadId ? `?thread_id=${encodeURIComponent(threadId)}` : ""}`,
    undefined,
    { attemptTimeoutMs: DISPLAY_READ_TIMEOUT_MS },
  );
}

/** A failed read hides the cards and nothing else. */
export function readAgentCards(
  threadId?: string,
  request: Request = api,
): Promise<AgentCardList | null> {
  return loadAgentCards(threadId, request).catch(() => null);
}

/** A shared or node chat's dock; like `readAgentCards`, a failed read is null. */
export function readChatCards(
  projectId: string,
  chatId: string,
  request: Request = api,
): Promise<AgentCardList | null> {
  return request<AgentCardList>(
    `/api/projects/${encodeURIComponent(projectId)}/chats/${encodeURIComponent(chatId)}/cards`,
    undefined,
    { attemptTimeoutMs: DISPLAY_READ_TIMEOUT_MS },
  ).catch(() => null);
}

/** A project's Inbox cards; like `readAgentCards`, a failed read is null. */
export function readProjectCards(
  projectId: string,
  request: Request = api,
): Promise<ProjectCardList | null> {
  return request<ProjectCardList>(
    `/api/projects/${encodeURIComponent(projectId)}/cards`,
    undefined,
    { attemptTimeoutMs: DISPLAY_READ_TIMEOUT_MS },
  ).catch(() => null);
}

/** Parks a pending Proposal for later, or brings it back to Needs you. */
export function parkProposal(
  projectId: string,
  proposalId: string,
  target: GraphTargetRef,
  parked: boolean,
  request: Request = api,
): Promise<ProposalParkRequest> {
  const body: ProposalParkRequest = {
    parked,
    branch_id: target.kind === "branch" ? target.branch_id : null,
  };
  return request(
    `/api/projects/${encodeURIComponent(projectId)}/proposals/${encodeURIComponent(proposalId)}/park`,
    { method: "POST", body: JSON.stringify(body) },
  );
}

/** The member's runs and project agents across their projects, for the Space thread. */
export function loadRunningList(request: Request = api): Promise<RunningList> {
  return request(`${THREADS}/running`, undefined, { attemptTimeoutMs: DISPLAY_READ_TIMEOUT_MS });
}

export type ProposalCardOutcome =
  | { outcome: "decided"; status: ProposalCardDecisionResult["status"] }
  | { outcome: "already"; status: ProposalCardDecisionResult["status"] }
  | { outcome: "gone" }
  | { outcome: "retry" }
  | { outcome: "refused"; reason: string };

/**
 * Decides a Proposal from its card, as the member. A Proposal someone already
 * decided names that outcome, a stale one redraws from a refetch, a moved graph or
 * an unreachable backend asks for another tap, and any other refusal shows the
 * server's reason.
 */
export async function decideProposalCard(
  projectId: string,
  proposalId: string,
  target: GraphTargetRef,
  decision: "approved" | "rejected",
  request: Request = api,
): Promise<ProposalCardOutcome> {
  try {
    const result = await request<ProposalCardDecisionResult>(
      `/api/approval-cards/proposals/${encodeURIComponent(projectId)}/${encodeURIComponent(proposalId)}`,
      {
        method: "POST",
        body: JSON.stringify({
          decision,
          branch_id: target.kind === "branch" ? target.branch_id : null,
        }),
      },
    );
    return { outcome: "decided", status: result.status };
  } catch (failure) {
    if (
      !(failure instanceof ApiError) ||
      failure.status === 503 ||
      failure.code === "graph_changed"
    )
      return { outcome: "retry" };
    const status = failure.detail?.status;
    if (failure.code === "proposal_decided" && (status === "approved" || status === "rejected"))
      return { outcome: "already", status };
    if (
      failure.code === "proposal_decided" ||
      failure.code === "proposal_stale" ||
      failure.code === "proposal_not_pending"
    )
      return { outcome: "gone" };
    return { outcome: "refused", reason: failure.message };
  }
}
