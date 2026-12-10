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
const { phoneAccessPolls, phoneAccessView } = await server.ssrLoadModule(
  "/src/desktop/phoneAccessModel.ts",
);

const access = (status, login_url = null) => ({ status, login_url, address: null });

test("each phone access status maps to one dialog view", () => {
  assert.deepEqual(phoneAccessView(null), { kind: "loading" });
  assert.deepEqual(phoneAccessView(access("operator")), { kind: "operator" });
  assert.deepEqual(phoneAccessView(access("off")), { kind: "off" });
  assert.deepEqual(phoneAccessView(access("ready")), { kind: "ready" });
  assert.deepEqual(phoneAccessView(access("unreachable")), { kind: "unreachable" });
});

test("setup shows the sign-in link until the server is signed in", () => {
  assert.deepEqual(phoneAccessView(access("signing_in", "https://login.example/a/1")), {
    kind: "setup",
    loginUrl: "https://login.example/a/1",
    signedIn: false,
  });
  assert.deepEqual(phoneAccessView(access("needs_token", "https://login.example/a/1")), {
    kind: "setup",
    loginUrl: null,
    signedIn: true,
  });
});

test("only a pending sign-in polls", () => {
  assert.equal(phoneAccessPolls(null), false);
  for (const status of ["operator", "off", "needs_token", "ready", "unreachable"]) {
    assert.equal(phoneAccessPolls(access(status)), false, status);
  }
  assert.equal(phoneAccessPolls(access("signing_in")), true);
});
