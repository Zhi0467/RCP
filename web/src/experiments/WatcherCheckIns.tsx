import type { WatcherRecord } from "../core/types";
import { useMinuteClock } from "../core/useMinuteClock";
import { checkInProgress, formatHours } from "./checkInProgress";

export function WatcherCheckIns({ watcher }: { watcher: WatcherRecord }) {
  const open = watcher.status === "active" || watcher.status === "degraded";
  const now = useMinuteClock(open && Boolean(watcher.expected_hours));
  const progress = checkInProgress(watcher, now);
  if (!progress) return null;
  return (
    <div className={`watcher-checkins${progress.overdue ? " overdue" : ""}`}>
      <div className="track">
        <div className="elapsed" style={{ width: `${progress.fillPercent}%` }} />
        {progress.ticks.map((tick) => (
          <span
            key={tick.percent}
            className={`tick ${tick.state}`}
            style={{ left: `${tick.percent}%` }}
            title={`Check-in at ${formatHours(tick.hours)} h${tick.state === "done" ? " · done" : ""}`}
          />
        ))}
        <span
          className="tick end"
          style={{ left: "100%" }}
          title={`Expected end · ${formatHours(progress.expectedHours)} h`}
        />
      </div>
      <span className="watcher-checkins-time">
        {formatHours(progress.elapsedHours)} h / ~{formatHours(progress.expectedHours)} h
      </span>
    </div>
  );
}
