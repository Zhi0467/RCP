import assert from "node:assert/strict";
import {
  experimentRunDisplay,
  withEpisodeAnswers,
  withExperimentControlAnswers,
  withTaskAnswers,
  withTurnAnswers,
} from "./taskAnswers.mjs";
import { after, test } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const server = await createServer({
  root: new URL("..", import.meta.url).pathname,
  configFile: false,
  logLevel: "silent",
  server: { middlewareMode: true, hmr: false },
  optimizeDeps: { noDiscovery: true },
});
const { ResourceRuntime, runtime } = await server.ssrLoadModule(
  "/tests/fixtures/resourceRuntime.ts",
);
after(() => runtime.scheduler.stop());
// Components that read backend data need the shared refresh runtime.
const renderMarkup = (element) =>
  renderToStaticMarkup(React.createElement(ResourceRuntime, null, element));
const { ExperimentRunDetail } = await server.ssrLoadModule(
  "/src/experiments/ExperimentRunDetail.tsx",
);
const { buildExperimentRun, experimentWatcherDisplayItems } = await server.ssrLoadModule(
  "/src/experiments/runProjection.ts",
);
const { ExecutionView } = await server.ssrLoadModule("/src/graph/GraphViews.tsx");

after(() => server.close());

function node(fields = {}) {
  return {
    id: "experiment/detail",
    type: "experiment",
    title: "Detailed bounded experiment",
    extension_fields: {},
    standing: "asserted",
    created_rev: 1,
    updated_rev: 1,
    source_refs: [],
    status: "running",
    objective: "Measure future plasticity.",
    current_summary: "The detached evaluation is still running.",
    next_action: "Inspect the held-out evaluation.",
    invocation_ceiling: 3,
    completion_criteria: ["All held-out evaluations have mechanically exited."],
    attempts: [
      {
        id: "attempt-1",
        sequence: 1,
        purpose: "Run the held-out evaluation",
        attempt_kind: "external_run",
        decision_bundle: [],
        status: "running",
        outcome: null,
        failure_reason: null,
        job_refs: ["slurm-48192"],
      },
    ],
    ...fields,
  };
}

function operational(fields = {}) {
  return withTurnAnswers({
    task_active: false,
    detached_work_active: false,
    watcher_degraded: false,
    watcher_completion_pending: false,
    episode_exited: false,
    episode_live: false,
    stop_requested: false,
    stop_settled: false,
    chat_id: "chat-1",
    current_operation_id: null,
    current_status: null,
    current_phase: null,
    current_status_message: null,
    current_last_activity_at: "2026-08-06T04:00:00Z",
    current_invocation: 3,
    session: {
      provider: "codex",
      model: "gpt-5.6",
      reasoning: "high",
      run_on: "cluster",
      run_truth_scope: ["repo-a", "repo-b"],
      native_session_bound: true,
      diagnostic: null,
    },
    ...fields,
  });
}

function control(fields = {}, operationalFields = {}) {
  return withExperimentControlAnswers({
    ready: true,
    reasons: [],
    graph_reasons: [],
    invocations_used: 3,
    invocation_ceiling: 3,
    invocations_remaining: 0,
    episode_id: "episode-1",
    episode: null,
    paused: true,
    active: false,
    governing_decisions: [
      { decision_id: "decision/resources", decision_revision: 7, selected_option: "4xA100" },
    ],
    decision_drift: [
      {
        decision_id: "decision/data",
        pinned_option: "v1",
        pinned_revision: 4,
        current_option: "v2",
        current_status: "decided",
        proposed: false,
      },
    ],
    operational: operational(operationalFields),
    ...fields,
  });
}

function watcher(fields = {}) {
  return {
    watcher_id: "watcher-1",
    project_id: "project",
    origin_operation_id: "origin-turn",
    origin_task_kind: "node_chat",
    chat_id: "chat-1",
    node_id: "experiment/detail",
    machine_id: "cluster",
    check_command:
      "ids=$(squeue -h -o '%A') || exit 2; grep -Fxq 48192 <<<\"$ids\"; case $? in 0) exit 1;; 1) exit 0;; *) exit 2;; esac",
    log_path: "/scratch/evaluation.log",
    cwd: "/scratch/run",
    continuation: {
      provider: "codex",
      model: "gpt-5.6",
      reasoning: "high",
      run_on: "cluster",
      run_truth_scope: ["repo-a", "repo-b"],
      patch_kind: "experiment_loop",
      control_node_id: "experiment/detail",
      control_revision: 7,
      control_episode_id: "episode-1",
      control_invocation: 3,
      control_invocation_ceiling: 3,
      control_decision_bundle: [],
      control_completion_criteria: [],
      workflow_ids: [],
      skill_ids: [],
      invoked_workflow_ids: [],
      invoked_skill_ids: [],
      resolved_skill_packages: [],
    },
    status: "completed",
    created_at: "2026-08-06T01:00:00Z",
    last_checked_at: "2026-08-06T04:00:00Z",
    last_exit_code: 0,
    last_error: null,
    completed_at: "2026-08-06T04:00:00Z",
    next_check_at: null,
    consecutive_error_count: 0,
    group_id: null,
    group_label: null,
    notified: false,
    notification_operation_id: null,
    stopped_by: null,
    stop_reason: null,
    stopped_at: null,
    stop_operation_id: null,
    delivery_label: "Pending delivery",
    ...fields,
  };
}

function graphWatcher(fields = {}) {
  const external = watcher(fields);
  const {
    check_command: _checkCommand,
    log_path: _logPath,
    cwd: _cwd,
    last_checked_at: _lastCheckedAt,
    last_exit_code: _lastExitCode,
    last_error: _lastError,
    next_check_at: _nextCheckAt,
    consecutive_error_count: _consecutiveErrorCount,
    group_id: _groupId,
    group_label: _groupLabel,
    ...shared
  } = external;
  return {
    ...shared,
    condition: fields.condition ?? { node_id: "blk/upstream", status_in: ["resolved"] },
    armed_revision: fields.armed_revision ?? 1,
    last_evaluated_at: fields.last_evaluated_at ?? "2026-08-06T03:30:00Z",
  };
}

