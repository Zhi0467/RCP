import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import test from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";
import { assertPaintedAtTap, sampleFrames } from "./fixtures/frames.mjs";
import {
  NODE_ID,
  artifact,
  dockRun,
  endedPresentation,
  planQuestion,
  serveTaskCards,
  taskNode,
} from "./fixtures/taskCardsApi.mjs";

const SHOTS = process.env.TASK_CARD_SHOTS;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });

const WIDE = { width: 1440, height: 900 };
const PHONE = { width: 390, height: 844 };
const CARD = '[data-task-card="q1"]';

async function withPage(viewport, run, options = {}) {
  const server = await createServer({
    root: new URL("..", import.meta.url).pathname,
    logLevel: "silent",
    server: { host: "127.0.0.1", port: 0 },
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport, ...options });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const url = `http://127.0.0.1:${server.httpServer.address().port}/tests/fixtures/taskCardsChat.html`;
    await run(page, url);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    await server.close();
  }
}

/** Waits out every finite animation, so the next pointer press lands where it aimed. */
const motionDone = (page) =>
  page.evaluate(() =>
    Promise.all(
      document
        .getAnimations()
        .filter((animation) => animation.effect.getComputedTiming().endTime !== Infinity)
        .map((animation) => animation.finished.catch(() => undefined)),
    ),
  );

/** Records each pane flight's keyframes as it is added, however briefly it lives. */
const recordFlights = (page) =>
  page.evaluate(() => {
    window.flights = [];
    new MutationObserver((records) => {
      for (const node of records.flatMap((record) => [...record.addedNodes]))
        if (node.classList?.contains("task-flight"))
          window.flights.push(node.getAnimations()[0].effect.getKeyframes());
    }).observe(document.body, { childList: true });
  });

const firstFlight = async (page) =>
  (await page.waitForFunction(() => window.flights[0])).jsonValue();

const shot = async (page, name) => {
  if (!SHOTS) return;
  await motionDone(page);
  await page.screenshot({ path: `${SHOTS}/${name}-${page.viewportSize().width}.png` });
};

async function until(page, done) {
  const deadline = Date.now() + 10_000;
  while (!done()) {
    assert.ok(Date.now() < deadline, "The fixture backend was never called");
    await page.waitForTimeout(20);
  }
}

const graphOf = (node = taskNode(), revision = 7) => ({ revision, nodes: { [NODE_ID]: node } });

const noSidewaysScroll = async (page) =>
  assert.equal(
    await page.evaluate(() => document.documentElement.scrollWidth),
    page.viewportSize().width,
  );

const paneButton = (page) => page.locator('button[aria-label="Tasks and artifacts"]');

function parkedCard(state, sha = "sha-2") {
  state.questions = [
    planQuestion(
      {},
      {
        ...state.questions[0].card,
        state: "parked",
        pinned_sha256: sha,
        shelved_at: new Date().toISOString(),
        revised_at: new Date().toISOString(),
        revised_by: { kind: "member", name: "Alex", user_id: "alex" },
      },
    ),
  ];
}

test("a plan card sits in its turn; a Design edit Syncs from its base revision before Start", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const state = {
        questions: [planQuestion()],
        graph: graphOf(),
        onSync: (body) => {
          state.graph = graphOf(
            taskNode({ updated_rev: 4, design: body.nodes[0].changes.design }),
            8,
          );
          return { body: { graph: state.graph } };
        },
        onDecision: () => ({ body: { outcome: "approved" } }),
      };
      const log = await serveTaskCards(page, state);
      await page.goto(url);
      const card = page.locator(CARD);
      await card.getByRole("button", { name: "Start", exact: true }).waitFor();
      assert.equal(
        await page.locator(`.agent-chat-view-line[data-task-id="turn-1"] ${CARD}`).count(),
        1,
      );
      const placed = await page.evaluate((selector) => {
        const line = document.querySelector('.agent-chat-view-line.agent[data-task-id="turn-1"]');
        const outcome = line.querySelector(".chat-turn-outcome");
        const box = document.querySelector(selector).getBoundingClientRect();
        return {
          afterAnswer:
            box.top >= line.querySelector(".chat-markdown p").getBoundingClientRect().bottom,
          beforeOutcome: !outcome || box.bottom <= outcome.getBoundingClientRect().top,
        };
      }, CARD);
      assert.deepEqual(placed, { afterAnswer: true, beforeOutcome: true });

      await card.getByRole("button", { name: "Edit design", exact: true }).click();
      await card.getByRole("textbox", { name: "Design", exact: true }).fill("A tighter design");
      await shot(page, "1-turn-edit-design");
      await noSidewaysScroll(page);
      const before = log.order.length;
      await card.getByRole("button", { name: "Start", exact: true }).click();
      await until(page, () => log.decisions.length > 0);
      assert.deepEqual(log.syncs, [
        {
          base_revision: 7,
          nodes: [
            { node_id: NODE_ID, base_updated_rev: 3, changes: { design: "A tighter design" } },
          ],
        },
      ]);
      const steps = log.order.slice(before);
      assert.ok(steps.indexOf("read") < steps.indexOf("sync"));
      assert.ok(steps.indexOf("sync") < steps.indexOf("decision:approve"));
      assert.equal(log.decisions[0].decision, "approve");
      assert.equal(log.decisions[0].start.node_rev, 4);
      assert.equal(log.decisions[0].pinned_sha256, "sha-1");
    });
});

test("a Sync refused only because the graph moved is sent once more from a new read", async () => {
  await withPage(WIDE, async (page, url) => {
    const state = {
      questions: [planQuestion()],
      graph: graphOf(),
      onSync: (body) => {
        if (body.base_revision === 7) {
          state.graph = graphOf(taskNode(), 9);
          return { status: 409, body: { detail: "moved" } };
        }
        state.graph = graphOf(taskNode({ updated_rev: 10 }), 10);
        return { body: { graph: state.graph } };
      },
      onDecision: () => ({ body: { outcome: "approved" } }),
    };
    const log = await serveTaskCards(page, state);
    await page.goto(url);
    const card = page.locator(CARD);
    await card.getByRole("button", { name: "Edit done when", exact: true }).click();
    await card.getByRole("textbox", { name: "Done when", exact: true }).fill("One\n\nTwo  ");
    await card.getByRole("button", { name: "Start", exact: true }).click();
    await until(page, () => log.decisions.length > 0);
    assert.deepEqual(
      log.syncs.map((sync) => sync.base_revision),
      [7, 9],
    );
    assert.deepEqual(log.syncs[1].nodes[0].changes, { completion_criteria: ["One", "Two"] });
    assert.equal(log.decisions[0].start.node_rev, 10);
  });
});

