import type {
  AgentRunConfig,
  AgentTask,
  Episode,
  ExternalWatcherRecord,
  ExperimentControlState,
  ExperimentLoopHealth,
  GraphCondition,
  GraphWatcherRecord,
  GraphNode,
  GraphTargetRef,
  ProviderId,
  RunPresentation,
  WatcherRecord,
} from "../core/types";
import { MAIN_GRAPH, sameGraphTarget } from "../core/graphTarget.ts";
import { isControlNode } from "../graph/researchType.ts";

/** Unused turns an episode that paused for its human resumes with; null when it cannot. */
export function pausedResumeTurns(episode: Episode | null | undefined): number | null {
  if (!episode?.can_continue || episode.ending !== "human_pause") return null;
  const turns = episode.budget.invocations_remaining;
  return turns > 0 ? turns : null;
}

/** The run as its Experiment publishes it, refined by node, watcher, and session rules. */
export function runPresentation(control: ExperimentControlState): RunPresentation | null {
  return control.presentation ?? control.episode?.presentation ?? null;
}

export interface AgentTaskGroup {
  rootId: string;
  root: AgentTask;
  latest: AgentTask;
  attempts: AgentTask[];
}

export interface ExperimentRun {
  node: GraphNode;
  control: ExperimentControlState;
  taskGroup: AgentTaskGroup | null;
  currentTask: AgentTask | null;
  watchers: WatcherRecord[];
  watcherItems: ExperimentWatcherItem[];
  currentWatchers: WatcherRecord[];
  health: ExperimentLoopHealth;
}

export interface ExperimentWatcherCounts {
  finished: number;
  degraded: number;
  running: number;
  stopped: number;
}

export interface ExperimentWatcherGroup {
  groupId: string;
  label: string;
  watchers: ExternalWatcherRecord[];
  counts: ExperimentWatcherCounts;
}

export type ExperimentWatcherItem =
  { kind: "group"; group: ExperimentWatcherGroup } | { kind: "watcher"; watcher: WatcherRecord };

export function isExternalWatcherRecord(watcher: WatcherRecord): watcher is ExternalWatcherRecord {
  return "check_command" in watcher;
}

export function isGraphWatcherRecord(watcher: WatcherRecord): watcher is GraphWatcherRecord {
  return "condition" in watcher;
}

export function graphConditionLabel(condition: GraphCondition): string {
  return "status_in" in condition
    ? `${condition.node_id} reaches ${condition.status_in.join(" or ")}`
    : `Proposal on ${condition.node_id} is resolved`;
}

const GENERIC_LOG_NAMES = new Set(["log", "stdout", "stderr", "output", "out"]);

/** A bare "log" says nothing; keep its parent folder so rows stay distinguishable. */
export function jobLabel(path: string): string {
  const parts = path.split("/").filter(Boolean);
  const name = parts.at(-1) ?? "";
  if (!GENERIC_LOG_NAMES.has(name) || parts.length < 2) return name;
  const folder = parts.at(-2) ?? "";
  return `${folder.length > 16 ? `${folder.slice(0, 8)}…` : folder}/${name}`;
}

/** A watcher reads by what it waits for; a legacy watcher named only by its log reads by the job. */
export function externalWatcherLabel(
  watcher: Pick<ExternalWatcherRecord, "purpose" | "log_path" | "watcher_id">,
): string {
  const purpose = watcher.purpose?.trim();
  if (purpose && purpose !== watcher.log_path) return purpose;
  return jobLabel(watcher.log_path) || watcher.watcher_id;
}

export function watcherLastObservedAt(watcher: WatcherRecord): string | null {
  return isGraphWatcherRecord(watcher) ? watcher.last_evaluated_at : watcher.last_checked_at;
}

/**
 * Chats show the resources they can observe: an Experiment node's same-target loop watchers and the exact
 * conversation's own watchers. Experiment-loop provenance does not make a chat its
 * owner, while generic self-wake watchers never leak into another conversation.
 */
export function visibleChatWatchers(
  watchers: WatcherRecord[],
  chatId: string,
  node: GraphNode | null | undefined,
  graphTarget: GraphTargetRef,
): WatcherRecord[] {
  const experimentNodeId = node && isControlNode(node.type) ? node.id : null;
  const visible = new Map<string, WatcherRecord>();
  for (const watcher of watchers) {
    // The strip is for live work only; ended watchers stay in Runs. A job whose
    // observer stopped but that can still be cancelled is still running.
    const live =
      watcher.status === "active" ||
      watcher.status === "degraded" ||
      (isExternalWatcherRecord(watcher) && watcher.can_cancel);
    if (!live) continue;
    const nodeLoopWatcher =
      experimentNodeId !== null &&
      watcher.continuation.patch_kind === "experiment_loop" &&
      watcher.continuation.control_node_id === experimentNodeId &&
      sameGraphTarget(watcher.graph_target, graphTarget);
    const chatWatcher = watcher.chat_id === chatId;
    if (nodeLoopWatcher || chatWatcher) visible.set(watcher.watcher_id, watcher);
  }
  return [...visible.values()];
}

export function isExperimentLoopTask(task: AgentTask): boolean {
  return (
    task.request?.patch_kind === "experiment_loop" && Boolean(task.request?.control_node_id ?? null)
  );
}

/** The whole positive integer a human typed to authorize a budget, or null.
 *
 * `parseInt` would accept a prefix, reading "1e2" as 1 and "2.5" as 2, and
 * `Number` alone rounds past 2^53, so "9007199254740993" would authorize
 * 9007199254740992. Either way the budget submitted is not the one on screen.
 */
