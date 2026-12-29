from __future__ import annotations

from datetime import timedelta

# Operational storage retention and query bounds.
SPACE_RUNS_COMPLETED_TTL = timedelta(days=7)
SPACE_RUNNING_MAX_ROWS = 50
CHAT_DOCK_ENDED_EPISODE_LIMIT = 20
LOOP_OVERLAP_MAX_ROWS = 10
LOOP_OVERLAP_MAX_BYTES = 12 * 1024
EPISODE_TIMELINE_EVENT_LIMIT = 400
EPISODE_TIMELINE_PREVIEW_MAX_LENGTH = 500
EPISODE_TIMELINE_HEADLINE_MAX_LENGTH = 240
EPISODE_TIMELINE_ERROR_MAX_LENGTH = 500
AGENT_TASK_LIST_DEFAULT_LIMIT = 20
AGENT_TASK_LIST_MAX_LIMIT = 100
# Chats whose latest turn is still moving or waiting on a person, listed beyond
# the recency limit so the Chats panel never loses one.
AGENT_TASK_LIST_OPEN_CHAT_LIMIT = 50
# How long such a chat's turn stays listed after it finishes, so an open client
# sees the terminal record and marks the result unread.
AGENT_TASK_LIST_FINISHED_CHAT_SECONDS = 600
# A running task's elapsed time and heuristic progress are computed from the
# clock, so its progress token moves on this cadence while any task runs.
TASK_PROGRESS_REFRESH_SECONDS = 5
# A running task's live agent status is written at most this often; a
# compaction or subagent change is written at once.
AGENT_STATUS_WRITE_SECONDS = 1.0
AGENT_STATUS_COMPACTION_LIMIT = 20
AGENT_STATUS_SUBAGENT_LIMIT = 50
AGENT_STATUS_MESSAGE_LIMIT = 20
AGENT_STATUS_MESSAGE_MAX_CHARS = 4000
AGENT_TASK_EVENT_LIST_DEFAULT_LIMIT = 200
AGENT_TASK_EVENT_LIST_MAX_LIMIT = 500
AGENT_TASK_EVENT_RETENTION_COUNT = 200
AGENT_TASK_RECEIPT_LIST_LIMIT = 112
AGENT_TASK_RECEIPT_RETENTION_COUNTS = {
    "summary": 64,
    "diagnostic": 32,
    "trace": 16,
}
AGENT_TASK_ESTIMATE_HISTORY_LIMIT = 100
AGENT_TASK_ESTIMATE_SAMPLE_LIMIT = 20
AGENT_TASK_RECEIPT_MAX_BYTES = 32 * 1024
PROVIDER_LIMIT_SNAPSHOT_MAX_BYTES = AGENT_TASK_RECEIPT_MAX_BYTES // 2
PROVIDER_LIMIT_PROBE_FAILURE_MAX_CHARS = AGENT_TASK_RECEIPT_MAX_BYTES // 32
# Episode ending receipts feed episode reports; they keep their own tighter budget.
EPISODE_RECEIPT_MAX_BYTES = 8 * 1024
TURN_OUTCOME_REASON_MAX_CHARS = 240
TURN_OUTCOME_CORRECTION_MAX_ROUNDS = 1
AGENT_TASK_RESULT_MAX_BYTES = 64 * 1024
# A Space turn's per-project Apply statuses kept on its task result.
SPACE_PROJECT_RESULTS_MAX_COUNT = 64
AGENT_COMMAND_EVENT_MAX_BYTES = 32 * 1024
PATCH_OUTPUT_RETENTION_DAYS = 7
RUN_TRACE_RETENTION_DAYS = 90
WRITING_SESSION_RETENTION_DAYS = 180
WRITING_SESSIONS_PER_PROJECT = 50

# Team enrollment and browser authentication.
TEAM_INVITATION_TTL_DAYS = 7
TEAM_CODE_FAILED_ATTEMPT_LIMIT = 5
TEAM_SESSION_IDLE_DAYS = 14
TEAM_SESSION_TOUCH_INTERVAL_SECONDS = 60
TEAM_PUBLIC_AUTH_REQUEST_MAX_BYTES = 4 * 1024
TEAM_ENROLLMENT_CODE_MAX_LENGTH = 128
TEAM_MEMBER_TOKEN_MAX_LENGTH = 64
TEAM_SESSION_TOKEN_MAX_LENGTH = 80
TEAM_SESSION_LABEL_MAX_LENGTH = 80
TEAM_DEVICE_PAIRING_TTL_MINUTES = 10
TEAM_DEVICE_PAIRING_CODE_MAX_LENGTH = 32
# Exact inventories are rendered into the bounded server CLI contract. Thirty-two
# identifiers fit in one nonsecret field; larger consequence sets must be reduced
# before an operator can confirm them safely.
MEMBER_REMOVAL_PREVIEW_MAX_ITEMS = 32

# Client error events written to the server log (see api/client_events.py).
# The message is cut, never refused, so the line still lands; the per-member
# window keeps a toast loop from flooding the log.
CLIENT_EVENT_MESSAGE_MAX_CHARS = 500
CLIENT_EVENT_VIEW_MAX_CHARS = 40
CLIENT_EVENT_RATE_WINDOW_SECONDS = 60.0
CLIENT_EVENT_RATE_MAX_EVENTS = 20

# Durable canonical chat history queries and summary labels.
CHAT_PAGE_DEFAULT_LIMIT = 50
CHAT_PAGE_MAX_LIMIT = 200
TRANSCRIPT_PAGE_TURNS_MAX = 500
# One cap for a conversation's stored agent name: starting names, self-names, renames.
AGENT_NAME_MAX_CHARS = 35
CHAT_PREVIEW_MAX_CHARS = 240
STEERING_MESSAGE_MAX_CHARS = 32_000
# One provider startup at a time per credential; see agents/credential_gate.py.
# The minimum outlives the provider's first line because neither CLI reports when
# it rotates its refresh token, and that call may follow the first line.
# One waiting attempt, not the whole wait: a waiter retries until it wins. Short
# enough that a queued startup hands its worker thread back well inside
# BACKGROUND_TASKS_SHUTDOWN_TIMEOUT_SECONDS.
PROVIDER_CREDENTIAL_ACQUIRE_SLICE_SECONDS = 0.5
PROVIDER_CREDENTIAL_STARTUP_MIN_HOLD_SECONDS = 2.0
# Generous, because it caps a hold rather than a startup: remote launches add an
# SSH round trip, and expiring mid-startup reopens the very race this closes.
PROVIDER_CREDENTIAL_STARTUP_TIMEOUT_SECONDS = 60.0
PROVIDER_STEER_WRITE_TIMEOUT_SECONDS = 10.0
PROVIDER_STEER_ACK_TIMEOUT_SECONDS = 30.0
PROVIDER_STDERR_DRAIN_TIMEOUT_SECONDS = 2.0
# Protocol setup before a provider takes the prompt (Codex app-server's
# initialize, config, and thread replies). Generous, because it spans the SSH
# handshake and a resumed thread's load; a reply that never comes is a failed
# launch, never an indefinite wait.
PROVIDER_SETUP_TIMEOUT_SECONDS = 300.0
REMOTE_PROVIDER_PID_WAIT_SECONDS = 2.0
REMOTE_PROVIDER_TERM_WAIT_SECONDS = 5.0
REMOTE_PROVIDER_KILL_WAIT_SECONDS = 2.0
REMOTE_PROVIDER_STOP_POLL_SECONDS = 0.05
REMOTE_PROVIDER_STOP_TIMEOUT_SECONDS = 12.0
# Reading a stopped pass's journal gives up only after this long with no bytes
# moving; a journal is as large as its turn, so a slow link that keeps moving is
# given the time the transfer needs.
REMOTE_JOURNAL_IDLE_TIMEOUT_SECONDS = 12.0

