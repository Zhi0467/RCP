import assert from "node:assert/strict";
import { test } from "node:test";

import { loadThreadTask, loadThreadTranscript } from "../src/agents/agentThreadsApi.ts";

const thread = { kind: "space", project_id: null, thread_id: "reads" };

test("an unchanged transcript read returns the kept body for its tag", async () => {
  const sent = [];
  const body = { messages: [{ text: "hi" }] };
  const request = async (path, _init, options) => {
    sent.push(options?.kept?.etag ?? null);
    if (options?.kept) return options.kept.body;
    options?.onEtag?.('"one"');
    return body;
  };
  assert.equal(await loadThreadTranscript(thread, request), body);
  assert.equal(await loadThreadTranscript(thread, request), body);
  assert.equal(await loadThreadTranscript(thread, request), body);
  assert.deepEqual(sent, [null, '"one"', '"one"']);
});

test("a running turn reads newer events, one request per read", async () => {
  const sent = [];
  const replies = [
    {
      settled: false,
      status: "running",
      events: [{ event_id: 1 }],
      debug_receipts: ["r"],
      contracts: ["c"],
    },
    { settled: false, status: "running", events: [{ event_id: 2 }] },
    {
      settled: true,
      status: "succeeded",
      events: [{ event_id: 3 }],
      debug_receipts: ["r", "s"],
      contracts: ["c"],
    },
  ];
  const request = async (path, init) => {
    sent.push(init?.headers?.["X-RCP-After-Event"] ?? null);
    return replies.shift();
  };
  await loadThreadTask(thread, "op", request);
  const running = await loadThreadTask(thread, "op", request);
  assert.deepEqual(
    running.events.map((event) => event.event_id),
    [1, 2],
  );
  assert.deepEqual([running.debug_receipts, running.contracts], [["r"], ["c"]]);
  const settled = await loadThreadTask(thread, "op", request);
  assert.deepEqual(
    settled.events.map((event) => event.event_id),
    [1, 2, 3],
  );
  assert.deepEqual(settled.debug_receipts, ["r", "s"]);
  assert.deepEqual(sent, [null, "1", "2"]);
});

test("a newer tail keeps the turns read before it and their older flag", async () => {
  const { joinTail } = await import("../src/agents/agentThreadModel.ts");
  const line = (id) => ({ message_id: id });
  const shown = { messages: ["a", "b", "c", "d"].map(line), older: false };
  assert.deepEqual(joinTail(shown, { messages: ["c", "d", "e"].map(line), older: true }), {
    messages: ["a", "b", "c", "d", "e"].map(line),
    older: false,
  });
  assert.deepEqual(joinTail(shown, { messages: ["x", "y"].map(line), older: true }), {
    messages: ["x", "y"].map(line),
    older: true,
  });
  assert.deepEqual(joinTail(null, { messages: [line("a")] }), {
    messages: [line("a")],
    older: false,
  });
});

test("a transcript read asks for a window, and an older read names its edge", async () => {
  const paths = [];
  const request = async (path) => {
    paths.push(path);
    return { messages: [] };
  };
  await loadThreadTranscript({ ...thread, thread_id: "window" }, request);
  await loadThreadTranscript({ ...thread, thread_id: "window" }, request, "m1");
  assert.match(paths[0], /\/transcript\?turns=\d+$/);
  assert.match(paths[1], /\/transcript\?turns=\d+&before=m1$/);
});