function render(run, props = {}) {
  const withWatcherItems = {
    ...run,
    watcherItems: run.watcherItems ?? experimentWatcherDisplayItems(run.watchers),
  };
  const html = renderMarkup(
    React.createElement(ExperimentRunDetail, {
      run: withWatcherItems,
      apiBase: "/api/projects/test",
      runBusy: false,
      runDisabled: false,
      stopBusy: false,
      recoveryBusy: false,
      onRun() {},
      onStopLoop() {},
      onRecover() {},
      onSwitchProvider() {},
      onStopWatcher() {},
      episodeReportHref: (episodeId) => `/reports/${episodeId}`,
      ...props,
    }),
  );
  const step = run.control.recommendation;
  const overrideOffered = (run.control.presentation?.actions ?? []).some(
    (action) => action.override_blockers?.length,
  );
  if (
    !overrideOffered &&
    (step !== "start_episode" || (!props.startDisabled && props.allowStart !== false))
  ) {
    assert.ok(html.includes(`class="experiment-run-recommendation ${step}"`));
  }
  return html;
}

function assertDetailProjection(html, health, step) {
  const healthViews = [
    ...html.matchAll(/<div class="experiment-run-health[^"]*"[^>]*>(.*?)<\/div>/gs),
  ];
  assert.equal(healthViews.length, health === null ? 0 : 1);
  if (health === null) return assertRecommendation(html, step);
  const { label, tone } = experimentRunDisplay(health);
  assert.ok(healthViews[0][0].includes(`class="experiment-run-health ${tone}"`));
  assert.ok(healthViews[0][1].startsWith(`<strong>${label}`));

  assertRecommendation(html, step);
}

function assertRecommendation(html, step) {
  const recommendationViews = [
    ...html.matchAll(/<div class="experiment-run-recommendation[^"]*">(.*?)<\/div>/gs),
  ];
  assert.equal(recommendationViews.length, 1);
  assert.match(
    recommendationViews[0][0],
    new RegExp(`class="experiment-run-recommendation ${step}"`),
  );
  assert.match(recommendationViews[0][1], /<strong>[^<]+<\/strong>/);
}

function recoveryTask(fields = {}) {
  return withTaskAnswers({
    operation_id: "wake-failed",
    project_id: "project",
    kind: "node_chat",
    status: "failed",
    request: {
      provider: "codex",
      model: "gpt-5.6",
      reasoning: "high",
      run_on: "cluster",
      patch_kind: "experiment_loop",
      control_node_id: "experiment/detail",
      control_episode_id: "episode-1",
    },
    created_at: "2026-08-06T04:00:00Z",
    updated_at: "2026-08-06T04:01:00Z",
    status_message: "Agent turn failed",
    error: "You've hit your session limit · resets 9:20am (UTC)",
    attempt: 1,
    estimate_seconds: 60,
    estimate_samples: 1,
    phase: "failed",
    elapsed_seconds: 1,
    progress: 0,
    can_pause: false,
    can_resume: false,
    can_retry: true,
    ...fields,
  });
}

function episode(fields = {}) {
  return withEpisodeAnswers({
    graph_target: { kind: "main" },
    episode_id: "episode-1",
    project_id: "project",
    mode: "experiment_loop",
    control_node_id: "experiment/detail",
    root_operation_id: "turn-root",
    current_operation_id: null,
    current_orchestrator_task_id: null,
    current_control_task_id: null,
    recovery: null,
    status: "wrapping_up",
    starting_instruction: null,
    budget: {
      invocation_ceiling: 3,
      invocations_used: 3,
      invocations_remaining: 0,
      observed_input_tokens: 10,
      observed_generated_tokens: 20,
    },
    authorized_by: null,
    stop_requested_at: null,
    ending: "exhausted",
    ending_diagnostic: null,
    wrapup_state: "running",
    wrapup_error: null,
    created_at: "2026-08-06T01:00:00Z",
    updated_at: "2026-08-06T04:00:00Z",
    ended_at: null,
    tasks: [],
    report: null,
    can_stop: false,
    can_continue: false,
    can_message: false,
    live: true,
    health: "wrapping_up",
    recommendation: "wait",
    task_control: null,
    run_section: "running",
    ...fields,
  });
}

