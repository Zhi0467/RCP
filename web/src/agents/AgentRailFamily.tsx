import { RunMark } from "./AgentMark";
import { useAgentLinks } from "./spaceAgentLinks";
import { AgentRailRow, type RailActions, type RailFold } from "./AgentRailRow";
import {
  foldedSignal,
  runSignal,
  type RunRow,
  sinceLabel,
  threadPlace,
  threadSignal,
  type ThreadFamily,
} from "./agentThreadModel";

const SIGNAL_NOTES = { needs_you: ", needs you", live: ", working", unread: ", unread" };

const counted = (count: number, one: string, many: string) =>
  count ? [`${count} ${count === 1 ? one : many}`] : [];

function RailRun({ run, now, active }: { run: RunRow; now: number; active: boolean }) {
  const links = useAgentLinks();
  const signal = runSignal(run);
  return (
    <div className="thread-row is-branch is-run">
      <a
        role="option"
        aria-selected={active}
        aria-current={active ? "page" : undefined}
        className={active ? "active" : undefined}
        href={links.run(run.link)}
        title={`${run.title}\n${run.label}`}
      >
        <RunMark run={run} />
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
  openRunId,
  ...row
}: {
  family: ThreadFamily;
  runs: RunRow[];
  folded: boolean;
  onToggle: () => void;
  openThreadId: string | null;
  openRunId: string | null;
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
  const chats = runs.filter((run) => run.kind === "chat").length;
  const contents = [
    ...counted(branches.length, "branch", "branches"),
    ...counted(runs.length - chats, "run", "runs"),
    ...counted(chats, "chat", "chats"),
  ].join(" and ");
  const fold: RailFold | undefined =
    original && count > 0
      ? {
          count,
          label: `${folded ? "Show" : "Hide"} ${contents} of ${original.agent_name}${signal ? SIGNAL_NOTES[signal] : ""}`,
          folded,
          signal,
          holdsOpen:
            folded &&
            (branches.some((branch) => branch.thread_id === row.openThreadId) ||
              runs.some((run) => run.id === openRunId)),
          listId,
          onToggle,
        }
      : undefined;
  return (
    <div className="thread-family" data-space={original && !original.project_id ? "" : undefined}>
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
              <RailRun key={run.id} run={run} now={row.now} active={run.id === openRunId} />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
