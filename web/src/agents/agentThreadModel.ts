// Pure presentation rules for the member's agent threads: the rail, a turn's
// progress line, approval card titles and the schedules list.

import type {
  AgentQuestion,
  AgentSchedule,
  AgentTask,
  AgentThread,
  ApprovalCard,
  ChatMessage,
  ChatSummary,
  ChatTranscript,
  DockEpisode,
  Episode,
  GraphTargetRef,
  RunningRow,
  RunningRowKind,
} from "../core/types";
import { graphTargetFromHash } from "../core/graphTarget.ts";

/** How long ago, as the Agents list shows it: now, 12m, 3h, then a date. */
export function sinceLabel(timestamp: string | null | undefined, now: number): string {
  const at = timestamp ? Date.parse(timestamp) : Number.NaN;
  if (!Number.isFinite(at)) return "";
  const minutes = Math.max(0, Math.round((now - at) / 60_000));
  if (minutes < 1) return "now";
  if (minutes < 60) return `${minutes}m`;
  if (minutes < 24 * 60) return `${Math.round(minutes / 60)}h`;
  return new Date(at).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export type RailRow = { thread: AgentThread; branch: boolean };

/**
 * The rail: open threads only, the Space place first, then each project as the
 * server ordered them. A place's branches follow its original, in server order.
 */
export function railThreads(threads: readonly AgentThread[]): RailRow[] {
  const open = threads.filter((thread) => thread.live_state !== "closed");
  const place = (thread: AgentThread) => thread.project_id ?? "";
  const originals = [
    ...open.filter((thread) => thread.kind === "space" && thread.is_default),
    ...open.filter((thread) => thread.kind !== "space" && thread.is_default),
  ];
  const placed = new Set(originals.map(place));
  return [
    ...originals.flatMap((original) => [
      { thread: original, branch: false },
      ...open
        .filter((thread) => !thread.is_default && place(thread) === place(original))
        .map((thread) => ({ thread, branch: true })),
    ]),
    ...open
      .filter((thread) => !thread.is_default && !placed.has(place(thread)))
      .map((thread) => ({ thread, branch: true })),
  ];
}

/** The place a thread belongs to: its project, or the Space. A place's branches share it. */
export function threadPlace(thread: Pick<AgentThread, "project_id">): string {
  return thread.project_id ?? "space";
}

export type ThreadFamily = { original: AgentThread | null; branches: AgentThread[] };

/** Rail rows gathered into each original with its branches; a branch listed
 *  without its original stands in a family that has none. */
export function threadFamilies(rows: readonly RailRow[]): ThreadFamily[] {
  const families: ThreadFamily[] = [];
  for (const { thread, branch } of rows) {
    const last = families.at(-1);
    if (!branch) families.push({ original: thread, branches: [] });
    else if (last && (last.original === null || threadPlace(last.original) === threadPlace(thread)))
      last.branches.push(thread);
    else families.push({ original: null, branches: [thread] });
  }
  return families;
}

export type ThreadSignal = "needs_you" | "live" | "unread";

/** The one mark a thread's row carries, the most pressing first. */
export function threadSignal(
  thread: AgentThread,
  openThreadId: string | null,
): ThreadSignal | null {
  if (threadIsLive(thread)) return "live";
  if (thread.chat_state === "needs_you") return "needs_you";
  return threadShowsUnread(thread, openThreadId) ? "unread" : null;
}

/** A run's mark beside the threads' own: it needs the member, or work is under way. */
export function runSignal(run: Pick<RunningRow, "needs_you" | "tone">): ThreadSignal | null {
  if (run.needs_you) return "needs_you";
  return run.tone === "running" ? "live" : null;
}

/** What a folded list still shows: the most pressing signal any of its rows carries. */
export function foldedSignal(signals: readonly (ThreadSignal | null)[]): ThreadSignal | null {
  return (
    (["needs_you", "live", "unread"] as const).find((signal) => signals.includes(signal)) ?? null
  );
}

/** A rail row under a project's agent: an Experiment or Auto-research run, or the open chat of neither. */
export type RunRow = Omit<RunningRow, "kind"> & {
  kind: Exclude<RunningRowKind, "thread"> | "chat";
};

/** A project's open Experiments and Auto-research runs, newest first. */
export function projectRuns(
  rows: readonly (RunningRow | RunRow)[],
  projectId: string | null,
): RunRow[] {
  return rows
    .filter((row): row is RunRow => row.kind !== "thread" && row.project_id === projectId)
    .sort((a, b) => (b.at ?? "").localeCompare(a.at ?? ""));
}

/** An episode as the Running list would show it. */
export function episodeRunRow(
  episode: Episode,
  projectName: string,
  link = agentRunHash(episode.project_id, episode.episode_id),
): RunRow {
  const { title, label, tone, needs_you } = episode.presentation;
  return {
    kind: episode.mode,
    id: episode.episode_id,
    project_id: episode.project_id,
    project_name: projectName,
    title,
    label,
    tone,
    needs_you,
    watching: 0,
    at: episode.updated_at,
    link,
  };
}

/** A project chat no run owns, as the rail shows it while it is open. */
export function openChatRow(
  projectId: string,
  chat: Pick<ChatSummary, "chat_id" | "title" | "updated_at" | "chat_state">,
  link: string,
): RunRow {
  return {
    kind: "chat",
    id: chat.chat_id,
    project_id: projectId,
    project_name: "",
    title: chat.title,
    label: "Chat",
    tone: chat.chat_state === "working" ? "running" : null,
    needs_you: chat.chat_state === "needs_you",
    watching: 0,
    at: chat.updated_at,
    link,
  };
}

/** The Running list's rows, with open runs the open thread's cards already show and the list lacks. */
export function withDockRuns(
  rows: readonly RunningRow[],
  dock: readonly DockEpisode[],
  projectName: string,
): (RunningRow | RunRow)[] {
  const listed = new Set(rows.map((row) => row.id));
  return [
    ...rows,
    ...dock
      .filter(
        ({ episode }) =>
          !listed.has(episode.episode_id) &&
          !episode.archived &&
          episode.presentation.section === "running",
      )
      .map(({ episode, link }) => episodeRunRow(episode, projectName, link)),
  ];
}

/** The thread on screen is being read, so only other threads show the unread mark. */
export function threadShowsUnread(
  thread: Pick<AgentThread, "thread_id" | "unread">,
  openThreadId: string | null,
): boolean {
  return thread.unread && thread.thread_id !== openThreadId;
}

/** A turn is live while it is queued or running; the rail shows a spinner then. */
export function threadIsLive(thread: AgentThread): boolean {
  return thread.live_state === "running" || thread.live_state === "queued";
}

/** The team list's Working filter holds a thread whose turn is queued or running. */
export function threadIsActive(thread: AgentThread): boolean {
  return thread.chat_state === "working";
}

/** The rail's right edge: "live" while working, else how long ago it last moved. */
export function threadTimeLabel(thread: AgentThread, now: number): string {
  return threadIsLive(thread) ? "live" : sinceLabel(thread.last_activity_at, now);
}

/** The thread whose deep link was asked for, else the original Space thread. */
export function chosenThread(
  threads: readonly AgentThread[],
  threadId: string | null,
): AgentThread | null {
  return (
    threads.find((thread) => thread.thread_id === threadId) ??
    threads.find((thread) => thread.kind === "space" && thread.is_default) ??
    threads[0] ??
    null
  );
}

export const AGENT_HASH = "#/agent";

export function agentThreadHash(threadId: string | null, turnId?: string): string {
  if (!threadId) return AGENT_HASH;
  const thread = `${AGENT_HASH}/${encodeURIComponent(threadId)}`;
  return turnId ? `${thread}?${new URLSearchParams({ turn: turnId })}` : thread;
}

/** What the Agent page opens beside the threads: a run, or any chat of a project. */
export type AgentRunRoute =
  | { projectId: string; episodeId: string }
  | { projectId: string; chatId: string; target: GraphTargetRef };

export function agentRunHash(projectId: string, episodeId: string): string {
  return `${AGENT_HASH}/run/${encodeURIComponent(projectId)}/${encodeURIComponent(episodeId)}`;
}

/** A run's project address as the Space page opens it; any other link is unchanged. */
export function spaceRunLink(link: string): string {
  const match = /^#\/projects\/([^/?#]+)\/targets\/[^/?#]+\/episode\/([^/?#]+)$/.exec(link);
  return match ? `${AGENT_HASH}/run/${match[1]}/${match[2]}` : link;
}

/** A project chat's address as the Space page opens it; any other link is unchanged. */
export function spaceChatLink(link: string): string {
  const match = /^#\/projects\/([^/?#]+)\?(.+)$/.exec(link);
  const params = new URLSearchParams(match?.[2]);
  const chatId = params.get("chat");
  if (!match || !chatId || params.get("view") !== "chats") return link;
  params.delete("chat");
  params.delete("view");
  const path = `${AGENT_HASH}/chat/${match[1]}/${encodeURIComponent(chatId)}`;
  return params.size ? `${path}?${params}` : path;
}

/**
 * `#/agent` opens the Agent view; `#/agent/<thread>` opens one thread, `?turn=` at a turn;
 * `#/agent/run/<project>/<episode>` opens one run's conversation, and
 * `#/agent/chat/<project>/<chat>` any other chat of a project.
 */
export function parseAgentHash(
  hash: string,
): { threadId: string | null; run?: AgentRunRoute } | null {
  if (hash === AGENT_HASH) return { threadId: null };
  const run = /^#\/agent\/(run|chat)\/([^/?#]+)\/([^/?#]+)(?:\?[^#]*)?$/.exec(hash);
  if (run) {
    try {
      return {
        threadId: null,
        run:
          run[1] === "run"
            ? { projectId: decodeURIComponent(run[2]), episodeId: decodeURIComponent(run[3]) }
            : {
                projectId: decodeURIComponent(run[2]),
                chatId: decodeURIComponent(run[3]),
                target: graphTargetFromHash(hash),
              },
      };
    } catch {
      return null;
    }
  }
  const match = /^#\/agent\/([^/?#]+)(?:\?[^#]*)?$/.exec(hash);
  if (!match) return null;
  try {
    return { threadId: decodeURIComponent(match[1]) || null };
  } catch {
    return null;
  }
}

export type TurnCommand = { id: string; text: string; seconds: number | null; at: number };

/** One turn's RCP commands, paired start to exit, for its "Ran 4 commands" line. */
export function turnCommands(task: Pick<AgentTask, "events">): TurnCommand[] {
  const commands = new Map<string, { text: string; start: number; end: number | null }>();
  for (const event of task.events ?? []) {
    if (event.event_kind !== "command") continue;
    const id = event.command_id ?? String(event.event_id);
    const at = Date.parse(event.created_at);
    const known = commands.get(id);
    if (!known) {
      commands.set(id, {
        text: event.message,
        start: at,
        end: event.command_phase === "exit" ? at : null,
      });
    } else if (event.command_phase === "exit") known.end = at;
  }
  return [...commands.entries()].map(([id, { text, start, end }]) => ({
    id,
    text,
    at: start,
    seconds:
      end !== null && Number.isFinite(start) && Number.isFinite(end)
        ? Math.max(0, Math.round((end - start) / 1000))
        : null,
  }));
}

export type TurnStep =
  { kind: "message"; id: string; text: string; at: number } | ({ kind: "command" } & TurnCommand);

/** One turn's in-between messages and RCP commands, in the order they happened. */
export function turnSteps(task: Pick<AgentTask, "events" | "agent_status">): TurnStep[] {
  const messages: TurnStep[] = (task.agent_status?.messages ?? []).map((message, index) => ({
    kind: "message",
    id: `message:${index}`,
    text: message.text,
    at: Date.parse(message.at),
  }));
  const commands: TurnStep[] = turnCommands(task).map((item) => ({ kind: "command", ...item }));
  return [...messages, ...commands].sort((a, b) => (a.at || 0) - (b.at || 0));
}

/** The folded line names the parts a turn has: "2 messages · Ran 4 commands · 12s". */
export function turnStepsSummary(steps: readonly TurnStep[]): string {
  const messages = steps.filter((step) => step.kind === "message").length;
  const commands = steps.flatMap((step) => (step.kind === "command" ? [step] : []));
  return [
    messages ? `${messages} ${messages === 1 ? "message" : "messages"}` : "",
    commands.length ? turnCommandsSummary(commands) : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

/** The folded line: "Ran 4 commands · 12s", with the total only when every command ended. */
export function turnCommandsSummary(commands: readonly TurnCommand[]): string {
  const noun = commands.length === 1 ? "command" : "commands";
  const total = commands.every((command) => command.seconds !== null)
    ? commands.reduce((sum, command) => sum + (command.seconds ?? 0), 0)
    : null;
  return `Ran ${commands.length} ${noun}${total !== null ? ` · ${total}s` : ""}`;
}

function pinnedText(card: ApprovalCard, key: string): string | null {
  const value = card.pinned[key];
  return typeof value === "string" && value.trim() ? value : null;
}

/** The card's question, built from the exact action it will run. */
export function approvalCardTitle(card: ApprovalCard): string {
  const action = card.action;
  switch (action.kind) {
    case "proposal": {
      const verb = action.decision === "approved" ? "Approve" : "Reject";
      const proposal = card.pinned.proposal as { title?: unknown } | undefined;
      const title =
        typeof proposal?.title === "string" && proposal.title.trim() ? proposal.title : null;
      const where = action.branch_id ? ` on branch ${action.branch_id}` : "";
      return title ? `${verb} Proposal${where}: ${title}?` : `${verb} this Proposal${where}?`;
    }
    case "truth_scope":
      return action.writable
        ? `Let agents write to ${action.alias}?`
        : `Make ${action.alias} read-only?`;
    case "experiment_start":
      return "Experiment plan";
    case "auto_research":
      return "Auto-research plan";
    case "merge_branch":
      return `Merge branch ${pinnedText(card, "branch_name") ?? action.branch_id} into main?`;
    case "merge_episode":
      return `Merge this run into ${action.target_branch ?? "main"}?`;
  }
}

/** A plan card's title wherever it shows: its Experiment's, once the graph is read. */
export function planCardTitle(card: ApprovalCard, node?: { title: string } | null): string {
  return node?.title || approvalCardTitle(card);
}

/** A pinned fact as one detail row; nested values read as compact JSON. */
export function approvalCardDetails(card: ApprovalCard): Array<[string, string]> {
  return Object.entries(card.pinned).map(([key, value]) => [
    key.replaceAll("_", " "),
    typeof value === "string" ? value : JSON.stringify(value),
  ]);
}

/** Whether a card still waits on its human: unsettled, and not expired by the server. */
export function askedCardOpen(
  question: Pick<AgentQuestion, "state"> & { card?: Pick<ApprovalCard, "state"> | null },
): boolean {
  return (
    question.state !== "answered" &&
    question.state !== "dismissed" &&
    question.card?.state !== "expired"
  );
}

const TIME = /^\d{1,2}$/;

function clock(hour: string, minute: string): string {
  return `${hour.padStart(2, "0")}:${minute.padStart(2, "0")}`;
}

function localDay(at: Date): string {
  return [
    at.getFullYear(),
    String(at.getMonth() + 1).padStart(2, "0"),
    String(at.getDate()).padStart(2, "0"),
  ].join("-");
}

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** A local time on the 24-hour `HH:MM` clock. */
export function localClock(at: Date): string {
  return clock(String(at.getHours()), String(at.getMinutes()));
}

/** When a card was asked: its clock time today, else with its date, and the year when it differs. */
export function askedLabel(timestamp: string, now: Date): string {
  const at = new Date(timestamp);
  const time = localClock(at);
  if (localDay(at) === localDay(now)) return time;
  const year = at.getFullYear() === now.getFullYear() ? "" : ` ${at.getFullYear()}`;
  return `${at.getDate()} ${MONTHS[at.getMonth()]}${year} ${time}`;
}

/** A thread's time divider: today, yesterday, else the weekday and date, with a different year. */
export function timeDividerLabel(at: Date, now: Date): string {
  const time = localClock(at);
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (localDay(at) === localDay(now)) return `Today · ${time}`;
  if (localDay(at) === localDay(yesterday)) return `Yesterday · ${time}`;
  const date = `${WEEKDAYS[at.getDay()]} ${at.getDate()} ${MONTHS[at.getMonth()]}`;
  const year = at.getFullYear() === now.getFullYear() ? "" : ` ${at.getFullYear()}`;
  return `${date}${year} · ${time}`;
}

/** A local `YYYY-MM-DDTHH:MM` as its time today, weekday this week, else its date. */
function wallLabel(local: string, now: Date): string {
  const [day, time = ""] = local.split("T");
  if (day === localDay(now)) return time;
  const date = new Date(`${day}T00:00`);
  const days = (date.getTime() - new Date(`${localDay(now)}T00:00`).getTime()) / 86_400_000;
  return days > 0 && days < 7 ? `${WEEKDAYS[date.getDay()]} ${time}` : `${day} ${time}`;
}

function everyLabel(minutes: number): string {
  const [count, unit] =
    minutes % 1440 === 0
      ? [minutes / 1440, "day"]
      : minutes % 60 === 0
        ? [minutes / 60, "hour"]
        : [minutes, "minute"];
  return count === 1 ? `Every ${unit}` : `Every ${count} ${unit}s`;
}

/** When a schedule next runs, as the Upcoming list shows it. */
export function scheduleWhen(schedule: AgentSchedule, now = new Date()): string {
  if (schedule.at_local) {
    const [day, time = ""] = schedule.at_local.split("T");
    return day === localDay(now) ? `Today ${time}` : `${day} ${time}`;
  }
  if (schedule.every_minutes) return everyLabel(schedule.every_minutes);
  const fields = (schedule.cron ?? "").trim().split(/\s+/);
  if (fields.length !== 5) return schedule.cron ?? "";
  const [minute, hour, dayOfMonth, month, dayOfWeek] = fields;
  if (!TIME.test(minute) || !TIME.test(hour) || dayOfMonth !== "*" || month !== "*")
    return schedule.cron ?? "";
  if (dayOfWeek === "*") return `Daily ${clock(hour, minute)}`;
  if (dayOfWeek === "1-5") return `Weekdays ${clock(hour, minute)}`;
  return schedule.cron ?? "";
}

/** A repeat's bounds: fires left, its last time, and a start still to come. */
export function scheduleLimits(schedule: AgentSchedule, now = new Date()): string[] {
  const limits: string[] = [];
  if (schedule.fires_left != null) limits.push(`${schedule.fires_left} left`);
  if (schedule.until_local) limits.push(`until ${wallLabel(schedule.until_local, now)}`);
  const wall = zoneWall(schedule.timezone, now);
  if (schedule.start_local && wall !== null && schedule.start_local > wall)
    limits.push(`from ${wallLabel(schedule.start_local, now)}`);
  return limits;
}

/** Active and paused schedules, those the member can switch back on, and a done
 *  one-shot whose wake still waits; the rest are history. */
export function upcomingSchedules(schedules: readonly AgentSchedule[]): AgentSchedule[] {
  return schedules.filter(
    (schedule) =>
      schedule.state === "active" ||
      schedule.state === "paused" ||
      schedule.state === "disabled" ||
      (schedule.state === "done" && Boolean(schedule.pending_since)),
  );
}

/** How many will run without the member: active ones and a done one-shot's waiting
 *  wake. Paused and disabled ones wait for a Resume or an Enable. */
export function firingScheduleCount(schedules: readonly AgentSchedule[]): number {
  return schedules.filter(
    (schedule) =>
      schedule.state === "active" || (schedule.state === "done" && Boolean(schedule.pending_since)),
  ).length;
}

/** The wall clock `YYYY-MM-DDTHH:MM` in `timezone`, or null for an unknown zone. */
function zoneWall(timezone: string, now: Date): string | null {
  let parts: Intl.DateTimeFormatPart[];
  try {
    parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: timezone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).formatToParts(now);
  } catch {
    return null;
  }
  const part = (type: string) => parts.find((item) => item.type === type)?.value ?? "";
  return `${part("year")}-${part("month")}-${part("day")}T${part("hour")}:${part("minute")}`;
}

/** Whether a one-shot's local time has passed in its own zone, so it cannot resume. */
export function oneShotPassed(schedule: AgentSchedule, now = new Date()): boolean {
  if (!schedule.at_local) return false;
  const wall = zoneWall(schedule.timezone, now);
  return wall !== null && schedule.at_local <= wall;
}

/** An instant as the reader's short weekday and time, such as `Mon 09:00`. */
export function scheduleInstant(iso: string): string {
  const at = new Date(iso);
  return Number.isNaN(at.getTime())
    ? ""
    : at.toLocaleString([], {
        weekday: "short",
        hour: "2-digit",
        minute: "2-digit",
        hourCycle: "h23",
      });
}

/** The operation the newest member message started, which is the thread's latest turn. */
export function latestTurnId(messages: readonly ChatMessage[]): string | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const id = messages[index].operation_id;
    if (id) return id;
  }
  return null;
}

