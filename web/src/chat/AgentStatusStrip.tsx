import { FoldVertical } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { AgentCompaction, ProviderLimitReading } from "../core/types";
import {
  agentStatusView,
  contextFraction,
  contextScale,
  formatLimitReset,
  formatTokens,
  limitTitle,
  mostUsedWindow,
  nearLimitWindow,
  NEAR_LIMIT,
  type AgentStatusView,
  type StatusTask,
} from "./agentStatusModel";

/** The chat header's running-subagent chip, compaction chip and context ring,
 *  and the one panel any of them opens. The context chip and its Context and
 *  Limits sections always show, with a dash for what no turn has reported. */
export function AgentStatusStrip({ tasks }: { tasks: StatusTask[] }) {
  const [open, setOpen] = useState(false);
  // The strip sits at the right of the Agents header but the left of a node chat
  // window, so the panel opens toward whichever side has room for it.
  const [opensLeft, setOpensLeft] = useState(true);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  const view = agentStatusView(tasks) ?? EMPTY_VIEW;
  const fraction = contextFraction(view);
  const busiest = mostUsedWindow(view);
  const toggle = () => {
    if (!open && root.current) setOpensLeft(roomToTheLeft(root.current) >= PANEL_WIDTH_PX + 8);
    setOpen(!open);
  };
  const percent = fraction == null ? null : Math.round(fraction * 100);
  const nearLimit = nearLimitWindow(view);

  return (
    <div className="agent-status" ref={root}>
      {view.runningSubagents > 0 && (
        <button
          type="button"
          className="agent-status-chip subagents"
          aria-label={`${view.runningSubagents} running subagents`}
          aria-expanded={open}
          onClick={toggle}
        >
          <span className="agent-status-dot running" />
          {view.runningSubagents}
        </button>
      )}
      {view.compactions.length > 0 && (
        <button
          type="button"
          className="agent-status-chip compactions"
          aria-label={`${view.compactions.length} compactions`}
          aria-expanded={open}
          onClick={toggle}
        >
          <FoldVertical size={12} />
          {view.compactions.length}
        </button>
      )}
      <button
        type="button"
        className="agent-status-chip context"
        data-compacting={view.compacting || undefined}
        data-near-limit={nearLimit ? true : undefined}
        title={nearLimit ? limitTitle(nearLimit) : undefined}
        aria-label="Context"
        aria-expanded={open}
        onClick={toggle}
      >
        {view.contextTokens != null ? (
          <>
            <ContextRing fraction={fraction ?? 0} />
            <span className="agent-status-context-full">
              {formatTokens(view.contextTokens)}
              {contextScale(view) ? ` / ${formatTokens(contextScale(view)!)}` : ""}
            </span>
            <span className="agent-status-context-short">
              {percent == null ? formatTokens(view.contextTokens) : `${percent}%`}
            </span>
          </>
        ) : busiest ? (
          <>
            <ContextRing fraction={busiest.used} />
            <span>
              {busiest.label} {Math.round(busiest.used * 100)}%
            </span>
          </>
        ) : (
          <>
            <ContextRing fraction={0} />
            <span>—</span>
          </>
        )}
      </button>
      {open && (
        <>
          <div className="agent-status-scrim" onClick={() => setOpen(false)} />
          <AgentStatusPanel view={view} fraction={fraction} opensLeft={opensLeft} />
        </>
      )}
    </div>
  );
}

function ContextRing({ fraction }: { fraction: number }) {
  return (
    <svg className="agent-status-ring" viewBox="0 0 18 18" aria-hidden="true">
      <circle cx="9" cy="9" r="7" pathLength={100} className="track" />
      <circle
        cx="9"
        cy="9"
        r="7"
        pathLength={100}
        className="fill"
        strokeDasharray={`${fraction * 100} 100`}
        transform="rotate(-90 9 9)"
      />
    </svg>
  );
}

const EMPTY_VIEW: AgentStatusView = {
  task: null,
  contextTokens: null,
  contextWindow: null,
  autocompactTokens: null,
  compacting: false,
  subagents: [],
  runningSubagents: 0,
  compactions: [],
  limits: null,
  runtime: null,
};

/** Width the panel needs, matching `.agent-status-panel` in 08-chat.css. */
const PANEL_WIDTH_PX = 300;

