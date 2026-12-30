import type { ReactNode } from "react";
import type { AgentThread } from "../core/types";
import { avatarTone, stablePick } from "../ui/Avatar";
import { threadPlace, type ThreadSignal } from "./agentThreadModel";

type Shape = { body: ReactNode; faceY: number };

const SPACE_SHAPE: Shape = {
  faceY: 16,
  body: Array.from({ length: 8 }, (_, petal) => (
    <circle
      key={petal}
      cx={16 + 9 * Math.cos((petal * Math.PI) / 4)}
      cy={16 + 9 * Math.sin((petal * Math.PI) / 4)}
      r={5}
    />
  )).concat(<circle key="center" cx={16} cy={16} r={9} />),
};

const PROJECT_SHAPES: readonly Shape[] = [
  { faceY: 16, body: <circle cx={16} cy={16} r={13} /> },
  { faceY: 16, body: <rect x={3.5} y={3.5} width={25} height={25} rx={8} /> },
  { faceY: 19, body: <path className="is-rounded" d="M16 7 25.5 24.5H6.5Z" /> },
  { faceY: 16, body: <path className="is-rounded" d="M16 6 24.7 11V21L16 26 7.3 21V11Z" /> },
  {
    faceY: 14,
    body: <path d="M4 15a12 12 0 0 1 24 0v13l-4-3.2-4 3.2-4-3.2-4 3.2-4-3.2L4 28Z" />,
  },
  {
    faceY: 16,
    body: (
      <>
        <circle cx={10.5} cy={10.5} r={7} />
        <circle cx={21.5} cy={10.5} r={7} />
        <circle cx={10.5} cy={21.5} r={7} />
        <circle cx={21.5} cy={21.5} r={7} />
        <rect x={9} y={9} width={14} height={14} />
      </>
    ),
  },
  { faceY: 19, body: <path d="M16 2.5c4 5.5 11 9.5 11 16a11 11 0 0 1-22 0c0-6.5 7-10.5 11-16Z" /> },
];

const SIGNAL_TITLES: Record<ThreadSignal, string> = {
  live: "Working",
  needs_you: "Needs you",
  unread: "Unread",
};

/** The ring or dot over a mark. */
export function AgentMarkSignal({ signal }: { signal: ThreadSignal | null }) {
  return (
    <>
      {signal === "live" && (
        <svg className="agent-mark-ring spin" viewBox="0 0 40 40">
          <circle cx={20} cy={20} r={18.5} pathLength={100} />
        </svg>
      )}
      {(signal === "needs_you" || signal === "unread") && (
        <span className="agent-mark-badge" data-signal={signal} />
      )}
    </>
  );
}

/**
 * An agent's face. Its shape and tone follow its place, so a branch looks like
 * its original; the eyes open while the agent works, waits or wants reading.
 */
export function AgentMark({
  thread,
  signal,
}: {
  thread: AgentThread;
  signal: ThreadSignal | null;
}) {
  const place = threadPlace(thread);
  const shape =
    thread.kind === "space"
      ? SPACE_SHAPE
      : PROJECT_SHAPES[stablePick(place, PROJECT_SHAPES.length)];
  const awake = signal !== null || thread.chat_state === "waiting";
  return (
    <span
      className="agent-mark"
      data-avatar-tone={avatarTone(place)}
      aria-hidden="true"
      title={signal ? SIGNAL_TITLES[signal] : undefined}
    >
      <svg viewBox="0 0 32 32">
        <g className="agent-mark-body">{shape.body}</g>
        <g className="agent-mark-eyes" transform={`translate(16 ${shape.faceY})`}>
          {awake ? (
            <>
              <ellipse cx={-4} rx={1.7} ry={2.4} />
              <ellipse cx={4} rx={1.7} ry={2.4} />
            </>
          ) : (
            <path d="M-6.2 0q2.2 2.2 4.400 0M1.800 0q2.2 2.2 4.400 0" />
          )}
        </g>
      </svg>
      <AgentMarkSignal signal={signal} />
    </span>
  );
}