/** A handoff's settlement, as the Space thread's wake reports it. */
export interface HandoffReport {
  threadId: string | null;
  projectId: string | null;
  status: string;
}

/** The handoff report a wake line carries, or null for any other line.
 *
 * The wake's source names it; its text is a summary line, then the report as JSON
 * (`render_handoff_report` in src/rcp/runs/agent_thread_commands.py).
 */
export function handoffReport(line: {
  text: string;
  source?: string | null;
}): HandoffReport | null {
  if (line.source !== "handoff_report") return null;
  try {
    const report: unknown = JSON.parse(line.text.slice(line.text.indexOf("\n") + 1));
    if (!report || typeof report !== "object") return null;
    const value = report as Record<string, unknown>;
    const text = (key: string) => (typeof value[key] === "string" ? (value[key] as string) : null);
    const status = text("status");
    return status
      ? {
          threadId: text("thread_id"),
          projectId: text("project_id"),
          status,
        }
      : null;
  } catch {
    return null;
  }
}

export interface WatcherWakeItem {
  purpose: string;
  status: string;
  unobservable: boolean;
  /** The watcher's name and its logs, one per line. */
  detail: string;
}

/** The watchers a wake's prompt names, for a person to read.
 *
 * Reads the list lines of `watcher_wake_message` and `watcher_check_in_message` in
 * src/rcp/watchers.py; a prompt without any, such as an Experiment's, names none.
 */