/** Pixels between the strip's right edge and the left edge of whatever clips it. */
function roomToTheLeft(element: HTMLElement): number {
  let clip = element.parentElement;
  while (clip && getComputedStyle(clip).overflowX === "visible") clip = clip.parentElement;
  return element.getBoundingClientRect().right - (clip?.getBoundingClientRect().left ?? 0);
}

function AgentStatusPanel({
  view,
  fraction,
  opensLeft,
}: {
  view: AgentStatusView;
  fraction: number | null;
  opensLeft: boolean;
}) {
  const runtime = view.runtime;
  return (
    <div
      className="agent-status-panel"
      data-opens={opensLeft ? "left" : "right"}
      role="dialog"
      aria-label="Agent status"
    >
      <section>
        <h3>Context</h3>
        <div className="agent-status-big">
          {view.contextTokens == null ? "—" : formatTokens(view.contextTokens)}
          {contextScale(view) ? <small> / {formatTokens(contextScale(view)!)}</small> : null}
        </div>
        {fraction != null && (
          <div className="agent-status-bar">
            <i style={{ width: `${fraction * 100}%` }} />
            {view.autocompactTokens != null && view.contextWindow ? (
              <u
                style={{
                  left: `${Math.min(100, (view.autocompactTokens / view.contextWindow) * 100)}%`,
                }}
              />
            ) : null}
          </div>
        )}
        {view.autocompactTokens != null && (
          <dl className="agent-status-facts">
            <dt>Auto-compact at</dt>
            <dd>{formatTokens(view.autocompactTokens)}</dd>
          </dl>
        )}
      </section>
      {view.limits ? (
        <ProviderLimitsSection reading={view.limits} />
      ) : (
        <section>
          <h3>Limits</h3>
          <div className="agent-status-big">—</div>
        </section>
      )}
      {view.subagents.length > 0 && (
        <section>
          <h3>Subagents</h3>
          <ul className="agent-status-subagents">
            {view.subagents.map((subagent) => (
              <li key={subagent.id}>
                <span className={`agent-status-dot ${subagent.state}`} />
                <strong>{subagent.kind}</strong>
                {subagent.tokens != null && <span>{formatTokens(subagent.tokens)} tok</span>}
                {subagent.label && <small>{subagent.label}</small>}
              </li>
            ))}
          </ul>
        </section>
      )}
      {view.compactions.length > 0 && (
        <section>
          <h3>Compactions</h3>
          <dl className="agent-status-compactions">
            {view.compactions.map((compaction, index) => (
              <div key={`${compaction.operationId}:${index}`}>
                <dt>Turn {compaction.turn}</dt>
                <dd>{compaction.trigger}</dd>
                <dd>{compactionSpan(compaction)}</dd>
              </div>
            ))}
          </dl>
        </section>
      )}
      {runtime && (
        <section>
          <h3>This turn</h3>
          <dl className="agent-status-facts">
            <dt>Runtime</dt>
            <dd>{runtime}</dd>
          </dl>
        </section>
      )}
    </div>
  );
}

/** One row per usage window of the turn's sign-in: label, bar, percent used, reset. */
export function ProviderLimitsSection({ reading }: { reading: ProviderLimitReading }) {
  return (
    <section>
      <h3>{reading.provider_label} limits</h3>
      <dl className="agent-status-limits">
        {reading.windows.map((window) => (
          <div key={window.label} data-near-limit={window.used > NEAR_LIMIT || undefined}>
            <dt>{window.label}</dt>
            <dd className="agent-status-limit-bar">
              <i style={{ width: `${window.used * 100}%` }} />
            </dd>
            <dd>
              {Math.round(window.used * 100)}%
              {window.resets_at ? ` · resets ${formatLimitReset(window.resets_at)}` : " used"}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function compactionSpan(compaction: AgentCompaction): string {
  const before = compaction.before_tokens == null ? "" : formatTokens(compaction.before_tokens);
  const after = compaction.after_tokens == null ? "" : formatTokens(compaction.after_tokens);
  return before && after ? `${before} → ${after}` : before || after;
}

/** A dashed rule in the transcript where the turn's context was compacted. */
export function CompactionDivider({ compactions }: { compactions: AgentCompaction[] }) {
  return (
    <>
      {compactions.map((compaction, index) => (
        <div
          className="chat-compaction-divider"
          role="separator"
          aria-label="Compacted"
          key={index}
        >
          <span>
            <FoldVertical size={12} />
            <b>{compactionSpan(compaction)}</b>
          </span>
        </div>
      ))}
    </>
  );
}
