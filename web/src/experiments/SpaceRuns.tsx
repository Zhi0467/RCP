import { ExperimentLoopMetadata } from "./ExperimentLoopMetadata";
import { BranchTag } from "../core/BranchTag";
import { ChevronRight, FlaskConical, Telescope, WifiOff } from "lucide-react";
import { useMemo, useState, type CSSProperties } from "react";
import { spaceRunRouteToken } from "./experimentBoardModel";
import type { ResolvedTheme } from "../ui/theme";
import type { SpaceRunIndexEntry, SpaceRunMode } from "../core/types";
import {
  EpisodeArchiveButton,
  EpisodeAuthor,
  type ArchiveEpisodeAction,
} from "./EpisodeRunControls";

interface Props {
  theme: ResolvedTheme;
  entries: SpaceRunIndexEntry[];
  stale?: boolean;
  onOpen: (projectId: string, experimentRoute?: string) => void;
  onArchive: ArchiveEpisodeAction;
}

/** Lifecycle badge colours, per painted theme.
 *
 * These are literal pairs rather than palette tokens because the contrast
 * guarantee is asserted on the exact values a reader sees; `contrastRatio`
 * cannot resolve a `var()` outside a browser.
 */
export const SPACE_RUN_BADGE_PALETTE: Record<
  ResolvedTheme,
  Record<SpaceRunIndexEntry["health_tone"], { background: string; foreground: string }>
> = {
  "classic-light": {
    running: { background: "#dce9e5", foreground: "#245759" },
    waiting: { background: "#f4e7c1", foreground: "#604600" },
    degraded: { background: "#f5e5df", foreground: "#7d2e24" },
    stopping: { background: "#f4e7c1", foreground: "#604600" },
    stopped: { background: "#eee3d3", foreground: "#4d443c" },
    actionable: { background: "#f5e5df", foreground: "#7d2e24" },
    completed: { background: "#dce9e5", foreground: "#245759" },
  },
  "classic-dark": {
    running: { background: "#1e3a38", foreground: "#8fd3cb" },
    waiting: { background: "#3a301a", foreground: "#e8c579" },
    degraded: { background: "#3d2521", foreground: "#f0a08c" },
    stopping: { background: "#3a301a", foreground: "#e8c579" },
    stopped: { background: "#2c2621", foreground: "#bdb2a2" },
    actionable: { background: "#3d2521", foreground: "#f0a08c" },
    completed: { background: "#1e3a38", foreground: "#8fd3cb" },
  },
  "aqua-light": {
    running: { background: "#dcece8", foreground: "#28594f" },
    waiting: { background: "#f2e9ce", foreground: "#675016" },
    degraded: { background: "#f2e0dd", foreground: "#803f35" },
    stopping: { background: "#f2e9ce", foreground: "#675016" },
    stopped: { background: "#e2e6eb", foreground: "#4a5664" },
    actionable: { background: "#f2e0dd", foreground: "#803f35" },
    completed: { background: "#dcece8", foreground: "#28594f" },
  },
  "aqua-dark": {
    running: { background: "#24443e", foreground: "#a5dace" },
    waiting: { background: "#443b27", foreground: "#ead293" },
    degraded: { background: "#4d3032", foreground: "#efb4ad" },
    stopping: { background: "#443b27", foreground: "#ead293" },
    stopped: { background: "#343f4c", foreground: "#c0cedd" },
    actionable: { background: "#4d3032", foreground: "#efb4ad" },
    completed: { background: "#24443e", foreground: "#a5dace" },
  },
  "snowbound-light": {
    running: { background: "#d6efe0", foreground: "#155232" },
    waiting: { background: "#fbefc4", foreground: "#5c4300" },
    degraded: { background: "#f6dcdc", foreground: "#8c1a1e" },
    stopping: { background: "#fbefc4", foreground: "#5c4300" },
    stopped: { background: "#dfe7f2", foreground: "#33415e" },
    actionable: { background: "#f6dcdc", foreground: "#8c1a1e" },
    completed: { background: "#d6efe0", foreground: "#155232" },
  },
  "snowbound-dark": {
    running: { background: "#12352a", foreground: "#8ee6a6" },
    waiting: { background: "#3a3416", foreground: "#ffd36e" },
    degraded: { background: "#3e1d24", foreground: "#ff9c84" },
    stopping: { background: "#3a3416", foreground: "#ffd36e" },
    stopped: { background: "#1f2d55", foreground: "#b8c6ea" },
    actionable: { background: "#3e1d24", foreground: "#ff9c84" },
    completed: { background: "#12352a", foreground: "#8ee6a6" },
  },
};

