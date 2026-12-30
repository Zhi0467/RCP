import { FlaskConical, Telescope } from "lucide-react";
import type { RunningRow } from "../core/types";
import { AgentMarkSignal } from "./AgentMark";
import { AgentRailRow, type RailActions, type RailFold } from "./AgentRailRow";
import {
  foldedSignal,
  runSignal,
  sinceLabel,
  threadPlace,
  threadSignal,
  type ThreadFamily,
} from "./agentThreadModel";

const SIGNAL_NOTES = { needs_you: ", needs you", live: ", working", unread: ", unread" };

const counted = (count: number, one: string, many: string) =>
  count ? [`${count} ${count === 1 ? one : many}`] : [];

function RailRun({ run, now }: { run: RunningRow; now: number }) {
  const signal = runSignal(run);
  const Icon = run.kind === "auto_research" ? Telescope : FlaskConical;
  return (
    <div className="thread-row is-branch is-run">
      <a href={run.link} title={`${run.title}\n${run.label}`}>
        <span className="agent-mark" aria-hidden="true">
          <Icon size={15} />
          <AgentMarkSignal signal={signal} />
        </span>
        <span className="agent-row-title">{run.title}</span>
        <span className="visually-hidden">, {run.label}</span>
        <time className={signal === "live" ? "live" : undefined}>
          {signal === "live" ? "live" : sinceLabel(run.at, now)}
        </time>
      </a>
    </div>
  );
}

/** One agent of the rail with what belongs to it: its branches, then its project's open runs. */
export function AgentRailFamily({
  family: { original, branches },
  runs,
  folded,
  onToggle,
  ...row
}: {
  family: ThreadFamily;
  runs: RunningRow[];
  folded: boolean;
  onToggle: () => void;
  openThreadId: string | null;
  now: number;
  actions: RailActions;
}) {
  const listId = `agent-branches-${original ? threadPlace(original) : "loose"}`;
  const count = branches.length + runs.length;
  const signal = folded
    ? foldedSignal([
        ...branches.map((branch) => threadSignal(branch, row.openThreadId)),
        ...runs.map(runSignal),
      ])
    : null;
  const contents = [
    ...counted(branches.length, "branch", "branches"),
    ...counted(runs.length, "run", "runs"),
  ].join(" and ");
  const fold: RailFold | undefined =
    original && count > 0
      ? {
          count,
          label: `${folded ? "Show" : "Hide"} ${contents} of ${original.agent_name}${signal ? SIGNAL_NOTES[signal] : ""}`,
          folded,
          signal,
          holdsOpen: folded && branches.some((branch) => branch.thread_id === row.openThreadId),
          listId,
          onToggle,
        }
      : undefined;
  return (
    <div className="thread-family" data-space={original?.kind === "space" ? "" : undefined}>
      {original && <AgentRailRow {...row} thread={original} branch={false} fold={fold} />}
      {count > 0 && (
        <div
          className={`thread-branches${folded ? " is-folded" : ""}${original ? "" : " is-loose"}`}
          id={listId}
          role="group"
          aria-label={original ? `Under ${original.agent_name}` : "Branches"}
        >
          <div>
            {branches.map((branch) => (
              <AgentRailRow {...row} key={branch.thread_id} thread={branch} branch />
            ))}
            {runs.map((run) => (
              <RailRun key={run.id} run={run} now={row.now} />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