test("staged changes refuse Start before any Sync or tap", async () => {
  await withPage(WIDE, async (page, url) => {
    const state = {
      questions: [planQuestion()],
      graph: graphOf(),
      onSync: () => ({ body: { graph: state.graph } }),
      onDecision: () => ({ body: { outcome: "approved" } }),
    };
    const log = await serveTaskCards(page, state);
    await page.goto(url);
    const card = page.locator(CARD);
    await card.getByRole("button", { name: "Edit design", exact: true }).click();
    await card.getByRole("textbox", { name: "Design", exact: true }).fill("A tighter design");
    await page.evaluate(() => localStorage.setItem(window.stagedKey, "{}"));
    await card.getByRole("button", { name: "Start", exact: true }).click();
    await card.locator(".approval-error").waitFor();
    assert.deepEqual([log.syncs.length, log.decisions.length], [0, 0]);
    assert.equal(await card.getByRole("button", { name: "Start", exact: true }).isDisabled(), true);
    assert.equal(
      await card.getByRole("button", { name: "Run in this chat", exact: true }).isDisabled(),
      true,
    );
  });
});

test("a node that moved under a Design edit keeps the card pending and drops the edit", async () => {
  await withPage(WIDE, async (page, url) => {
    const state = {
      questions: [planQuestion()],
      graph: graphOf(),
      onSync: () => {
        state.graph = graphOf(taskNode({ updated_rev: 5, design: "The agent's newer design" }), 8);
        return { status: 409, body: { detail: "moved" } };
      },
      onDecision: () => ({ body: { outcome: "approved" } }),
    };
    const log = await serveTaskCards(page, state);
    await page.goto(url);
    const card = page.locator(CARD);
    await card.getByRole("button", { name: "Edit design", exact: true }).click();
    await card.getByRole("textbox", { name: "Design", exact: true }).fill("A tighter design");
    await card.getByRole("button", { name: "Start", exact: true }).click();
    await card.getByText("The agent's newer design").waitFor();
    assert.equal(log.syncs.length, 1);
    assert.equal(log.decisions.length, 0);
    assert.equal(await card.getByRole("textbox", { name: "Design", exact: true }).count(), 0);
    assert.equal(await card.getByText("A tighter design").count(), 0);
    assert.equal(await card.getByRole("button", { name: "Start", exact: true }).isEnabled(), true);
  });
});

test("Park folds the card into the pane, and Delete takes it out", async () => {
  await withPage(WIDE, async (page, url) => {
    const state = {
      questions: [planQuestion()],
      graph: graphOf(),
      onSync: () => ({ body: { graph: state.graph } }),
      onDecision: (body) => {
        if (body.decision === "park") {
          parkedCard(state);
          return { body: { outcome: "parked", pinned_sha256: "sha-2" } };
        }
        state.questions = [
          planQuestion(
            { state: "answered", answer: "declined" },
            { ...state.questions[0].card, result: { outcome: "declined" } },
          ),
        ];
        return { body: { outcome: "declined" } };
      },
    };
    const log = await serveTaskCards(page, state);
    await page.goto(url);
    const card = page.locator(CARD);
    await card.getByRole("button", { name: "Edit handoff", exact: true }).click();
    await card.getByRole("textbox", { name: "Handoff", exact: true }).fill("A shorter pilot");
    assert.equal((await paneButton(page).textContent()).trim(), "0");
    await recordFlights(page);
    await card.getByRole("button", { name: "Park for later", exact: true }).click();
    const flight = (await firstFlight(page)).map((frame) => frame.transform);
    assert.ok(flight.every((transform) => transform && transform !== "none"));
    await page.locator(`${CARD}.folded`).waitFor();
    await page.locator(".task-flight").waitFor({ state: "detached" });
    assert.equal(log.decisions[0].start.goal, "A shorter pilot");
    await page.waitForFunction(
      () =>
        document.querySelector('button[aria-label="Tasks and artifacts"]').textContent.trim() ===
        "1",
    );
    await paneButton(page).click();
    const pane = page.getByRole("complementary");
    const row = pane.getByRole("list", { name: "Parked" }).locator(".task-row");
    assert.equal(await row.count(), 1);

    await card.locator("button.approval-head").click();
    await card.getByRole("button", { name: "Start", exact: true }).waitFor();
    assert.equal(await card.locator("button.approval-head").getAttribute("aria-expanded"), "true");
    await motionDone(page);
    await card.locator("button.approval-head").click();
    await page.locator(`${CARD}.folded`).waitFor();
    await motionDone(page);
    await card.locator("button.approval-head").click();
    await card.getByRole("button", { name: "Start", exact: true }).waitFor();
    await motionDone(page);
    assert.equal(await card.locator(".plan-note").count(), 0);
    assert.equal(await card.getByRole("button", { name: "Save", exact: true }).count(), 0);
    assert.equal(
      await card.getByRole("button", { name: "Run in this chat", exact: true }).count(),
      1,
    );
    await shot(page, "pane-parked");
    await card.getByRole("button", { name: "Delete", exact: true }).click();
    await row.waitFor({ state: "detached" });
    assert.deepEqual(
      log.decisions.map((sent) => [sent.decision, sent.pinned_sha256]),
      [
        ["park", "sha-1"],
        ["decline", "sha-2"],
      ],
    );
    assert.equal((await paneButton(page).textContent()).trim(), "0");
    assert.equal(await page.locator(`${CARD} [role=textbox]`).count(), 0);
  });
});

