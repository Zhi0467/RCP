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
const { ResourceStore } = await server.ssrLoadModule("/src/core/resourceStore.ts");
const { cacheAgentCards, cachedAgentCards } = await server.ssrLoadModule(
  "/src/agents/useAgentCards.ts",
);
const { taskStatusProfile, taskProgressProfile } = await server.ssrLoadModule(
  "/src/agents/taskResources.ts",
);

test("cached cards show only in their own runtime and epoch", () => {
  const store = new ResourceStore();
  store.observeEpoch("e1");
  const list = { proposal_cards: [] };
  cacheAgentCards(store, "chat:p:c", "e1", list);
  assert.equal(cachedAgentCards(store, "chat:p:c"), list);
  assert.equal(cachedAgentCards(new ResourceStore(), "chat:p:c"), null);
  store.observeEpoch("e2");
  assert.equal(cachedAgentCards(store, "chat:p:c"), null);
});

test("status and progress reads started together share one task request", async (t) => {
  const requests = [];
  const originalFetch = globalThis.fetch;
  t.after(() => {
    globalThis.fetch = originalFetch;
  });
  globalThis.fetch = (url, init) => {
    requests.push(url);
    return new Promise((resolve, reject) => {
      init.signal.addEventListener("abort", () => reject(init.signal.reason));
      setImmediate(() => resolve(Response.json([{ operation_id: "t" }])));
    });
  };
  const status = new AbortController();
  const progress = new AbortController();
  const statusRead = taskStatusProfile("p").fetch(status.signal);
  const progressRead = taskProgressProfile("p").fetch(progress.signal);
  status.abort(new Error("fenced"));
  await assert.rejects(statusRead);
  assert.deepEqual(await progressRead, [{ operation_id: "t" }]);
  assert.equal(requests.length, 1);
  await taskStatusProfile("p").fetch(new AbortController().signal);
  assert.equal(requests.length, 2);
});