export function watcherWakes(text: string): WatcherWakeItem[] {
  const wakes: WatcherWakeItem[] = [];
  for (const line of text.split("\n")) {
    const watcher = /^- watcher `(.+?)`: (.+)$/.exec(line);
    if (watcher) {
      const checkIn = /^(.+)\. (Check-in \d+ of \d+) \(\d+%\): .+$/.exec(watcher[2]);
      wakes.push({
        purpose: checkIn?.[1] ?? watcher[2],
        status: checkIn?.[2] ?? "Done",
        unobservable: false,
        detail: watcher[1],
      });
      continue;
    }
    const wake = wakes.at(-1);
    if (!wake) continue;
    if (/^ {2}- .*\(unobservable\b/.test(line)) {
      wake.status = "Could not be checked";
      wake.unobservable = true;
    }
    const log = /^ {2}- (?:external check )?log `(.+?)`(.*)$/.exec(line);
    if (log) wake.detail += `\n${log[1]}${log[2]}`;
  }
  return wakes;
}

/** The browser's IANA zone, sent with each message so schedules default to it. */
export function browserTimezone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
}

/** The lines an agent window holds, and whether earlier turns exist beyond them. */
export type ShownTurns = { messages: ChatMessage[]; older: boolean };

/**
 * The newest turns laid over the lines already shown: lines older than the tail's
 * first stay, so turns read earlier never drop out while the thread grows.
 */
export function joinTail(shown: ShownTurns | null, tail: ChatTranscript): ShownTurns {
  const first = tail.messages[0]?.message_id;
  const at = shown && first ? shown.messages.findIndex((line) => line.message_id === first) : -1;
  return shown && at > 0
    ? { messages: [...shown.messages.slice(0, at), ...tail.messages], older: shown.older }
    : { messages: tail.messages, older: tail.older ?? false };
}
