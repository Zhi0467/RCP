export type WorkingMove = "charge" | "pound" | "power-up";

const MOVE_BEAT_MS: Record<WorkingMove, number> = { charge: 400, pound: 600, "power-up": 400 };
const MOVES = Object.keys(MOVE_BEAT_MS) as WorkingMove[];
const MOVE_MIN_MS = 4_000;
const MOVE_SPREAD_MS = 4_000;
/** One call for attention, two hops and a look around, then the rest before the next. */
export const CALL_MS = 2_400;
export const CALL_REST_MS = 6_000;

/** Another working move than the one just shown; `random` is in [0, 1). */
export function nextMove(shown: WorkingMove | null, random: number): WorkingMove {
  const others = MOVES.filter((move) => move !== shown);
  return others[Math.floor(random * others.length)];
}

/** How long a move plays: whole beats, so it ends grounded, where the next begins. */
export function moveMs(move: WorkingMove, tempo: number, random: number): number {
  const beat = MOVE_BEAT_MS[move];
  return Math.round((MOVE_MIN_MS + random * MOVE_SPREAD_MS) / beat) * beat * tempo;
}

/** A thread's own pace, so agents working side by side fall out of step. */
export function moveTempo(pick: number, picks: number): number {
  return 0.9 + (0.2 * pick) / (picks - 1);
}

type Part = {
  selector: string;
  ms: number;
  easing?: string;
  /** How far into its beat each matched element starts, in milliseconds. */
  leads?: readonly number[];
  /** Plays this often; endless when absent. */
  times?: number;
  frames: readonly Keyframe[];
};

/** A hundredth of the mark's size. A percentage here would keep the browser from handing the animation to its compositor. */
const u = (hundredths: number) => `calc(${hundredths} * var(--u))`;
const FIGURE = ".agent-mark-figure";

function dust(nth: number, x: number, y: number): Part {
  return {
    selector: `.agent-mark-dust i:nth-child(${nth})`,
    ms: MOVE_BEAT_MS.pound,
    easing: "ease-out",
    frames: [
      { opacity: 0.9, transform: "none" },
      { opacity: 0, transform: `translate(${u(x)}, ${u(y)}) scale(0.3)`, offset: 0.6 },
      { opacity: 0, transform: `translate(${u(x)}, ${u(y)}) scale(0.3)` },
    ],
  };
}

const CROUCH = "translate(0, 0) scale(1.22, 0.74)";