# Per-pass execution-host durability; overflow is an explicit incomplete turn.
TURN_JOURNAL_MAX_BYTES = 64 * 1024 * 1024
TURN_JOURNAL_MAX_EVENT_BYTES = 16 * 1024 * 1024
TURN_JOURNAL_MAX_STDERR_BYTES = 1024 * 1024
TURN_JOURNAL_MAX_PATCH_BYTES = 16 * 1024 * 1024
TURN_JOURNAL_MAX_CONTROL_MESSAGES = 1024
TURN_JOURNAL_MAX_WATCHER_FILES = 64
TURN_JOURNAL_MAX_WATCHER_BYTES = 16 * 1024 * 1024
OPEN_PLAN_CARDS_MAX = TURN_JOURNAL_MAX_WATCHER_FILES // 2
REMOTE_RESULT_RECONCILIATION_INTERVAL_SECONDS = 5.0

# Staged agent command mailbox, and the Auto-research broker that fronts it.
# The broker deliberately outwaits the client. Whichever side gives up first owns
# the diagnostic the agent reads, and the client's is the one that correctly says
# "unavailable" rather than blaming the request. Keep the grace positive, or a
# slow RCP starts reporting a perfectly good command as a broker-side failure.
COMMAND_MAILBOX_TIMEOUT_SECONDS = 30.0
COMMAND_MAILBOX_POLL_SECONDS = 0.2
COMMAND_MAILBOX_REMOTE_POLL_SECONDS = 2.0
COMMAND_MAILBOX_RETRY_INITIAL_SECONDS = 0.5
COMMAND_MAILBOX_RETRY_MAX_SECONDS = 30.0
COMMAND_MAILBOX_RETRY_JITTER = 0.25
COMMAND_MAILBOX_STOP_POLL_SECONDS = 0.1
# After Stop or settlement, each drain step gets only this many failed attempts.
COMMAND_MAILBOX_STOP_MAX_FAILED_ATTEMPTS = 3
# A handler whose own SSH call gave no verdict is re-run at most this many more
# times, and only for a turn that checkpoints its responses; then "unavailable".
COMMAND_MAILBOX_HANDLER_MAX_RETRIES = 2
# Reconciliation passes that may retry resuming a saved mailbox after a
# transient read error, before that turn's mailbox is refused for this process.
COMMAND_MAILBOX_RESUME_MAX_ATTEMPTS = 5
COMMAND_BROKER_RESPONSE_GRACE_SECONDS = 5.0
# Keep standalone brokers responsive to stop signals while stdin remains open.
COMMAND_BROKER_STDIN_POLL_SECONDS = 0.2
SHELL_TIMEOUT_DEFAULT_SECONDS = 120
SHELL_TIMEOUT_MIN_MINUTES = 2
SHELL_TIMEOUT_MAX_MINUTES = 120
COMMAND_CLIENT_WAIT_MARGIN_SECONDS = 30
# How long one client invocation waits before it returns "not answered yet".
# Provider shell tools kill long commands (Claude Code's Bash stops at 120 s,
# probed 2026-09-29), so a slow command must return inside that and let the
# agent rerun the same keyed call; RCP keeps working on the request meanwhile.
COMMAND_CLIENT_WAIT_SECONDS = 90.0
# Models listed per provider in the orchestrator's child-profile choices; the
# rest stay valid picks and are named in the provider's documentation or CLI.
CHILD_PROFILE_PROMPT_MAX_MODELS = 20
COMMAND_ASK_POLL_SECONDS = 2.0
ASK_MAX_ATTEMPTS = 3
ASK_TRACKED_CALLS = 32
# Ask pauses 2 s between rounds; SSH mailbox polling adds up to another 2 s
# plus transport time. 10 s tolerates that cadence without a flickering card.
ASK_WAITING_FRESH_SECONDS = 10.0
QUESTION_STORED_MAX_LENGTH = 8_000
CHOICE_STORED_MAX_LENGTH = 1_000
ASK_QUESTION_MAX_LENGTH = 300
ASK_DETAILS_MAX_BYTES = 16 * 1024
PARENT_QUESTION_HOLD_SECONDS = 60
PARENT_QUESTION_HOLD_RETRY_SECONDS = 5.0
ASK_CHOICE_MAX_COUNT = 20
ASK_CHOICE_MAX_LENGTH = 80
ASK_ANSWER_MAX_LENGTH = 16_000
AUTO_RESEARCH_QUESTION_SNAPSHOT_MAX_RECORDS = 32
# Internal answer mail can carry JSON-escaped answer text and every selected choice.
# Public message commands retain their ordinary prose limit.
AUTO_RESEARCH_MAIL_BODY_MAX_LENGTH = (
    6
    * (
        ASK_ANSWER_MAX_LENGTH
        + ASK_CHOICE_MAX_COUNT * CHOICE_STORED_MAX_LENGTH
        + ASK_QUESTION_MAX_LENGTH
    )
    + 1024
)
QUESTION_SNAPSHOT_MAX_RECORDS = 32
QUESTION_SNAPSHOT_INLINE_BYTES = 8_000
# A signed broker refusal notice; the broker writes at most this many per turn.
COMMAND_REJECTION_NOTICE_MAX_BYTES = 8 * 1024
COMMAND_REJECTION_NOTICE_MAX_COUNT = 20
AUTO_RESEARCH_PROMPT_FILE_MAX_BYTES = 16 * 1024
AUTO_RESEARCH_APPLY_MAX_PER_TURN = 32
AUTO_RESEARCH_FORK_STATUS_MAX_ROWS = 32
# One turn's in-turn Applies plus the end-of-turn settlement disposition. The
# capture side and the storage side must agree, so it is derived once here.
GRAPH_UPDATE_HISTORY_MAX_COUNT = AUTO_RESEARCH_APPLY_MAX_PER_TURN + 1

# Temporary agent-created preview artifacts.
ARTIFACT_PREVIEW_MAX_BYTES = 2 * 1024 * 1024
ARTIFACT_PREVIEW_MAX_LINES = 10_000
CHAT_ARTIFACT_MAX_COUNT = 8
ARTIFACT_VIEWER_STATE_REFRESH_MS = 2000
ARTIFACT_DISPLAY_TITLE_MAX_CHARS = 240
# Runtime error summaries use UTF-16 code units, as measured by JavaScript.
ARTIFACT_ERROR_MAX_CHARS = 1024
ARTIFACT_ERROR_INTERVAL_MS = 1000
# An artifact shown inside a reply has a frame this tall from before it loads, so
# loading never moves the chat; taller content scrolls inside it. The web mirrors it.
ARTIFACT_INLINE_HEIGHT_PX = 480
# Selections one chat turn may carry from an artifact viewer; the web mirrors it.
ARTIFACT_CONTEXT_MAX_SELECTIONS = 50
# A boxed region of an image artifact is cropped for the agent, scaled to fit this side.
ARTIFACT_CROP_MAX_SIDE = 1200
# A larger image is not decoded to crop; its boxes travel as positions only.
ARTIFACT_CROP_MAX_PIXELS = 25_000_000
CHAT_ARTIFACT_MAX_FILE_BYTES = 16 * 1024 * 1024
CHAT_ARTIFACT_MAX_TOTAL_BYTES = 32 * 1024 * 1024
# One paid Auto-research mail wake carries only this bounded prefix. The byte limit
# stays well inside the reusable stage mailbox's per-file artifact ceiling.
AUTO_RESEARCH_MAIL_MAX_MESSAGES = 64
AUTO_RESEARCH_MAIL_MAX_BYTES = min(1024 * 1024, CHAT_ARTIFACT_MAX_FILE_BYTES)
AGENT_MAIL_DISPLAY_LIMIT = 200
# Let settlements that land together coalesce and let a graph-condition wake fired by the
# same settlement claim the notices first; every lifecycle wake waits at most this long.
AUTO_RESEARCH_LIFECYCLE_WAKE_GRACE_SECONDS = 5.0
AUTO_RESEARCH_LIFECYCLE_MAX_NOTICES = 50
AUTO_RESEARCH_LIFECYCLE_MAX_BYTES = 256 * 1024
# One authorized Auto-research turn may allocate this many child Experiments.
AUTO_RESEARCH_CHILD_EXPERIMENTS_PER_INVOCATION = 5
# Temporary human-provided chat inputs. Keep these independent from output artifact
# limits even while their initial bounds happen to be the same.
PROJECT_REFERENCE_NODE_MAX_BYTES = 256 * 1024
CHAT_ATTACHMENT_MAX_COUNT = 8
CHAT_ATTACHMENT_MAX_FILE_BYTES = 16 * 1024 * 1024
CHAT_ATTACHMENT_MAX_TOTAL_BYTES = 32 * 1024 * 1024
RUN_STAGE_RETENTION_DAYS = 7
PROVIDER_SESSION_RETENTION_DAYS = 30
PROVIDER_SESSION_SWEEP_INTERVAL_SECONDS = 86400
PROVIDER_SESSION_SWEEP_BATCH = 500
PROVIDER_AUTO_UPDATE_INTERVAL_SECONDS = 86400
PROVIDER_UPDATE_LAUNCH_POLL_SECONDS = 1.0
PROVIDER_UPDATE_TIMEOUT_SECONDS = 15 * 60.0
PROVIDER_UPDATE_PROBE_TIMEOUT_SECONDS = 30.0
PROVIDER_SESSION_SWEEP_RETRY_BATCH = 100
PROVIDER_SESSION_SWEEP_MAX_ATTEMPTS = 5
PROVIDER_SESSION_SWEEP_CHUNK = 10
PROVIDER_SESSION_DELETE_TIMEOUT_SECONDS = 30
PROVIDER_SESSION_SSH_TIMEOUT_CAP_SECONDS = 900


