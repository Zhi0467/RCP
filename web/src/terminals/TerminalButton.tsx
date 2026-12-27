import { SquareTerminal } from "lucide-react";
import { useProjectResource } from "../projects/projectResources";
import { terminalsProfile } from "./terminalResources";

/** Opens the terminal pane; hidden while no machine of the project can hold a shell. */
export function TerminalButton({
  projectId,
  open,
  onClick,
}: {
  projectId: string;
  open: boolean;
  onClick: () => void;
}) {
  const { value } = useProjectResource(terminalsProfile(projectId));
  const count = value?.sessions.length ?? 0;
  const available =
    count > 0 ||
    value?.repositories.some((repository) => repository.eligible || repository.probe_state);
  if (!available && !open) return null;
  return (
    <button
      className={`agent-pane-button terminal-pane-button${open ? " is-open" : ""}`}
      type="button"
      aria-expanded={open}
      aria-label={count ? `Terminal: ${count} open` : "Terminal"}
      title="Terminal"
      onClick={onClick}
    >
      <SquareTerminal size={14} />
      {count > 0 && <span>{count}</span>}
    </button>
  );
}