test("Experiment wrap-up uses the shared parent state without report recovery controls", () => {
  const run = buildExperimentRun(
    node(),
    control(
      {
        episode: episode(),
        ready: false,
        reasons: ["A previous episode is still open on this Experiment."],
        health: "wrapping_up",
        recommendation: "wait",
        run_section: "running",
        live: false,
        can_start: false,
      },
      { episode_live: true },
    ),
    [recoveryTask({ can_retry: true, can_resume: true })],
    [],
  );
  const html = render(run);

  assertDetailProjection(html, "wrapping_up", "wait");

  // Start is refused because the published gate says so, not because this card
  // recognised the parent status itself.
  assert.match(html, /experiment-run-button" disabled=""/);
});

test("a ready Experiment report preserves the available next episode action", () => {
  const readyEpisode = episode({
    status: "needs_action",
    ending: "human_pause",
    wrapup_state: "ready",
    ended_at: "2026-08-06T04:00:00Z",
    report: {
      report_id: "report-hidden-from-url",
      ending: "human_pause",
      created_at: "2026-08-06T04:00:00Z",
    },
    can_continue: true,
  });
  const html = render(
    buildExperimentRun(
      node(),
      control({
        episode: readyEpisode,
        health: "needs_action",
        recommendation: "open_report",
        can_open_report: true,
        report_episode_id: readyEpisode.episode_id,
        report_is_current: true,
      }),
      [],
      [],
    ),
  );

  assert.doesNotMatch(html, /report-hidden-from-url/);
  assert.doesNotMatch(html, /experiment-run-button" disabled=""/);
});

test("a waiting Experiment labels its earlier episode report explicitly", () => {
  const html = render(
    buildExperimentRun(
      node(),
      control({
        episode: episode(),
        health: "waiting_on_watchers",
        recommendation: "wait",
        can_open_report: true,
        report_episode_id: "previous-completed-episode",
        report_is_current: false,
      }),
      [],
      [],
    ),
  );

  assert.match(html, /href="\/reports\/previous-completed-episode"/);
});

test("a completed watcher waits for continuation delivery, not completion", () => {
  const html = render(
    buildExperimentRun(
      node(),
      control(
        {
          health: "completion_pending",
          recommendation: "wait",
          run_section: "running",
          can_stop: true,
        },
        { watcher_completion_pending: true },
      ),
      [],
      [watcher()],
    ),
  );

  assertDetailProjection(html, "completion_pending", "wait");

  assert.match(html, /experiment-stop-loop/);
});

test("blocked watcher delivery exposes its backend reason and available next step", () => {
  const reason = "The owning Auto-research episode has no invocations remaining.";
  const html = render(
    buildExperimentRun(
      node(),
      control(
        {
          ready: false,
          reasons: [reason],
          health: "needs_action",
          recommendation: "stop_and_restart",
          run_section: "actionable",
          can_stop: true,
          can_start: false,
        },
        { watcher_completion_pending: true, watcher_delivery_diagnostic: reason },
      ),
      [],
      [watcher()],
    ),
  );

  assertDetailProjection(html, "needs_action", "stop_and_restart");

  assert.ok(html.includes(reason));

  assert.match(html, /class="experiment-gate-reasons"/);
  assert.match(html, /experiment-stop-loop/);
});

test("an Experiment the human closed stays completed whatever its last episode did", () => {
  // Regression: deriving health from the ending alone put every Experiment whose
  // last episode paused for a human decision back into Needs action, including
  // ones the human had already marked done.
  const paused = episode({
    status: "needs_action",
    ending: "human_pause",
    wrapup_state: "legacy_unavailable",
  });
  const html = render(
    buildExperimentRun(
      { ...node(), status: "completed" },
      control({
        episode: paused,
        ready: false,
        reasons: ["This Experiment is completed. Edit its status before starting a new episode."],
        health: "completed",
        recommendation: "none",
        run_section: "completed",
        can_start: false,
        can_open_report: true,
        report_episode_id: "previous-completed-episode",
        node_closed: true,
      }),
      [],
      [],
    ),
  );

  assertDetailProjection(html, "completed", "none");
  assert.match(html, /href="\/reports\/previous-completed-episode"/);

  assert.doesNotMatch(html, /experiment-run-button/);
});

test("an open Experiment whose episode paused for a human still needs action", () => {
  const paused = episode({
    status: "needs_action",
    ending: "human_pause",
    wrapup_state: "legacy_unavailable",
  });
  const html = render(
    buildExperimentRun(
      { ...node(), status: "running" },
      control({ episode: paused, recommendation: "none" }),
      [],
      [],
    ),
  );

  assertDetailProjection(html, "needs_action", "none");
});

test("a final Experiment report error is a note beside the episode's own outcome", () => {
  const reportFailed = episode({
    status: "needs_action",
    wrapup_state: "failed",
    wrapup_error: "The visual report could not be generated.",
    can_continue: true,
  });
  const html = render(
    buildExperimentRun(
      node(),
      control({
        episode: reportFailed,
        health: "paused_at_limit",
        recommendation: "start_episode",
      }),
      [recoveryTask({ can_retry: true, can_resume: true })],
      [],
    ),
  );

  // The episode exhausted its invocations; the missing report never restates that
  // as the episode's own health or as the human's next step.
  assertDetailProjection(html, "paused_at_limit", "start_episode");

  assert.doesNotMatch(html, /experiment-run-button" disabled=""/);

  assert.match(html, /The visual report could not be generated\./);
});

test("the reason an Experiment episode ended outranks its report error", () => {
  const failedBeforeSession = episode({
    status: "failed",
    ending: "failed",
    ending_diagnostic: "This Experiment turn failed before it started its agent session.",
    wrapup_state: "not_started",
    live: false,
    health: "failed",
    recommendation: "review",
  });
  const html = render(
    buildExperimentRun(
      node(),
      control({
        episode: failedBeforeSession,
        health: "failed",
        recommendation: "none",
        run_section: "completed",
      }),
      [recoveryTask({ can_retry: true, can_resume: true })],
      [],
    ),
  );

  assertDetailProjection(html, "failed", "none");

  assert.doesNotMatch(html, /experiment-run-button" disabled=""/);

  assert.match(html, /This Experiment turn failed before it started its agent session\./);
});

test("a closed Experiment offers no episode start until its status is edited", () => {
  const html = render({
    node: node({ status: "completed", invocation_ceiling: 7 }),
    control: control(
      {
        ready: false,
        reasons: ["This Experiment is completed. Edit its status before starting a new episode."],
        invocations_used: 0,
        invocation_ceiling: 7,
        invocations_remaining: 7,
        episode_id: null,
        paused: false,
        health: "completed",
        recommendation: "none",
        run_section: "completed",
        can_start: false,
        node_closed: true,
      },
      { current_invocation: null },
    ),
    taskGroup: null,
    currentTask: null,
    watchers: [],
    currentWatchers: [],
    health: "completed",
  });

  assertDetailProjection(html, null, "none");

  assert.doesNotMatch(html, /experiment-run-button/);
});

test("provider-limited Experiment recovery stays on the loop detail", () => {
  const task = recoveryTask();
  const diagnostic =
    "Retry Codex to recheck availability, or switch provider to continue this episode.";
  const html = render({
    node: node(),
    control: control(
      {
        can_start: false,
        can_stop: true,
        task_control: "retry",
        can_switch_provider: true,
        recommendation: "retry",
      },
      {
        current_operation_id: task.operation_id,
        session: { ...operational().session, diagnostic },
      },
    ),
    taskGroup: { rootId: task.operation_id, root: task, latest: task, attempts: [task] },
    currentTask: task,
    watchers: [],
    currentWatchers: [],
    health: "needs_action",
  });

  assert.match(html, /You&#x27;ve hit your session limit/);

  assert.match(html, /experiment-recovery-button/);
  assert.match(html, /experiment-stop-loop/);
});

test("detail follows the exact backend operation even when a newer retry row exists", () => {
  const failed = recoveryTask({ operation_id: "failed-attempt" });
  const retry = recoveryTask({
    operation_id: "running-retry",
    parent_operation_id: failed.operation_id,
    status: "running",
    attempt: 2,
    created_at: "2026-08-06T04:02:00Z",
    updated_at: "2026-08-06T04:02:00Z",
    can_retry: false,
    error: null,
  });
  const run = buildExperimentRun(
    node(),
    control(
      {
        ready: false,
        reasons: ["An experiment loop is already active."],
        health: "agent_active",
        recommendation: "wait",
        run_section: "running",
        live: true,
        can_start: false,
        can_stop: true,
      },
      {
        task_active: true,
        current_operation_id: failed.operation_id,
        current_status: "failed",
      },
    ),
    [failed, retry],
    [],
  );
  const html = render(run);

  assertDetailProjection(html, "agent_active", "wait");
  assert.match(html, /<dd class="mono experiment-run-breakable">failed-attempt<\/dd>/);

  assert.doesNotMatch(html, /experiment-recovery-button/);
});

test("an Auto-research child explains its active turn, stale guidance, and watcher ownership", () => {
  const task = recoveryTask({
    operation_id: "active-child-turn",
    status: "running",
    status_message: "Turn is running.",
    error: null,
    can_retry: false,
    request: {
      provider: "codex",
      model: "gpt-5.6",
      reasoning: "high",
      run_on: "cluster",
      patch_kind: "experiment_loop",
      control_node_id: "experiment/detail",
      control_episode_id: "episode-1",
      control_invocation: 1,
    },
  });
  const run = buildExperimentRun(
    node({
      current_summary: "No baseline has been run yet.",
      current_summary_stale: true,
      next_action: "Run the baseline.",
      next_action_stale: true,
    }),
    control(
      {
        episode: episode({ tasks: [{ ...task, role: "orchestrator", depth: 0 }] }),
        active: true,
        health: "agent_active",
        recommendation: "wait",
        run_section: "running",
        live: true,
        can_start: false,
        can_stop: true,
      },
      {
        task_active: true,
        current_operation_id: task.operation_id,
        current_status: "running",
        current_invocation: 1,
      },
    ),
    [task],
    [],
  );
  const html = render(run, {
    ownedByAutoResearch: true,
    watchedByParentAutoResearch: true,
  });

  assertDetailProjection(html, "agent_active", "wait");
  // Timeline data arrives after mount; SSR no longer duplicates the turn list.

  assert.match(html, /No baseline has been run yet\./);
  assert.match(html, /Run the baseline\./);
});

test("staged graph changes disable Start until Sync", () => {
  const html = render(
    {
      node: node({ status: "planned" }),
      control: control(
        {
          episode_id: null,
          invocations_used: 0,
          invocations_remaining: 3,
          recommendation: "start_episode",
          can_start: true,
        },
        { current_invocation: null },
      ),
      taskGroup: null,
      currentTask: null,
      watchers: [],
      currentWatchers: [],
      health: "needs_action",
    },
    { startDisabled: true },
  );

  assertDetailProjection(html, null, "review");
  assert.match(html, /experiment-run-button" disabled=""/);
});

test("a paused Experiment offers native-session resume and disables recovery while busy", () => {
  const task = recoveryTask({ status: "paused", can_resume: true });
  const html = render(
    {
      node: node(),
      control: control(
        {
          can_start: false,
          can_stop: true,
          task_control: "resume",
          can_switch_provider: true,
          recommendation: "resume",
        },
        { current_operation_id: task.operation_id },
      ),
      taskGroup: { rootId: task.operation_id, root: task, latest: task, attempts: [task] },
      currentTask: task,
      watchers: [],
      currentWatchers: [],
      health: "needs_action",
    },
    { recoveryBusy: true },
  );

  assert.match(html, /<button[^>]*disabled=""/);

  assert.match(html, /experiment-recovery-button"[^>]*disabled=""/);
});

test("an unsettled stop enables exact paused recovery and hides the requested Stop action", () => {
  const task = recoveryTask({ status: "paused", can_resume: true, can_retry: true });
  const experimentControl = control(
    {
      ready: false,
      reasons: ["A graceful stop is finishing the current loop turn."],
      can_start: false,
      stop_pending: true,
      task_control: "resume",
      can_switch_provider: true,
      recommendation: "resume",
    },
    {
      task_active: true,
      stop_requested: true,
      stop_settled: false,
      current_operation_id: task.operation_id,
      current_status: "paused",
    },
  );
  const run = buildExperimentRun(node(), experimentControl, [task], []);
  const detail = render(run);

  assertDetailProjection(detail, "needs_action", "resume");
  assert.match(
    detail,
    /class="button primary compact experiment-recovery-button"[^>]*aria-busy="false"/,
  );

  assert.doesNotMatch(detail, /experiment-stop-loop/);
  assert.match(detail, /experiment-run-button" disabled=""/);

  const row = renderMarkup(
    React.createElement(ExecutionView, {
      graph: { nodes: { [run.node.id]: run.node } },
      episodes: [
        episode({
          status: "running",
          ending: null,
          wrapup_state: "not_started",
          tasks: [task],
          current_control_task_id: task.operation_id,
          can_stop: true,
          live: true,
          health: "needs_action",
          recommendation: "resume",
          task_control: "resume",
        }),
      ],
      episodeMessages: {},
      episodeAction: null,
      tasks: [task],
      watchers: [],
      experimentControl: { [run.node.id]: experimentControl },
      selectedExperimentId: null,
      focusExperimentId: null,
      runBusy: false,
      stopBusyIds: new Set(),
      taskActionId: null,
      onInspectTask() {},
      onSelectExperiment() {},
      onDetailFocused() {},
      onRunExperiment() {},
      onStopExperiment() {},
      onStopExperimentWatcher() {},
      onRecoverExperiment() {},
      onSwitchExperimentProvider() {},
    }),
  );
  const detailRecommendation = detail.match(
    /<div class="experiment-run-recommendation[^"]*">.*?<strong>([^<]+)<\/strong><\/div>/s,
  )?.[1];

  assert.doesNotMatch(row, /campaign-run-summary/);
});

test("a running episode with nothing left to wake it points at Stop loop", () => {
  // Regression: the loop's turn succeeded without arming a watcher or exiting, so
  // the episode row stayed open. Admission refuses a second live parent, but the
  // control projection did not say so, so Runs recommended "Start a new episode"
  // and disabled that button while the Research node panel offered it. The reason
  // now arrives from the server, and Stop loop is the control that frees it.
  const stranded = episode({
    status: "running",
    ending: null,
    wrapup_state: "not_started",
    budget: {
      invocation_ceiling: 10,
      invocations_used: 1,
      invocations_remaining: 9,
      observed_input_tokens: 10,
      observed_generated_tokens: 20,
    },
  });
  const html = render(
    buildExperimentRun(
      node(),
      control(
        {
          episode: stranded,
          ready: false,
          reasons: ["A previous episode is still open on this Experiment."],
          invocations_used: 1,
          invocation_ceiling: 10,
          invocations_remaining: 9,
          paused: false,
          health: "needs_action",
          recommendation: "stop_and_restart",
          live: true,
          can_start: false,
          can_stop: true,
        },
        { current_status: "succeeded", current_invocation: 1, episode_live: true },
      ),
      [],
      [],
    ),
  );

  assertDetailProjection(html, "needs_action", "stop_and_restart");

  // The reason is the server's sentence, not one this card composed.

  assert.match(html, /experiment-run-button"[^>]*disabled=""/);
  assert.match(html, /experiment-stop-loop/);
  assert.match(html, /A previous episode is still open on this Experiment\./);
});

test("a Run at the ceiling offers the node's limit as the count the human can override", () => {
  const html = render({
    node: node(),
    control: control({
      health: "paused_at_limit",
      recommendation: "start_episode",
      can_start: true,
    }),
    taskGroup: null,
    currentTask: null,
    watchers: [],
    currentWatchers: [],
    health: "paused_at_limit",
  });

  assert.match(html, /value="3"/);

  assert.match(html, /experiment-run-button/);
});

test("the authorized count renders whatever the node's current limit is", () => {
  // Untouched, the field derives from the node rather than initializing once, so
  // raising Next episode limit while this card stays mounted cannot leave a stale
  // default behind. SSR remounts per render, so this checks the derivation only;
  // the mounted-update path has no coverage here.
  const paused = (ceiling) => ({
    node: node({ invocation_ceiling: ceiling }),
    control: control({
      health: "paused_at_limit",
      recommendation: "start_episode",
      can_start: true,
    }),
    taskGroup: null,
    currentTask: null,
    watchers: [],
    currentWatchers: [],
    health: "paused_at_limit",
  });

  assert.match(render(paused(3)), /value="3"/);
  assert.match(render(paused(10)), /value="10"/);
});

test("completed watcher at the ceiling leaves Start new episode enabled", () => {
  const completed = watcher();
  const html = render({
    node: node(),
    control: control(
      {
        health: "paused_at_limit",
        recommendation: "start_episode",
        live: true,
        can_stop: true,
      },
      { watcher_completion_pending: true },
    ),
    taskGroup: null,
    currentTask: null,
    watchers: [completed],
    currentWatchers: [completed],
    health: "paused_at_limit",
  });

  // At the ceiling with nothing to continue, the next Run starts fresh and carries the count.
  assertDetailProjection(html, "paused_at_limit", "start_episode");

  assert.match(html, /class="experiment-fold-count">1<\/span>/);

  assert.match(html, /experiment-run-button/);
  assert.doesNotMatch(html, /experiment-run-button"[^>]*disabled=""/);
  assert.match(html, /experiment-stop-loop/);
});

test("a gated human-stopped loop recommends its available requirement action", () => {
  const reason = "Blocker blk/required-input is open.";
  const html = render({
    node: node(),
    control: control(
      {
        ready: false,
        reasons: [reason],
        graph_reasons: [reason],
        health: "human_stopped",
        recommendation: "resolve_requirements",
        can_start: false,
      },
      { stop_requested: true, stop_settled: true },
    ),
    taskGroup: null,
    currentTask: null,
    watchers: [],
    currentWatchers: [],
    health: "human_stopped",
  });

  assertDetailProjection(html, "human_stopped", "resolve_requirements");
  assert.match(html, new RegExp(reason.replaceAll(".", "\\.")));

  assert.match(html, /experiment-run-button"[^>]*disabled=""/);
});

test("detail keeps Experiment meaning under a neutral Research summary", () => {
  const html = render({
    node: node({ status: "debugging" }),
    control: control(
      { invocations_used: 1, invocations_remaining: 2 },
      { current_phase: "provider output" },
    ),
    taskGroup: null,
    currentTask: null,
    watchers: [],
    currentWatchers: [],
    health: "needs_action",
  });

  assert.match(html, /The detached evaluation is still running/);
  assert.match(html, /Inspect the held-out evaluation/);
  assertDetailProjection(html, "needs_action", "start_episode");
});

test("degraded external watcher exposes backoff without recommending stop", () => {
  const degraded = watcher({
    status: "degraded",
    completed_at: null,
    last_exit_code: null,
    last_error: "ssh connection timed out",
    next_check_at: "2026-08-06T04:30:00Z",
    consecutive_error_count: 3,
  });
  const html = render({
    node: node({ status: "debugging" }),
    control: control(
      {
        ready: false,
        invocations_used: 1,
        invocations_remaining: 2,
        paused: false,
        health: "degraded",
        recommendation: "keep_loop",
        run_section: "running",
        live: true,
        can_start: false,
        can_stop: true,
      },
      { detached_work_active: true, watcher_degraded: true },
    ),
    taskGroup: null,
    currentTask: null,
    watchers: [degraded],
    currentWatchers: [degraded],
    health: "degraded",
  });

  assert.match(html, />3<\/dd>/);

  assertDetailProjection(html, "degraded", "keep_loop");
});

test("missing episode continuity recommends stop then start without parsing diagnostic text", () => {
  const task = recoveryTask({ can_retry: false, can_resume: false });
  const html = render({
    node: node(),
    control: control(
      {
        ready: false,
        invocations_used: 1,
        invocations_remaining: 2,
        recommendation: "stop_and_restart",
        can_start: false,
        can_stop: true,
      },
      {
        current_operation_id: task.operation_id,
        session: {
          ...operational().session,
          diagnostic: "The saved continuation no longer exists.",
        },
      },
    ),
    taskGroup: { rootId: task.operation_id, root: task, latest: task, attempts: [task] },
    currentTask: task,
    watchers: [],
    currentWatchers: [],
    health: "needs_action",
  });

  assertDetailProjection(html, "needs_action", "stop_and_restart");
  assert.match(html, /class="button compact experiment-stop-loop"/);
});

test("an unavailable Stop is neither shown nor recommended", () => {
  const task = recoveryTask({ can_retry: false, can_resume: false });
  const html = render({
    node: node(),
    control: control({ episode_id: null, ready: true }),
    taskGroup: { rootId: task.operation_id, root: task, latest: task, attempts: [task] },
    currentTask: task,
    watchers: [],
    currentWatchers: [],
    health: "needs_action",
  });

  assertDetailProjection(html, null, "start_episode");

  assert.doesNotMatch(html, /experiment-stop-loop/);

  assert.match(html, /experiment-run-button/);
});

test("a succeeded legacy-attribution episode offers a fresh start without an unusable Stop", () => {
  const task = recoveryTask({
    operation_id: "legacy-attribution-succeeded",
    status: "succeeded",
    status_message: "OBSOLETE SUCCEEDED TASK STATUS",
    phase: "complete",
    can_retry: false,
    can_resume: false,
  });
  const diagnostic =
    "Automatic watcher wake stopped: an originating task predates durable human attribution, so RCP cannot prove who authorized the wake. Start a new Work turn or Experiment Run to continue.";
  const run = {
    node: node(),
    control: control(
      { ready: true, reasons: [], invocations_used: 1, invocations_remaining: 2 },
      {
        current_operation_id: task.operation_id,
        current_status: "succeeded",
        current_status_message: task.status_message,
        current_phase: task.phase,
        session: { ...operational().session, diagnostic },
      },
    ),
    taskGroup: { rootId: task.operation_id, root: task, latest: task, attempts: [task] },
    currentTask: task,
    watchers: [],
    currentWatchers: [],
    health: "needs_action",
  };

  const detail = render(run);
  assertDetailProjection(detail, "needs_action", "start_episode");

  assert.doesNotMatch(detail, /experiment-stop-loop|OBSOLETE SUCCEEDED TASK STATUS/);

  const row = renderMarkup(
    React.createElement(ExecutionView, {
      graph: { nodes: { [run.node.id]: run.node } },
      episodes: [
        episode({
          status: "failed",
          ending: "failed",
          wrapup_state: "failed",
          tasks: [task],
          live: false,
          health: "failed",
          recommendation: "review",
          run_section: "actionable",
        }),
      ],
      episodeMessages: {},
      episodeAction: null,
      tasks: [task],
      watchers: [],
      experimentControl: { [run.node.id]: run.control },
      selectedExperimentId: null,
      focusExperimentId: null,
      runBusy: false,
      stopBusyIds: new Set(),
      taskActionId: null,
      onInspectTask() {},
      onSelectExperiment() {},
      onDetailFocused() {},
      onRunExperiment() {},
      onStopExperiment() {},
      onStopExperimentWatcher() {},
      onRecoverExperiment() {},
      onSwitchExperimentProvider() {},
    }),
  );
  const detailRecommendation = detail.match(
    /<div class="experiment-run-recommendation[^"]*">.*?<strong>([^<]+)<\/strong><\/div>/s,
  )?.[1];

  assert.doesNotMatch(row, /campaign-run-summary/);
  assert.doesNotMatch(row, /OBSOLETE SUCCEEDED TASK STATUS/);

  assert.match(detail, /experiment-run-button/);
});

test("graph watcher detail shows its condition and independent parent ownership", () => {
  const graph = graphWatcher({
    watcher_id: "graph-watcher",
    status: "active",
    completed_at: null,
  });
  const html = render(
    {
      node: node(),
      control: control({ invocations_used: 1, invocations_remaining: 2, paused: false }),
      taskGroup: null,
      currentTask: null,
      watchers: [graph],
      currentWatchers: [graph],
      health: "waiting_on_watchers",
    },
    { ownedByAutoResearch: true, watchedByParentAutoResearch: true },
  );

  assert.match(html, /graph-watcher/);
  assert.doesNotMatch(html, /evaluation\.log/);

  assert.match(html, /blk\/upstream[^<]*resolved/);
});

test("detail separates watcher provenance from semantic meaning and execution binding", () => {
  const stopped = watcher({
    status: "stopped",
    notified: true,
    completed_at: null,
    last_exit_code: null,
    delivery_label: "Stopped · not delivered",
  });
  const html = render({
    node: node({ status: "planned" }),
    control: control(
      { invocations_used: 1, invocations_remaining: 2, paused: false },
      {
        stop_requested: true,
        stop_settled: true,
        current_operation_id: "authoritative-current-task",
      },
    ),
    taskGroup: null,
    currentTask: null,
    watchers: [stopped],
    currentWatchers: [stopped],
    health: "human_stopped",
  });

  assert.match(html, /role="status" aria-live="polite"/);

  assert.match(html, /origin-turn/);

  assert.match(html, /squeue -h -o/);
  assert.match(html, /evaluation\.log/);

  assert.match(html, /codex/);
  assert.match(html, /gpt-5\.6/);
  assert.match(html, /high/);
  assert.match(html, /cluster/);
  assert.match(html, /repo-a, repo-b/);

  assert.match(html, /authoritative-current-task/);

  assert.match(html, /All held-out evaluations have mechanically exited/);

  assert.match(html, /Run the held-out evaluation/);
  assert.match(html, /slurm-48192/);

  assert.match(html, /decision\/resources/);

  assert.match(html, /decision\/data moved to v2/);

  assert.match(html, /episode-1[^<]*3 \/ 3/);
});

test("stopped watcher history is collapsed separately from current watchers", () => {
  const active = watcher({ watcher_id: "watcher-active", status: "active" });
  const stopped = watcher({
    watcher_id: "watcher-stopped",
    status: "stopped",
    notified: true,
  });
  const html = render({
    node: node(),
    control: control(),
    taskGroup: null,
    currentTask: null,
    watchers: [active, stopped],
    currentWatchers: [active],
    health: "waiting_on_watchers",
  });

  assert.match(html, /class="experiment-fold-count">1<\/span>/);
  assert.match(html, /<details class="experiment-fold nested">/);
  assert.doesNotMatch(html, /<details class="experiment-fold nested" open/);
});

test("grouped watchers show truthful operational counts and preserve member provenance", () => {
  const watchers = [
    watcher({
      watcher_id: "shard-finished",
      group_id: "group-eval-shards",
      group_label: "eval-shards",
    }),
    watcher({
      watcher_id: "shard-degraded",
      status: "degraded",
      completed_at: null,
      last_exit_code: null,
      last_error: "ssh connection timed out",
      consecutive_error_count: 5,
      group_id: "group-eval-shards",
      group_label: "eval-shards",
    }),
    watcher({
      watcher_id: "shard-running",
      status: "active",
      completed_at: null,
      last_exit_code: 1,
      group_id: "group-eval-shards",
      group_label: "eval-shards",
    }),
    watcher({
      watcher_id: "shard-retired",
      status: "stopped",
      completed_at: null,
      last_exit_code: null,
      notified: true,
      group_id: "group-eval-shards",
      group_label: "eval-shards",
      stopped_by: "agent",
      stop_reason: "Cancelled superseded external job",
      stopped_at: "2026-08-06T05:00:00Z",
      stop_operation_id: "wake-turn",
    }),
    watcher({
      watcher_id: "ungrouped-history",
      group_id: null,
      group_label: null,
      log_path: "/scratch/ungrouped.log",
    }),
  ];
  const html = render({
    node: node(),
    control: control(),
    taskGroup: null,
    currentTask: null,
    watchers,
    currentWatchers: watchers,
    health: "degraded",
  });

  assert.match(html, /<details>/);

  assert.match(html, /eval-shards/);

  assert.match(html, /group-eval-shards/);
  assert.match(html, /shard-finished/);
  assert.match(html, /shard-degraded/);
  assert.match(html, /shard-running/);
  assert.match(html, /shard-retired/);

  assert.match(html, /ssh connection timed out/);

  assert.match(html, /evaluation\.log/);
  assert.match(html, /ungrouped-history/);
  assert.match(html, /ungrouped\.log/);

  assert.match(html, /Cancelled superseded external job/);

  assert.equal((html.match(/class="experiment-run-watcher-group"/g) ?? []).length, 1);
  assert.deepEqual(
    html.match(/class="experiment-run-watcher-group-counts">([^<]+)/)?.[1].match(/\d+/g),
    ["1", "1", "1", "1"],
  );
  assert.equal((html.match(/class="button compact watcher-action"/g) ?? []).length, 2);
});

test("external job rows use watcher facts and keep Cancel independent of observation status", async () => {
  const { ExternalJobRow } = await server.ssrLoadModule("/src/experiments/ExternalJobRow.tsx");
  const record = watcher({
    status: "stopped",
    log_path: "/scratch/training.log",
    can_cancel: true,
    cancel_requested_by: "human-1",
    cancel_requested_by_name: "Ada Researcher",
    cancel_requested_at: "2026-09-06T10:00:00Z",
    cancel_error: "Scheduler is unavailable",
    last_error: "Check could not connect",
  });
  const html = renderMarkup(
    React.createElement(ExternalJobRow, {
      apiBase: "/api/projects/test",
      watcher: record,
    }),
  );
  assert.match(html, /training\.log/);

  assert.match(html, /Scheduler is unavailable/);

  const completed = renderMarkup(
    React.createElement(ExternalJobRow, {
      apiBase: "/api/projects/test",
      watcher: { ...record, status: "completed", can_cancel: false },
    }),
  );

  assert.match(html, /Ada Researcher/);
  assert.doesNotMatch(html, /human-1/);
  assert.match(html, /class="button compact watcher-action"/);
  assert.doesNotMatch(completed, /<button/);
});

test("an ended episode with a bound session offers Add N turns beside Start new episode", () => {
  const continued = [];
  const html = render(
    {
      node: node(),
      control: control({
        episode: episode({ status: "needs_action", can_continue: true }),
        health: "paused_at_limit",
        recommendation: "start_episode",
        can_start: true,
      }),
      taskGroup: null,
      currentTask: null,
      watchers: [],
      currentWatchers: [],
      health: "paused_at_limit",
    },
    { onContinue: (episodeId, count) => continued.push([episodeId, count]) },
  );

  // The count belongs to the continuation; the fresh start keeps the node's own limit.

  assert.doesNotMatch(html, /experiment-continue-button" disabled=""/);

  assert.match(html, /experiment-continue-button/);
  assert.match(html, /experiment-run-button/);
});

test("a pause for the human resumes with its unused turns, even on a branch card", () => {
  const continued = [];
  const paused = episode({
    status: "needs_action",
    ending: "human_pause",
    can_continue: true,
    budget: {
      ...episode().budget,
      invocation_ceiling: 40,
      invocations_used: 13,
      invocations_remaining: 27,
    },
  });
  const html = render(
    {
      node: node(),
      control: control({
        episode: paused,
        health: "paused_at_limit",
        recommendation: "start_episode",
        can_start: true,
      }),
      taskGroup: null,
      currentTask: null,
      watchers: [],
      currentWatchers: [],
      health: "paused_at_limit",
    },
    { onContinue: (episodeId, count) => continued.push([episodeId, count]), allowStart: false },
  );

  // Resume takes no count, and a branch card that cannot start fresh still resumes.
  assert.match(html, /experiment-continue-button/);
  assert.match(html, /\b27\b/);
  assert.doesNotMatch(html, /experiment-run-recommendation review/);
  assert.doesNotMatch(html, /class="experiment-reauthorize-count"/);
  assert.doesNotMatch(html, /experiment-run-button/);
});

test("an open Blocker disables Resume unless the continue action offers an override", () => {
  const paused = episode({ status: "needs_action", ending: "human_pause", can_continue: true });
  const blocked = (readyWithOverride) =>
    render(
      {
        node: node(),
        control: control({
          ready: false,
          reasons: ["Blocker blk/loader is open."],
          graph_reasons: ["Blocker blk/loader is open."],
          blocker_ids: ["blk/loader"],
          ready_with_override: readyWithOverride,
          episode: paused,
          health: "needs_action",
          recommendation: "resolve_requirements",
          can_start: false,
        }),
        taskGroup: null,
        currentTask: null,
        watchers: [],
        currentWatchers: [],
        health: "needs_action",
      },
      { onContinue() {} },
    );

  assert.match(blocked(false), /experiment-continue-button"[^>]*disabled=""/);
  const overridable = blocked(true);
  assert.doesNotMatch(overridable, /experiment-continue-button"[^>]*disabled=""/);
  assert.match(
    overridable,
    /class="run-blockers"><a class="run-blocker"[^>]*href="[^"]*blk%2Floader"/,
  );
  assert.doesNotMatch(overridable, /experiment-gate-reasons|experiment-run-recommendation/);
  assert.doesNotMatch(blocked(false), /run-blockers/);
  assert.match(blocked(false), /experiment-gate-reasons/);
});

test("without a continuation callback an ended episode only starts fresh", () => {
  const html = render({
    node: node(),
    control: control({
      episode: episode({ status: "needs_action", can_continue: true }),
      health: "paused_at_limit",
      recommendation: "start_episode",
      can_start: true,
    }),
    taskGroup: null,
    currentTask: null,
    watchers: [],
    currentWatchers: [],
    health: "paused_at_limit",
  });
  assert.doesNotMatch(html, /experiment-continue-button/);
  assert.match(html, /class="experiment-reauthorize-count"/);
});

test("an observer left live by an ended episode offers Stop watching beside Cancel", () => {
  // Cancel kills the observed job. Once the episode has ended, Stop loop is gone,
  // so retiring the observer is the only non-destructive way out of the wait.
  const live = watcher({
    status: "active",
    completed_at: null,
    last_exit_code: 1,
    delivery_label: "Not delivered",
    can_cancel: true,
    can_stop_watching: true,
  });
  const html = render({
    node: node(),
    control: control(
      {
        ready: false,
        reasons: ["Detached Experiment work is still running."],
        health: "paused_at_limit",
        recommendation: "open_report",
        can_start: false,
      },
      { detached_work_active: true, episode_exited: true },
    ),
    taskGroup: null,
    currentTask: null,
    watchers: [live],
    currentWatchers: [live],
    health: "paused_at_limit",
  });

  assert.equal((html.match(/class="button compact watcher-action"/g) ?? []).length, 2);
});

test("recovery controls stay hidden when their exact backend task is absent", () => {
  const html = render({
    node: node(),
    control: control(
      {
        can_start: false,
        can_stop: true,
        task_control: "retry",
        can_switch_provider: true,
        recommendation: "retry",
      },
      { current_operation_id: "missing-task", current_status: "failed" },
    ),
    taskGroup: null,
    currentTask: null,
    watchers: [],
    currentWatchers: [],
    health: "needs_action",
  });

  assert.doesNotMatch(html, /experiment-recovery-button/);
  assert.match(html, /experiment-stop-loop/);
});

test("prior invocation totals stay pinned beside the edited next episode limit", () => {
  const html = render({
    node: node({ status: "planned", invocation_ceiling: 7 }),
    control: control(
      {
        invocations_used: 4,
        invocation_ceiling: 5,
        invocations_remaining: 1,
        paused: false,
      },
      { current_invocation: null },
    ),
    taskGroup: null,
    currentTask: null,
    watchers: [],
    currentWatchers: [],
    health: "completed",
  });

  assert.match(html, /<\/span>4\s*\/ 5/);
  assert.match(html, /<\/span>7/);
  assert.match(html, /experiment-run-button/);
});

test("a parent link selects and expands the newest member of its continued run", () => {
  const parent = episode({
    episode_id: "parent-newest",
    mode: "auto_research",
    run_section: "completed",
    chain: [
      { episode_id: "parent-original", invocation_ceiling: 3, invocations_used: 3 },
      { episode_id: "parent-newest", invocation_ceiling: 3, invocations_used: 1 },
    ],
  });
  const html = renderMarkup(
    React.createElement(ExecutionView, {
      graph: { nodes: {} },
      episodes: [parent],
      episodeMessages: {},
      tasks: [],
      watchers: [],
      experimentControl: {},
      selectedAutoResearchEpisodeId: "parent-original",
      stopBusyIds: new Set(),
    }),
  );
  assert.match(html, /data-episode-id="parent-newest"[^>]*data-selected="true"/);
  assert.match(html, /aria-expanded="true"/);
  assert.match(html, /<details[^>]*class="episode-type-group"[^>]*open=""/);
});

function shownState(html) {
  const badge = html.match(/<span class="[^"]*task-state[^"]*"[^>]*>[^<]*<\/span>/);
  if (!badge) return null;
  return {
    phase: badge[0].match(/data-phase="([^"]*)"/)[1],
    tone: badge[0].match(/data-tone="([^"]*)"/)[1],
    text: badge[0].replace(/<[^>]*>/g, ""),
  };
}

test("the dock, the compact card, and Runs show one run in the same phase, label, and tone", async () => {
  const { RUN_STATE_CASES } = await import("./fixtures/runStates.mjs");
  const { ApprovalCardStack, dockStackCards } = await server.ssrLoadModule(
    "/src/agents/ApprovalCardStack.tsx",
  );
  const { TaskCardHeader } = await server.ssrLoadModule("/src/agents/TaskCardHeader.tsx");
  for (const state of RUN_STATE_CASES) {
    const experiment = node({ status: state.control.node_closed ? "completed" : "running" });
    const answered = control({
      ...state.control,
      episode: episode({ status: "running", wrapup_state: "not_started", ...state.episode }),
    });
    const { presentation } = answered;
    const runs = shownState(
      renderMarkup(
        React.createElement(ExecutionView, {
          graph: { nodes: { [experiment.id]: experiment } },
          episodes: [answered.episode],
          episodeMessages: {},
          tasks: [],
          watchers: [],
          experimentControl: { [experiment.id]: answered },
          stopBusyIds: new Set(),
        }),
      ),
    );
    const compact = shownState(
      renderMarkup(
        React.createElement(TaskCardHeader, { compact: true, presentation, icon: "span" }),
      ),
    );
    const dock = shownState(
      renderMarkup(
        React.createElement(ApprovalCardStack, {
          stackKey: `shared:${state.name}`,
          cards: dockStackCards(
            [],
            [{ episode: answered.episode, title: "Run", link: "#/run", questions: [] }],
            [],
          ),
          onDecided() {},
          onResolved() {},
          onAnswered() {},
          onChanged() {},
        }),
      ),
    );
    assert.deepEqual({ phase: runs.phase, tone: runs.tone }, state.shows, `${state.name} on Runs`);
    assert.equal(runs.text, presentation.label, state.name);
    assert.deepEqual(
      { phase: compact.phase, tone: compact.tone },
      state.shows,
      `${state.name} compact`,
    );
    assert.equal(compact.text, presentation.state_line, state.name);
    if (state.shows.phase === "needs_you") assert.deepEqual(dock, compact, state.name);
    else assert.equal(dock, null, `${state.name} stays out of the dock`);
  }
});