def provider_session_ssh_timeout(count: int) -> float:
    """One SSH deletion call: each id may take two provider calls, plus connection slack."""
    return min(
        PROVIDER_SESSION_DELETE_TIMEOUT_SECONDS * 2 * count + 60,
        PROVIDER_SESSION_SSH_TIMEOUT_CAP_SECONDS,
    )


REMOTE_ARTIFACT_READ_TIMEOUT_SECONDS = 30

# Human-requested repository source previews. These bytes are held only for the
# request and are never copied into RCP storage.
REPOSITORY_PREVIEW_MAX_BYTES = 2 * 1024 * 1024
REPOSITORY_PREVIEW_TIMEOUT_SECONDS = 30
# Lines kept on each side of a cited line when the file exceeds the byte limit.
REPOSITORY_PREVIEW_WINDOW_LINES = 100

CODE_FILE_MAX_BYTES = 2 * 1024 * 1024
CODE_VIEW_MAX_BYTES = CHAT_ARTIFACT_MAX_FILE_BYTES
CODE_TREE_MAX_FILES = 20_000
CODE_SEARCH_MAX_MATCHES = 200
CODE_SEARCH_LINE_CHARS = 240
CODE_QUERY_MAX_CHARS = 200
CODE_GIT_TIMEOUT_SECONDS = 20
CODE_HOST_TIMEOUT_SECONDS = 30
CODE_CHANGES_MAX_FILES = 2_000
CODE_DIFF_MAX_LINES = 5_000
CODE_COMMIT_MESSAGE_MAX_CHARS = 20_000
# A commit runs the repository's own hooks, and a push its remote's.
CODE_GIT_WRITE_TIMEOUT_SECONDS = 300
COMPUTE_JOB_LAUNCH_TIMEOUT_SECONDS = 20
COMPUTE_JOB_STATUS_TIMEOUT_SECONDS = 10
COMPUTE_PROBE_TIMEOUT_SECONDS = 15
COMPUTE_PROBE_JOB_SECONDS = 0.5
COMPUTE_JOB_LOG_TAIL_MAX_BYTES = 64 * 1024
# A helper launch re-checks its job once after this delay so startup failures
# (port in use, bad path) reach the agent in the launch response.
COMPUTE_JOB_STARTUP_CHECK_SECONDS = 2.0
COMPUTE_JOB_STARTUP_LOG_TAIL_BYTES = 2048
COMPUTE_JOB_LABEL_MAX_CHARS = 80
COMPUTE_JOBS_PER_PROJECT_LIST_LIMIT = 100
COMPUTE_JOB_DIAGNOSTIC_MAX_CHARS = 600
COMPUTE_JOB_POLL_INTERVAL_SECONDS = 0.05
REMOTE_RUN_STAGE_COMMAND_TIMEOUT_SECONDS = 60
# A probe resolves identity/facility, then may try mirrored and cooperative jobs.
# Each job includes root setup, launch, polling (including one in-flight pair
# of status/file reads past the poll deadline), log read, cancel and cleanup.
_COMPUTE_PROBE_RESPONSE_TIMEOUT_SECONDS = 4 * COMPUTE_JOB_STATUS_TIMEOUT_SECONDS + 2 * (
    7 * COMPUTE_JOB_STATUS_TIMEOUT_SECONDS
    + COMPUTE_JOB_LAUNCH_TIMEOUT_SECONDS
    + COMPUTE_PROBE_TIMEOUT_SECONDS
    + COMPUTE_JOB_POLL_INTERVAL_SECONDS
)
# Outwait cwd resolution, two mailbox listings, request read and response write;
# two probes if the first binding goes stale; both launch resolutions and the
# final launch/receipt or cleanup. The existing client/broker share this budget.
COMPUTE_COMMAND_TIMEOUT_SECONDS = (
    5 * REMOTE_RUN_STAGE_COMMAND_TIMEOUT_SECONDS
    + 2 * _COMPUTE_PROBE_RESPONSE_TIMEOUT_SECONDS
    + 10 * COMPUTE_JOB_STATUS_TIMEOUT_SECONDS
    + COMPUTE_JOB_LAUNCH_TIMEOUT_SECONDS
    # The startup check: its delay, then one refresh (alive + three reads) and a log read.
    + COMPUTE_JOB_STARTUP_CHECK_SECONDS
    + 5 * COMPUTE_JOB_STATUS_TIMEOUT_SECONDS
    + COMMAND_BROKER_RESPONSE_GRACE_SECONDS
)
# One page of the machine folder picker and setup's repository browser. Names
# are filtered before paging, so every directory is reachable.
MACHINE_DIRECTORY_PAGE_SIZE = 200
SSH_REPOSITORY_BROWSER_TIMEOUT_SECONDS = 20

# Live patch self-validation through the run-stage file mailbox.
PATCH_SELF_CHECK_MAX_COUNT = 6
PATCH_SELF_CHECK_POLL_SECONDS = 0.2
PATCH_SELF_CHECK_TIMEOUT_SECONDS = 30
PATCH_SELF_CHECK_MAX_REQUEST_BYTES = 16 * 1024 * 1024
PENDING_CHANGE_MAX_PATCH_BYTES = 1024 * 1024
PENDING_CHANGE_CACHE_ENTRIES = 256

# Scratch-only correction rounds in the recovery ladder. Work and the
# Auto-research worker each hand validation errors back to the same live session at
# most this many times before the run is rejected. One number, one policy: raising it
# here raises it everywhere, which is the point.
PATCH_CORRECTION_MAX_ROUNDS = 2

# The Experiment loop hands a rejected watcher folder back this many times. A
# correction round is cheap beside the long turn a final handoff failure throws away.
EXPERIMENT_LOOP_WATCH_CORRECTION_MAX_ROUNDS = 3