test("a parked plan card and its pane row share one title, and Unpark reopens the card", async () => {
  await withPage(PHONE, async (page, url) => {
    const state = {
      questions: [planQuestion()],
      graph: graphOf(),
      onSync: () => ({ body: { graph: state.graph } }),
      onDecision: (body) => {
        if (body.decision === "park") {
          parkedCard(state);
          return { body: { outcome: "parked", pinned_sha256: "sha-2" } };
        }
        state.questions = [
          planQuestion(
            {},
            {
              ...state.questions[0].card,
              state: "pending",
              shelved_at: null,
              pinned_sha256: "sha-3",
            },
          ),
        ];
        return { body: { outcome: "unparked", pinned_sha256: "sha-3" } };
      },
    };
    const log = await serveTaskCards(page, state);
    await page.goto(url);
    const card = page.locator(CARD);
    await card.getByRole("button", { name: "Park for later", exact: true }).click();
    await page.locator(`${CARD}.folded`).waitFor();
    await motionDone(page);
    const heading = await card.locator(".approval-title strong").innerText();
    await paneButton(page).click();
    const row = page
      .getByRole("complementary")
      .getByRole("list", { name: "Parked" })
      .locator(".task-row strong");
    assert.equal(await row.innerText(), heading);
    await paneButton(page).click();
    await motionDone(page);

    await card.locator("button.approval-head").click();
    await card.getByRole("button", { name: "Unpark", exact: true }).click();
    await page.locator(`${CARD}[data-needs-you]:not(.parked)`).waitFor();
    await card.getByRole("button", { name: "Park for later", exact: true }).waitFor();
    assert.deepEqual(
      log.decisions.map((sent) => [sent.decision, sent.pinned_sha256]),
      [
        ["park", "sha-1"],
        ["unpark", "sha-2"],
      ],
    );
    await page.waitForFunction(
      () =>
        document.querySelector('button[aria-label="Tasks and artifacts"]').textContent.trim() ===
        "0",
    );
    await noSidewaysScroll(page);
  });
});

test("an agent revision drops the member's draft, notes who changed it, and moves the card", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const state = {
        questions: [planQuestion()],
        graph: graphOf(),
        onSync: () => ({ body: { graph: state.graph } }),
        onDecision: () => {
          state.questions = [
            planQuestion(
              {},
              {
                state: "parked",
                shelved_at: new Date().toISOString(),
                pinned_sha256: "sha-9",
                action: { ...state.questions[0].card.action, goal: "The agent's revised handoff" },
                revised_at: new Date(Date.now() - 2 * 3600_000).toISOString(),
                revised_by: { kind: "agent", name: "Alice" },
                revised_operation_id: "turn-2",
              },
            ),
          ];
          return { status: 409, body: { detail: { code: "plan_revised" } } };
        },
      };
      await serveTaskCards(page, state);
      await page.goto(url);
      const card = page.locator(CARD);
      await card.getByRole("button", { name: "Edit handoff", exact: true }).click();
      await card.getByRole("textbox", { name: "Handoff", exact: true }).fill("My own draft");
      await card.getByRole("button", { name: "Start", exact: true }).click();
      const moved = page.locator(`.agent-chat-view-line[data-task-id="turn-2"] ${CARD}`);
      await moved.waitFor();
      assert.equal(await page.locator(".card-reveal[data-reveal]").count(), 0);
      await moved.locator("button.approval-head").click();
      await moved.getByText("The agent's revised handoff").waitFor();
      assert.equal(await moved.getByText("My own draft").count(), 0);
      assert.match(await moved.locator(".plan-note").textContent(), /Alice/);
      assert.equal(await moved.locator(".plan-note time").count(), 1);
      assert.equal(
        await moved.getByRole("button", { name: "Start", exact: true }).isEnabled(),
        true,
      );
      await moved.locator(".plan-note").scrollIntoViewIfNeeded();
      await shot(page, "2-parked-agent-changed");
      await noSidewaysScroll(page);
    });
});

test("Run in this chat sends the card's fields and the card then links its turn", async () => {
  await withPage(WIDE, async (page, url) => {
    const asked = { operation_id: "later-15" };
    const state = {
      questions: [planQuestion(asked)],
      graph: graphOf(),
      onSync: () => ({ body: { graph: state.graph } }),
      onDecision: () => {
        state.questions = [
          planQuestion(
            { ...asked, state: "answered", answer: "run_here" },
            { state: "ran_here", result: { outcome: "run_here" }, run_here_operation_id: "turn-1" },
          ),
        ];
        return { body: { outcome: "run_here" } };
      },
    };
    const log = await serveTaskCards(page, state);
    await page.goto(`${url}?long`);
    const card = page.locator(CARD);
    await card.getByRole("button", { name: "Run in this chat", exact: true }).click();
    await card.getByRole("button", { name: "Open turn", exact: true }).click();
    assert.equal(log.decisions[0].decision, "run_here");
    assert.equal(log.decisions[0].start.node_rev, 3);
    await page.waitForFunction(() => {
      const box = document
        .querySelector('.agent-chat-view-line[data-task-id="turn-1"]')
        .getBoundingClientRect();
      return box.bottom > 0 && box.top < window.innerHeight;
    });
    assert.equal(await card.getByRole("button", { name: "Start", exact: true }).count(), 0);
  });
});

/** Samples a card's frame after every paint until `stop()`: its height, badge, and animations. */
async function recordCardMotion(page) {
  await page.evaluate((selector) => {
    const frame = document.querySelector(selector).closest(".task-card-frame");
    window.cardMotion = { frame, samples: [], running: true };
    const sample = () => {
      const card = frame.querySelector(".approval-card");
      window.cardMotion.samples.push({
        height: frame.getBoundingClientRect().height,
        badge: card?.querySelector(".question-state")?.textContent,
        animations: card?.getAnimations().length ?? 0,
        easing: frame
          .getAnimations()
          .some(
            (motion) => motion.transitionProperty === "height" && motion.playState === "running",
          ),
      });
      if (window.cardMotion.running) requestAnimationFrame(() => setTimeout(sample));
    };
    requestAnimationFrame(() => setTimeout(sample));
  }, CARD);
  return async () =>
    page.evaluate((selector) => {
      window.cardMotion.running = false;
      const frame = document.querySelector(selector).closest(".task-card-frame");
      return {
        ...window.cardMotion,
        frame: undefined,
        sameFrame: window.cardMotion.frame === frame,
      };
    }, CARD);
}

