import assert from "node:assert/strict";
import { test } from "node:test";
import { checkInProgress, formatHours } from "../src/experiments/checkInProgress.ts";

const created = "2026-12-09T00:00:00Z";
const at = (hours) => Date.parse(created) + hours * 3_600_000;

function watcher(fields) {
  return {
    status: "active",
    created_at: created,
    expected_hours: 10,
    check_in_at: [25, 50, 75],
    checked_in_through: 25,
    ...fields,
  };
}

test("ticks mark delivered, next, and later check-ins", () => {
  const progress = checkInProgress(watcher({}), at(3));
  assert.deepEqual(
    progress.ticks.map((tick) => [tick.percent, tick.hours, tick.state]),
    [
      [25, 2.5, "done"],
      [50, 5, "next"],
      [75, 7.5, "pending"],
    ],
  );
  assert.equal(progress.fillPercent, 30);
  assert.equal(progress.overdue, false);
});

test("elapsed past the expected end caps the fill and is overdue", () => {
  const progress = checkInProgress(watcher({ checked_in_through: 75 }), at(12));
  assert.equal(progress.fillPercent, 100);
  assert.equal(progress.overdue, true);
  assert.ok(progress.ticks.every((tick) => tick.state === "done"));
});

test("only open watchers with an expected duration have progress", () => {
  assert.equal(checkInProgress(watcher({ expected_hours: null }), at(1)), null);
  assert.equal(checkInProgress(watcher({ status: "completed" }), at(1)), null);
  assert.equal(checkInProgress(watcher({ status: "stopped" }), at(1)), null);
  assert.notEqual(checkInProgress(watcher({ status: "degraded" }), at(1)), null);
});

test("hours keep one decimal below ten and round above", () => {
  assert.equal(formatHours(2.46), "2.5");
  assert.equal(formatHours(3), "3");
  assert.equal(formatHours(12.6), "13");
});
