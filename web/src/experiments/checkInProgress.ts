import type { WatcherRecord } from "../core/types";

export type CheckInTickState = "done" | "next" | "pending";

export interface CheckInTick {
  percent: number;
  hours: number;
  state: CheckInTickState;
}

export interface CheckInProgress {
  elapsedHours: number;
  expectedHours: number;
  fillPercent: number;
  overdue: boolean;
  ticks: CheckInTick[];
}

const HOUR_MS = 3_600_000;

export function checkInProgress(watcher: WatcherRecord, now: number): CheckInProgress | null {
  const expectedHours = watcher.expected_hours;
  if (!expectedHours || expectedHours <= 0) return null;
  if (watcher.status !== "active" && watcher.status !== "degraded") return null;
  const startedAt = Date.parse(watcher.created_at);
  if (Number.isNaN(startedAt)) return null;
  const elapsedHours = Math.max(0, (now - startedAt) / HOUR_MS);
  const through = watcher.checked_in_through ?? 0;
  let nextFound = false;
  const ticks = (watcher.check_in_at ?? []).map((percent): CheckInTick => {
    const hours = (expectedHours * percent) / 100;
    if (percent <= through) return { percent, hours, state: "done" };
    const state = nextFound ? "pending" : "next";
    nextFound = true;
    return { percent, hours, state };
  });
  return {
    elapsedHours,
    expectedHours,
    fillPercent: Math.min(100, (elapsedHours / expectedHours) * 100),
    overdue: elapsedHours > expectedHours,
    ticks,
  };
}

export function formatHours(hours: number): string {
  return hours < 10 ? hours.toFixed(1).replace(/\.0$/, "") : String(Math.round(hours));
}