test("Start keeps one card that shows it is busy, then eases into its run", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const run = dockRun("episode/one");
      const state = {
        questions: [planQuestion()],
        graph: graphOf(),
        episodes: [],
        onDecision: () => {
          state.questions = [started()];
          state.episodes = [run];
          return { body: { outcome: "approved", result: { episode_id: "episode/one" } } };
        },
      };
      await serveTaskCards(page, state);
      let answer;
      const answered = new Promise((resolve) => (answer = resolve));
      await page.route("**/api/approval-cards/*", async (route) => {
        await answered;
        await route.fallback();
      });
      await page.goto(url);
      const card = page.locator(CARD);
      const start = card.getByRole("button", { name: "Start", exact: true });
      await start.waitFor();
      await page.waitForTimeout(300);
      const stop = await recordCardMotion(page);
      await start.click();
      await page.waitForFunction((selector) => {
        const button = [...document.querySelectorAll(`${selector} .approval-actions button`)];
        return button.find((item) => item.textContent === "Start")?.getAttribute("aria-busy");
      }, CARD);
      assert.equal(await start.isDisabled(), true);
      await shot(page, "start-busy");
      answer();
      await page.waitForFunction(
        (selector) => document.querySelector(selector)?.dataset.tone === "running",
        CARD,
      );
      await page.waitForTimeout(500);
      const motion = await stop();
      assert.equal(motion.sameFrame, true);
      const badges = motion.samples
        .map((sample) => sample.badge)
        .filter((badge, index, all) => badge !== all[index - 1]);
      assert.deepEqual(badges, ["Needs you", run.episode.presentation.state_line]);
      assert.ok(motion.samples.every((sample) => sample.animations === 0));
      const heights = motion.samples.map((sample) => sample.height);
      const drop = heights[0] - heights.at(-1);
      const swapped = motion.samples.findIndex((sample) => sample.badge !== "Needs you");
      assert.ok(drop > 100, `the card shrank only ${drop}px`);
      assert.ok(
        heights[swapped] > heights.at(-1) + 1,
        `the run painted at its own height first: ${heights.join(", ")}`,
      );
      assert.ok(motion.samples.some((sample) => sample.easing));
      assert.ok(
        heights.slice(1).every((height, index) => height <= heights[index] + 1),
        `the card grew back: ${heights.join(", ")}`,
      );
      await noSidewaysScroll(page);
    });
});

test("a long handoff folds to six lines, and its editor grows to a bound then scrolls", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const goal = Array.from({ length: 40 }, (_, index) => `Step ${index + 1} of the handoff`);
      const state = {
        questions: [
          planQuestion({}, { action: { ...planQuestion().card.action, goal: goal.join("\n") } }),
        ],
        graph: graphOf(),
        onSync: () => ({ body: { graph: state.graph } }),
        onDecision: () => ({ body: { outcome: "approved" } }),
      };
      await serveTaskCards(page, state);
      await page.goto(url);
      const card = page.locator(CARD);
      const text = card.locator(".plan-handoff");
      const more = card.locator(".plan-more");
      await more.waitFor();
      const lines = (locator) =>
        locator.evaluate((element) =>
          Math.round(element.clientHeight / parseFloat(getComputedStyle(element).lineHeight)),
        );
      assert.equal(await lines(text), 6);
      await more.click();
      assert.equal(await lines(text), 40);
      await more.click();
      assert.equal(await lines(text), 6);
      await card.getByRole("button", { name: "Edit handoff", exact: true }).click();
      const editor = card.getByRole("textbox", { name: "Handoff", exact: true });
      const shown = await lines(editor);
      assert.ok(shown >= 15 && shown <= 17, `The editor shows about 16 lines, got ${shown}`);
      assert.ok(await editor.evaluate((element) => element.scrollHeight > element.clientHeight));
      await editor.fill("Short");
      assert.ok((await lines(editor)) <= 3);
      await noSidewaysScroll(page);
    });
});

test("the pane button shows with nothing to list, and the empty pane is only its header", async () => {
  await withPage(WIDE, async (page, url) => {
    await serveTaskCards(page, { questions: [], graph: graphOf() });
    await page.goto(url);
    await paneButton(page).waitFor();
    assert.equal((await paneButton(page).textContent()).trim(), "0");
    await paneButton(page).click();
    const pane = page.getByRole("complementary");
    await pane.waitFor();
    assert.equal(await pane.locator(".agent-pane-section").count(), 0);
    assert.equal(await page.locator(".dock-runs").count(), 0);
  });
});

const started = (episodeId = "episode/one") =>
  planQuestion(
    { state: "answered", answer: "approved" },
    {
      state: "running",
      result: { outcome: "approved" },
      started_episode_id: episodeId,
      current_episode_id: episodeId,
    },
  );

const fullPane = () => ({
  questions: [
    started(),
    planQuestion(
      { question_id: "q2", operation_id: "turn-2" },
      { state: "parked", shelved_at: new Date().toISOString(), pinned_sha256: "sha-p" },
    ),
  ],
  episodes: [
    dockRun("episode/one"),
    dockRun(
      "episode/node",
      {
        phase: "needs_you",
        title: "Thinking-only steering baseline with a very long Experiment title",
        label: "Needs action",
        state_line: "Needs action · turn 6 of 30",
        tone: "actionable",
        needs_you: true,
        recommendation: "continue",
        actions: [
          {
            kind: "continue",
            episode_id: "episode/node",
            operation_id: null,
            report_episode_id: null,
            node_id: null,
          },
        ],
      },
      { run: { source: "node" } },
    ),
    dockRun("episode/done", endedPresentation("Draft-side adaptation follow-up"), {
      episode: { ended_at: new Date(Date.now() - 3600_000).toISOString(), status: "completed" },
    }),
  ],
  artifacts: [
    artifact("report", "Thinking-only steering report", "text/html", "html"),
    artifact("plot", "acceptance-by-arm.png", "image/png", "image"),
  ],
  graph: graphOf(),
  onSync: () => ({ body: {} }),
  onDecision: () => ({ body: { outcome: "declined" } }),
});

test("a started card shows its live run and then its outcome, through a reload, as the pane does", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const state = fullPane();
      await serveTaskCards(page, state);
      await page.goto(url);
      const card = page.locator(CARD);
      const badge = card.locator(".question-state");
      await badge.waitFor();
      await page.waitForFunction(
        (selector) => document.querySelector(selector).dataset.tone === "running",
        CARD,
      );
      const live = state.episodes[0].episode.presentation;
      assert.equal(await badge.textContent(), live.state_line);
      assert.equal(await badge.isVisible(), true);
      assert.equal(await card.getByRole("button", { name: "Start", exact: true }).count(), 0);
      assert.equal(
        await card.getByRole("link", { name: "Open agent", exact: true }).getAttribute("href"),
        state.episodes[0].link,
      );
      await shot(page, "6-running");
      await noSidewaysScroll(page);
      await card.getByRole("button", { name: "Show handoff" }).click();
      await card.getByText(state.questions[0].card.action.goal).waitFor();
      await paneButton(page).click();
      const pane = page.getByRole("complementary");
      const row = pane.getByRole("list", { name: "Running" }).locator(".task-row").first();
      assert.equal(await row.locator(".task-state").textContent(), live.label);
      assert.equal(await row.locator(".task-state").getAttribute("data-tone"), live.tone);

      state.questions[0] = started("episode/done");
      state.episodes = [state.episodes[2]];
      await page.reload();
      await page.waitForFunction(
        (selector) => document.querySelector(selector)?.dataset.tone === "completed",
        CARD,
      );
      assert.equal(
        await card.locator(".question-state").textContent(),
        state.episodes[0].episode.presentation.state_line,
      );
      assert.equal(await card.getByRole("button", { name: "Open report", exact: true }).count(), 1);
      assert.equal(await card.getByRole("link", { name: "Open agent", exact: true }).count(), 0);
      await shot(page, "7-ended");
      await noSidewaysScroll(page);
    });
});