export function SpaceRuns({ entries, stale = false, theme, onOpen, onArchive }: Props) {
  const [showArchived, setShowArchived] = useState(false);
  const groups = useMemo(() => {
    const visible = entries.filter((entry) => !entry.archived);
    const needsAction = visible.filter((entry) => entry.run_section === "actionable");
    const inProgress = visible.filter((entry) => entry.run_section === "running");
    const completed = visible.filter((entry) => entry.run_section === "completed");
    return {
      needsAction,
      inProgress,
      completed,
      completedByMode: [
        {
          mode: "experiment_loop" as const,
          title: "Experiment loop",
          entries: completed.filter((entry) => entry.mode === "experiment_loop"),
        },
        {
          mode: "auto_research" as const,
          title: "Auto-research",
          entries: completed.filter((entry) => entry.mode === "auto_research"),
        },
      ],
    };
  }, [entries]);

  return (
    <section className="space-runs" aria-labelledby="space-runs-title">
      <header className="space-runs-header">
        <h2 id="space-runs-title" title={stale ? "Runs couldn't refresh. Retrying." : undefined}>
          Runs
        </h2>
        <label className="show-archived-runs">
          <input
            type="checkbox"
            checked={showArchived}
            onChange={(event) => setShowArchived(event.target.checked)}
          />
          Show archived
        </label>
      </header>

      <div className="space-runs-sections">
        <RunSection
          title="Needs action"
          entries={groups.needsAction}
          theme={theme}
          onOpen={onOpen}
          onArchive={onArchive}
        />
        <RunSection
          title="In progress"
          entries={groups.inProgress}
          theme={theme}
          onOpen={onOpen}
          onArchive={onArchive}
        />
        <section className="space-runs-completed" aria-label="Completed runs">
          <header title="Last 7 days">
            <h3>Completed</h3>
            <span>{groups.completed.length}</span>
          </header>
          {groups.completedByMode.map((group) => (
            <CompletedGroup
              {...group}
              theme={theme}
              onOpen={onOpen}
              onArchive={onArchive}
              key={group.mode}
            />
          ))}
        </section>
        {showArchived && (
          <RunSection
            title="Archived"
            entries={entries.filter((entry) => entry.archived)}
            theme={theme}
            onOpen={onOpen}
            onArchive={onArchive}
          />
        )}
      </div>
    </section>
  );
}

function RunSection({
  title,
  entries,
  theme,
  onOpen,
  onArchive,
}: {
  title: string;
  entries: SpaceRunIndexEntry[];
  theme: ResolvedTheme;
  onOpen: Props["onOpen"];
  onArchive: ArchiveEpisodeAction;
}) {
  return (
    <section className="space-runs-section" aria-label={title}>
      <header>
        <h3>{title}</h3>
        <span>{entries.length}</span>
      </header>
      {entries.length > 0 && (
        <RunRows entries={entries} theme={theme} onOpen={onOpen} onArchive={onArchive} />
      )}
    </section>
  );
}

function CompletedGroup({
  mode,
  title,
  entries,
  theme,
  onOpen,
  onArchive,
}: {
  mode: SpaceRunMode;
  title: string;
  entries: SpaceRunIndexEntry[];
  theme: ResolvedTheme;
  onOpen: Props["onOpen"];
  onArchive: ArchiveEpisodeAction;
}) {
  if (entries.length === 0) return null;
  return (
    <details className="space-runs-group">
      <summary>
        <span aria-hidden="true">
          {mode === "experiment_loop" ? <FlaskConical size={14} /> : <Telescope size={14} />}
        </span>
        <strong>{title}</strong>
        <span>{entries.length}</span>
        <ChevronRight className="space-runs-fold" size={14} aria-hidden="true" />
      </summary>
      <RunRows entries={entries} theme={theme} onOpen={onOpen} onArchive={onArchive} />
    </details>
  );
}

function RunRows({
  entries,
  theme,
  onOpen,
  onArchive,
}: {
  entries: SpaceRunIndexEntry[];
  theme: ResolvedTheme;
  onOpen: Props["onOpen"];
  onArchive: ArchiveEpisodeAction;
}) {
  return (
    <ul className="space-runs-rows">
      {entries.map((entry) => (
        <SpaceRunRow
          entry={entry}
          theme={theme}
          onOpen={onOpen}
          onArchive={onArchive}
          key={entry.episode_id}
        />
      ))}
    </ul>
  );
}

export function SpaceRunRow({
  entry,
  theme,
  onOpen,
  onArchive,
}: {
  entry: SpaceRunIndexEntry;
  theme: ResolvedTheme;
  onOpen: Props["onOpen"];
  onArchive: ArchiveEpisodeAction;
}) {
  const badge = SPACE_RUN_BADGE_PALETTE[theme][entry.health_tone];
  return (
    <li className={`space-run-row ${entry.health_tone}`} data-episode-id={entry.episode_id}>
      <button
        type="button"
        onClick={() => {
          onOpen(entry.project_id, spaceRunRouteToken(entry));
        }}
      >
        <span className="space-run-rail" aria-hidden="true" />
        <span className="space-run-copy">
          <strong>{entry.title}</strong>
          <span className="space-run-attribution">
            <span>{entry.project_name}</span>
            <EpisodeAuthor author={entry.authorized_by} />
          </span>
        </span>
        <span className="space-run-meta">
          <span
            className={`status-pill ${entry.health_tone}`}
            style={
              {
                backgroundColor: badge.background,
                color: badge.foreground,
              } as CSSProperties
            }
          >
            {entry.health_label}
          </span>
          {entry.project_reachable === false && (
            <span className="space-run-unavailable">
              <WifiOff size={12} aria-hidden="true" /> Unavailable
            </span>
          )}
          {/* Space rows span projects; names arrive once the index carries them. */}
          <BranchTag refs={null} target={entry.graph_target} name={entry.graph_branch_name} />
          <time dateTime={entry.started_at}>{formatActivity(entry.started_at)}</time>
        </span>
        <ChevronRight className="space-run-arrow" size={16} aria-hidden="true" />
      </button>
      {entry.mode === "experiment_loop" && (
        <span className="space-run-loop-metadata">
          <ExperimentLoopMetadata
            projectId={entry.project_id}
            graphTarget={entry.graph_target}
            metadata={entry}
            author={entry.authorized_by}
          />
        </span>
      )}
      <EpisodeArchiveButton episode={entry} onArchive={onArchive} />
    </li>
  );
}

function formatActivity(timestamp: string): string {
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return "Activity time unavailable";
  return date.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}
