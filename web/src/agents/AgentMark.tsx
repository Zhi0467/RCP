import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { FlaskConical, MessageSquare, Telescope, type LucideIcon } from "lucide-react";
import type { AgentThread } from "../core/types";
import { avatarTone, stablePick } from "../ui/Avatar";
import {
  CALL_MS,
  CALL_REST_MS,
  moveMs,
  moveTempo,
  nextMove,
  playMotion,
  type MarkMotion,
  type WorkingMove,
} from "./agentMarkMotion";
import { runSignal, threadPlace, type RunRow, type ThreadSignal } from "./agentThreadModel";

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
const TEMPOS = 9;
const REDUCED_MOTION = "(prefers-reduced-motion: reduce)";

/** Whether a mark may move now: it has something to show, is on screen, and motion is welcome. */
function useMoving(mark: RefObject<HTMLElement | null>, lively: boolean): boolean {
  const [onScreen, setOnScreen] = useState(false);
  const [reduced, setReduced] = useState(() => window.matchMedia(REDUCED_MOTION).matches);
  useEffect(() => {
    if (!lively || !mark.current) return;
    const observer = new IntersectionObserver((entries) =>
      setOnScreen(entries.at(-1)?.isIntersecting ?? false),
    );
    observer.observe(mark.current);
    const preference = window.matchMedia(REDUCED_MOTION);
    const follow = () => setReduced(preference.matches);
    follow();
    preference.addEventListener("change", follow);
    return () => {
      observer.disconnect();
      preference.removeEventListener("change", follow);
    };
  }, [mark, lively]);
  return lively && onScreen && !reduced;
}

/** The working move shown now; another is picked at random each time one ends. */
function useWorkingMove(moving: boolean, tempo: number): WorkingMove {
  const [move, setMove] = useState(() => nextMove(null, Math.random()));
  useEffect(() => {
    if (!moving) return;
    const timer = setTimeout(
      () => setMove(nextMove(move, Math.random())),
      moveMs(move, tempo, Math.random()),
    );
    return () => clearTimeout(timer);
  }, [moving, move, tempo]);
  return moving ? move : "charge";
}

/** Whether a mark that needs the member is calling, or resting between calls. */
function useCalling(moving: boolean): boolean {
  const [calling, setCalling] = useState(true);
  useEffect(() => {
    if (!moving) return;
    const timer = setTimeout(() => setCalling(!calling), calling ? CALL_MS : CALL_REST_MS);
    return () => clearTimeout(timer);
  }, [moving, calling]);
  return moving && calling;
}

function useMotion(mark: RefObject<HTMLElement | null>, motion: MarkMotion | null, tempo: number) {
  useLayoutEffect(() => {
    if (motion && mark.current) return playMotion(mark.current, motion, tempo);
  }, [mark, motion, tempo]);
}

function Eyes({ signal, awake }: { signal: ThreadSignal | null; awake: boolean }) {
  if (signal === "live")
    return (
      <>
        <path d="M-7.4-3.2-1.5-.2Q-1.6 2.9-4.1 2.8-7 2.6-7.4-3.2Z" />
        <path d="M7.4-3.2 1.5-.2Q1.6 2.9 4.1 2.8 7 2.6 7.4-3.2Z" />
      </>
    );
  if (signal === "needs_you")
    return (
      <g transform="translate(0 -1.5)">
        <ellipse cx={-4.4} rx={3.1} ry={3.9} />
        <ellipse cx={4.4} rx={3.1} ry={3.9} />
        <ellipse cy={6.6} rx={1.5} ry={1.7} />
        <circle className="agent-mark-pupil" cx={-4} r={1.6} />
        <circle className="agent-mark-pupil" cx={4} r={1.6} />
      </g>
    );
  if (awake)
    return (
      <>
        <ellipse cx={-4} rx={1.7} ry={2.4} />
        <ellipse cx={4} rx={1.7} ry={2.4} />
      </>
    );
  return <path className="is-shut" d="M-6.2 0q2.2 2.2 4.4 0M1.8 0q2.2 2.2 4.4 0" />;
}

