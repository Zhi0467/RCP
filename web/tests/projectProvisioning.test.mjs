import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

import {
  cancelProjectProvisioningRequest,
  completeProjectProvisioningRequest,
  createTeamProjectProvisioning,
  createProjectRepositoryRequest,
  loadProjectProvisioningRequest,
  loadProjectProvisioningRequests,
  startProjectProvisioningSetup,
} from "../src/core/api.ts";
import {
  listedSetupRequests,
  provisioningPollReplaces,
} from "../src/projects/projectSetupModel.ts";

const requestBody = {
  name: "Shared paper project",
  state_repository: "paper",
  project_truth_scope: ["paper"],
  default_run_truth_scope: ["paper"],
  default_auto_research_invocation_ceiling: 10,
  machines: [{ machine_id: "card-server", central_root: null }],
  repositories: [
    {
      alias: "paper",
      source: "https://github.com/OpenAI/RCP.git",
      machine_id: "card-server",
    },
  ],
  provider_checks: [
    {
      profile: "node_chat",
      provider: "codex",
      runtime_id: "codex:exec",
      model: "gpt-5.6-luna",
      reasoning: "medium",
      machine_id: "card-server",
    },
  ],
};

const projectedResponse = {
  request_id: "request / one",
  kind: "create_team_project",
  status: "waiting_for_server_setup",
  status_label: "Waiting for server setup",
  next_action: "Run server setup.",
  can_run_setup: true,
  can_review: false,
  can_cancel: true,
  target_space_id: "space",
  proposed_project_id: "project",
  name: "Shared paper project",
  state_repository: "paper",
  project_truth_scope: ["paper"],
  default_run_truth_scope: ["paper"],
  default_auto_research_invocation_ceiling: 10,
  authorized_by: { space_id: "space", user_id: "alice", display_name: "Alice" },
  machines: [],
  repositories: [],
  provider_checks: [],
  readiness: {
    machines_ready: 0,
    machines_total: 0,
    repositories_ready: 0,
    repositories_total: 0,
    providers_ready: 0,
    providers_total: 0,
    all_ready: false,
  },
  diagnostic: null,
  operator_action: null,
  operator_argv: ["/usr/local/bin/rcp", "server", "project", "provision", "request / one"],
  final_review: null,
  cancellation_disposition: null,
  revision: 0,
  created_at: "2026-08-29T00:00:00Z",
  updated_at: "2026-08-29T00:00:00Z",
  setup_started_at: null,
  completed_at: null,
  cancelled_at: null,
};

test("project provisioning calls preserve the backend projection and exact request identity", async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (path, init) => {
    requests.push({ path, init });
    const body =
      path === "/api/project-provisioning/requests" && init?.method === undefined
        ? [projectedResponse]
        : projectedResponse;
    return new Response(JSON.stringify(body), {
      status: path === "/api/project-provisioning/requests" && init?.method === "POST" ? 201 : 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    assert.deepEqual(await createTeamProjectProvisioning(requestBody), projectedResponse);
    assert.deepEqual(await loadProjectProvisioningRequests(), [projectedResponse]);
    assert.deepEqual(await loadProjectProvisioningRequest("request / one"), projectedResponse);
    assert.deepEqual(await cancelProjectProvisioningRequest("request / one"), projectedResponse);
    assert.deepEqual(
      await completeProjectProvisioningRequest("request / one", "a".repeat(64)),
      projectedResponse,
    );

    assert.equal(requests[0].path, "/api/project-provisioning/requests");
    assert.equal(requests[0].init.method, "POST");
    assert.deepEqual(JSON.parse(requests[0].init.body), requestBody);
    assert.equal(requests[1].path, "/api/project-provisioning/requests");
    assert.equal(requests[1].init.method, undefined);
    assert.equal(requests[2].path, "/api/project-provisioning/requests/request%20%2F%20one");
    assert.equal(requests[2].init.method, undefined);
    assert.equal(requests[3].path, "/api/project-provisioning/requests/request%20%2F%20one/cancel");
    assert.equal(requests[3].init.method, "POST");
    assert.deepEqual(JSON.parse(requests[3].init.body), {});
    assert.equal(
      requests[4].path,
      "/api/project-provisioning/requests/request%20%2F%20one/complete",
    );
    assert.equal(requests[4].init.method, "POST");
    assert.deepEqual(JSON.parse(requests[4].init.body), {
      final_review_digest: "a".repeat(64),
      invite_user_ids: [],
    });

    assert.deepEqual(await startProjectProvisioningSetup("request / one"), projectedResponse);
    assert.equal(requests[5].path, "/api/project-provisioning/requests/request%20%2F%20one/setup");
    assert.equal(requests[5].init.method, "POST");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("complete provisioning and transfer lifecycles remain opaque to browser code", async () => {
  const types = await readFile(new URL("../src/core/types.ts", import.meta.url), "utf8");

  assert.doesNotMatch(types, /type ProjectProvisioningStatus\s*=\s*"/);
  assert.doesNotMatch(types, /type ProjectProvisioningCheckStatus\s*=\s*"/);
  assert.doesNotMatch(types, /type ProjectTransferPhase\s*=\s*"/);
  assert.doesNotMatch(types, /type ProjectTransferProofState\s*=\s*"/);
});

test("repository requests preserve add/connect intent and project identity", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (path, init) => {
    calls.push({ path, method: init.method, body: JSON.parse(init.body) });
    return new Response(JSON.stringify(projectedResponse));
  };
  try {
    for (const body of [
      {
        kind: "add_repository",
        repository: { alias: "state", path: "/home/me/state", count_as_project_truth: false },
      },
      {
        kind: "add_repository",
        repository: {
          alias: "code",
          source: "https://github.com/lab/code.git",
          count_as_project_truth: true,
        },
      },
      { kind: "connect_repository", alias: "state", source: "https://github.com/lab/state.git" },
    ]) {
      assert.deepEqual(
        await createProjectRepositoryRequest("project / one", body),
        projectedResponse,
      );
      assert.deepEqual(calls.at(-1), {
        path: "/api/projects/project%20%2F%20one/repository-requests",
        method: "POST",
        body,
      });
    }
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("existing setup requests list open ones and cancelled ones with keys left on GitHub", () => {
  const cancelled = { cancelled_at: "2026-08-30T00:00:00Z" };
  const open = { ...projectedResponse, request_id: "open" };
  const keysLeft = {
    ...projectedResponse,
    ...cancelled,
    request_id: "keys-left",
    cancellation_disposition: "prepared_state_preserved",
  };
  const cleaned = {
    ...projectedResponse,
    ...cancelled,
    request_id: "cleaned",
    cancellation_disposition: "request_owned_state_removed",
  };
  const completed = {
    ...projectedResponse,
    request_id: "completed",
    completed_at: "2026-08-30T00:00:00Z",
  };

  assert.deepEqual(
    listedSetupRequests([open, keysLeft, cleaned, completed]).map((item) => item.request_id),
    ["open", "keys-left"],
  );
});

test("a poll replaces the view only with newer state or a finished run", () => {
  const running = { revision: 4, setup_running: true };
  assert.equal(provisioningPollReplaces(null, running), true);
  assert.equal(provisioningPollReplaces(running, { revision: 5, setup_running: true }), true);
  assert.equal(provisioningPollReplaces(running, { revision: 4, setup_running: false }), true);
  assert.equal(provisioningPollReplaces(running, { revision: 3, setup_running: false }), false);
  assert.equal(provisioningPollReplaces({ revision: 4, setup_running: false }, running), false);
});
