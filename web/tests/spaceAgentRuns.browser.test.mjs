import assert from "node:assert/strict";
import test from "node:test";
import {
  ago,
  message,
  mockApi,
  readiness,
  threads,
  transcript,
  withFixture,
} from "./fixtures/agentThreadsApi.mjs";
import { withEpisodeAnswers, withTaskAnswers } from "./taskAnswers.mjs";

const main = { kind: "main", branch_id: null };
const branch = { kind: "branch", branch_id: "b-merge" };
const profile = { provider: "claude", model: "opus", reasoning: "high", run_on: "local" };

const vocabNode = {
  id: "exp/vocab",
  type: "experiment",
  title: "Vocab 32k",
  status: "running",
  standing: "asserted",
  created_rev: 1,
  updated_rev: 1,
  source_refs: [],
  extension_fields: {},
  objective: "Compare vocabulary sizes",
  design: "",
  expected_outcomes: [],
  interpretation_rules: [],
  completion_criteria: [],
  invocation_ceiling: 5,
  attempts: [],
  current_summary: "",
  next_action: null,
};

const task = (operationId, episodeId, chatId, target, extra = {}) =>
  withTaskAnswers({
    operation_id: operationId,
    project_id: "p2",
    kind: "node_chat",
    status: "succeeded",
    attempt: 1,
    graph_target: target,
    episode_id: episodeId,
    created_at: ago(20),
    updated_at: ago(10),
    finished_at: ago(10),
    can_steer: false,
    request: {
      patch_kind: "experiment_loop",
      node_id: vocabNode.id,
      control_node_id: vocabNode.id,
      control_episode_id: episodeId,
      chat_id: chatId,
      mode: "work",
      message: "Sweep the vocabulary sizes.",
      ...profile,
    },
    ...extra,
  });
const vocabTask = task("op-vocab", "vocab", "vocab-chat", main, { can_branch: true });
const mergeTask = task("op-merge", "merge", "b-merge", branch, {
  kind: "auto_research",
  request: {
    ...profile,
    patch_kind: "auto_research",
    role: "orchestrator",
    chat_id: "b-merge",
    message: "Merge sweep",
  },
});

const episode = (id, title, extra) =>
  withEpisodeAnswers(
    {
      episode_id: id,
      project_id: "p2",
      control_node_id: null,
      ending: null,
      wrapup_state: "not_started",
      created_at: ago(30),
      updated_at: ago(10),
      archived: false,
      health: "waiting_on_watchers",
      live: true,
      can_stop: true,
      budget: { invocation_ceiling: 5, invocations_used: 1, invocations_remaining: 4 },
      recommendation: "wait",
      ...extra,
    },
    title,
  );
const vocab = episode("vocab", "Vocab 32k", {
  mode: "experiment_loop",
  control_node_id: "exp/vocab",
  graph_target: main,
  tasks: [vocabTask],
  current_operation_id: "op-vocab",
});
const merge = episode("merge", "Merge sweep", {
  mode: "auto_research",
  graph_target: branch,
  tasks: [mergeTask],
  current_operation_id: "op-merge",
});

const runRow = ({ episode_id, mode, graph_target, presentation }) => ({
  kind: mode,
  id: episode_id,
  project_id: "p2",
  project_name: "Tokenizer ablations",
  title: presentation.title,
  label: presentation.label,
  tone: presentation.tone,
  needs_you: false,
  watching: 0,
  at: ago(10),
  link: `#/projects/p2/targets/${graph_target.branch_id ?? "main"}/episode/${episode_id}`,
});