/** What flies around a working agent: speed lines, dust, or flames. */
function MoveEffect({ move }: { move: WorkingMove }) {
  if (move === "power-up")
    return (
      <span className="agent-mark-flames">
        <svg viewBox="0 0 32 32">
          <path d="M3 29C-1 19 4 16 3 7c4 3 5 5 6 8 0-6 3-9 6-14 2 5 5 8 5 13 2-3 3-5 6-7 0 7 7 13 3 22Z" />
        </svg>
      </span>
    );
  return (
    <span className={move === "charge" ? "agent-mark-lines" : "agent-mark-dust"}>
      <i />
      <i />
      <i />
    </span>
  );
}

/**
 * An agent's face. Its shape and tone follow its place, so a branch looks like its
 * original. A working one charges, pounds or powers up, one that needs the member
 * hops and calls, and one at rest sleeps still.
 */
export function AgentMark({
  thread,
  signal,
}: {
  thread: AgentThread;
  signal: ThreadSignal | null;
}) {
  const mark = useRef<HTMLSpanElement>(null);
  const moving = useMoving(mark, signal === "live" || signal === "needs_you");
  const tempo = moveTempo(stablePick(thread.thread_id, TEMPOS), TEMPOS);
  const move = useWorkingMove(moving && signal === "live", tempo);
  const calling = useCalling(moving && signal === "needs_you");
  useMotion(mark, calling ? "call" : moving && signal === "live" ? move : null, tempo);
  const place = threadPlace(thread);
  const shape =
    thread.project_id === null
      ? SPACE_SHAPE
      : PROJECT_SHAPES[stablePick(place, PROJECT_SHAPES.length)];
  return (
    <span
      ref={mark}
      className="agent-mark"
      data-avatar-tone={avatarTone(place)}
      data-mood={signal ?? undefined}
      data-move={signal === "live" ? move : undefined}
      data-moving={moving || undefined}
      aria-hidden="true"
      title={signal ? SIGNAL_TITLES[signal] : undefined}
    >
      {signal === "live" && <MoveEffect move={move} />}
      <span className="agent-mark-figure">
        <svg viewBox="0 0 32 32">
          <g className="agent-mark-body">{shape.body}</g>
          <g className="agent-mark-eyes" transform={`translate(16 ${shape.faceY})`}>
            <Eyes signal={signal} awake={signal !== null || thread.chat_state === "waiting"} />
          </g>
        </svg>
      </span>
      <AgentMarkBadge signal={signal} />
    </span>
  );
}

function AgentMarkBadge({ signal }: { signal: ThreadSignal | null }) {
  if (signal !== "needs_you" && signal !== "unread") return null;
  return (
    <span className="agent-mark-badge" data-signal={signal}>
      {signal === "needs_you" && "!"}
    </span>
  );
}

type RunLook = { Icon: LucideIcon; motion: MarkMotion | null; bubbles: boolean };

const RUN_LOOKS: Record<RunRow["kind"], RunLook> = {
  experiment_loop: { Icon: FlaskConical, motion: "brew", bubbles: true },
  auto_research: { Icon: Telescope, motion: "scan", bubbles: false },
  chat: { Icon: MessageSquare, motion: null, bubbles: false },
};

/** A run's icon: a running Experiment's flask swirls and bubbles, an Auto-research telescope sweeps. */
export function RunMark({ run }: { run: RunRow }) {
  const mark = useRef<HTMLSpanElement>(null);
  const signal = runSignal(run);
  const moving = useMoving(mark, signal === "live");
  const { Icon, motion, bubbles } = RUN_LOOKS[run.kind];
  useMotion(mark, moving ? motion : null, 1);
  return (
    <span
      ref={mark}
      className="agent-mark"
      data-mood={signal ?? undefined}
      data-moving={moving || undefined}
      aria-hidden="true"
    >
      <span className="agent-mark-figure">
        <Icon />
      </span>
      {signal === "live" && bubbles && (
        <span className="agent-mark-bubbles">
          <i />
          <i />
        </span>
      )}
      <AgentMarkBadge signal={signal} />
    </span>
  );
}
