import assert from "node:assert/strict";
import { test } from "node:test";
import { lineChanges, mergeCode, textChange } from "../src/code/mergeCode.ts";

const lines = (text) => text.split("\n");
function apply(text, changes) {
  const all = lines(text);
  return [...changes]
    .reverse()
    .map((change) => textChange(all, change))
    .reduce((now, { from, to, insert }) => now.slice(0, from) + insert + now.slice(to), text);
}

function random(seed) {
  let state = seed;
  return (limit) => {
    state = (state * 1103515245 + 12345) & 0x7fffffff;
    return (state >> 8) % limit;
  };
}

test("line changes rebuild the other text for every kind of edit", () => {
  const pick = random(7);
  for (let round = 0; round < 3000; round++) {
    const make = () => Array.from({ length: pick(8) }, () => "abc"[pick(3)]).join("\n");
    const [before, after] = [make(), make()];
    assert.equal(apply(before, lineChanges(lines(before), lines(after))), after);
  }
});

test("an edit elsewhere merges in and the member's own stays", () => {
  const base = "a\nb\nc\nd\ne\n";
  const mine = "a\nB mine\nadded\nc\nd\ne\n";
  const theirs = "a\nb\nc\nD agent\ne\nf\n";
  const merge = mergeCode(lines(base), lines(mine), lines(theirs));
  assert.deepEqual(merge.clashes, []);
  assert.equal(apply(mine, merge.changes), "a\nB mine\nadded\nc\nD agent\ne\nf\n");
});

test("the same line edited twice is a clash holding the agent's version", () => {
  const merge = mergeCode(lines("a\nb\nc"), lines("a\nmine\nc"), lines("A\nagent\nc"));
  assert.equal(apply("a\nmine\nc", merge.clashes), "A\nagent\nc");
  const apart = mergeCode(lines("a\nb\nc\nd"), lines("a\nmine\nc\nd"), lines("a\nagent\nc\nD"));
  assert.equal(apply("a\nmine\nc\nd", apart.changes), "a\nmine\nc\nD");
  assert.equal(apply("a\nmine\nc\nd", apart.clashes), "a\nagent\nc\nd");
});

test("the same edit on both sides is neither a change nor a clash", () => {
  assert.deepEqual(mergeCode(lines("a\nb"), lines("a\nB"), lines("a\nB")), {
    changes: [],
    clashes: [],
  });
});

test("taking every change and clash always ends with the agent's lines", () => {
  const pick = random(11);
  for (let round = 0; round < 3000; round++) {
    const make = () => Array.from({ length: 1 + pick(7) }, () => "abcd"[pick(4)]);
    const [base, theirs] = [make(), make()];
    assert.equal(apply(base.join("\n"), mergeCode(base, base, theirs).changes), theirs.join("\n"));
    const mine = make();
    const merge = mergeCode(base, mine, theirs);
    const both = [...merge.changes, ...merge.clashes].sort(
      (a, b) => a.from - b.from || a.to - b.to,
    );
    for (let index = 1; index < both.length; index++)
      assert.ok(both[index - 1].to <= both[index].from);
    if (!merge.clashes.length) assert.doesNotThrow(() => apply(mine.join("\n"), both));
  }
});