# Durable external-work watchers.
WATCHER_CHECK_TIMEOUT_SECONDS = 15
WATCHER_POLL_INTERVAL_SECONDS = 5
EPISODE_REPORT_STALL_SECONDS = 300
CONSOLIDATION_AUTHORIZATION_DAYS = 30
CONSOLIDATION_POLL_SECONDS = 60
CONSOLIDATION_EXPIRY_NOTICE_DAYS = 3
# Nights shown in the Nightly consolidation card's recent strip.
CONSOLIDATION_RECENT_NIGHTS = 7
ACCEPTANCE_AGENT_JOB_SECONDS = 2.0
WATCHER_CHECK_WORKERS = 4
WATCHER_ERROR_MAX_CHARS = 4000
WATCHER_HEALTHY_INTERVAL_SECONDS = 2 * 60
WATCHER_ERROR_BACKOFF_SECONDS = (2 * 60, 4 * 60, 8 * 60, 15 * 60, 30 * 60)
WATCHER_SCHEDULE_JITTER_RATIO = 0.10
WATCHER_GROUP_DIAGNOSTIC_ERROR_COUNT = 5
WATCHER_MAX_WAIT_SECONDS = 7 * 24 * 3600
WATCHER_MAX_CHECK_INS = 5
WATCHER_ERROR_STREAK_WAKE_SECONDS = 24 * 3600

# Agent context budgets.
CHAT_CONVERSATION_LIMIT = 120
RUN_INLINE_SESSION_LIMIT = 40
RUN_INLINE_SESSION_BYTES = 12 * 1024

# Rebuildable display/source caches and remote source operations.
PROJECT_DISPLAY_SNAPSHOT_MAX_BYTES = 16 * 1024 * 1024
REMOTE_STATE_HEAD_PROBE_TIMEOUT_SECONDS = 5.0
REMOTE_STATE_RECONCILE_WINDOW_SECONDS = 2.0
# Background capture cadence; display reads retain the last good generation on failure.
REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS = 10.0
REMOTE_STATE_CLIENT_LEASE_SECONDS = 60.0
REMOTE_SOURCE_CACHE_TTL_SECONDS = 30 * 24 * 60 * 60
REMOTE_SOURCE_CACHE_MAX_COUNT = 256
REMOTE_SOURCE_CACHE_MAX_BYTES = 1024 * 1024 * 1024
SESSION_SLICE_CACHE_TTL_SECONDS = 14 * 24 * 60 * 60
SESSION_SLICE_CACHE_MAX_COUNT = 512
PROJECT_TRANSFER_SOURCE_PROBE_TIMEOUT_SECONDS = 30
PROJECT_TRANSFER_GIT_TIMEOUT_SECONDS = 600
PROJECT_TRANSFER_GIT_OUTPUT_MAX_BYTES = 16 * 1024 * 1024
SESSION_SLICE_CACHE_MAX_BYTES = 512 * 1024 * 1024
REMOTE_SOURCE_OPERATION_TIMEOUT_SECONDS = 180
SOURCE_ORIGINAL_COPY_BUFFER_BYTES = 1024 * 1024

# Personal-to-team transfer archives fail visibly when an inventory or diagnostic
# cannot be represented. Scientific payload bytes have no aggregate size ceiling;
# later capture/relay owners stream them with this fixed buffer instead.
PROJECT_TRANSFER_INVENTORY_MAX_ENTRIES = 100_000
PROJECT_TRANSFER_DIAGNOSTIC_MAX_COUNT = 128
PROJECT_TRANSFER_DIAGNOSTIC_MAX_CHARS = 4000
PROJECT_TRANSFER_MANIFEST_MAX_BYTES = 64 * 1024 * 1024
PROJECT_TRANSFER_COPY_BUFFER_BYTES = 1024 * 1024
PROJECT_TRANSFER_STABLE_READ_ATTEMPTS = 3

# SSH clients notice a dead peer within about a minute after a network change.
SSH_SERVER_ALIVE_INTERVAL_SECONDS = 15
SSH_SERVER_ALIVE_COUNT_MAX = 4

# How long a multiplexed master outlives its last client. The window only
# spares a follow-up call the cost of a fresh handshake; it never shortens a
# call in progress, because the timer does not run while a client is attached.
SSH_CONTROL_PERSIST_SECONDS = 60
# Asking a leftover mux socket whether anyone is still listening is a local
# connect, so anything slower than this is a socket that cannot answer.
SSH_CONTROL_PROBE_TIMEOUT_SECONDS = 1.0

# A run keeps its own SSH connection, so a dropped link ends that run and not
# its neighbours. It still ends it for a reason that has nothing to do with the
# work, so RCP reattempts such a turn a bounded number of times and then leaves
# it to a human, because a link still down after the last wait is not a
# transient stall. The waits grow so a host rebooting or a laptop changing
# networks has time to come back.
AGENT_TRANSPORT_RETRY_LIMIT = 3
AGENT_TRANSPORT_RETRY_BACKOFF_SECONDS = (30.0, 120.0, 600.0)

# A laptop sleeping with its lid closed still wakes for a few seconds at a time,
# too briefly to finish a remote launch (median 8 s, p90 14 s). Automatic
# launches wait until the machine has stayed awake this long since it last
# slept. Growth in the gap between a sleep-counting clock and a clock that
# skips sleep past the tolerance is a sleep; less is clock-read jitter.
AUTOMATIC_LAUNCH_AWAKE_SECONDS = 30.0
SLEEP_DETECTION_TOLERANCE_SECONDS = 2.0

# Canonical-state advisory lock acquisition and holder lifecycle.
STATE_LOCK_ATTEMPT_TIMEOUT_SECONDS = 30.0
# A read-side snapshot refresh gives up on a lock another run holds instead of
# blocking every reader of the project behind one stuck writer.
STATE_LOCK_REFRESH_WAIT_TIMEOUT_SECONDS = 20.0
STATE_LOCK_HOLDER_STOP_TIMEOUT_SECONDS = 5.0
STATE_LOCK_POLL_INTERVAL_SECONDS = 0.2
# A human's Apply again gives up on the agent-run lock rather than holding the
# request open behind a long graph-writing run.
APPLY_AGAIN_RUN_LOCK_WAIT_SECONDS = 20.0
# Holder-enforced liveness tolerates command round trips and missed heartbeats.
STATE_LOCK_HOLDER_HEARTBEAT_INTERVAL_SECONDS = 10.0
STATE_LOCK_HOLDER_HEARTBEAT_TIMEOUT_SECONDS = 60.0