export function authorizedInvocationCount(input: string): number | null {
  const trimmed = input.trim();
  if (!trimmed) return null;
  const value = Number(trimmed);
  return Number.isSafeInteger(value) && value >= 1 ? value : null;
}

export function buildExperimentRun(
  node: GraphNode,
  control: ExperimentControlState,
  tasks: AgentTask[],
  allWatchers: WatcherRecord[],
): ExperimentRun {
  const watchers = allWatchers
    .filter(
      (watcher) =>
        watcher.continuation.patch_kind === "experiment_loop" &&
        watcher.continuation.control_node_id === node.id &&
        sameGraphTarget(watcher.graph_target, control.episode?.graph_target ?? MAIN_GRAPH),
    )
    .sort(
      (left, right) =>
        right.created_at.localeCompare(left.created_at) ||
        left.watcher_id.localeCompare(right.watcher_id),
    );
  const currentWatchers = watchers.filter(
    (watcher) =>
      Boolean(control.episode_id) && watcher.continuation.control_episode_id === control.episode_id,
  );
  const { taskGroup, currentTask } = currentExperimentTaskGroup(node.id, control, tasks);
  return {
    node,
    control,
    taskGroup,
    currentTask,
    watchers,
    watcherItems: experimentWatcherDisplayItems(watchers),
    currentWatchers,
    health: control.health,
  };
}

/** Keep an Experiment's immutable watcher group visible as one operational unit. */
export function experimentWatcherDisplayItems(watchers: WatcherRecord[]): ExperimentWatcherItem[] {
  const groups = new Map<string, ExperimentWatcherGroup>();
  const items: ExperimentWatcherItem[] = [];
  for (const watcher of watchers) {
    if (!isExternalWatcherRecord(watcher) || !watcher.group_id) {
      items.push({ kind: "watcher", watcher });
      continue;
    }
    let group = groups.get(watcher.group_id);
    if (!group) {
      group = {
        groupId: watcher.group_id,
        label: watcher.group_label ?? watcher.group_id,
        watchers: [],
        counts: { finished: 0, degraded: 0, running: 0, stopped: 0 },
      };
      groups.set(watcher.group_id, group);
      items.push({ kind: "group", group });
    }
    group.watchers.push(watcher);
    group.counts[watcherGroupCountKey(watcher)] += 1;
  }
  return items;
}

function watcherGroupCountKey(watcher: ExternalWatcherRecord): keyof ExperimentWatcherCounts {
  switch (watcher.status) {
    case "completed":
      return "finished";
    case "active":
      return "running";
    case "degraded":
      return "degraded";
    case "stopped":
      return "stopped";
  }
}

export function groupAgentTasks(tasks: AgentTask[]): AgentTaskGroup[] {
  const byId = new Map(tasks.map((task) => [task.operation_id, task]));
  const grouped = new Map<string, AgentTask[]>();
  tasks.forEach((task) => {
    const rootId = logicalRootId(task, byId);
    const attempts = grouped.get(rootId) ?? [];
    attempts.push(task);
    grouped.set(rootId, attempts);
  });
  return [...grouped.entries()]
    .map(([rootId, attempts]) => {
      attempts.sort(compareTaskAscending);
      return {
        rootId,
        root: byId.get(rootId) ?? attempts[0],
        latest: attempts.at(-1) ?? attempts[0],
        attempts,
      };
    })
    .sort((left, right) => compareTaskAscending(right.latest, left.latest));
}

function currentExperimentTaskGroup(
  nodeId: string,
  control: ExperimentControlState,
  tasks: AgentTask[],
): { taskGroup: AgentTaskGroup | null; currentTask: AgentTask | null } {
  const nodeTasks = tasks.filter(
    (task) => isExperimentLoopTask(task) && task.request.control_node_id === nodeId,
  );
  const currentOperationId = control.operational.current_operation_id;
  const currentTask = currentOperationId
    ? (nodeTasks.find((task) => task.operation_id === currentOperationId) ?? null)
    : null;
  const episodeTasks = control.episode_id
    ? nodeTasks.filter((task) => taskEpisodeId(task) === control.episode_id)
    : nodeTasks;
  const groups = groupAgentTasks(episodeTasks);
  const taskGroup =
    (currentOperationId
      ? groups.find((group) =>
          group.attempts.some((task) => task.operation_id === currentOperationId),
        )
      : null) ??
    groups[0] ??
    null;
  return { taskGroup, currentTask };
}

function taskEpisodeId(task: AgentTask): string | null {
  const value = task.request.control_episode_id;
  return typeof value === "string" && value ? value : null;
}

function logicalRootId(task: AgentTask, byId: Map<string, AgentTask>): string {
  const seen = new Set([task.operation_id]);
  let current = task;
  while (
    current.parent_operation_id &&
    byId.has(current.parent_operation_id) &&
    !seen.has(current.parent_operation_id)
  ) {
    seen.add(current.parent_operation_id);
    current = byId.get(current.parent_operation_id) as AgentTask;
  }
  return current.operation_id;
}

function compareTaskAscending(left: AgentTask, right: AgentTask): number {
  return (
    left.created_at.localeCompare(right.created_at) ||
    left.operation_id.localeCompare(right.operation_id)
  );
}

export function experimentRunConfig(
  run: ExperimentRun,
  baseMachine: string,
): AgentRunConfig | null {
  const request = (run.currentTask ?? run.taskGroup?.latest)?.request;
  const agent = request?.provider ? request : run.control.operational.session;
  if (!agent.provider) return null;
  return {
    provider: agent.provider as ProviderId,
    model: agent.model ?? "",
    reasoning: agent.reasoning ?? "",
    fast: agent.fast ?? false,
    run_on: baseMachine,
  };
}
