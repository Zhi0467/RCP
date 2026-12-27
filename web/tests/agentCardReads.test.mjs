import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createServer } from "vite";

const server = await createServer({
  root: new URL("..", import.meta.url).pathname,
  configFile: false,
  logLevel: "silent",
  server: { middlewareMode: true, hmr: false },
  optimizeDeps: { noDiscovery: true },
});
after(() => server.close());
const { oneAtATime, readOrder } = await server.ssrLoadModule("/src/agents/useAgentCards.ts");

test("a card read outrun by the next version move still lands", () => {
  const order = readOrder();
  const reads = [order.begin(), order.begin(), order.begin()];
  assert.deepEqual(
    reads.map((read) => order.lands(read)),
    [true, true, true],
  );
});

test("an older answer never replaces a newer one", () => {
  const order = readOrder();
  const older = order.begin();
  const newer = order.begin();
  assert.equal(order.lands(newer), true);
  assert.equal(order.lands(older), false);
});

test("calls during a read share the one read that follows it", async () => {
  const finish = [];
  const refetch = oneAtATime(() => new Promise((resolve) => finish.push(resolve)));
  const first = refetch();
  const second = refetch();
  const third = refetch();
  assert.equal(finish.length, 1, "a read was already running");
  assert.equal(second, third);
  finish[0]();
  await first;
  await new Promise((resolve) => setTimeout(resolve));
  assert.equal(finish.length, 2, "one read follows, started after both calls");
  finish[1]();
  await second;
  const later = refetch();
  assert.equal(finish.length, 3);
  finish[2]();
  await later;
});
