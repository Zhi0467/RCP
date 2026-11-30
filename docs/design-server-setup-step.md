# Design: the backend runs server setup

Extends the existing **Cancel** and **Confirm** actions, which already call
`ProjectProvisionCoordinator` in the team service, to a **Set up** action. Set up
runs the same walk as `rcp server project provision`.

## Problem

Today a member runs server setup through their own SSH login to the server and
`sudo -u rcp`. The page offers Copy server command, Use this login, and Open in
Terminal. Each one breaks when the member has no sudo, needs a sudo password,
uses a browser, or is on another machine. The page explains all of this in
paragraphs.

The CLI is a thin client. `prepare_project_provision_command` calls the
service's own `plan` and `advance` through the `ProjectProvisionControl`
protocol, and the coordinator implements that protocol. The service already
runs as `rcp` and does every step. Nothing in the walk needs the caller's
account.

## Mechanism

### Endpoint

`POST /api/project-provisioning/requests/{id}/setup` follows these rules:

- **Who:** the authorizer only. This is the same rule and the same 404 as
  Cancel, including 404 for `incoming_transfer`.
- **No coordinator:** without a coordinator it returns 409, as Cancel does for
  started setups.
- **Admission:** the backend checks admission synchronously. Under the run lock,
  it refuses if a run is live for this request. It calls `coordinator.plan(id)`,
  and any `ProjectProvisionRefused` becomes a 409 in the request. Only then does
  it start the thread. This covers every `_resolve` refusal (missing, completed,
  cancelled, in cancellation, existing project) without an in-memory error
  channel. `ProviderUpdateRunner.start` admits the same way.
- **Response:** the endpoint returns the fresh projection.

### Run

`ProjectProvisionSetupRunner` lives in `server_ops/project_provision.py`. It is
built in `app.py` beside the coordinator and owns these pieces:

- **Run registry:** a `_runs: dict[str, Thread]` guarded by one lock. The
  registry check and the thread start happen inside that lock, so two quick
  POSTs start one run. `is_running(id)` reads the registry.
- **Thread body:** the body calls `prepare_project_provision_command(request,
  identity, control=coordinator).execute(emitter, stdin)` with a discarding
  emitter. It reuses the CLI walk as is, with no refactor. The `finally` block
  removes the registry entry whatever the walk raises.
- **Thread shape:** each run gets one daemon thread named
  `rcp-project-setup-<id8>`.
- **Admission gate:** every step passes the gate. The runner's control adapter
  wraps each `advance` in `background_admission_gate.mutation(...)`, as other
  background mutations do. While maintenance, update, or backup holds the gate,
  the step refuses. The walk records that refusal as a failed step and stops.
  The durable state stays resumable.
- **Failures:**
  - In-step failures already land durably in `retryable_diagnostic` or
    `operator_action`.
  - A walk that ends early from a control refusal is logged with the request id.
    Mid-walk races are a parallel CLI run, a cancel, or a closed gate, and the
    durable status already shows each one. No second diagnostic channel exists.
- **Stop:** Cancel does not stop the run. Cancel takes `member_hold`, which
  waits `PROJECT_PROVISION_CANCEL_WAIT_SECONDS` for the current step. The next
  `advance` then refuses on the cancelled status, and the walk ends.
- **Shutdown:** runs are abandoned at shutdown. Steps are durable and
  resumable, so the next Set up continues from the stored state.
- **Test seam:** the runner takes an injectable `start_thread` callable.
  `join(id, timeout)` exists for tests and for shutdown.

The CLI and the backend share one coordinator, so their steps serialize on the
per-request lock. `setup_running` does not reflect a CLI run. That is intended:
the CLI is the admin path.

### Projection

`_project_provisioning_response(record, *, viewer_user_id, setup_running=False)`
changes in four ways:

- Callers with app access pass `runner.is_running(id)`. Callers without it keep
  the default.
- It adds `can_start_setup = can_run_setup and kind != "incoming_transfer" and
  viewer is authorizer`. `can_run_setup` keeps its meaning for transfer.
- It adds `setup_running: bool`.
- The response model and `web/src/core/types.ts` change serially.

`operator_argv` stays, because the transfer page still copies it.

## Page

The layout is the one from the approved mockups.