const graph = (target) => ({
  id: "p2",
  name: "Tokenizer ablations",
  revision: 1,
  graph_target: target,
  graph_head: { target, revision: 1, transition_id: null },
  snapshot_freshness: "fresh",
  home_space_id: "space",
  canonical_state: { remote: false, reachable: true },
  graph_mutation: { available: true, reason: null },
  run_on: "local",
  repositories: [],
  machines: [{ machine_id: "local" }],
  project_truth_scope: [],
  default_run_truth_scope: [],
  providers: { claude: readiness },
  agent_profiles: { node_chat: profile, project_chat: profile, orchestrator: profile },
  provider_readiness: { local: { claude: readiness } },
  provider_skill_inventories: {},
  skill_catalog: [],
  skill_defaults: { workflow_ids: [], skill_ids: [] },
  experiment_control: {},
  attention: {
    pending_proposal_ids: [],
    open_blocker_ids: [],
    decisions_awaiting_choice_ids: [],
    proposal_actions: {},
    stale_proposal_ids: [],
    refreshable_proposal_ids: [],
    stale_edge_ids: [],
    decision_prior_choices: {},
  },
  counts: {},
  graph: {
    revision: 1,
    nodes: { [vocabNode.id]: vocabNode },
    edges: {},
    proposals: {},
    glossary: {},
    ambiguities: {},
    ontology: { types: [], fields: [], relations: [] },
    validation_messages: [],
    belief_transitions: [],
    replay_status: "complete",
  },
  paper: { text: "", sections: [] },
  validation_messages: [],
});

const chat = (id, title, target, answer) => ({
  ...transcript(id, [
    message(`${id}-1`, "user", "Start the sweep.", target === main ? "op-vocab" : "op-merge"),
    message(`${id}-2`, "assistant", answer, target === main ? "op-vocab" : "op-merge"),
  ]),
  title,
  graph_target: target,
});
const chats = {
  "vocab-chat": {
    ...chat("vocab-chat", "Vocab 32k", main, "The 32k run reached step 20k."),
    kind: "node_chat",
    node_id: vocabNode.id,
  },
  "b-merge": chat("b-merge", "Merge sweep", branch, "Two merge orders are left to compare."),
};

/** The Agent page with two open runs under Biscuit's project. `running` answers the Running read. */
async function mockRuns(page, running = async () => [vocab, merge]) {
  await mockApi(page, []);
  const listed = { ...chats };
  await page.route("**/api/agent-threads/vocab-chat/branch", (route) => {
    listed["vocab-branch"] = {
      ...transcript("vocab-branch", []),
      title: "Try 48k instead",
      graph_target: main,
      conversation_kind: "chat",
      origin: {
        source_chat_id: "vocab-chat",
        source_operation_id: "op-vocab",
        source_graph_target: main,
        source_title: "Vocab 32k",
        pending: true,
        ...profile,
      },
    };
    return route.fulfill({ json: listed["vocab-branch"] });
  });
  await page.route("**/api/agent-threads/running", async (route) => {
    const rows = (await running()).map(runRow);
    await route.fulfill({ json: { rows, needs: 0, total: rows.length } });
  });
  for (const [chatId, body] of Object.entries(chats))
    await page.route(`**/api/agent-threads/${chatId}/transcript?**`, (route) =>
      route.fulfill({ json: body }),
    );
  await page.route("**/api/projects/p2{,/**,?**}", async (route) => {
    const url = new URL(route.request().url());
    const path = decodeURIComponent(url.pathname).slice("/api/projects/p2".length);
    const target = url.search.includes("b-merge") ? branch : main;
    const json = (body) => route.fulfill({ json: body });
    if (path === "" || path === "/cached") return json(graph(target));
    if (path === "/episodes") return json([vocab, merge]);
    if (path === "/tasks") return json([vocabTask, mergeTask]);
    if (path === "/chats")
      return json({
        items: Object.values(listed).map(({ messages: _, ...item }) => item),
        total: Object.keys(listed).length,
      });
    if (path === "/chat-reads")
      return json({ baseline: ago(0), reads: {}, latest_finished: {}, archived: [] });
    if (path === "/watchers") return json([]);
    if (path.endsWith("/cards"))
      return json({ proposal_cards: [], asked_cards: [], questions: [], episodes: [], run: null });
    return route.fallback();
  });
}

const rowNamed = (page, name) =>
  page.getByRole("listbox", { name: "Threads" }).getByRole("option", { name });