test("an unsaved report warms its card and pane row until Save to Artifacts", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const state = fullPane();
      state.questions = [started("episode/done")];
      state.episodes = [state.episodes[2]];
      const report = {
        ...state.artifacts[0],
        supplier: "episode_ending",
        can_keep: true,
      };
      state.artifacts = [report, state.artifacts[1]];
      const keeps = [];
      await serveTaskCards(page, state);
      await page.route("**/api/projects/p/episodes/*/artifacts", (route) =>
        route.fulfill({ json: [report] }),
      );
      await page.route("**/api/projects/p/artifacts/report/keep", (route) => {
        keeps.push(route.request().method());
        report.can_keep = false;
        return route.fulfill({ json: {} });
      });
      await page.goto(url);
      const card = page.locator(CARD);
      await page.locator(`${CARD}.report-unsaved`).waitFor();
      await noSidewaysScroll(page);
      await paneButton(page).click();
      const pane = page.getByRole("complementary");
      const row = pane.locator(".artifact-report-card");
      await row.getByRole("button", { name: "Save to Artifacts" }).waitFor();
      await noSidewaysScroll(page);
      await shot(page, "11-unsaved-report");

      if (viewport === WIDE) await card.getByRole("button", { name: "Save to Artifacts" }).click();
      else await row.getByRole("button", { name: "Save to Artifacts" }).click();
      await (
        viewport === WIDE
          ? page.locator(`${CARD}:not(.report-unsaved)`)
          : pane.locator("li.artifact-entry", { hasText: report.name })
      ).waitFor();
      await page.reload();
      await card.waitFor();
      await paneButton(page).click();
      await pane.locator("li.artifact-entry", { hasText: report.name }).waitFor();
      assert.equal(await page.locator(".report-unsaved").count(), 0);
      assert.equal(await page.getByRole("button", { name: "Save to Artifacts" }).count(), 0);
      assert.deepEqual(keeps, ["POST"]);
    });
});

test("a started card's first paint is its run, and the chat stays at its bottom while runs load", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const state = fullPane();
      state.questions = [started()];
      await serveTaskCards(page, state);
      let releaseCards;
      const cardsHeld = new Promise((resolve) => (releaseCards = resolve));
      await page.route("**/api/projects/p/chats/chat/cards", async (route) => {
        await cardsHeld;
        await route.fallback();
      });
      await page.addInitScript((selector) => {
        window.cardBadges = [];
        new MutationObserver(() => {
          const badge = document.querySelector(`${selector} .question-state`)?.textContent;
          if (badge && window.cardBadges.at(-1) !== badge) window.cardBadges.push(badge);
        }).observe(document, { subtree: true, childList: true, characterData: true });
      }, CARD);
      await page.goto(`${url}?long`);
      const lines = page.locator(".agent-chat-view-lines");
      await page.locator('.agent-chat-view-line[data-task-id="later-15"]').first().waitFor();
      await page.waitForTimeout(200);
      releaseCards();
      await page.locator(CARD).waitFor();
      await page.waitForTimeout(200);
      assert.deepEqual(await page.evaluate(() => window.cardBadges), [
        state.episodes[0].episode.presentation.state_line,
      ]);
      const gap = await lines.evaluate(
        (element) => element.scrollHeight - element.clientHeight - element.scrollTop,
      );
      assert.ok(gap < 2, `the chat left its bottom by ${gap}px`);
    });
});

test("a started card waits through a failed run list read and paints its run after the retry", async () => {
  await withPage(WIDE, async (page, url) => {
    const state = fullPane();
    state.questions = [started()];
    await serveTaskCards(page, state);
    let reads = 0;
    await page.route("**/api/projects/p/chats/chat/cards", (route) =>
      ++reads === 1 ? route.fulfill({ status: 500, json: { detail: "down" } }) : route.fallback(),
    );
    await page.addInitScript((selector) => {
      window.cardBadges = [];
      new MutationObserver(() => {
        const badge = document.querySelector(`${selector} .question-state`)?.textContent;
        if (badge && window.cardBadges.at(-1) !== badge) window.cardBadges.push(badge);
      }).observe(document, { subtree: true, childList: true, characterData: true });
    }, CARD);
    await page.goto(url);
    await page.locator(CARD).waitFor();
    assert.ok(reads >= 2);
    assert.deepEqual(await page.evaluate(() => window.cardBadges), [
      state.episodes[0].episode.presentation.state_line,
    ]);
  });
});

