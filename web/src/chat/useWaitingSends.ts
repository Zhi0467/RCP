import { useEffect, useMemo, useState } from "react";
import {
  type PendingAgentWindowTurn,
  turnShownByHistory,
} from "../agentWindow/useAgentWindowLines";
import type { AgentTask, AgentThreadQueueItem, ChatMessage } from "../core/types";
import type { QueuedMessage } from "./agentViewPieces";

/** A sent message the agent has not taken yet, shown where it was sent. */
export interface WaitingSend extends PendingAgentWindowTurn {
  requestId: string;
}

const STARTED_SEND_GRACE_MS = 60_000;
const NONE: readonly WaitingSend[] = [];
const keptSends = new Map<string, readonly WaitingSend[]>();

export function waitingClientId(requestId: string): string {
  return `pending-${requestId}`;
}

function sentRows(queue: readonly AgentThreadQueueItem[] | null): QueuedMessage[] {
  return (queue ?? []).filter((item): item is QueuedMessage =>
    Boolean(item.kind === "message" && item.sent && item.request_id),
  );
}

function fromRow(row: QueuedMessage, known: WaitingSend | undefined): WaitingSend {
  const ids = { queueId: row.queue_id, operationId: row.turn_id };
  if (known)
    return known.queueId === ids.queueId && known.operationId === ids.operationId
      ? known
      : { ...known, ...ids };
  return {
    requestId: row.request_id!,
    clientId: waitingClientId(row.request_id!),
    text: row.message,
    timestamp: row.created_at,
    mode: "work",
    attachments: [],
    ...ids,
  };
}

function withRows(
  kept: readonly WaitingSend[],
  rows: readonly QueuedMessage[],
): readonly WaitingSend[] {
  const byRequest = new Map(rows.map((row) => [row.request_id, row]));
  const known = new Set(kept.map((send) => send.requestId));
  const next = [
    ...kept.flatMap((send) => {
      const row = byRequest.get(send.requestId);
      if (row?.refusal_reason) return [];
      return [row ? fromRow(row, send) : send];
    }),
    ...rows
      .filter((row) => !row.refusal_reason && !known.has(row.request_id!))
      .map((row) => fromRow(row, undefined)),
  ];
  return next.length === kept.length && next.every((send, index) => send === kept[index])
    ? kept
    : next;
}

function onTheirWay(
  kept: readonly WaitingSend[],
  rows: readonly QueuedMessage[],
  messages: readonly ChatMessage[],
  tasks: readonly AgentTask[],
): readonly WaitingSend[] {
  const sends = withRows(kept, rows);
  const waiting = sends.filter((send) => !turnShownByHistory(send, messages, tasks));
  return waiting.length === sends.length ? sends : waiting;
}

/** Every sent message still on its way, from Enter until the transcript shows it taken. */
export function useWaitingSends({
  scopeKey,
  queue,
  messages,
  tasks,
}: {
  scopeKey: string;
  queue: readonly AgentThreadQueueItem[] | null;
  messages: readonly ChatMessage[];
  tasks: readonly AgentTask[];
}) {
  const [state, setState] = useState(() => ({
    scopeKey,
    sends: keptSends.get(scopeKey) ?? NONE,
  }));
  const kept = state.scopeKey === scopeKey ? state.sends : (keptSends.get(scopeKey) ?? NONE);
  const change = (update: (sends: readonly WaitingSend[]) => readonly WaitingSend[]) => {
    const sends = update(keptSends.get(scopeKey) ?? NONE);
    if (sends.length) keptSends.set(scopeKey, sends);
    else keptSends.delete(scopeKey);
    setState((current) =>
      current.scopeKey === scopeKey && current.sends === sends ? current : { scopeKey, sends },
    );
  };
  const rows = useMemo(() => sentRows(queue), [queue]);
  const waiting = useMemo(
    () => onTheirWay(kept, rows, messages, tasks),
    [kept, rows, messages, tasks],
  );
  useEffect(() => {
    change((sends) => onTheirWay(sends, rows, messages, tasks));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the change only names this scope
  }, [rows, messages, tasks]);
  const listed = new Set(rows.map((row) => row.request_id));
  const gone =
    queue === null
      ? ""
      : waiting
          .filter((send) => send.operationId && !listed.has(send.requestId))
          .map((send) => send.requestId)
          .join("\n");
  const drop = (requestId: string) =>
    change((sends) => sends.filter((send) => send.requestId !== requestId));
  useEffect(() => {
    if (!gone) return;
    const lost = new Set(gone.split("\n"));
    const timer = window.setTimeout(
      () => change((sends) => sends.filter((send) => !lost.has(send.requestId))),
      STARTED_SEND_GRACE_MS,
    );
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the change only names this scope
  }, [gone]);
  return {
    waiting,
    rowOf: (send: WaitingSend) => rows.find((row) => row.request_id === send.requestId),
    keep: (send: WaitingSend) =>
      change((sends) => [...sends.filter((entry) => entry.requestId !== send.requestId), send]),
    drop,
  };
}