- **Heading:** eyebrow and project name, unchanged.
- **Status line:** a dot followed by `status_label`, with `next_action` on hover.
  - Amber pulse while `can_run_setup`.
  - Red when `diagnostic` is set.
  - Teal when `can_review`.
- **Primary button:** **Set up**, shown while `can_start_setup`.
  - It shows a spinner and is disabled while `setup_running`.
  - It reads **Resume setup** when `status != "waiting_for_server_setup"`.
- **Cancel request:** a quiet secondary button, shown while `can_cancel`.
  Refusals such as "A setup step is running." show in the existing error strip.
- **Checklist:** one row per machine and per repository, plus one Agents row
  with the existing provider chips.
  - Each row has a mark, a name, and `status_label` on the right.
  - Mark mapping:
    - `ready` → teal filled
    - `diagnostic` set → red
    - `checking` → cobalt spinner
    - `operator_action_needed` → amber
    - otherwise → empty ring
  - Machines map `ready` true to teal and false to an empty ring.
  - Paths, repository identity, server-only, truth scope, and Git write move to
    the row's hover.
  - The cancelled-request "Remove deploy key" link stays inline.
- **Unchanged:** `diagnostic`, `OperatorActionPanel`, and Final review.
  - The panel already hides its own shell resume line unless a route is proved.
    The team page passes no route.
  - `next_action` wording for `setup_in_progress` changes to resuming setup on
    this page.
- **Removed:**
  - The Reserved project, Authorized by, and Readiness tiles.
  - Every explanatory paragraph.
  - Copy server command.
  - The SSH login card, Check this login, Run setup now, and Open in Terminal.
  - The event log.

The phone layout is the same column. The left steps already collapse at 390px.

## Removed native surface

The team-page provisioning entry points go:

- `desktop_run_project_provision` and `desktop_open_project_provision_terminal`
  in `commands.rs`
- their `lib.rs` and `build.rs` registrations
- their autogenerated permission files
- `terminal_argv` and `interactive_ssh_argv` in `server_commands.rs`
- `runDesktopProjectProvision`, `openDesktopProjectProvisionTerminal`,
  `configureDesktopServerOperatorRoute`, and their tests in `desktopRuntime.ts`
  and `web/tests`
- `serverOperatorModeFor` and `serverOperatorProbeMatchesDraft`

Some code stays for incoming transfer: `run_project_provision`, `ssh_argv`,
`probe`, `configured_route`, the transfer Terminal, and
`desktop_run_incoming_project_provision`.

## Transfer route

The team page was the only place to save an SSH route, and transfer still runs
target setup and archive import over it. Decision: `configured_route` returns
an owned `ServerOperatorRoute`. Without a saved route it uses the connection's
own `ssh_target`: `direct_rcp` for `rcp@…`, otherwise `sudo_rcp`. Saved routes
keep working. Transfer still needs password-free sudo until a follow-up moves
transfer target setup onto the backend.

## Docs

- `server-and-machine-operations.md#durable-project-provisioning`: the backend
  runs setup on the authorizer's Set up. The CLI is the admin path.
- `api-web-and-desktop-projections.md`: replace the provisioning paragraph about
  the operator route with `can_start_setup`, `setup_running`, and Set up. The
  route stays for transfer.
- `server.md` §10: the operator route serves project transfer only.

## Checks

- **Python**
  - Test file: `tests/api/test_project_provisioning*.py`, using node ids.
  - Admission returns 409 for completed, cancelled, and missing requests, a
    non-authorizer, `incoming_transfer`, and no coordinator.
  - Two starts produce one run.
  - A run with an injected thread starter reaches `ready_for_review` through the
    real coordinator test double.
  - A closed admission gate stops the walk.
  - `setup_running` is true during a run and false after it.
  - The existing CLI walk tests pass unchanged.
- **Web**
  - Test file: `web/tests/projectSetup.test.mjs`.
  - `ProvisioningStatus` renders Set up only for `can_start_setup`, with no
    route or Terminal controls.
  - Cancel is wired.
  - `npm --prefix web run build`.
- **Rust:** `cargo test` after the removals, plus the transfer tests.
- **Served drive:** on a throwaway team data directory, the browser clicks Set
  up and a real request reaches review. Console, network, and server logs are
  inspected, and the 390px render gets a screenshot.