test("the pane lists four sections that fold and stay folded, at phone width too", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const state = fullPane();
      const log = await serveTaskCards(page, state);
      await page.goto(`${url}?long`);
      await page.waitForFunction(
        () =>
          document.querySelector('button[aria-label="Tasks and artifacts"]')?.textContent.trim() ===
          "5",
      );
      await paneButton(page).click();
      const pane = page.getByRole("complementary");
      await pane.waitFor();
      assert.deepEqual(
        await pane
          .locator(".agent-pane-fold")
          .evaluateAll((folds) => folds.map((fold) => fold.getAttribute("aria-label"))),
        ["Running", "Parked", "Ended", "Artifacts"],
      );
      assert.deepEqual(
        await Promise.all(
          ["Running", "Parked", "Ended", "Artifacts"].map((name) =>
            pane.getByRole("list", { name }).locator(":scope > li").count(),
          ),
        ),
        [2, 1, 1, 2],
      );
      assert.equal(await page.locator(".dock-runs").count(), 0);
      assert.equal(
        await page.locator(".agent-chat-view-lines .experiment-continue-button").count(),
        1,
      );
      assert.equal(await pane.getByRole("button", { name: /^Copy (link|reference)$/ }).count(), 2);
      assert.equal(await pane.getByRole("link", { name: /^Download / }).count(), 2);
      const box = await pane.boundingBox();
      if (viewport === PHONE) assert.deepEqual([box.x, box.width], [0, 390]);
      else assert.ok(box.x > 900 && box.x + box.width === 1440);
      await noSidewaysScroll(page);
      assert.deepEqual(
        await pane.evaluate((element) =>
          [...element.querySelectorAll("*")]
            .filter(
              (child) =>
                child.getBoundingClientRect().right > element.getBoundingClientRect().right + 1,
            )
            .map((child) => child.className),
        ),
        [],
      );
      await shot(page, "8-pane-sections");

      const running = pane.getByRole("list", { name: "Running" });
      await running
        .locator(".task-row")
        .first()
        .getByRole("button", { name: /actions$/ })
        .click();
      await page.getByRole("menuitem", { name: "Open agent" }).waitFor();
      await shot(page, "10-pane-menu");
      await page.getByRole("menuitem", { name: "Stop" }).click();
      await running.locator(".task-row-error").waitFor();
      assert.equal(log.stops.length, 1);
      assert.ok(log.stops[0].endsWith("/episodes/episode/one/stop"));

      await pane.getByRole("button", { name: "Ended", exact: true }).click();
      assert.equal(await pane.getByRole("list", { name: "Ended" }).count(), 0);
      assert.equal(
        (
          await pane
            .getByRole("button", { name: "Ended", exact: true })
            .locator(".agent-pane-count")
            .textContent()
        ).trim(),
        "1",
      );
      await page.reload();
      await paneButton(page).click();
      await pane.getByRole("list", { name: "Running" }).waitFor();
      assert.equal(await pane.getByRole("list", { name: "Ended" }).count(), 0);
      assert.equal(
        await pane
          .getByRole("button", { name: "Ended", exact: true })
          .getAttribute("aria-expanded"),
        "false",
      );
    });
});

test("a pane row scrolls the chat to its card, and a node-started run opens in place", async () => {
  await withPage(WIDE, async (page, url) => {
    const state = fullPane();
    await serveTaskCards(page, state);
    await page.goto(`${url}?long`);
    await page.locator(CARD).waitFor();
    const lines = page.locator(".agent-chat-view-lines");
    await lines.evaluate((element) => (element.scrollTop = element.scrollHeight));
    const hash = await page.evaluate(() => location.hash);
    const inView = () =>
      page.evaluate((selector) => {
        const box = document.querySelector(selector).getBoundingClientRect();
        return box.bottom > 0 && box.top < window.innerHeight;
      }, CARD);
    assert.equal(await inView(), false);
    await paneButton(page).click();
    const pane = page.getByRole("complementary");
    const rows = pane.getByRole("list", { name: "Running" }).locator(".task-row");
    await rows.first().locator(".task-row-main").click();
    await page.waitForFunction((selector) => {
      const box = document.querySelector(selector).getBoundingClientRect();
      return box.top >= 0 && box.bottom <= window.innerHeight;
    }, CARD);
    assert.equal(await rows.first().locator(".approval-card").count(), 0);

    await rows.nth(1).locator(".task-row-main").click();
    const opened = rows.nth(1).locator(".approval-card");
    await opened.waitFor();
    assert.equal(
      await opened.getByRole("link", { name: "Open agent", exact: true }).getAttribute("href"),
      state.episodes[1].link,
    );
    await shot(page, "pane-node-run-open");
    await rows.nth(1).locator(".task-row-main").click();
    await opened.waitFor({ state: "detached" });
    assert.equal(await page.evaluate(() => location.hash), hash);
    await pane.waitFor();
  });
});

test("reduced motion parks with a fade and no flight", async () => {
  await withPage(
    PHONE,
    async (page, url) => {
      const state = {
        questions: [planQuestion()],
        graph: graphOf(),
        onSync: () => ({ body: { graph: state.graph } }),
        onDecision: () => {
          parkedCard(state);
          return { body: { outcome: "parked", pinned_sha256: "sha-2" } };
        },
      };
      await serveTaskCards(page, state);
      await page.goto(url);
      const card = page.locator(CARD);
      await recordFlights(page);
      await card.getByRole("button", { name: "Park for later", exact: true }).click();
      const frames = await firstFlight(page);
      assert.ok(frames.every((frame) => !frame.transform || frame.transform === "none"));
      assert.notEqual(frames[0].opacity, frames.at(-1).opacity);
      await page.locator(`${CARD}.folded`).waitFor();
      await noSidewaysScroll(page);
    },
    { reducedMotion: "reduce" },
  );
});

test("the node chip opens the node in place, else in a new tab, and the chat stays", async () => {
  await withPage(WIDE, async (page, url) => {
    const state = { questions: [planQuestion()], graph: graphOf() };
    await serveTaskCards(page, state);
    await page.goto(`${url}?open`);
    const chip = page.locator(`${CARD} .entity-chip`, { hasText: NODE_ID });
    await chip.waitFor();
    assert.equal(await page.locator(".card-reveal[data-reveal]").count(), 0);
    await chip.click();
    assert.deepEqual(await page.evaluate(() => window.openedNodes), [NODE_ID]);
    assert.equal(await page.evaluate(() => location.hash), "");

    await page.goto(url);
    await chip.waitFor();
    const before = page.url();
    const [popup] = await Promise.all([page.waitForEvent("popup"), chip.click()]);
    assert.ok(popup.url().includes(`#/projects/p/targets/main/node/`));
    await popup.close();
    assert.equal(page.url(), before);
    assert.equal(await page.locator(CARD).count(), 1);
  });
});

/** Records each `data-reveal` change on the reveal that holds the card. */
const recordReveals = (page) =>
  page.addInitScript((selector) => {
    window.reveals = [];
    new MutationObserver((records) => {
      for (const record of records)
        if (record.target.querySelector?.(selector))
          window.reveals.push(record.target.dataset.reveal ?? "done");
    }).observe(document, { subtree: true, attributes: true, attributeFilter: ["data-reveal"] });
  }, CARD);

/**
 * Samples how far `measure` has moved from its first value each time the
 * transcript lays out, after the chat's own resize handling for that layout.
 */
const sampleDrift = (page, measure) =>
  page.evaluate((source) => {
    const read = new Function(`return (${source})()`);
    const start = read();
    window.drift = [];
    const root = document.querySelector(".agent-chat-view-lines");
    const observer = new ResizeObserver(() => window.drift.push(Math.abs(read() - start)));
    for (const element of [root, ...root.children]) observer.observe(element);
    window.stopSampling = () => {
      observer.disconnect();
      window.drift.push(Math.abs(read() - start));
    };
  }, measure.toString());