for (const width of [1440, 390]) {
  test(`a run in the rail opens its conversation on the Agent page at ${width}px`, async () => {
    await withFixture(async (browser, base) => {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      page.setDefaultTimeout(10000);
      const pageErrors = [];
      page.on("pageerror", (error) => pageErrors.push(error.message));
      await mockRuns(page);
      await page.goto(`${base}#/agent`);

      for (const [name, hash, answer] of [
        [/^Vocab 32k/, "#/agent/run/p2/vocab", "The 32k run reached step 20k."],
        [/^Merge sweep/, "#/agent/run/p2/merge", "Two merge orders are left to compare."],
      ]) {
        await rowNamed(page, name).click();
        await page.getByText(answer).waitFor();
        assert.equal(await page.evaluate(() => location.hash), hash);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
        if (width === 390) {
          await page.getByRole("button", { name: "Threads", exact: true }).click();
          await rowNamed(page, name).waitFor();
        } else {
          assert.equal(await rowNamed(page, name).getAttribute("aria-selected"), "true");
          assert.equal(await page.locator('[role="option"][aria-selected="true"]').count(), 1);
        }
      }
      assert.deepEqual(pageErrors, []);
      await page.close();
    });
  });
}

test("a run open on the Agent page takes a message in its own chat", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 844 } });
    page.setDefaultTimeout(10000);
    await mockRuns(page);
    await page.goto(`${base}#/agent/run/p2/vocab`);
    await page.getByText("The 32k run reached step 20k.").waitFor();
    const composer = page.locator(".conversation-surface textarea");
    await composer.fill("Also try 48k.");
    const sent = page.waitForRequest((request) =>
      request.url().includes("/api/agent-threads/vocab-chat/turns"),
    );
    await composer.press("Enter");
    assert.equal((await sent).postDataJSON().message, "Also try 48k.");
    assert.equal(await page.evaluate(() => location.hash), "#/agent/run/p2/vocab");
    await page.close();
  });
});

test("the rail shows a run the open thread already shows, even while the Running list lacks it", async () => {
  await withFixture(async (browser, base) => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 844 } });
    page.setDefaultTimeout(10000);
    const answer = Promise.withResolvers();
    await mockRuns(page, () => answer.promise);
    await page.route("**/api/agent-threads/cards?*", (route) =>
      route.fulfill({
        json: {
          proposal_cards: [],
          asked_cards: [],
          questions: [],
          episodes: [
            {
              episode: vocab,
              title: "Vocab 32k",
              source: "chat",
              link: runRow(vocab).link,
              questions: [],
            },
          ],
        },
      }),
    );
    await page.goto(`${base}#/agent/${threads[2].thread_id}`);
    await rowNamed(page, /^Vocab 32k/).waitFor();
    assert.equal(await rowNamed(page, /^Merge sweep/).count(), 0);
    answer.resolve([merge]);
    await rowNamed(page, /^Merge sweep/).waitFor();
    assert.equal(await rowNamed(page, /^Vocab 32k/).count(), 1);

    await page.getByRole("button", { name: "Tasks and artifacts" }).click();
    await page.getByRole("link", { name: "Open agent" }).click();
    await page.getByText("The 32k run reached step 20k.").waitFor();
    assert.equal(await page.evaluate(() => location.hash), "#/agent/run/p2/vocab");
    assert.equal(await rowNamed(page, /^Vocab 32k/).getAttribute("aria-selected"), "true");
    await page.close();
  });
});

for (const width of [1440, 390]) {
  test(`a branch of a run's chat opens on the Agent page and links back to the run at ${width}px`, async () => {
    await withFixture(async (browser, base) => {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      page.setDefaultTimeout(10000);
      await mockRuns(page);
      await page.goto(`${base}#/agent/run/p2/vocab`);
      await page.getByText("The 32k run reached step 20k.").hover();
      await page.getByRole("button", { name: "Branch from here", exact: true }).first().click();
      await page.getByRole("menuitem").click();

      const origin = page.locator(".conversation-surface .chat-origin-link");
      await origin.waitFor();
      assert.equal(await page.evaluate(() => location.hash), "#/agent/chat/p2/vocab-branch");
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      if (width === 1440)
        assert.equal(
          await rowNamed(page, /^Try 48k instead/).getAttribute("aria-selected"),
          "true",
        );

      await origin.click();
      await page.getByText("The 32k run reached step 20k.").waitFor();
      assert.match(await page.evaluate(() => location.hash), /^#\/agent\/chat\/p2\/vocab-chat/);
      if (width === 1440) {
        assert.equal(await rowNamed(page, /^Vocab 32k/).getAttribute("aria-selected"), "true");
        assert.equal(await rowNamed(page, /^Try 48k instead/).count(), 0);
      }
      await page.close();
    });
  });
}
