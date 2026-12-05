import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import {
  ApiError,
  startEpisode,
  startExperimentRun,
  loadClientRequest,
  TURN_REFUSAL_REASONS,
  REQUEST_REFUSAL_REASONS,
  api,
  branchChat,
  clearAllProjectCaches,
  clearProjectCaches,
  createTeamInvitation,
  exchangeTeamSession,
  loadTeamInvitations,
  loadProjectReadiness,
  pinApiInstance,
  registerIdentityNameRequiredHandler,
  registerMutationFailureHandler,
  registerTransportFailureHandler,
  removeChatAttachment,
  removeComposerAttachment,
  steerChatTurn,
  TEAM_SHELL_PROTOCOL_HEADER,
  TEAM_SHELL_PROTOCOL_VERSION,
  uploadChatAttachment,
  uploadComposerAttachment,
  refreshProposal,
} from "../src/core/api.ts";

const teamShellProtocolOne = JSON.parse(
  readFileSync(
    new URL("../../tests/fixtures/team_shell_protocol_v1.json", import.meta.url),
    "utf8",
  ),
);

const metrics = {
  remote_sources: {
    bytes: 128,
    count: 2,
    limits: { max_bytes: 1024, max_count: 8, ttl_seconds: 86400 },
    oldest_accessed_at: "2026-07-28T00:00:00Z",
    reclaimable_bytes: 64,
    reclaimable_count: 1,
  },
  session_slices: {
    bytes: 0,
    count: 0,
    limits: { max_bytes: 2048, max_count: 16, ttl_seconds: 172800 },
    oldest_accessed_at: null,
    reclaimable_bytes: 0,
    reclaimable_count: 0,
  },
};

