import { useMemo, useRef } from "react";
import {
  chatTasksMissingFromHistory,
  orderTranscriptLines,
  reconcileChatHistoryArtifacts,
  reconstructTaskTranscript,
  type TaskTranscriptLine,
  withoutRepeatedTurnPrompts,
} from "../agents/agentTasks";
import { chatStatusTasks, compactionAnchors } from "../chat/agentStatusModel";
import type {
  AgentTask,
  ChatAttachmentDescriptor,
  ChatMessage,
  ChatSentComments,
  ConversationMode,
} from "../core/types";

export interface PendingAgentWindowTurn {
  clientId: string;
  text: string;
  timestamp: string;
  mode: ConversationMode;
  attachments: ChatAttachmentDescriptor[];
  /** The comment threads it carries, as the member wrote them. */
  sentComments?: ChatSentComments;
  error?: string;
  /** The turn the backend admitted it as, once known. */
  operationId?: string;
  queueId?: string;
}

/** A steer shown from Enter until its receipt or the history carries it. */
export interface PendingSteer {
  messageId: string;
  taskId: string;
  text: string;
  timestamp: string;
  sentComments?: ChatSentComments;
}

/** Whether history already carries the in-flight store overlay. */
export function pendingTurnShownByHistory(
  clientId: string,
  messages: readonly { operation_id?: string | null }[],
): boolean {
  return messages.some((message) => message.operation_id === clientId);
}

/** Whether the transcript shows a send as the turn it started or the steer it became. */
export function turnShownByHistory(
  turn: Pick<PendingAgentWindowTurn, "clientId" | "operationId">,
  messages: readonly ChatMessage[],
  tasks: readonly AgentTask[],
): boolean {
  const ids = [turn.clientId, turn.operationId];
  return (
    ids.some((id) => id && pendingTurnShownByHistory(id, messages)) ||
    messages.some((message) => message.message_id === turn.operationId) ||
    tasks.some((task) => ids.includes(task.operation_id) && Boolean(task.request.message))
  );
}

function pendingLine(turn: PendingAgentWindowTurn): TaskTranscriptLine {
  return {
    lineId: `pending:${turn.clientId}`,
    role: "human",
    text: turn.text,
    taskId: turn.clientId,
    timestamp: turn.timestamp,
    mode: turn.mode,
    attachments: turn.attachments,
    trigger: "human",
    sentComments: turn.sentComments,
  };
}

const NO_WAITING: readonly PendingAgentWindowTurn[] = [];
const NO_STEERS: readonly PendingSteer[] = [];
const NO_PARENTS: ReadonlyMap<string, string | null> = new Map();

/** A Resume or Retry of this turn was asked for and its new attempt has not shown yet. */
export function isRecoveringTask(task: AgentTask): boolean {
  return task.action_pending === "resume" || task.action_pending === "retry";
}

export function useAgentWindowLines({
  messages,
  tasks,
  pendingTurn = null,
  pendingSteers = NO_STEERS,
  waitingSends = NO_WAITING,
  parents = NO_PARENTS,
}: {
  messages: ChatMessage[];
  tasks: AgentTask[];
  pendingTurn?: PendingAgentWindowTurn | null;
  pendingSteers?: readonly PendingSteer[];
  /** Sent messages no turn has taken yet, in the order sent. */
  waitingSends?: readonly PendingAgentWindowTurn[];
  /** Retry and Resume links of attempts not among `tasks`. */
  parents?: ReadonlyMap<string, string | null>;
}) {
  const humanLinesAtSend = useRef<{ clientId: string; count: number } | null>(null);
  const transcript = useMemo(() => {
    const sending = new Set(pendingSteers.map((steer) => steer.messageId));
    const shown = sending.size
      ? messages.filter((message) => !sending.has(message.message_id))
      : messages;
    const lines = orderTranscriptLines(
      withoutRepeatedTurnPrompts(
        [
          ...reconcileChatHistoryArtifacts(shown, tasks),
          ...reconstructTaskTranscript(chatTasksMissingFromHistory(tasks, shown)),
          ...pendingSteers.map((steer): TaskTranscriptLine => ({
            lineId: `message:${steer.messageId}`,
            role: "human",
            text: steer.text,
            taskId: steer.taskId,
            timestamp: steer.timestamp,
            trigger: "human",
            sentComments: steer.sentComments,
            steerSending: true,
          })),
        ],
        new Map([
          ...parents,
          ...tasks.map((task) => [task.operation_id, task.parent_operation_id ?? null] as const),
        ]),
      ),
    );
    const waiting = waitingSends.map(pendingLine);
    if (!pendingTurn) return waiting.length ? [...lines, ...waiting] : lines;
    const humanLines = [...lines, ...waiting].filter(
      (line) => line.role === "human" && !line.steering && !line.steerSending,
    ).length;
    if (humanLinesAtSend.current?.clientId !== pendingTurn.clientId)
      humanLinesAtSend.current = { clientId: pendingTurn.clientId, count: humanLines };
    const onScreen =
      turnShownByHistory(pendingTurn, messages, tasks) ||
      (!pendingTurn.queueId && humanLines > humanLinesAtSend.current.count);
    return [...lines, ...(onScreen ? [] : [pendingLine(pendingTurn)]), ...waiting];
  }, [messages, parents, pendingSteers, pendingTurn, tasks, waitingSends]);
  const statusTasks = useMemo(() => chatStatusTasks(tasks, messages), [tasks, messages]);
  const compactionByLine = useMemo(
    () => compactionAnchors(transcript, statusTasks),
    [statusTasks, transcript],
  );
  const continuedTaskIds = useMemo(
    () =>
      new Set(
        tasks.flatMap((task) => (task.parent_operation_id ? [task.parent_operation_id] : [])),
      ),
    [tasks],
  );
  const latestGraphReceiptLineIds = useMemo(() => {
    const latest = new Map<string, string>();
    for (const line of transcript)
      if (line.role === "agent" && line.graphUpdate) latest.set(line.taskId, line.lineId);
    return new Set(latest.values());
  }, [transcript]);
  return {
    transcript,
    statusTasks,
    compactionByLine,
    continuedTaskIds,
    latestGraphReceiptLineIds,
  };
}