# Server and frontend-build lifecycle timings.
# Replacement outwaits request grace, both watcher joins, and background shutdown.
SERVER_SHUTDOWN_TIMEOUT_SECONDS = 60.0
# Request grace leaves room for lifespan teardown within the replacement window.
SERVER_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 10
# Idle connections outlive the client's own idle timeout, so WebKit never sends a
# POST on a socket the server just closed; it reports that as an outage.
SERVER_KEEP_ALIVE_TIMEOUT_SECONDS = 75
# After uvicorn returns, request threads still in a bounded remote call get this
# long; then the process ends while it still holds its instance lock.
SERVER_THREAD_DRAIN_TIMEOUT_SECONDS = 5.0
BACKGROUND_TASKS_SHUTDOWN_TIMEOUT_SECONDS = 7.0
PROJECT_SETUP_SHUTDOWN_TIMEOUT_SECONDS = 7.0
# Project deletion waits this long for stopped task workers to exit; it covers
# one remote provider stop (REMOTE_PROVIDER_STOP_TIMEOUT_SECONDS) plus SSH setup.
PROJECT_DELETION_STOP_TIMEOUT_SECONDS = 30.0
# After an accepted cancel, Delete re-runs each job's saved check until it stops
# reporting running; a scheduler cancel is asynchronous, so a job can lag it.
PROJECT_DELETION_CANCEL_CONFIRM_SECONDS = 20.0
PROJECT_DELETION_CANCEL_CONFIRM_INTERVAL_SECONDS = 2.0
SERVER_LOCK_DEFAULT_TIMEOUT_SECONDS = 0.0
SERVER_LOCK_OWNER_READ_ATTEMPTS = 10
SERVER_LOCK_POLL_INTERVAL_SECONDS = 0.05
SERVER_HEALTH_REQUEST_TIMEOUT_SECONDS = 2
SERVER_INSTALL_PROBE_TIMEOUT_SECONDS = 30.0
SERVER_SUPERVISOR_COMMAND_TIMEOUT_SECONDS = 2 * 60 * 60.0
SERVER_INSTALL_ACCOUNT_TIMEOUT_SECONDS = 300.0
SERVER_INSTALL_SOURCE_TIMEOUT_SECONDS = 300.0
SERVER_INSTALL_BUILD_TIMEOUT_SECONDS = 30 * 60.0
SERVER_UPDATE_REHEARSAL_TIMEOUT_SECONDS = 30 * 60.0
SERVER_UPDATE_CHECKPOINT_TIMEOUT_SECONDS = 30 * 60.0
SERVER_INSTALL_SERVICE_TIMEOUT_SECONDS = 60.0
SERVER_INSTALL_HEALTH_TIMEOUT_SECONDS = 15.0
SERVER_INSTALL_HEALTH_POLL_INTERVAL_SECONDS = 0.25
SERVER_INSTALL_HEALTH_RESPONSE_MAX_BYTES = 64 * 1024
SERVER_GIT_CREDENTIAL_TIMEOUT_SECONDS = 30.0
SERVER_GIT_PROBE_TIMEOUT_SECONDS = 120.0
SERVER_PROJECT_CHECKOUT_TIMEOUT_SECONDS = 120.0
PROJECT_PROVISION_CANCEL_WAIT_SECONDS = 5.0
SERVER_BACKUP_CONFIGURATION_TIMEOUT_SECONDS = 30.0
SERVER_RESTORE_DECRYPT_TIMEOUT_SECONDS = 30 * 60.0
SERVER_CONTROL_IO_TIMEOUT_SECONDS = 5.0
SERVER_CONTROL_BACKUP_CAPTURE_TIMEOUT_SECONDS = 30 * 60.0
SERVER_CONTROL_UPDATE_MAINTENANCE_TIMEOUT_SECONDS = 2 * 60 * 60.0
SERVER_CONTROL_UPDATE_VERIFY_TIMEOUT_SECONDS = 5 * 60.0
SERVER_CONTROL_PROVIDER_CHECK_TIMEOUT_SECONDS = 60.0
# Machine and facility discovery, a probe job start, observation, and cleanup, with the
# mirrored-containment fallback running the job probe twice.
SERVER_CONTROL_COMPUTE_PROBE_TIMEOUT_SECONDS = 180.0
SERVER_CONTROL_PROJECT_PROVISION_TIMEOUT_SECONDS = 30 * 60.0
SERVER_CONTROL_ACCEPT_POLL_INTERVAL_SECONDS = 0.2
SERVER_CONTROL_STOP_TIMEOUT_SECONDS = 5.0
SERVER_WEB_BUILD_MAX_FILES = 8192
SERVER_WEB_BUILD_MAX_BYTES = 512 * 1024 * 1024
# Doctor reads at most the newest entries and characters of rcp.service's journal
# within the window. A minute-by-minute failure fills the count in five minutes;
# a once-a-night failure stays a warning.
SERVER_DOCTOR_LOG_WINDOW_SECONDS = 24 * 60 * 60
SERVER_DOCTOR_LOG_MAX_ENTRIES = 20_000
SERVER_DOCTOR_LOG_MAX_CHARS = 16 * 1024 * 1024
SERVER_DOCTOR_RECURRING_ERROR_COUNT = 5
SERVER_DOCTOR_LOG_MAX_SIGNATURES = 5

# Online team-server backup capture. Entry and diagnostic limits fail a capture
# visibly; they never truncate scientific history and call the result complete.
BACKUP_INVENTORY_MAX_ENTRIES = 100_000
BACKUP_STABLE_READ_ATTEMPTS = 3
BACKUP_COPY_BUFFER_BYTES = 1024 * 1024
# Keep idle WAL handles below the common 256-file-descriptor soft limit.
STORAGE_IDLE_CONNECTION_LIMIT = 32
BACKUP_SQLITE_PAGES_PER_STEP = 256
BACKUP_SQLITE_BUSY_SLEEP_SECONDS = 0.01
BACKUP_RECEIPT_MAX_BYTES = 64 * 1024 * 1024
BACKUP_REMOTE_EXPORT_TIMEOUT_SECONDS = 30 * 60.0
BACKUP_DIAGNOSTIC_MAX_COUNT = 128
BACKUP_DIAGNOSTIC_MAX_CHARS = 4000
# Keep one failed plaintext capture for diagnosis; a protected run removes it.
BACKUP_RETAINED_FAILED_CAPTURES = 1
BROWSER_OPEN_DELAY_SECONDS = 0.7
WEB_BUILD_TIMEOUT_SECONDS = 60.0
WEB_BUILD_STOP_TIMEOUT_SECONDS = 5.0
WEB_BUILD_POLL_INTERVAL_SECONDS = 0.05

# Bounded conversation worktree Git/SSH operations.
WORKTREE_GIT_TIMEOUT_SECONDS = 30

SERVER_SUPERVISOR_PROJECTION_MAX_BYTES = 16 * 1024

SERVER_SUPERVISOR_CHILD_STOP_TIMEOUT_SECONDS = 5.0
SERVER_SUPERVISOR_CHILD_WAIT_MIN_SECONDS = 0.1
SERVER_SUPERVISOR_PIPE_CHUNK_BYTES = 64 * 1024

PROVIDER_LOGIN_DETAIL_MAX_CHARS = 500
PROVIDER_LOGIN_LIMIT_HINT_SECONDS = 5 * 60 * 60
PROVIDER_LIMIT_PROBE_TIMEOUT_SECONDS = 30.0
LIMIT_RESET_MIN_SECONDS = 60
LIMIT_RESUME_RETRY_SECONDS = 60
LIMIT_RESUME_DEFER_MAX = 60
LIMIT_AUTO_RESUME_MAX = 3
# A device-code sign-in the human never finishes is abandoned after this long;
# the provider's own code expires on the same order.
PROVIDER_SIGN_IN_TIMEOUT_SECONDS = 15 * 60
#: How long a canceled device sign-in may take to end before RCP stops it.
PROVIDER_SIGN_IN_CANCEL_GRACE_SECONDS = 5
PROVIDER_SIGN_OUT_TIMEOUT_SECONDS = 60
PROVIDER_LOGIN_GATE_WAIT_SECONDS = 10.0
PROVIDER_TOKEN_PLACEMENT_TIMEOUT_SECONDS = 60
PROVIDER_TOKEN_MAX_CHARS = 4096
# A Claude setup token carries no expiry RCP can read; its documented lifetime
# is about one year, so the UI warns from eleven months after the paste.
PROVIDER_CLAUDE_TOKEN_ESTIMATED_LIFETIME_DAYS = 335

# A minimal authenticated sign-in request can outlast a metadata probe.
PROVIDER_LOGIN_VERIFY_TIMEOUT_SECONDS = 60

