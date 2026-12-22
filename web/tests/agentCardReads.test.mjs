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
const { readOrder } = await server.ssrLoadModule("/src/agents/useAgentCards.ts");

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
