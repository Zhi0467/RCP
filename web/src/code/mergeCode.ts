/** Lines `from` up to `to` of one text, replaced by `insert`. */
export interface LineChange {
  from: number;
  to: number;
  insert: string[];
}

/** Past this many differing lines a comparison settles for one change over the whole span. */
const MAX_EDITS = 1000;

export function lineChanges(before: readonly string[], after: readonly string[]): LineChange[] {
  let start = 0;
  let endA = before.length;
  let endB = after.length;
  while (start < endA && start < endB && before[start] === after[start]) start++;
  while (endA > start && endB > start && before[endA - 1] === after[endB - 1]) {
    endA--;
    endB--;
  }
  if (start === endA && start === endB) return [];
  const whole = [{ from: start, to: endA, insert: after.slice(start, endB) }];
  if (start === endA || start === endB) return whole;
  const kept = commonLines(before.slice(start, endA), after.slice(start, endB));
  if (!kept) return whole;
  const changes: LineChange[] = [];
  let a = 0;
  let b = 0;
  for (const [nextA, nextB] of [...kept, [endA - start, endB - start]]) {
    if (nextA > a || nextB > b)
      changes.push({
        from: start + a,
        to: start + nextA,
        insert: after.slice(start + b, start + nextB),
      });
    a = nextA + 1;
    b = nextB + 1;
  }
  return changes;
}

/** Myers' greedy comparison: the pairs of lines both texts keep, or null past the bound. */
function commonLines(a: readonly string[], b: readonly string[]): [number, number][] | null {
  const limit = Math.min(a.length + b.length, MAX_EDITS);
  const width = 2 * limit + 3;
  const middle = limit + 1;
  const reach = new Int32Array(width);
  const steps: Int32Array[] = [];
  for (let edits = 0; edits <= limit; edits++) {
    steps.push(reach.slice());
    for (let diagonal = -edits; diagonal <= edits; diagonal += 2) {
      const down =
        diagonal === -edits ||
        (diagonal !== edits && reach[middle + diagonal - 1] < reach[middle + diagonal + 1]);
      let x = down ? reach[middle + diagonal + 1] : reach[middle + diagonal - 1] + 1;
      while (x < a.length && x - diagonal < b.length && a[x] === b[x - diagonal]) x++;
      reach[middle + diagonal] = x;
      if (x >= a.length && x - diagonal >= b.length) return walkBack(steps, a, b, middle);
    }
  }
  return null;
}

function walkBack(
  steps: readonly Int32Array[],
  a: readonly string[],
  b: readonly string[],
  middle: number,
): [number, number][] {
  const kept: [number, number][] = [];
  let x = a.length;
  let y = b.length;
  for (let edits = steps.length - 1; edits >= 0; edits--) {
    const reach = steps[edits];
    const diagonal = x - y;
    const down =
      diagonal === -edits ||
      (diagonal !== edits && reach[middle + diagonal - 1] < reach[middle + diagonal + 1]);
    const previous = down ? diagonal + 1 : diagonal - 1;
    const fromX = edits ? reach[middle + previous] : 0;
    const fromY = edits ? fromX - previous : 0;
    while (x > fromX && y > fromY && a[x - 1] === b[y - 1]) kept.push([--x, --y]);
    x = fromX;
    y = fromY;
  }
  return kept.reverse();
}

export interface CodeMerge {
  /** Their edits to lines mine left alone, placed in mine. */
  changes: LineChange[];
  /** Their version of lines both edited, placed in mine. */
  clashes: LineChange[];
}

/** Brings another writer's version into edits made from the same base. */
export function mergeCode(
  base: readonly string[],
  mine: readonly string[],
  theirs: readonly string[],
): CodeMerge {
  const ours = lineChanges(base, mine);
  const others = lineChanges(base, theirs);
  const result: CodeMerge = { changes: [], clashes: [] };
  let a = 0;
  let b = 0;
  let shift = 0;
  while (b < others.length) {
    if (a < ours.length && ours[a].to <= others[b].from && ours[a].from < others[b].from) {
      shift += ours[a].insert.length - (ours[a].to - ours[a].from);
      a++;
      continue;
    }
    const from = Math.min(others[b].from, ours[a]?.from ?? Infinity);
    let to = from;
    const firstA = a;
    const firstB = b;
    let grew = shift;
    for (;;) {
      const mineNext = ours[a];
      const otherNext = others[b];
      if (mineNext && (mineNext.from < to || mineNext.from === from)) {
        to = Math.max(to, mineNext.to);
        grew += mineNext.insert.length - (mineNext.to - mineNext.from);
        a++;
      } else if (otherNext && (otherNext.from < to || otherNext.from === from)) {
        to = Math.max(to, otherNext.to);
        b++;
      } else break;
    }
    if (b > firstB) {
      const change = {
        from: from + shift,
        to: to + grew,
        insert: applied(base, from, to, others.slice(firstB, b)),
      };
      if (a === firstA) result.changes.push(change);
      else if (!sameLines(mine.slice(change.from, change.to), change.insert))
        result.clashes.push(change);
    }
    shift = grew;
  }
  return result;
}

function applied(
  base: readonly string[],
  from: number,
  to: number,
  changes: readonly LineChange[],
): string[] {
  const lines: string[] = [];
  let at = from;
  for (const change of changes) {
    lines.push(...base.slice(at, change.from), ...change.insert);
    at = change.to;
  }
  return [...lines, ...base.slice(at, to)];
}

function sameLines(a: readonly string[], b: readonly string[]) {
  return a.length === b.length && a.every((line, index) => line === b[index]);
}

/** A line change as character offsets in `lines` joined by newlines. */
export function textChange(
  lines: readonly string[],
  change: LineChange,
): { from: number; to: number; insert: string } {
  let start = 0;
  for (let line = 0; line < change.from; line++) start += lines[line].length + 1;
  let end = start;
  for (let line = change.from; line < change.to; line++) end += lines[line].length + 1;
  if (change.to < lines.length)
    return { from: start, to: end, insert: change.insert.map((line) => `${line}\n`).join("") };
  const length = Math.max(0, lines.join("\n").length);
  const text = change.insert.join("\n");
  if (change.from < lines.length && (change.insert.length || !change.from))
    return { from: start, to: length, insert: text };
  if (!change.insert.length) return { from: Math.max(0, start - 1), to: length, insert: "" };
  return { from: length, to: length, insert: `\n${text}` };
}