const MOTIONS: Record<WorkingMove | "call" | "brew" | "scan", readonly Part[]> = {
  charge: [
    {
      selector: FIGURE,
      ms: MOVE_BEAT_MS.charge,
      frames: [
        { transform: `translate(${u(-2)}, 0) rotate(15deg) scale(1.14, 0.86)` },
        { transform: `translate(${u(8)}, ${u(-15)}) rotate(8deg) scale(0.95, 1.1)` },
        { transform: `translate(${u(-2)}, 0) rotate(15deg) scale(1.14, 0.86)` },
      ],
    },
    {
      selector: ".agent-mark-lines i",
      ms: MOVE_BEAT_MS.charge,
      easing: "linear",
      leads: [0, 140, 270],
      frames: [
        { opacity: 0, transform: `translateX(${u(16)}) scaleX(0.3)` },
        { opacity: 0.8, offset: 0.35 },
        { opacity: 0, transform: `translateX(${u(-6)}) scaleX(1)` },
      ],
    },
  ],
  pound: [
    {
      selector: FIGURE,
      ms: MOVE_BEAT_MS.pound,
      frames: [
        { transform: CROUCH, easing: "ease-out" },
        { transform: "scale(0.92, 1.1)", offset: 0.16 },
        { transform: `translateY(${u(-24)}) rotate(-7deg) scale(0.95, 1.05)`, offset: 0.48 },
        { transform: `translateY(${u(-22)}) rotate(5deg)`, offset: 0.62, easing: "ease-in" },
        { transform: "scale(0.9, 1.1)", offset: 0.9 },
        { transform: CROUCH },
      ],
    },
    dust(1, -50, -7),
    dust(2, 50, -7),
    dust(3, 40, -24),
  ],
  "power-up": [
    {
      selector: FIGURE,
      ms: MOVE_BEAT_MS["power-up"] / 2,
      easing: "linear",
      frames: [
        { transform: `translate(${u(-3)}, 0) rotate(-2.5deg) scale(0.95, 0.9)` },
        { transform: `translate(${u(3)}, ${u(-3)}) rotate(2.5deg) scale(0.9, 0.95)` },
        { transform: `translate(${u(-3)}, 0) rotate(-2.5deg) scale(0.95, 0.9)` },
      ],
    },
    {
      selector: ".agent-mark-flames",
      ms: MOVE_BEAT_MS["power-up"],
      frames: [
        { transform: "scale(1.24, 1.06) skewX(0deg)" },
        { transform: "scale(1.16, 1.2) skewX(5deg)", offset: 0.3 },
        { transform: "scale(1.27, 1.12) skewX(-6deg)", offset: 0.65 },
        { transform: "scale(1.24, 1.06) skewX(0deg)" },
      ],
    },
  ],
  call: [
    {
      selector: FIGURE,
      ms: CALL_MS,
      times: 1,
      frames: [
        { transform: "none" },
        { transform: "scale(1.12, 0.86)", offset: 0.08 },
        { transform: `translateY(${u(-22)}) rotate(-9deg) scale(0.95, 1.07)`, offset: 0.16 },
        { transform: "scale(1.12, 0.86)", offset: 0.25 },
        { transform: `translateY(${u(-22)}) rotate(9deg) scale(0.95, 1.07)`, offset: 0.34 },
        { transform: "scale(1.1, 0.88)", offset: 0.43 },
        { transform: "rotate(-9deg)", offset: 0.5 },
        { transform: "rotate(-9deg)", offset: 0.62 },
        { transform: "rotate(9deg)", offset: 0.7 },
        { transform: "rotate(9deg)", offset: 0.84 },
        { transform: "none" },
      ],
    },
    {
      selector: ".agent-mark-badge",
      ms: CALL_MS / 2,
      times: 2,
      frames: [
        { transform: "none" },
        { transform: "scale(1.2) rotate(10deg)", offset: 0.25 },
        { transform: "none", offset: 0.5 },
        { transform: "none" },
      ],
    },
  ],
  brew: [
    swirl(1_400),
    {
      selector: ".agent-mark-bubbles i",
      ms: 1_200,
      easing: "linear",
      leads: [0, 600],
      frames: [
        { opacity: 0, transform: "translateY(2px) scale(0.4)" },
        { opacity: 1, offset: 0.3 },
        { opacity: 0, transform: "translateY(-7px) scale(1)" },
      ],
    },
  ],
  scan: [swirl(2_800)],
};

function swirl(ms: number): Part {
  return {
    selector: FIGURE,
    ms,
    frames: [
      { transform: "rotate(-12deg)" },
      { transform: "rotate(12deg)" },
      { transform: "rotate(-12deg)" },
    ],
  };
}

export type MarkMotion = keyof typeof MOTIONS;

/**
 * Plays a motion on a mark's parts and returns what stops it. Script starts these rather
 * than a stylesheet because an endless CSS animation wakes the page on every loop, and
 * several agents at work loop many times a second.
 */
export function playMotion(mark: HTMLElement, motion: MarkMotion, tempo: number): () => void {
  const playing = MOTIONS[motion].flatMap(
    ({ selector, ms, easing = "ease-in-out", leads, times = Infinity, frames }) =>
      Array.from(mark.querySelectorAll(selector), (element, index) =>
        element.animate(
          frames.map((frame) => ({ easing, ...frame })),
          { duration: ms * tempo, delay: -(leads?.[index] ?? 0) * tempo, iterations: times },
        ),
      ),
  );
  return () => playing.forEach((animation) => animation.cancel());
}
