import type { AgentTask } from "../core/types";

/** The turn's staged change, shown until the turn ends and its real card takes over. */
export function PendingChangeLine({ task }: { task: AgentTask }) {
  const pending = task.active ? task.pending_change : null;
  const count = pending?.nodes.length ?? 0;
  if (!pending || !count) return null;
  const noun =
    pending.decisions === count ? "Decision" : pending.proposals === count ? "Proposal" : "change";
  return (
    <span className="agent-turn-pending" title={pending.nodes.map((node) => node.title).join("\n")}>
      {`${count} ${noun}${count === 1 ? "" : "s"} pending`}
    </span>
  );
}