# Member terminal lifetime and bounded in-memory transport; no byte log is stored.
TERMINAL_IDLE_TIMEOUT_SECONDS = 30 * 60
TERMINAL_SWEEP_INTERVAL_SECONDS = 5.0
# Output admission is rechecked on this interval rather than per PTY chunk.
TERMINAL_OUTPUT_ADMISSION_INTERVAL_SECONDS = 1.0
TERMINAL_LAUNCH_TIMEOUT_SECONDS = 15.0
TERMINAL_PROBE_TIMEOUT_SECONDS = 30.0
TERMINAL_PROBE_COMMAND_TIMEOUT_SECONDS = 5.0
TERMINAL_PROBE_WORKERS = 4
# Probes run on their own threads, not the interpreter's shared default pool,
# which the rest of the application uses for every other blocking call. A probe
# cannot be stopped once it is in its thread, so one abandoned by a refresh
# runs out its own timeout above; on the shared pool a burst of refreshes
# against unreachable machines could therefore hold up unrelated work. This
# bounds what probes can hold, with room above the admitted count for the ones
# a burst abandons, so the newest answer still finds a thread.
TERMINAL_PROBE_THREADS = 16
TERMINAL_STOP_TIMEOUT_SECONDS = 5.0
# Stops run on their own threads, not the interpreter's shared default pool,
# which the rest of the application uses for every other blocking call. Ending
# a project's worth of shells at once is only as concurrent as the pool it runs
# on, and a stop against a machine that has gone spends its own timeout while
# its caller holds the instance lock. This admits a realistic project's worth
# at once; beyond it they still queue, but never behind unrelated work.
TERMINAL_STOP_THREADS = 32
# Startup reconciles every record at once, but their stops run in a shared
# thread pool, so enough unreachable records still queue into timeout-sized
# batches. This bounds what they can cost the boot; whatever has not finished
# keeps its record and blocks its repository, and a later attempt retries it.
TERMINAL_STARTUP_RECONCILE_TIMEOUT_SECONDS = 30.0
TERMINAL_POLL_INTERVAL_SECONDS = 0.05
TERMINAL_OUTPUT_BUFFER_BYTES = 256 * 1024
TERMINAL_SUBSCRIBER_QUEUE_SIZE = 64
TERMINAL_IO_CHUNK_BYTES = 16 * 1024
TERMINAL_MAX_DIMENSION = 1000

# Public release metadata polling, shared by the app and the explicit doctor lookup.
RELEASE_CHECK_START_DELAY_SECONDS = 5.0
RELEASE_CHECK_INTERVAL_SECONDS = 6 * 60 * 60
# A route looks GitHub up again past this age, so opening a space shows the
# real status; the refresh button uses the shorter bound.
RELEASE_CHECK_FRESH_SECONDS = 10 * 60
RELEASE_CHECK_REFRESH_SECONDS = 60
RELEASE_CHECK_DEADLINE_SECONDS = 10.0
RELEASE_CHECK_MAX_BYTES = 256 * 1024
RELEASE_CHECK_MAX_REDIRECTS = 3
PROVIDER_LATEST_CHECK_INTERVAL_SECONDS = 86400
PROVIDER_LATEST_DEADLINE_SECONDS = 10.0
PROVIDER_LATEST_MAX_BYTES = 1_048_576

# Notification reconciliation and desktop at-least-once delivery.
NOTIFICATION_RECHECK_SECONDS = 15.0
NOTIFICATION_TTL_SECONDS = 24 * 60 * 60
NOTIFICATION_RETRY_BASE_SECONDS = 15.0
NOTIFICATION_RETRY_MAX_SECONDS = 60 * 60
NOTIFICATION_STOP_TIMEOUT_SECONDS = 5.0
# Web Push: one outgoing request per device and item, to an allowlisted service.
WEB_PUSH_CONNECT_TIMEOUT_SECONDS = 5.0
WEB_PUSH_REQUEST_TIMEOUT_SECONDS = 10.0
WEB_PUSH_MAX_ENDPOINT_BYTES = 2048
WEB_PUSH_MAX_ORIGIN_BYTES = 512
WEB_PUSH_VAPID_LIFETIME_SECONDS = 12 * 60 * 60
# The personal phone listener stops once no pairing code is live.
PHONE_LISTENER_POLL_SECONDS = 2.0
PHONE_ACCESS_COMMAND_TIMEOUT_SECONDS = 10.0
PHONE_ACCESS_DAEMON_START_TIMEOUT_SECONDS = 15.0
PHONE_ACCESS_LOGIN_URL_TIMEOUT_SECONDS = 15.0
PHONE_ACCESS_SIGN_IN_WAIT_SECONDS = 600
PHONE_ACCESS_SERVE_TIMEOUT_SECONDS = 30.0
PHONE_ACCESS_POLL_SECONDS = 0.2
PHONE_ACCESS_STOP_TIMEOUT_SECONDS = 5.0
PHONE_ACCESS_API_TIMEOUT_SECONDS = 15.0
PHONE_ACCESS_TOKEN_MAX_LENGTH = 256
PHONE_ACCESS_DOWNLOAD_TIMEOUT_SECONDS = 300
PHONE_ACCESS_MAX_TARBALL_BYTES = 256 * 1024 * 1024

ARTIFACT_RECENT_VERSIONS = 5
ARTIFACT_MAX_VERSION_BYTES = 128 * 1024 * 1024

# Background import bounds and durable retry backoff for legacy artifact sources.
ARTIFACT_IMPORT_BATCH_SIZE = 16
ARTIFACT_IMPORT_RETRY_SECONDS = 30
ARTIFACT_IMPORT_MAX_RETRY_SECONDS = 3600

# Live artifact declarations, bounded reads, viewer refresh, and final capture retries.
# Serialized UTF-8 envelopes; graphs are complete or return an error, never clipped.
LIVE_ARTIFACT_GRAPH_MAX_BYTES = 2 * 1024 * 1024
LIVE_ARTIFACT_MESSAGE_MAX_BYTES = 4 * 1024 * 1024
LIVE_ARTIFACT_MAX_NEEDS = 16
LIVE_ARTIFACT_MAX_ROWS = 1000
LIVE_ARTIFACT_MAX_BYTES = 256 * 1024
LIVE_ARTIFACT_MAX_FILES = 128
LIVE_ARTIFACT_MAX_TOTAL_BYTES = 1024 * 1024
# Directory entries one folder source may list per refresh, across its whole walk.
LIVE_ARTIFACT_MAX_SCANNED_ENTRIES = 10_000
LIVE_ARTIFACT_MAX_PATTERN_SEGMENTS = 8
LIVE_ARTIFACT_MAX_PATTERN_CHARS = 256
LIVE_ARTIFACT_LOG_TAIL_LINES = 100
LIVE_ARTIFACT_REFRESH_SECONDS = 2
LIVE_ARTIFACT_SSH_REFRESH_SECONDS = 10
LIVE_ARTIFACT_RETRY_SECONDS = 30
LIVE_ARTIFACT_MAX_RETRY_SECONDS = 3600
LIVE_ARTIFACT_MAX_CAPTURE_ATTEMPTS = 8

# State transfer capability negotiation and one complete snapshot transfer.
STATE_TRANSFER_PROBE_TIMEOUT_SECONDS = 15
STATE_TRANSFER_TIMEOUT_SECONDS = 120
# One run stage's queued inputs, which can include a provider-history inventory.
RUN_STAGE_INPUT_TRANSFER_TIMEOUT_SECONDS = 180
# A transfer that dies mid-stream is retried this many times in all, with capped
# backoff; each retry re-sends the same bytes to the same destination.
STATE_TRANSFER_ATTEMPTS = 3
STATE_TRANSFER_RETRY_INITIAL_SECONDS = 1.0
STATE_TRANSFER_RETRY_MAX_SECONDS = 8.0
STATE_TRANSFER_STDERR_BYTES = 4096

# How often the keep-awake idle hold re-reads RCP's work.
MACHINE_POWER_PASS_SECONDS = 10

# Machine-local macOS keep-awake safety bounds; never user-configurable.
MACHINE_POWER_HEARTBEAT_STALE_SECONDS = 60
MACHINE_POWER_BATTERY_FLOOR = 20
MACHINE_POWER_COMMAND_TIMEOUT_SECONDS = 5
MACHINE_POWER_ADMIN_TIMEOUT_SECONDS = 120
MACHINE_POWER_WATCHDOG_INTERVAL_SECONDS = 1

# Evidence flags retain bounded findings and execution-host source locators.
EVIDENCE_FLAG_ADDRESS_BATCH_MAX = 10
EVIDENCE_FLAG_FINDING_MAX_CHARS = 400
EVIDENCE_FLAG_SOURCE_MAX_CHARS = 1000

# Project groups are space-local labels over related projects.
PROJECT_GROUP_NAME_MAX_CHARS = 120

# The memory index is notes, independent of graph authority.
MEMORY_INDEX_MAX_BYTES = 32 * 1024
# A migrated lesson's index title is its first line, capped so one lesson cannot fill the index.
MEMORY_MIGRATED_TITLE_MAX_CHARS = 120