const maxDrift = async (page) => {
  await page.evaluate(() => window.stopSampling());
  const drift = await page.evaluate(() => window.drift);
  assert.ok(drift.length > 2);
  return Math.max(...drift);
};

test("a card that arrives mid-turn opens out once while the chat keeps its bottom", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const state = { questions: [], graph: graphOf() };
      await serveTaskCards(page, state);
      await recordReveals(page);
      await page.goto(url);
      await page.locator('.agent-chat-view-line[data-task-id="turn-2"]').first().waitFor();
      await page.waitForTimeout(300);
      await sampleDrift(page, () => {
        const root = document.querySelector(".agent-chat-view-lines");
        return root.scrollHeight - root.clientHeight - root.scrollTop;
      });
      state.questions = [planQuestion()];
      await page.evaluate(() => window.refreshAll());
      await page.locator(`.card-reveal:not([data-reveal]) ${CARD}`).waitFor();
      await motionDone(page);
      assert.deepEqual(await page.evaluate(() => window.reveals), ["in", "done"]);
      const drift = await maxDrift(page);
      assert.ok(drift < 2, `the chat left its bottom by ${drift}px`);
    });
});

test("a card that arrives above the reader appears without moving their place", async () => {
  await withPage(WIDE, async (page, url) => {
    const state = { questions: [], graph: graphOf() };
    await serveTaskCards(page, state);
    await recordReveals(page);
    await page.goto(`${url}?long`);
    const lines = page.locator(".agent-chat-view-lines");
    await page.locator('.agent-chat-view-line[data-task-id="later-8"]').first().waitFor();
    await page.waitForTimeout(300);
    await lines.evaluate((element) => {
      const line = element.querySelector('.agent-chat-view-line[data-task-id="later-8"]');
      element.scrollTop += line.getBoundingClientRect().top - element.getBoundingClientRect().top;
    });
    await page.waitForTimeout(100);
    await sampleDrift(page, () => {
      const root = document.querySelector(".agent-chat-view-lines");
      const line = root.querySelector('.agent-chat-view-line[data-task-id="later-8"]');
      return line.getBoundingClientRect().top - root.getBoundingClientRect().top;
    });
    state.questions = [planQuestion()];
    await page.evaluate(() => window.refreshAll());
    await page.locator(`.card-reveal:not([data-reveal]) ${CARD}`).waitFor({ state: "attached" });
    await motionDone(page);
    assert.deepEqual(await page.evaluate(() => window.reveals), ["done"]);
    const drift = await maxDrift(page);
    assert.ok(drift < 2, `the reader's line moved by ${drift}px`);
  });
});

test("a plan for a node that already ran links that run under its chip, and a fresh node shows no line", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const prior = dockRun("episode/prior", {
        phase: "ended",
        label: "Stopped",
        tone: "stopped",
        section: "ended",
      }).episode;
      const state = {
        questions: [planQuestion()],
        graph: graphOf(),
        experimentControl: { [NODE_ID]: { episode: { ...prior, ended_at: prior.created_at } } },
      };
      await serveTaskCards(page, state);
      await page.goto(url);
      const card = page.locator(CARD);
      const link = card.locator(".approval-sub a");
      await link.waitFor();
      assert.equal(
        await link.getAttribute("href"),
        "#/projects/p/targets/main/episode/episode%2Fprior",
      );
      await shot(page, "plan-prior-run");
      await noSidewaysScroll(page);

      state.experimentControl = {};
      await page.reload();
      await card.getByRole("button", { name: "Start", exact: true }).waitFor();
      assert.equal(await card.locator(".approval-sub").count(), 0);
    });
});

const needsYou = (id) =>
  dockRun(id, {
    phase: "needs_you",
    label: "Needs action",
    state_line: "Needs action · turn 2 of 30",
    tone: "actionable",
    needs_you: true,
    recommendation: "review",
    actions: [
      { kind: "stop", episode_id: id, operation_id: null, report_episode_id: null, node_id: null },
    ],
  });

const childAsking = () => {
  const run = needsYou("episode/child");
  run.questions = [
    {
      ...planQuestion({
        question_id: "cq",
        owner_kind: "episode",
        owner_id: "episode/child",
        operation_id: "op-child",
        question: "Which arm runs first?",
      }),
      card: null,
      project_id: "p",
      project_name: "Steering",
      source_label: null,
    },
  ];
  return run;
};

/** Holds each write to `pattern` until the test answers it. */
async function holdWrites(page, pattern) {
  const held = [];
  await page.route(pattern, (route) => {
    held.push(route);
  });
  return held;
}

const answerHeld = async (page, held, response) => {
  await until(page, () => held.length === 1);
  await held.shift().fulfill(response);
};

const REFUSED = { status: 409, json: { detail: "refused" } };

/** What a tap on a run's card changes: the card, the run's card, and its pane row. */
const runProbe = (question) => {
  const lines = document.querySelector(".agent-chat-view-lines");
  const row = document.querySelector(".agent-pane .task-row .task-state");
  return {
    question: Boolean(lines.querySelector(`.question-card[data-question-id="${question}"]`)),
    run: Boolean(lines.querySelector(".episode-run-card")),
    tone: row?.dataset.tone ?? null,
    label: row?.textContent ?? null,
  };
};

const paneTone = (page) =>
  page.locator(".agent-pane .task-row .task-state").getAttribute("data-tone");

const openPaneBeside = async (page, viewport) => {
  if (viewport !== WIDE) return;
  await paneButton(page).click();
  await page.locator(".agent-pane .task-row .task-state").waitFor();
};

