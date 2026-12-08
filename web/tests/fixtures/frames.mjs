import assert from "node:assert/strict";

/**
 * Reads `probe(arg)` in the page on every animation frame and notes when the next click
 * lands. The probe runs from its source, so it reads nothing from the test's scope.
 */
export async function sampleFrames(page, probe, arg = null) {
  await page.evaluate(
    ([source, arg]) => {
      const probe = new Function(`return (${source});`)();
      const read = () => probe(arg);
      window.frameSamples = [];
      window.tapAt = null;
      document.addEventListener("click", () => (window.tapAt ??= performance.now()), true);
      const tick = () => {
        window.frameSamples.push({ at: performance.now(), state: read() });
        window.frameLoop = requestAnimationFrame(tick);
      };
      window.frameLoop = requestAnimationFrame(tick);
    },
    [probe.toString(), arg],
  );
}

/**
 * Stops sampling and checks the tap painted `predicted` in its first frame and every
 * frame after it, through the server's answer: never the old state, a blank or a jump back.
 */
export async function assertPaintedAtTap(page, predicted) {
  const { tapAt, samples } = await page.evaluate(() => {
    cancelAnimationFrame(window.frameLoop);
    return { tapAt: window.tapAt, samples: window.frameSamples };
  });
  assert.notEqual(tapAt, null, "no tap was sampled");
  const after = samples.filter((sample) => sample.at > tapAt);
  assert.ok(after.length > 2, `only ${after.length} frames after the tap`);
  const off = after.find((sample) => !predicted(sample.state));
  assert.equal(off, undefined, `frame ${after.indexOf(off)} after the tap: ${JSON.stringify(off)}`);
}