# In-memory dictation uploads and bounded service calls.
TRANSCRIPTION_AUDIO_MAX_BYTES = 4 * 1024 * 1024
TRANSCRIPTION_KEY_MAX_CHARS = 4096
TRANSCRIPTION_OUTBOUND_SECONDS = 60.0
TRANSCRIPTION_RESPONSE_MAX_BYTES = 1024 * 1024
TRANSCRIPTION_CONCURRENT_PER_MEMBER = 2
TRANSCRIPTION_UPLOAD_SECONDS = 15.0
TRANSCRIPTION_ERROR_MAX_CHARS = 500

# Standby voice lifetime (enforced by the page) and bounded session setup.
# The member picks the idle limit in minutes, within this range.
VOICE_IDLE_MINUTES_DEFAULT = 5
VOICE_IDLE_MINUTES_MIN = 1
VOICE_IDLE_MINUTES_MAX = 60
VOICE_HARD_CAP_SECONDS = 1800
VOICE_CONFIRM_TIMEOUT_SECONDS = 60
VOICE_COMMENTARY_MAX_CHARS = 240
VOICE_TOOLS_MAX_BYTES = 64 * 1024
VOICE_SDP_MAX_CHARS = 64 * 1024
VOICE_PLAYBOOK_MAX_CHARS = 8 * 1024

# Pull-only digest projector lifecycle.
DIGEST_RECHECK_SECONDS = 10.0
DIGEST_STOP_TIMEOUT_SECONDS = 10.0

# Landing counts are a lower bound when this latest-event window is full.
DIGEST_LANDING_EVENT_LIMIT = 1000

# Personal sign-in capabilities expire even if the backend remains running.
OWNER_SIGN_IN_TTL_MINUTES = 10

# RCP closes a host browser no turn has held for this long.
BROWSER_SESSION_IDLE_SECONDS = 1800
# An agent's artifact preview exits on its own after this long without a request,
# since a Discuss shell may not be allowed to kill it.
ARTIFACT_PREVIEW_IDLE_SECONDS = 120
BROWSER_SESSION_START_TIMEOUT_SECONDS = 60
BROWSER_SESSION_CLOSE_TIMEOUT_SECONDS = 30
BROWSER_READINESS_TIMEOUT_SECONDS = 60
BROWSER_INSTALL_TIMEOUT_SECONDS = 900
BROWSER_MAX_SESSIONS_PER_HOST = 8

# Per-launch secret-hiding policy and per-machine folder payload bounds.
HIDDEN_READ_PATH_MAX_LENGTH = 4096
HIDDEN_READ_PATH_MAX_COUNT = 256
# A machine's own folders join the defaults in one scope, so they get a smaller share.
HIDDEN_READ_MACHINE_FOLDER_MAX_COUNT = 64
HIDDEN_READ_ENV_NAME_MAX_LENGTH = 256
HIDDEN_READ_ENV_MAX_COUNT = 128
HIDDEN_READ_IDENTITY_MAX_LENGTH = 256
HIDDEN_READ_REASON_MAX_COUNT = 16

# Machine dependency check (`rcp.dependency_check`). A ready result is reused this
# long; a missing one is always rechecked before it refuses a run. Remote checks
# retry with the state-transfer attempts and backoff, each attempt bounded by this
# timeout, so admission waits at most about three timeouts plus the backoff. An
# unreachable (not checked) result is reused briefly so runs sent to a dead machine
# do not each wait out the retries; it admits either way.
DEPENDENCY_CHECK_TTL_SECONDS = 600.0
DEPENDENCY_CHECK_NOT_CHECKED_TTL_SECONDS = 60.0
DEPENDENCY_CHECK_ATTEMPT_TIMEOUT_SECONDS = 10.0
# A caller waits at most this long for another check of the same machine.
DEPENDENCY_CHECK_LOCK_WAIT_SECONDS = 45.0

# Selected-secret wrapper readiness and account SSH-agent operations.
HIDDEN_READ_READINESS_TTL_SECONDS = 30.0
HIDDEN_READ_STAGE_TIMEOUT_SECONDS = 30.0
AGENT_COMMAND_TIMEOUT_SECONDS = 5.0
AGENT_SOCKET_PATH_MAX_BYTES = 100
AGENT_POLL_SECONDS = 0.05
AGENT_WORKER_DRAIN_POLL_SECONDS = 1.0


def ask_hold_seconds(shell_timeout_seconds: int | None) -> int:
    """Leave time for the client to return before the provider kills its shell."""
    timeout = (
        SHELL_TIMEOUT_DEFAULT_SECONDS if shell_timeout_seconds is None else shell_timeout_seconds
    )
    return timeout - COMMAND_CLIENT_WAIT_MARGIN_SECONDS


# Member-private saved voice transcripts and bounded text-only Resume context.
VOICE_TRANSCRIPT_REQUEST_MAX_BYTES = 512 * 1024
VOICE_TRANSCRIPT_ENTRY_MAX_BYTES = 16 * 1024
VOICE_TRANSCRIPT_SESSION_MAX_BYTES = 256 * 1024
VOICE_TRANSCRIPT_MAX_ENTRIES = 512
VOICE_TRANSCRIPT_MAX_RECEIPTS = 256
# Projects one saved voice session names in its history row.
VOICE_SESSION_MAX_PROJECTS = 20
VOICE_TRANSCRIPT_MAX_SESSIONS = 20
VOICE_TRANSCRIPT_RETENTION_SECONDS = 30 * 24 * 60 * 60
VOICE_RESUME_MAX_MESSAGES = 128
VOICE_RESUME_MAX_TOKENS = 8192
VOICE_RESUME_MESSAGE_OVERHEAD_TOKENS = 16

# Graph history commands: one answer, envelope and cursor included.
GRAPH_HISTORY_COMMAND_IDS_MAX_COUNT = 100
GRAPH_HISTORY_COMMAND_CURSOR_MAX_LENGTH = 16 * 1024
GRAPH_HISTORY_COMMAND_RESPONSE_MAX_BYTES = 128 * 1024

# Graph history: encoded answer bounds include the continuation cursor.
GRAPH_HISTORY_PAGE_MAX_ENTRIES = 128
GRAPH_HISTORY_PAGE_MAX_BYTES = 64 * 1024
GRAPH_HISTORY_VALUE_CHUNK_BYTES = 8 * 1024
GRAPH_HISTORY_CURSOR_MAX_BYTES = 1024

GRAPH_BRANCH_MAX_DEPTH = 32
GRAPH_HISTORY_CHECKPOINT_INTERVAL = 256
GRAPH_HISTORY_MEMORY_STATES = 8
GRAPH_HISTORY_MEMORY_ANSWERS = 8
GRAPH_HISTORY_MEMORY_PROJECT_BYTES = 256 * 1024 * 1024
GRAPH_HISTORY_MEMORY_PROCESS_BYTES = 512 * 1024 * 1024
GRAPH_HISTORY_STORE_MAX_BYTES = 1024 * 1024 * 1024
GRAPH_HISTORY_STORE_MAX_COUNT = 4096
GRAPH_HISTORY_STORE_TTL_SECONDS = 30 * 24 * 60 * 60

RESEARCH_VIEW_PIN_LIMIT = 12

# Target-local Bulletin context and retention.
BULLETIN_TEXT_MAX_CHARS = 8000
BULLETIN_UNREAD_MAX_COUNT = 99
BULLETIN_REFS_MAX_COUNT = 20
BULLETIN_RENDER_MAX_BYTES = 32 * 1024
BULLETIN_POSTS_PER_TARGET_MAX = 200
BULLETIN_PAGE_SIZE = 20
BULLETIN_DELTA_MAX_POSTS = 20
BULLETIN_DELTA_MIN_BYTES = 512