test("answering a child's last question shows it running at the tap, and a refusal brings both back", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const state = { ...fullPane(), questions: [], episodes: [childAsking()] };
      await serveTaskCards(page, state);
      const held = await holdWrites(page, "**/api/projects/p/questions/cq/answer");
      await page.goto(url);
      const lines = page.locator(".agent-chat-view-lines");
      const question = lines.locator('.question-card[data-question-id="cq"]');
      await question.waitFor();
      await lines.locator(".episode-run-card").waitFor();
      await question.getByRole("textbox", { name: "Question answer" }).fill("Arm B");
      await question.getByRole("button", { name: "Answer", exact: true }).click();
      await question.waitFor({ state: "detached", timeout: 1000 });
      assert.equal(await lines.locator(".episode-run-card").count(), 0);
      await paneButton(page).click();
      assert.equal(await paneTone(page), "running");

      await answerHeld(page, held, REFUSED);
      await page.locator('.agent-pane .task-row .task-state[data-tone="actionable"]').waitFor();
      await question.getByRole("alert").waitFor({ state: "attached" });
      assert.equal(await question.getByRole("textbox").inputValue(), "Arm B");
      assert.equal(await lines.locator(".episode-run-card").count(), 1);
      await noSidewaysScroll(page);

      await page.reload();
      await question.waitFor();
      await openPaneBeside(page, viewport);
      await question.getByRole("textbox", { name: "Question answer" }).fill("Arm B");
      await sampleFrames(page, runProbe, "cq");
      await question.getByRole("button", { name: "Answer", exact: true }).click();
      state.episodes = [dockRun("episode/child", { state_line: "Running · turn 2 of 30" })];
      await answerHeld(page, held, { json: {} });
      await page.waitForTimeout(800);
      await assertPaintedAtTap(
        page,
        (shown) =>
          !shown.question &&
          !shown.run &&
          (viewport !== WIDE || (shown.tone === "running" && shown.label === "Running")),
      );
    });
});

test("Stop on a run card moves it at the tap, and a refusal brings the card back with its error", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const state = { ...fullPane(), questions: [], episodes: [needsYou("episode/held")] };
      await serveTaskCards(page, state);
      const held = await holdWrites(page, "**/api/projects/p/episodes/*/stop");
      await page.goto(url);
      const lines = page.locator(".agent-chat-view-lines");
      const runCard = lines.locator(".episode-run-card");
      await runCard.locator(".campaign-stop").click();
      await runCard.waitFor({ state: "detached", timeout: 1000 });
      await paneButton(page).click();
      assert.equal(await paneTone(page), "stopping");

      await answerHeld(page, held, REFUSED);
      await page.locator('.agent-pane .task-row .task-state[data-tone="actionable"]').waitFor();
      await runCard.getByRole("alert").waitFor({ state: "attached" });
      await noSidewaysScroll(page);

      await page.reload();
      await runCard.waitFor();
      await openPaneBeside(page, viewport);
      await sampleFrames(page, runProbe, "");
      await runCard.locator(".campaign-stop").click();
      const stopping = needsYou("episode/held");
      stopping.episode.presentation = {
        ...stopping.episode.presentation,
        phase: "running",
        needs_you: false,
        tone: "stopping",
        label: "Stopping gracefully",
        state_line: "Stopping gracefully · turn 2 of 30",
        recommendation: "wait",
        actions: [],
      };
      state.episodes = [stopping];
      await answerHeld(page, held, { json: stopping.episode });
      await page.waitForTimeout(800);
      await assertPaintedAtTap(
        page,
        (shown) =>
          !shown.run &&
          (viewport !== WIDE ||
            (shown.tone === "stopping" && shown.label === "Stopping gracefully")),
      );
    });
});

test("a run paused at its limit archives from its card, and a refusal brings the card back", async () => {
  const atLimit = () => {
    const run = needsYou("episode/limit");
    Object.assign(run.episode.presentation, {
      label: "Paused at invocation limit",
      state_line: "Paused at invocation limit · 12 turns",
      actions: [
        { kind: "continue", episode_id: "episode/limit", operation_id: null },
        { kind: "open_report", report_episode_id: "episode/limit", operation_id: null },
      ],
    });
    return run;
  };
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const state = { ...fullPane(), questions: [], episodes: [atLimit()] };
      await serveTaskCards(page, state);
      const held = await holdWrites(page, "**/api/projects/p/episodes/*/archive");
      await page.goto(url);
      const runCard = page.locator(".agent-chat-view-lines .episode-run-card");
      const archive = runCard.getByRole("button", { name: "Archive", exact: true });
      await archive.waitFor();
      await noSidewaysScroll(page);
      const shots = process.env.RCP_AGENT_SHOTS;
      if (shots) await runCard.screenshot({ path: `${shots}/limit-card-${viewport.width}.png` });

      await archive.click();
      await runCard.waitFor({ state: "detached", timeout: 1000 });
      await answerHeld(page, held, REFUSED);
      await runCard.getByRole("alert").waitFor({ state: "attached" });

      await archive.click();
      await until(page, () => held.length === 1);
      assert.deepEqual(held[0].request().postDataJSON(), { archived: true });
      const archived = atLimit();
      archived.episode.archived = true;
      Object.assign(archived.episode.presentation, { phase: "ended", needs_you: false });
      state.episodes = [archived];
      await answerHeld(page, held, { json: archived.episode });
      await page.waitForTimeout(800);
      assert.equal(await runCard.count(), 0);
    });
});

test("a started card's run asking one question counts once, and a run needing action alone counts its run card", async () => {
  await withPage(PHONE, async (page, url) => {
    const state = {
      ...fullPane(),
      questions: [started("episode/child")],
      episodes: [childAsking()],
    };
    await serveTaskCards(page, state);
    await page.goto(url);
    const lines = page.locator(".agent-chat-view-lines");
    await lines.locator('.question-card[data-question-id="cq"]').waitFor();
    await lines.locator(".episode-run-card").waitFor();
    const counted = () =>
      lines
        .locator("[data-needs-you]")
        .evaluateAll((cards) => cards.map((card) => card.dataset.questionId ?? card.className));
    assert.deepEqual(await counted(), ["cq"]);
    await page.waitForFunction(
      () => document.querySelector(".open-cards-pill button")?.textContent === "1",
    );

    state.episodes = [needsYou("episode/child")];
    await page.reload();
    await lines.locator(".episode-run-card").waitFor();
    assert.deepEqual(await counted(), ["approval-card open episode-run-card"]);
    await noSidewaysScroll(page);
  });
});

test("a run that needs its member shows its card in its own pane", async () => {
  for (const viewport of [WIDE, PHONE])
    await withPage(viewport, async (page, url) => {
      const state = { questions: [], graph: graphOf(), episodes: [], run: null };
      state.run = {
        ...needsYou("episode/own").episode,
        started_by: { chat_id: null, operation_id: null, graph_target: null },
      };
      await serveTaskCards(page, state);
      await page.goto(url);
      await page.locator(".agent-chat-view-lines .episode-run-card").waitFor();
      await noSidewaysScroll(page);
    });
});
