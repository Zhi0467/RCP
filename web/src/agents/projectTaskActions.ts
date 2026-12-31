import { projectAgentPath } from "./agentRoutes";
import { beginChatSend } from "./chatSendMutation";
import { beginTaskPublication } from "./taskActions";
import { taskResourceProfile, tasksResourceKey } from "./taskResources";
import { api, ApiError, markChatRead, setChatArchived } from "../core/api";
import { chatsResourceKey, type ChatsResource } from "../chat/chatResources";
import { chatReadThrough } from "../chat/chatWorkspace";
import { graphTargetUrl, sameGraphTarget } from "../core/graphTarget";
import { resourceKeyId, type ResourceStore } from "../core/resourceStore";
import { IDEMPOTENT_TASK_START_TIMEOUT_MS } from "../core/uiConstants";
import { watcherResourceKey } from "../experiments/episodeResources";
import type {
  AgentTask,
  AgentTaskKind,
  AgentTaskRequest,
  ChatReads,
  GraphTargetRef,
  GraphUpdateRecovery,
  QueuedSend,
  WatcherRecord,
} from "../core/types";

const projectBase = (projectId: string) => `/api/projects/${encodeURIComponent(projectId)}`;

/**
 * Starts a task, or sends a chat turn to its own graph, painting it before the request. The
 * key makes a repeat safe, so a lost request ends instead of holding the caller's start lock.
 */
export async function startProjectTask(
  store: ResourceStore,
  projectId: string,
  kind: AgentTaskKind,
  request: AgentTaskRequest,
  requestId: string,
  target: GraphTargetRef,
): Promise<AgentTask | QueuedSend> {
  const chatTurn = kind === "node_chat" || kind === "project_chat";
  const base = projectBase(projectId);
  const send = chatTurn ? beginChatSend(store, projectId, target, kind, request, requestId) : null;
  const publication = send ? null : beginTaskPublication(store, projectId);
  try {
    const task = await api<AgentTask | QueuedSend>(
      chatTurn
        ? graphTargetUrl(projectAgentPath(base, request.chat_id ?? requestId, "turns"), target)
        : `${base}/tasks/${kind}`,
      {
        method: "POST",
        body: JSON.stringify(request),
        headers: { "Idempotency-Key": requestId },
      },
      { attemptTimeoutMs: IDEMPOTENT_TASK_START_TIMEOUT_MS },
    );
    if ("queue_id" in task) {
      send?.queued();
      return task;
    }
    if (chatTurn && !sameGraphTarget(task.graph_target, target))
      throw new Error("Conversation start returned a different graph target.");
    (send ?? publication)?.settle(task);
    return task;
  } catch (error) {
    send?.fail(error);
    publication?.fail();
    throw error;
  }
}

export async function refreshProjectTask(
  store: ResourceStore,
  projectId: string,
  operationId: string,
): Promise<AgentTask> {
  const owner = crypto.randomUUID();
  const id = store.register(owner, taskResourceProfile(projectId, operationId));
  try {
    await store.refresh(id);
    store.invalidate(tasksResourceKey(projectId));
    return store.committedValue<AgentTask>(id)!;
  } finally {
    store.release(owner, [id]);
  }
}

/** Repairs a turn's graph update as a new task, or applies it again on the same one. */
export async function recoverGraphUpdate(
  store: ResourceStore,
  projectId: string,
  operationId: string,
  action: GraphUpdateRecovery,
): Promise<AgentTask> {
  const mutation = beginTaskPublication(store, projectId, operationId);
  const route = action === "apply_again" ? "apply-graph-update-again" : "repair-graph-update";
  try {
    const next = await api<AgentTask>(
      `${projectBase(projectId)}/tasks/${encodeURIComponent(operationId)}/${route}`,
      { method: "POST" },
    );
    mutation.settle(next);
    return next;
  } catch (error) {
    mutation.fail();
    throw error;
  }
}

export async function stopProjectWatcher(
  store: ResourceStore,
  projectId: string,
  target: GraphTargetRef,
  watcherId: string,
): Promise<void> {
  const mutation = store.beginMutation(
    crypto.randomUUID(),
    new Map([
      [
        resourceKeyId(watcherResourceKey(projectId, target)),
        (value: unknown) =>
          (value as WatcherRecord[] | undefined)?.map((watcher) =>
            watcher.watcher_id === watcherId
              ? {
                  ...watcher,
                  status: "stopped" as const,
                  stopped_by: "human" as const,
                  stopped_at: new Date().toISOString(),
                  can_stop_watching: false,
                }
              : watcher,
          ),
      ],
    ]),
  );
  try {
    await api<WatcherRecord>(
      `${projectBase(projectId)}/watchers/${encodeURIComponent(watcherId)}/stop`,
      { method: "POST" },
    );
    mutation.settle();
  } catch (error) {
    mutation.fail();
    throw error;
  }
}

function beginReadsChange(
  store: ResourceStore,
  projectId: string,
  change: (reads: ChatReads) => ChatReads,
) {
  const id = resourceKeyId(chatsResourceKey(projectId));
  const mutation = store.beginMutation(
    crypto.randomUUID(),
    new Map([
      [
        id,
        (value: unknown) => {
          const current = value as ChatsResource | undefined;
          return current && { ...current, reads: change(current.reads) };
        },
      ],
    ]),
  );
  return { id, mutation };
}

export async function restoreProjectChat(
  store: ResourceStore,
  projectId: string,
  chatId: string,
): Promise<void> {
  const { mutation } = beginReadsChange(store, projectId, (reads) => ({
    ...reads,
    archived: reads.archived.filter((id) => id !== chatId),
  }));
  try {
    await setChatArchived(projectBase(projectId), chatId, false);
    mutation.settle();
  } catch (error) {
    mutation.fail();
    throw error;
  }
}

/**
 * Marks a shown chat read through its newest finished turn. `refused` keeps the marks the
 * server turned down, so the same one is never sent again.
 */
export async function markShownChatRead(
  store: ResourceStore,
  projectId: string,
  chatId: string,
  tasks: readonly AgentTask[],
  chatReads: ChatReads,
  refused: Set<string>,
): Promise<void> {
  const readThrough = chatReadThrough(tasks, chatReads, chatId);
  const marker = chatReads.reads[chatId] ?? chatReads.baseline;
  if (!readThrough || Date.parse(readThrough) <= Date.parse(marker)) return;
  const attempt = `${chatId} ${readThrough}`;
  if (refused.has(attempt)) return;
  const { id, mutation } = beginReadsChange(store, projectId, (reads) => ({
    ...reads,
    reads: { ...reads.reads, [chatId]: readThrough },
  }));
  try {
    const reads = await markChatRead(
      `${projectAgentPath(projectBase(projectId), chatId, "read")}&inventory=true`,
      readThrough,
    );
    const current = store.view<ChatsResource>(id).value;
    mutation.settle(current ? new Map([[id, { ...current, reads }]]) : undefined);
  } catch (error) {
    if (error instanceof ApiError && error.status < 500) refused.add(attempt);
    mutation.fail();
    throw error;
  }
}