BULLETIN_ROSTER_MAX_COUNT = 20
BULLETIN_ARTIFACT_LIST_MAX_COUNT = 200
BULLETIN_KEY_MAX_CHARS = 200
BULLETIN_REPLY_MAX_CHARS = 200
BULLETIN_CURSOR_MAX_CHARS = 200

# Semantic branch merge retries after its destination advances.
MAX_BRANCH_MERGE_REBASE_ROUNDS = 3

# PAPER: saved live documents, bounded history, and publication scheduling.
PAPER_MAX_MESSAGE_BYTES = 4 * 1024 * 1024
PAPER_MAX_DOC_BYTES = 2 * 1024 * 1024
PAPER_TURN_DIFF_MAX_BYTES = 1024 * 1024
PAPER_MAX_UPLOAD_BYTES = 16 * 1024 * 1024
PAPER_MAX_TREE_BYTES = 64 * 1024 * 1024
PAPER_MAX_FILES = 256
PAPER_MAX_ROOMS_PER_PROJECT = 64
PAPER_MAX_AWARENESS_BYTES = 16 * 1024
PAPER_AWARENESS_MAX_CLIENTS = 256
PAPER_CONNECTION_UPDATES_PER_SECOND = 60
PAPER_PROJECT_UPDATES_PER_SECOND = 240
PAPER_SOCKET_QUEUE_SIZE = 128
PAPER_ADMISSION_RECHECK_SECONDS = 1.0
PAPER_MULTIPART_OVERHEAD_BYTES = 64 * 1024
PAPER_PUBLISH_IDLE_SECONDS = 30.0
PAPER_PUBLISH_MAX_SECONDS = 180.0
PAPER_PUBLISH_RETRY_SECONDS = 60.0
PAPER_HISTORY_IDLE_SECONDS = 300.0
PAPER_HISTORY_MAX_SECONDS = 1800.0
PAPER_HISTORY_AUTO_LIMIT = 100
PAPER_HISTORY_NAMED_LIMIT = 50
PAPER_HISTORY_MAX_BYTES = 256 * 1024 * 1024
PAPER_SAVED_REVISION_LIMIT = 512
PAPER_COMPACT_UPDATES = 64
PAPER_TIMER_SECONDS = 1.0
PAPER_SAVE_IDLE_SECONDS = 1.0
PAPER_SAVE_RETRIES = 3
# Continuous typing rescans history for pruning at most this often.
PAPER_PRUNE_SECONDS = 30.0
PAPER_POLL_SECONDS = 1.0
PAPER_REMOTE_POLL_SECONDS = 2.0
PAPER_STARTUP_PROBE_SECONDS = 5.0
PAPER_POLL_MAX_FILES = 64
PAPER_POLL_MAX_HASH_MB = 16

# PAPER_COMPILE: runtime assets and bounded paper previews.
PAPER_COMPILE_TIMEOUT_SECONDS = 180
PAPER_COMPILE_MAX_OUTPUT_BYTES = 32 * 1024 * 1024
PAPER_COMPILE_MAX_LOG_BYTES = 64 * 1024
PAPER_COMPILE_CONCURRENCY = 2
PAPER_COMPILE_RESULT_LIMIT = 32
PAPER_COMPILE_POLL_SECONDS = 0.1
PAPER_COMPILE_DOWNLOAD_TIMEOUT_SECONDS = 120
PAPER_COMPILE_MAX_ASSET_BYTES = 64 * 1024 * 1024
# Decompressed SyncTeX a compile may parse to let the preview follow the cursor.
PAPER_SYNCTEX_MAX_BYTES = 64 * 1024 * 1024

PAPER_HTML_PREVIEW_MAX_ASSET_BYTES = PAPER_MAX_UPLOAD_BYTES
PAPER_HTML_PREVIEW_MAX_ASSET_TOTAL_BYTES = 32 * 1024 * 1024
PAPER_HTML_PREVIEW_MAX_OUTPUT_BYTES = 32 * 1024 * 1024
# Line pairs a turn's diff compares after trimming the common head and tail; past it,
# the changed middle becomes one hunk instead of a quadratic comparison.
PAPER_CHANGES_DIFF_MAX_LINE_PAIRS = 1_000_000

# Single-entry agent context and command bounds.
AGENT_THREAD_TAIL_MAX_MESSAGES = 40
AGENT_THREAD_TAIL_MAX_BYTES = 64 * 1024
CHAT_CATCH_UP_MAX_BYTES = 64 * 1024
AGENT_THREAD_COMPACT_TIMEOUT_SECONDS = 300
AGENT_THREAD_COMPACT_MAX_BYTES = 64 * 1024
AGENT_HANDOFF_MAX_CHARS = 16_000
# A handoff whose delivery stays transiently refused this long is refused for its sender.
AGENT_HANDOFF_DELIVERY_TIMEOUT_SECONDS = 30 * 60
AGENT_THREAD_QUEUE_MAX_CHARS = STEERING_MESSAGE_MAX_CHARS
AGENT_THREAD_QUEUE_MAX_ITEMS = 20
AGENT_THREAD_QUEUE_MAX_INVOCATIONS = 32
AGENT_THREAD_QUEUE_RETRY_SECONDS = 60.0
SENT_MESSAGE_OPENING_SECONDS = 0.25
SENT_MESSAGE_LAUNCH_SECONDS = 2.0
PROPOSAL_AUTO_REFRESH_MAX_PER_DAY = 3
AGENT_PROJECTS_MAX_ITEMS = 100
AGENT_PROJECT_DETAILS_MAX_ITEMS = 20
# Member-requested standing schedules per private agent thread.
AGENT_SCHEDULES_MAX_ACTIVE = 20
AGENT_SCHEDULE_NOTE_MAX_CHARS = 4000
# The largest --count one repeating schedule may take.
AGENT_SCHEDULE_MAX_COUNT = 10_000
# Consecutive fires of one schedule, or one-shots on one thread, stay this far apart.
AGENT_SCHEDULE_MIN_GAP_MINUTES = 15

# Human approval cards expire on read, after each watcher poll, and at startup.
APPROVAL_CARD_TTL_HOURS = 72
PROPOSAL_DECISION_ATTEMPTS = 3

# Gregorian leap-day schedules may span eight years across a non-leap century.
AGENT_SCHEDULE_SEARCH_DAYS = 366 * 8

PAPER_GIT_POLL_SECONDS = 60
PAPER_GIT_RETRY_SECONDS = 300
PAPER_GIT_TIMEOUT_SECONDS = 60
PAPER_GIT_MAX_REPOSITORY_BYTES = 256 * 1024 * 1024
PAPER_GIT_APPLY_RETRIES = 3
PAPER_GIT_PUSH_ATTEMPTS = 2
PAPER_GIT_AUTHOR_MAX_CHARS = 120
PAPER_GIT_DIFF_LINES = 400
PAPER_GIT_FOLDER_ENTRIES = 500

COMMENT_POST_MAX_CHARS = 2048
COMMENT_THREAD_MAX_CHARS = 6000
COMMENT_NAME_MAX_CHARS = 64
COMMENT_CONTEXT_RENDER_CHARS = 160

EPISODE_TEXT_MAX_LENGTH = 16_000
PLAN_CARD_RECOVERY_BATCH_LIMIT = 1000
CHAT_WAKE_MIN_SECONDS = 30
EPISODE_RESTART_RETRY_SECONDS = 15
BULLETIN_WAKE_MIN_SECONDS = 300
CHAT_MAIL_RECONCILE_LIMIT = 100
EPISODE_MAIL_LINEAGE_MAX = 16

CHAT_CHILD_EPISODE_CONTEXT_LIMIT = 64

JSON_SAFE_INTEGER_MAX = 2**53 - 1

OPENCODE_SESSION_FORK_TIMEOUT_SECONDS = 60
AGY_SESSION_FORK_TIMEOUT_SECONDS = 60

RESPONSE_COMPRESSION_LEVEL = 4
RESPONSE_COMPRESSION_MIN_BYTES = 1024
RESPONSE_COMPRESSION_THREAD_BYTES = 32 * 1024