test("clearProjectCaches issues one DELETE and returns replacement metrics", async () => {
  const originalFetch = globalThis.fetch;
  let request;
  globalThis.fetch = async (path, init) => {
    request = { path, init };
    return new Response(JSON.stringify(metrics), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    assert.deepEqual(await clearProjectCaches("/api/projects/demo"), metrics);
    assert.equal(request.path, "/api/projects/demo/caches");
    assert.equal(request.init.method, "DELETE");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("a Proposal refresh names the card's branch and nothing on main", async () => {
  const originalFetch = globalThis.fetch;
  const paths = [];
  globalThis.fetch = async (path) => {
    paths.push(path);
    return new Response(JSON.stringify({ chat_id: "c", operation_id: "o" }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    await refreshProposal("/api/projects/p", "pr/1", { kind: "main" });
    await refreshProposal("/api/projects/p", "pr/1", { kind: "branch", branch_id: "b 1" });
    assert.deepEqual(paths, [
      "/api/projects/p/proposals/pr/1/refresh",
      "/api/projects/p/proposals/pr/1/refresh?branch_id=b%201",
    ]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("clearAllProjectCaches returns authoritative zero metrics for the open project", async () => {
  const originalFetch = globalThis.fetch;
  let request;
  const clearedMetrics = {
    remote_sources: { ...metrics.remote_sources, bytes: 0, count: 0 },
    session_slices: { ...metrics.session_slices, bytes: 0, count: 0 },
  };
  globalThis.fetch = async (path, init) => {
    request = { path, init };
    return new Response(JSON.stringify(clearedMetrics), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    assert.deepEqual(await clearAllProjectCaches("project/with spaces"), clearedMetrics);
    assert.equal(request.path, "/api/projects/project%2Fwith%20spaces/caches/all");
    assert.equal(request.init.method, "DELETE");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("automatic readiness reads cached state while explicit refresh bypasses it", async () => {
  const originalFetch = globalThis.fetch;
  const paths = [];
  globalThis.fetch = async (path) => {
    paths.push(path);
    return new Response(JSON.stringify({ provider_readiness: {}, providers: {} }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    await loadProjectReadiness("/api/projects/demo");
    await loadProjectReadiness("/api/projects/demo", true);
    assert.deepEqual(paths, [
      "/api/projects/demo/readiness",
      "/api/projects/demo/readiness?refresh=true",
    ]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("API errors retain status for stale and active-task handling", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ detail: "Agent task is active" }), {
      status: 409,
      headers: { "Content-Type": "application/json" },
    });
  try {
    await assert.rejects(
      clearProjectCaches("/api/projects/demo"),
      (error) =>
        error instanceof ApiError &&
        error.status === 409 &&
        error.message === "Agent task is active",
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("a failed mutation runs the registered identity verifier once", async () => {
  const originalFetch = globalThis.fetch;
  let checkedPath = null;
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ detail: "Conflict" }), {
      status: 409,
      headers: { "Content-Type": "application/json" },
    });
  registerMutationFailureHandler(async (path) => {
    checkedPath = path;
  });
  try {
    await assert.rejects(
      api("/api/projects/demo/sync", { method: "POST", body: "{}" }),
      (error) => error instanceof ApiError && error.status === 409,
    );
    assert.equal(checkedPath, "/api/projects/demo/sync");
  } finally {
    registerMutationFailureHandler(null);
    globalThis.fetch = originalFetch;
  }
});

test("a read that loses its transport reports it; an abort or a parse error does not", async () => {
  const originalFetch = globalThis.fetch;
  let failures = 0;
  registerTransportFailureHandler(() => {
    failures += 1;
  });
  try {
    globalThis.fetch = async () => {
      throw new TypeError("Load failed");
    };
    await assert.rejects(api("/api/projects/demo/episodes"), TypeError);
    globalThis.fetch = async () => {
      throw new DOMException("The operation was aborted.", "AbortError");
    };
    await assert.rejects(api("/api/projects/demo/episodes"), DOMException);
    // A deadline or a caller's own abort reason is not an outage either.
    for (const reason of [
      new DOMException("The operation timed out.", "TimeoutError"),
      new Error("Resource read timed out"),
    ]) {
      globalThis.fetch = async () => {
        throw reason;
      };
      await assert.rejects(api("/api/projects/demo/episodes"));
    }
    assert.equal(failures, 1);
    globalThis.fetch = async () =>
      new Response(
        new ReadableStream({
          start(controller) {
            controller.error(new TypeError("Load failed"));
          },
        }),
        { status: 200 },
      );
    await assert.rejects(api("/api/projects/demo/episodes"), TypeError);
    assert.equal(failures, 2, "a body cut off mid-read is a transport failure");
    globalThis.fetch = async () =>
      new Response(
        new ReadableStream({
          start(controller) {
            controller.error(new TypeError("Load failed"));
          },
        }),
        { status: 500 },
      );
    await assert.rejects(api("/api/projects/demo/episodes"), ApiError);
    assert.equal(failures, 3, "so is a cut-off error body");
    globalThis.fetch = async () => new Response("not json", { status: 200 });
    await assert.rejects(api("/api/projects/demo/episodes"), SyntaxError);
    assert.equal(failures, 3, "a parse error is not");
  } finally {
    registerTransportFailureHandler(null);
    globalThis.fetch = originalFetch;
  }
});

test("an attempt timeout bounds each request, not the name prompt between them", async () => {
  const originalFetch = globalThis.fetch;
  const signals = [];
  globalThis.fetch = async (_path, requestInit) => {
    signals.push(requestInit.signal);
    return new Response(
      JSON.stringify(
        signals.length === 1
          ? { detail: { code: "identity_name_required", message: "Choose a name." } }
          : { saved: true },
      ),
      { status: signals.length === 1 ? 428 : 200, headers: { "Content-Type": "application/json" } },
    );
  };
  // The human takes longer to choose a name than one attempt may last.
  registerIdentityNameRequiredHandler(
    () => new Promise((resolve) => setTimeout(() => resolve(true), 80)),
  );
  try {
    const result = await api(
      "/api/projects/demo/tasks/project_chat",
      { method: "POST", body: "{}" },
      { attemptTimeoutMs: 40 },
    );
    assert.deepEqual(result, { saved: true });
    assert.equal(signals.length, 2);
    assert.notEqual(signals[0], signals[1]);
    assert.equal(signals[1].aborted, false);
  } finally {
    registerIdentityNameRequiredHandler(null);
    globalThis.fetch = originalFetch;
  }
});

test("a named identity retries the exact mutation once before reconnect handling", async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  let prompted = 0;
  let reconnects = 0;
  const init = { method: "POST", headers: { "X-Caller": "kept" }, body: '{"value":1}' };
  globalThis.fetch = async (path, requestInit) => {
    requests.push({ path, init: requestInit });
    return new Response(
      requests.length === 1
        ? JSON.stringify({
            detail: { code: "identity_name_required", message: "Choose a name." },
          })
        : JSON.stringify({ saved: true }),
      {
        status: requests.length === 1 ? 428 : 200,
        headers: { "Content-Type": "application/json" },
      },
    );
  };
  registerIdentityNameRequiredHandler(async () => {
    prompted += 1;
    return true;
  });
  registerMutationFailureHandler(async () => {
    reconnects += 1;
  });
  try {
    assert.deepEqual(await api("/api/projects/demo/sync", init), { saved: true });
    assert.equal(prompted, 1);
    assert.equal(reconnects, 0);
    assert.equal(requests.length, 2);
    assert.equal(requests[0].path, requests[1].path);
    assert.equal(requests[0].init.method, requests[1].init.method);
    assert.equal(requests[0].init.body, requests[1].init.body);
    assert.equal(new Headers(requests[1].init.headers).get("X-Caller"), "kept");
  } finally {
    registerIdentityNameRequiredHandler(null);
    registerMutationFailureHandler(null);
    globalThis.fetch = originalFetch;
  }
});

test("cancelling the identity prompt rejects the original 428 without reconnect handling", async () => {
  const originalFetch = globalThis.fetch;
  let requests = 0;
  let reconnects = 0;
  globalThis.fetch = async () => {
    requests += 1;
    return new Response(
      JSON.stringify({
        detail: { code: "identity_name_required", message: "Choose a name." },
      }),
      { status: 428, headers: { "Content-Type": "application/json" } },
    );
  };
  registerIdentityNameRequiredHandler(async () => false);
  registerMutationFailureHandler(async () => {
    reconnects += 1;
  });
  try {
    await assert.rejects(
      api("/api/projects/demo/sync", { method: "POST", body: "{}" }),
      (error) =>
        error instanceof ApiError &&
        error.status === 428 &&
        error.code === "identity_name_required",
    );
    assert.equal(requests, 1);
    assert.equal(reconnects, 0);
  } finally {
    registerIdentityNameRequiredHandler(null);
    registerMutationFailureHandler(null);
    globalThis.fetch = originalFetch;
  }
});

test("a repeated identity 428 is not prompted or retried again", async () => {
  const originalFetch = globalThis.fetch;
  let requests = 0;
  let prompts = 0;
  let reconnects = 0;
  globalThis.fetch = async () => {
    requests += 1;
    return new Response(
      JSON.stringify({
        detail: { code: "identity_name_required", message: "Choose a name." },
      }),
      { status: 428, headers: { "Content-Type": "application/json" } },
    );
  };
  registerIdentityNameRequiredHandler(async () => {
    prompts += 1;
    return true;
  });
  registerMutationFailureHandler(async () => {
    reconnects += 1;
  });
  try {
    await assert.rejects(
      api("/api/projects/demo/sync", { method: "POST", body: "{}" }),
      (error) => error instanceof ApiError && error.status === 428,
    );
    assert.equal(requests, 2);
    assert.equal(prompts, 1);
    assert.equal(reconnects, 1);
  } finally {
    registerIdentityNameRequiredHandler(null);
    registerMutationFailureHandler(null);
    globalThis.fetch = originalFetch;
  }
});

test("mutations carry the pinned backend identity and preserve caller headers", async () => {
  const originalFetch = globalThis.fetch;
  let request;
  globalThis.fetch = async (path, init) => {
    request = { path, init };
    return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
  };
  pinApiInstance("instance-a");
  try {
    await api("/api/projects/demo/sync", {
      method: "POST",
      headers: new Headers({ Authorization: "Bearer test", "X-Caller": "kept" }),
      body: "{}",
    });
    const headers = new Headers(request.init.headers);
    assert.equal(headers.get("X-RCP-Instance-ID"), "instance-a");
    assert.equal(headers.get("Authorization"), "Bearer test");
    assert.equal(headers.get("X-Caller"), "kept");
  } finally {
    pinApiInstance(null);
    globalThis.fetch = originalFetch;
  }
});

test("reads never carry the pinned backend identity", async () => {
  const originalFetch = globalThis.fetch;
  let request;
  globalThis.fetch = async (path, init) => {
    request = { path, init };
    return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
  };
  pinApiInstance("instance-a");
  try {
    await api("/api/projects/demo", { headers: { "X-Caller": "kept" } });
    const headers = new Headers(request.init.headers);
    assert.equal(headers.get("X-RCP-Instance-ID"), null);
    assert.equal(headers.get("X-Caller"), "kept");
  } finally {
    pinApiInstance(null);
    globalThis.fetch = originalFetch;
  }
});

test("chat attachment ingress preserves multipart content and client scope", async () => {
  const originalFetch = globalThis.fetch;
  let request;
  const descriptor = {
    attachment_id: "attachment-a",
    name: "notes.md",
    media_type: "text/markdown",
    size: 5,
    expires_at: "2026-08-15T00:00:00Z",
  };
  globalThis.fetch = async (path, init) => {
    request = { path, init };
    return new Response(JSON.stringify({ attachment_set_id: "set-a", attachment: descriptor }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    const file = new File(["hello"], "notes.md", { type: "text/markdown" });
    const result = await uploadChatAttachment(
      "/api/projects/demo",
      "chat-a",
      file,
      "client-a",
      "set-a",
    );
    assert.equal(result.attachment.name, "notes.md");
    assert.equal(request.path, "/api/agent-threads/chat-a/attachments?project_id=demo");
    assert.equal(request.init.method, "POST");
    assert.ok(request.init.body instanceof FormData);
    assert.equal(request.init.body.get("client_id"), "client-a");
    assert.equal(request.init.body.get("attachment_set_id"), "set-a");
    assert.equal(new Headers(request.init.headers).get("Content-Type"), null);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("removing an unsent attachment preserves the claimed set scope", async () => {
  const originalFetch = globalThis.fetch;
  let request;
  globalThis.fetch = async (path, init) => {
    request = { path, init };
    return new Response(JSON.stringify({ removed: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    await removeChatAttachment("/api/projects/demo", "chat-a", "set-a", "attachment-a", "client-a");
    assert.equal(
      request.path,
      "/api/agent-threads/chat-a/attachments/attachment-a?project_id=demo&attachment_set_id=set-a&client_id=client-a",
    );
    assert.match(request.path, /attachment_set_id=set-a/);
    assert.match(request.path, /client_id=client-a/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("Space attachment ingress and removal use the owner collection with the shared contract", async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  const attachment = { attachment_id: "file/a", name: "notes.md" };
  globalThis.fetch = async (path, init) => {
    requests.push({ path, init });
    return new Response(
      JSON.stringify(
        init.method === "POST" ? { attachment_set_id: "set-a", attachment } : { removed: true },
      ),
      { status: 200, headers: { "Content-Type": "application/json" } },
    );
  };
  try {
    const collection = "/api/agent-threads/space%2Fthread/attachments";
    const file = new File(["hello"], "notes.md", { type: "text/markdown" });
    const uploaded = await uploadComposerAttachment(collection, file, "client-a");
    assert.deepEqual(uploaded.attachment, attachment);
    assert.equal(requests[0].path, collection);
    assert.equal(requests[0].init.body.get("client_id"), "client-a");
    assert.equal(requests[0].init.body.get("attachment_set_id"), null);
    assert.equal(await requests[0].init.body.get("file").text(), "hello");
    assert.equal(new Headers(requests[0].init.headers).get("Content-Type"), null);
    await removeComposerAttachment(
      collection,
      uploaded.attachment_set_id,
      attachment.attachment_id,
      "client-a",
    );
    const deleted = new URL(requests[1].path, "http://localhost");
    assert.equal(requests[1].init.method, "DELETE");
    assert.equal(deleted.pathname, `${collection}/file%2Fa`);
    assert.equal(deleted.searchParams.get("attachment_set_id"), "set-a");
    assert.equal(deleted.searchParams.get("client_id"), "client-a");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("team session exchange sends the raw token once in the JSON body only", async () => {
  const originalFetch = globalThis.fetch;
  const rawToken = "rcp_super-secret-member-token";
  let request;
  const identity = {
    space_id: "space-a",
    space_kind: "team",
    space_name: "Causal Systems Lab",
    user: { user_id: "user-a", display_name: "Ada", identity_kind: "team_member" },
  };
  globalThis.fetch = async (path, init) => {
    request = { path, init };
    return new Response(JSON.stringify(identity), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    assert.deepEqual(await exchangeTeamSession(rawToken), identity);
    assert.equal(
      request.path,
      teamShellProtocolOne.handshake_requests.find(
        (request) => request.method === "POST" && request.path.endsWith("/session/exchange"),
      ).path,
    );
    assert.equal(request.init.method, "POST");
    assert.deepEqual(JSON.parse(request.init.body), { token: rawToken });
    assert.doesNotMatch(request.path, new RegExp(rawToken));
    const headers = new Headers(request.init.headers);
    assert.equal(headers.get("Authorization"), null);
    assert.equal(headers.get(TEAM_SHELL_PROTOCOL_HEADER), String(TEAM_SHELL_PROTOCOL_VERSION));
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("a project deletion request selects the team shell protocol", async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (path, init) => {
    requests.push({ path, init });
    return new Response(JSON.stringify({ project_id: "project-1" }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    await api("/api/projects/project-1", { method: "DELETE" });
    await api("/api/projects/project-1/caches/all", { method: "DELETE" });
    await api("/api/projects/project-1");
  } finally {
    globalThis.fetch = originalFetch;
  }
  const [deletion, caches, read] = requests.map(({ init }) => new Headers(init.headers));
  assert.equal(deletion.get(TEAM_SHELL_PROTOCOL_HEADER), String(TEAM_SHELL_PROTOCOL_VERSION));
  assert.equal(caches.get(TEAM_SHELL_PROTOCOL_HEADER), null);
  assert.equal(read.get(TEAM_SHELL_PROTOCOL_HEADER), null);
});

test("team shell protocol one remains the initial thin entrance contract", () => {
  assert.deepEqual(teamShellProtocolOne.advertised_range, {
    minimum: 1,
    maximum: 1,
  });
  assert.equal(TEAM_SHELL_PROTOCOL_VERSION, 3);
  assert.equal(teamShellProtocolOne.selection_header, TEAM_SHELL_PROTOCOL_HEADER);
  assert.deepEqual(teamShellProtocolOne.mismatch, {
    status: 426,
    code: "team_shell_protocol_mismatch",
  });
  assert.deepEqual(teamShellProtocolOne.handshake_requests, [
    { method: "POST", path: "/api/team/enroll" },
    { method: "POST", path: "/api/team/session/exchange" },
    { method: "GET", path: "/api/projects" },
  ]);
});

test("team shell protocol three matches the current wire selection", () => {
  const fixture = JSON.parse(
    readFileSync(
      new URL("../../tests/fixtures/team_shell_protocol_v3.json", import.meta.url),
      "utf8",
    ),
  );
  assert.equal(fixture.protocol_version, TEAM_SHELL_PROTOCOL_VERSION);
  assert.equal(fixture.selection_header, TEAM_SHELL_PROTOCOL_HEADER);
});

test("team invitation helpers use the member-scoped collection without code URLs", async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  const invitation = {
    invitation_id: "invite-a",
    created_by: "user-a",
    created_at: "2026-08-12T00:00:00Z",
    expires_at: "2026-08-19T00:00:00Z",
    consumed_at: null,
    consumed_by: null,
    failed_attempts: 0,
    locked_at: null,
    revoked_at: null,
    status: "waiting",
    status_label: "Waiting for someone to join",
    can_revoke: true,
  };
  globalThis.fetch = async (path, init) => {
    requests.push({ path, init });
    const body =
      init?.method === "POST"
        ? { invitation, code: "rcp_invite-secret", space_name: "Causal Systems Lab" }
        : [invitation];
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    assert.deepEqual(await loadTeamInvitations(), [invitation]);
    assert.equal((await createTeamInvitation()).code, "rcp_invite-secret");
    assert.deepEqual(
      requests.map(({ path, init }) => [path, init?.method ?? "GET"]),
      [
        ["/api/team/invitations", "GET"],
        ["/api/team/invitations", "POST"],
      ],
    );
    assert.deepEqual(JSON.parse(requests[1].init.body), {});
    assert.ok(requests.every(({ path }) => !path.includes("rcp_invite-secret")));
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("steering sends the exact attempt once and returns its stored human receipt", async () => {
  const originalFetch = globalThis.fetch;
  const request = {
    message_id: "steer-uuid",
    attempt: 2,
    expected_turn_id: "active-turn",
    message: "Use the shorter explanation.",
  };
  const receipt = { message_id: request.message_id, steering: { label: "Delivered" } };
  const calls = [];
  globalThis.fetch = async (path, init) => {
    calls.push({ path, init });
    return new Response(JSON.stringify(receipt), { status: 200 });
  };
  try {
    assert.deepEqual(await steerChatTurn("project/a", "attempt/b", request), receipt);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].path, "/api/agent-threads/project%2Fa/tasks/attempt%2Fb/steer");
    assert.equal(calls[0].init.method, "POST");
    assert.deepEqual(JSON.parse(calls[0].init.body), request);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("steering never retries after identity refusal or a disconnected response", async () => {
  const originalFetch = globalThis.fetch;
  let identityPrompts = 0;
  registerIdentityNameRequiredHandler(async () => {
    identityPrompts += 1;
    return true;
  });
  const request = {
    message_id: "steer-uuid",
    attempt: 1,
    expected_turn_id: "turn",
    message: "Hello",
  };
  try {
    for (const disconnect of [false, true]) {
      let calls = 0;
      globalThis.fetch = async () => {
        calls += 1;
        if (disconnect) throw new TypeError("Network disconnected");
        return new Response(
          JSON.stringify({
            detail: { code: "identity_name_required", message: "Choose a name." },
          }),
          { status: 428 },
        );
      };
      await assert.rejects(steerChatTurn("project", "task", request));
      assert.equal(calls, 1);
    }
    assert.equal(identityPrompts, 0);
  } finally {
    registerIdentityNameRequiredHandler(null);
    globalThis.fetch = originalFetch;
  }
});

test("watcher cancellation preserves the response and encodes identifiers", async () => {
  const { cancelWatcher } = await import("../src/core/api.ts");
  const originalFetch = globalThis.fetch;
  const requests = [];
  const response = { watcher_id: "watcher/1", status: "active", cancel_requested_by: "human-1" };
  globalThis.fetch = async (path, init) => {
    requests.push([path, init.method ?? "GET"]);
    return new Response(JSON.stringify(response), { status: 200 });
  };
  try {
    assert.deepEqual(await cancelWatcher("/api/projects/project-1", "watcher/1"), response);
    assert.deepEqual(requests, [["/api/projects/project-1/watchers/watcher%2F1/cancel", "POST"]]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("structured API failures expose their message and retain the error code", async () => {
  const originalFetch = globalThis.fetch;
  try {
    for (const detail of [
      { code: "lesson_not_found", message: "Fixture failure" },
      [{ msg: "Fixture failure", type: "value_error" }, { msg: "Other failure" }],
    ]) {
      globalThis.fetch = async () =>
        new Response(JSON.stringify({ detail }), {
          status: 422,
          headers: { "Content-Type": "application/json" },
        });
      await assert.rejects(api("/api/projects/demo/lessons"), (error) => {
        assert.ok(error instanceof ApiError);
        assert.equal(error.message, Array.isArray(detail) ? detail[0].msg : detail.message);
        assert.equal(error.code, Array.isArray(detail) ? undefined : detail.code);
        assert.equal(error.status, 422);
        return true;
      });
    }
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("an unauthorized request signals the sign-in boundary", async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const target = new EventTarget();
  globalThis.window = target;
  let required = 0;
  target.addEventListener("rcp:session-required", () => required++);
  globalThis.fetch = async () => new Response("{}", { status: 401 });
  try {
    await assert.rejects(api("/api/projects"), (error) => error.status === 401);
    assert.equal(required, 1);
    await assert.rejects(
      api("/api/owner/redeem", { method: "POST" }),
      (error) => error.status === 401,
    );
    assert.equal(required, 1);
    await assert.rejects(api("/api/owner/sessions"), (error) => error.status === 401);
    assert.equal(required, 2);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test("browser clients encode owners and send strict preference and install bodies", async () => {
  const {
    loadChatBrowser,
    setChatBrowser,
    loadMachineBrowser,
    installMachineBrowser,
    startEpisode,
  } = await import("../src/core/api.ts");
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (path, init) => {
    calls.push([path, init?.method ?? "GET", init?.body ? JSON.parse(init.body) : null]);
    return new Response(JSON.stringify({ browser_requested: true }), { status: 200 });
  };
  try {
    const base = "/api/projects/project%2F1";
    assert.deepEqual(await loadChatBrowser(base, "chat/1"), { browser_requested: true });
    await setChatBrowser(base, "chat/1", true);
    await setChatBrowser(base, "chat/1", false);
    await loadMachineBrowser("host/1");
    await installMachineBrowser("host/1");
    await startEpisode(base, {
      mode: "auto_research",
      invocation_ceiling: 2,
      browser_requested: true,
    });
    assert.deepEqual(calls, [
      ["/api/agent-threads/chat%2F1/browser?project_id=project%2F1", "GET", null],
      [
        "/api/agent-threads/chat%2F1/browser?project_id=project%2F1",
        "PUT",
        { browser_requested: true },
      ],
      [
        "/api/agent-threads/chat%2F1/browser?project_id=project%2F1",
        "PUT",
        { browser_requested: false },
      ],
      ["/api/space/machines/host%2F1/browser", "GET", null],
      ["/api/space/machines/host%2F1/browser/install", "POST", {}],
      [
        `${base}/episodes`,
        "POST",
        { mode: "auto_research", invocation_ceiling: 2, browser_requested: true },
      ],
    ]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("admission helpers attach only supplied keys and lookup reads the exact request", async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (path, init) => {
    requests.push({ path, init });
    return new Response(JSON.stringify({ route: "experiments", episode_id: "episode-one" }));
  };
  try {
    for (const start of [startEpisode, startExperimentRun]) {
      await start("/api/projects/p", {});
      await start("/api/projects/p", {}, "request-one");
    }
    assert.deepEqual(
      requests.map(({ init }) => new Headers(init.headers).get("Idempotency-Key")),
      [null, "request-one", null, "request-one"],
    );
    assert.equal((await loadClientRequest("p", "request-one")).episode_id, "episode-one");
    assert.equal(requests.at(-1).path, "/api/projects/p/client-requests/request-one");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

// Exercise the refusal response, preserving machine-readable details for callers.
test("turn admission refusals resolve through the shared code map", async () => {
  const originalFetch = globalThis.fetch;
  try {
    for (const code of ["episode_merge_reserved", "episode_isolation_unavailable"]) {
      for (const detail of [code, { code }]) {
        globalThis.fetch = async () =>
          new Response(JSON.stringify({ detail }), {
            status: 409,
            headers: { "Content-Type": "application/json" },
          });
        await assert.rejects(api("/api/projects/p/tasks", { method: "POST" }), (error) => {
          assert.equal(error.code, code);
          assert.equal(error.status, 409);
          assert.ok(Object.hasOwn(TURN_REFUSAL_REASONS, error.code));
          // Identity with the mapping, without locking down its prose.
          assert.equal(error.message, TURN_REFUSAL_REASONS[code]);
          return true;
        });
      }
    }
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("a refusal reads as a sentence, never its raw body", async () => {
  const originalFetch = globalThis.fetch;
  try {
    for (const [detail, expected] of [
      [{ code: "host_invalid" }, REQUEST_REFUSAL_REASONS.host_invalid],
      [{ code: "unmapped_code" }, null],
      [{ code: "constructor" }, null],
      [{ fields: ["a"] }, null],
      [["not", "a", "validation", "list"], null],
      [42, null],
    ]) {
      globalThis.fetch = async () =>
        new Response(JSON.stringify({ detail }), {
          status: 421,
          headers: { "Content-Type": "application/json" },
        });
      await assert.rejects(api("/api/projects/p/chats/c/worktree"), (error) => {
        assert.ok(error instanceof ApiError);
        if (expected) assert.equal(error.message, expected);
        assert.equal(typeof error.message, "string");
        assert.doesNotMatch(error.message, /[{}[\]"]/);
        assert.equal(error.status, 421);
        return true;
      });
    }
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("an expired branch source reads as its shared reason", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ detail: { code: "chat_session_expired", message: "expired" } }), {
      status: 422,
      headers: { "Content-Type": "application/json" },
    });
  try {
    await assert.rejects(branchChat("chat", "turn", "r"), (error) => {
      assert.equal(error.code, "chat_session_expired");
      assert.equal(error.message, TURN_REFUSAL_REASONS.chat_session_expired);
      return true;
    });
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("watermark POST honors caller cancellation without mutation reconciliation", async () => {
  const originalFetch = globalThis.fetch;
  const controller = new AbortController();
  let mutations = 0;
  registerMutationFailureHandler(async () => {
    mutations += 1;
  });
  globalThis.fetch = async (_path, { signal }) =>
    new Promise((_resolve, reject) => {
      signal.addEventListener("abort", () => reject(signal.reason), { once: true });
    });
  try {
    const request = api(
      "/api/resource-watermarks",
      {
        method: "POST",
        body: "{}",
        signal: controller.signal,
      },
      { attemptTimeoutMs: 5000, readOnly: true },
    );
    controller.abort();
    await assert.rejects(request, { name: "AbortError" });
    assert.equal(mutations, 0);
  } finally {
    globalThis.fetch = originalFetch;
    registerMutationFailureHandler(null);
  }
});
