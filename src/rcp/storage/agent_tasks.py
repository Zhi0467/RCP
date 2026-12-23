from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import PurePosixPath
from statistics import median
from typing import TYPE_CHECKING, Literal, cast

from pydantic import (
    TypeAdapter,
)

from rcp.artifacts import AgentArtifactDescriptor
from rcp.artifacts import artifact_id as scoped_artifact_id
from rcp.core.authority import (
    AgentDispatchAuthority,
    AgentDispatchScope,
    AgentTaskAuthority,
    require_dispatch,
)
from rcp.core.graph_targets import graph_target_json
from rcp.core.models import (
    AuthorizedHuman,
    BranchMergeReceipt,
    EpisodeIsolationState,
)
from rcp.core.transition_models import GraphHeadRef, GraphTargetRef
from rcp.limits import (
    AGENT_COMMAND_EVENT_MAX_BYTES,
    AGENT_TASK_ESTIMATE_HISTORY_LIMIT,
    AGENT_TASK_ESTIMATE_SAMPLE_LIMIT,
    AGENT_TASK_EVENT_LIST_DEFAULT_LIMIT,
    AGENT_TASK_EVENT_LIST_MAX_LIMIT,
    AGENT_TASK_EVENT_RETENTION_COUNT,
    AGENT_TASK_LIST_DEFAULT_LIMIT,
    AGENT_TASK_LIST_FINISHED_CHAT_SECONDS,
    AGENT_TASK_LIST_MAX_LIMIT,
    AGENT_TASK_LIST_OPEN_CHAT_LIMIT,
    AGENT_TASK_RECEIPT_LIST_LIMIT,
    AGENT_TASK_RECEIPT_MAX_BYTES,
    AGENT_TASK_RECEIPT_RETENTION_COUNTS,
    AGENT_TASK_RESULT_MAX_BYTES,
    CHAT_ARTIFACT_MAX_COUNT,
    GRAPH_UPDATE_HISTORY_MAX_COUNT,
    PATCH_OUTPUT_RETENTION_DAYS,
    PLAN_CARD_RECOVERY_BATCH_LIMIT,
    RUN_TRACE_RETENTION_DAYS,
    SPACE_PROJECT_RESULTS_MAX_COUNT,
    WRITING_SESSION_RETENTION_DAYS,
    WRITING_SESSIONS_PER_PROJECT,
)
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.providers import PROVIDERS, ProviderUsage, classify_terminal_error, require_runtime_id
from rcp.providers.live_status import AgentStatus
from rcp.storage.agents import AgentSessionRecord, bind_session, ensure_turn_agent
from rcp.storage.branch_names import _chain_root
from rcp.storage.chat_forks import ChatForkRefused, launch_profile
from rcp.storage.chat_names import initialize_task_chat_name
from rcp.storage.client_requests import record_client_request
from rcp.storage.digest import append_task_failed
from rcp.storage.evidence_flags import (
    adopt_legacy_evidence_flag_requests,
    record_evidence_flag_address,
    settle_ended_evidence_flag_addresses,
    settle_evidence_flag_address,
)
from rcp.storage.mixin_base import StoreMixinBase
from rcp.storage.models import (
    ACTIVE_AGENT_TASK_STATUSES,
    AGENT_TASK_PROJECTION_FIELDS,
    AGENT_TASK_TRANSITIONS,
    AWAITING_HUMAN_AGENT_TASK_STATUSES,
    AgentFailureKind,
    AgentTaskAdmissionConflict,
    AgentTaskAlreadyContinued,
    AgentTaskContractRecord,
    AgentTaskEventRecord,
    AgentTaskKind,
    AgentTaskReceiptRecord,
    AgentTaskReceiptTier,
    AgentTaskRecord,
    AgentTaskStatus,
    AgentUsageCell,
    AgentUsageCountReason,
    AgentUsageMetric,
    AgentUsageRecord,
    AgentUsageSnapshot,
    AutoResearchRole,
    ChatSessionContextRecord,
    EpisodeRecord,
    NativeSessionBusy,
    ProviderExit,
    RunStageLifecycleRecord,
    _canonical_uuid4,
    _required_timestamp,
    _retention_reference_time,
    conversation_kinds,
)
from rcp.storage.question_models import PARENT_HELD_SQL, QuestionRecord
from rcp.storage.request_compat import stored_dispatch_authority
from rcp.storage.wake_inputs import wake_caused_sql
from rcp.turn_outcomes import TurnOutcome

if TYPE_CHECKING:
    from rcp.storage import AppStore

# Ordered Apply history is a contiguous latest tail. The singular projection
# retains the detailed latest result; history entries are concise so task JSON
# remains below its existing 64 KiB storage boundary.
_GRAPH_UPDATE_HISTORY_RESERVE_BYTES = 8 * 1024


def native_session_profile_reason(
    previous: Mapping[str, object], requested: Mapping[str, object]
) -> Literal["current_session", "provider_mismatch", "machine_mismatch"]:
    """Model and effort may change in-place; provider and machine bind the session."""
    if previous.get("provider") != requested.get("provider"):
        return "provider_mismatch"
    if previous.get("run_on") != requested.get("run_on"):
        return "machine_mismatch"
    return "current_session"


SESSION_TASK_KINDS = frozenset({"node_chat", "project_chat", "space_chat"})


def _kinds_in(table: str, kind: str, *, ordinary: bool = True) -> tuple[str, tuple[str, ...]]:
    """An SQL test that a `table` row is on a `kind` turn's conversation line.

    That is its own kind, or, for an ordinary turn, an ordinary turn of another
    kind forming the same conversation. Episode turns keep their kind's line.
    """
    group = conversation_kinds(kind) if ordinary else (kind,)
    if len(group) == 1:
        return f"{table}.kind = ?", (kind,)
    marks = ", ".join("?" for _ in group)
    return (
        f"({table}.kind = ? OR ({table}.kind IN ({marks}) AND {table}.episode_id IS NULL))",
        (kind, *group),
    )


def _origin_bound_edit(request: Mapping[str, object]) -> bool:
    """A viewer comment's edit runs on its origin's session, outside chat admission.

    A record from before composer comments carries no flag and was origin-bound.
    """
    edit = request.get("artifact_edit")
    return isinstance(edit, dict) and edit.get("origin_bound", True) is not False


_PROTECTED_AGENT_TASK_RECEIPT_CATEGORIES = (
    "watcher_folder_applied",
    # Settlement reads a missing launch as "never launched, committed nothing".
    "agent_launch",
    "operation_admitted",
    "operation_dispatch_attempt",
    "operation_dispatch_failed_before_start",
    "operation_dispatch_started",
    "operation_dispatch_reset",
    "chat_stage_layout",
    "chat_session_resolution",
    "codex_resume_refused",
    "codex_fresh_session_retry",
    "codex_history_context",
    "paper_turn",
    # The latest discovery outcome is projected as the turn's omission notice.
    "artifact_discovery",
    "artifact_edit_published",
    "artifact_edit_publish_failed",
    "artifact_edit_unchanged",
    "compute_command_started",
    "compute_command_result",
    "remote_provider_started",
    "remote_provider_stopped",
    # What a recorded pass settles against, read back after its link drops.
    "branch_merge_turn_plan",
    "merge_effects_required",
    "merge_warning_carry_complete",
    "merge_display_publication_complete",
    "merge_effects_complete",
    "graph_pass_baseline",
    "question_answer_offered",
    "question_answer_acknowledged",
    # Login binding evidence: a Codex session resumes only in its login's home,
    # and a limit retry or inherited lineage must survive a restart.
    "provider_runtime_selected",
    "provider_login_lineage",
    "provider_login_limit_retry",
    "provider_terminal_error",
    "limit_auto_resume",
    "limit_auto_resume_deferred",
    "limit_auto_resume_stopped",
    "provider_auth_auto_retry",
    "provider_auth_retry_deferred",
)
_PROTECTED_AGENT_TASK_RECEIPT_PLACEHOLDERS = ", ".join(
    "?" for _category in _PROTECTED_AGENT_TASK_RECEIPT_CATEGORIES
)

_AGENT_TASK_CONTINUATION_CAUSES = frozenset(
    {
        "fresh",
        "resume",
        "retry",
        "handoff",
        "graph_repair",
        "watcher_wake",
        "graph_condition_wake",
        "message_wake",
        "lifecycle_wake",
        "auto_research_continuation",
        "episode_report",
    }
)
# An ordinary task's children are its recoveries, and the first one admitted
# takes it over: `agent_task_has_continuation` already reads any child as
# exactly that. Claiming it inside the transaction that inserts the child lets
# an automatic reattempt and a human Retry race without running the turn twice.
# Experiment and Auto-research recoveries keep their own atomic claims, because
# their lineages carry children that are not recoveries. The first graph repair
# of a Work turn has its own claimant too; a recovery of a failed repair, which
# reaches this path as `graph_repair`, is an ordinary recovery.
_EXCLUSIVE_CONTINUATION_CAUSES = frozenset({"resume", "retry", "handoff", "graph_repair"})


def _completed_graph_status_message(graph_update: object) -> str:
    """A completed task's status line for a graph update that did not simply apply."""

    status = graph_update.get("status") if isinstance(graph_update, dict) else None
    if status == "unavailable":
        commit_status = (
            graph_update.get("commit_status") if isinstance(graph_update, dict) else None
        )
        if commit_status == "present":
            return "Completed; graph update committed but not confirmed."
        if commit_status == "unknown":
            return "Completed; graph update may have been committed."
        return "Completed; graph update not applied."
    if status == "rejected":
        return "Completed; graph update rejected."
    return "Turn completed."


# The chat's agent a wake continues, taken from its current turn.
_WAKE_FOLLOWS_CHAT = ("provider", "model", "reasoning", "fast")


@dataclass(frozen=True)
class _AgentTaskTransitionResult:
    outcome: Literal["applied", "refused", "missing"]
    observed_status: AgentTaskStatus | None = None


@dataclass
class _RunStageLifecycleAggregate:
    owner_refs: set[str]
    must_exist: bool = False
    protect_from_cleanup: bool = False


_RUN_STOP_MAIL = frozenset({"ending", "pause", "failure"})
_COOLDOWN_EXEMPT_MAIL = _RUN_STOP_MAIL | {"question"}


def _within_seconds(earlier: str | None, now: str, seconds: float) -> bool:
    return (
        earlier is not None
        and (datetime.fromisoformat(now) - datetime.fromisoformat(earlier)).total_seconds()
        < seconds
    )


class AgentTaskStoreMixin(StoreMixinBase):
    """Agent task lifecycle, chat sessions, usage, receipts, and pruning."""

    def agent_task_profile(self, operation_id: str) -> Literal["ordinary", "orchestrator"]:
        """Resolve the one semantic profile canonically bound to a task."""

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT run.operation_id, invocation.role
                FROM graph_runs AS run
                LEFT JOIN auto_research_invocations AS invocation
                  ON invocation.operation_id = run.operation_id
                WHERE run.operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
        if row is None:
            raise KeyError(operation_id)
        return "orchestrator" if row["role"] == "orchestrator" else "ordinary"

    def create_agent_task(
        self,
        record: AgentTaskRecord,
        *,
        continuation_cause: str = "fresh",
        handoff_id: str | None = None,
        handoff_wake_id: str | None = None,
        queue_id: str | None = None,
        limit_auto_resume: bool = False,
    ) -> AgentTaskRecord:
        if record.kind == "episode_report":
            raise ValueError("episode report tasks must use their episode wrap-up allocation")
        if record.kind == "branch_merge":
            raise ValueError("branch merge tasks must use their dedicated admission")
        if record.episode_id is not None:
            raise ValueError("episode tasks must spend from their episode manager atomically")
        try:
            with self.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                from rcp.storage.agent_threads import claim_handoff_turn, claim_queued_turn

                if claim_handoff_turn(
                    connection, record, handoff_id=handoff_id, handoff_wake_id=handoff_wake_id
                ) or claim_queued_turn(connection, record, queue_id):
                    existing = connection.execute(
                        "SELECT * FROM graph_runs WHERE operation_id=?", (record.operation_id,)
                    ).fetchone()
                    if existing is None:
                        raise ValueError("Thread claim lost its task")
                    return self._agent_task_record(existing)
                if continuation_cause == "fresh":
                    self._require_project_accepts_new_work(connection, record.project_id)
                if self._has_active_chat_overlap(connection, record):
                    raise AgentTaskAdmissionConflict(
                        "Another task is already active in this conversation."
                    )
                if (
                    record.parent_operation_id is not None
                    and continuation_cause in _EXCLUSIVE_CONTINUATION_CAUSES
                    and connection.execute(
                        "SELECT 1 FROM graph_runs WHERE parent_operation_id = ? LIMIT 1",
                        (record.parent_operation_id,),
                    ).fetchone()
                    is not None
                ):
                    raise AgentTaskAlreadyContinued(
                        "Another attempt already continues this task; "
                        "recover its latest attempt instead."
                    )
                self._insert_agent_task(
                    connection,
                    record,
                    continuation_cause=continuation_cause,
                )
                if limit_auto_resume:
                    self._insert_agent_task_receipt(
                        connection,
                        record.operation_id,
                        "limit_auto_resume",
                        "{}",
                        tier="summary",
                        created_at=record.created_at,
                    )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Could not create the agent task.") from exc
        stored = self.agent_task(record.operation_id)
        assert stored is not None
        return stored

    def admit_chat_question_followup(self, question_id: str) -> AgentTaskRecord | None:
        """Claim and insert atomically; unresolved remote liveness still defers."""
        from rcp.service import RunRequest
        from rcp.storage.question_models import question_followup_operation_id
        from rcp.storage.questions import _question_record

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM questions WHERE question_id=?", (question_id,)
            ).fetchone()
            if row is None:
                raise KeyError(question_id)
            question = _question_record(row)
            operation_id = question_followup_operation_id(question_id, question.answer_revision)
            if (
                question.state != "answered"
                or question.client_receipt_revision is not None
                or question.followup_operation_id is not None
                or question.withdrawn_readonly
            ):
                return None
            origin = question.origin
            if origin.owner_kind != "chat":
                raise ValueError("question_owner_not_chat")
            row = connection.execute(
                "SELECT * FROM graph_runs WHERE operation_id=?", (origin.operation_id,)
            ).fetchone()
            if row is None:
                raise ValueError("question_origin_missing")
            task = self._agent_task_record(row)
            if task.status not in {"succeeded", "failed"}:
                raise AgentTaskAdmissionConflict("question_origin_unsettled")
            if (
                task.history_only
                or task.authorized_by is None
                or task.kind not in {"node_chat", "project_chat"}
                or task.episode_id is not None
                or task.project_id != origin.project_id
                or task.request.get("chat_id") != origin.owner_id
                or task.request.get("provider") != origin.provider
                or task.native_session_id != origin.native_session_id
                or task.stage_root != origin.stage_root
                or (task.stage_machine_id or "") != (origin.stage_machine_id or "")
                or task.graph_target != origin.graph_target
                or task.dispatch_authority is None
                or task.dispatch_authority.task_contract != origin.capability
                or task.request.get("mode")
                != ("discuss" if origin.capability == "discuss" else "work")
                or (
                    task.dispatch_authority.scope.patch_kind is not None
                    if origin.capability == "discuss"
                    else task.request.get("patch_kind", "work") != "work"
                )
                or self.failure_classification(
                    task.operation_id,
                    task.error or "",
                    connection=connection,
                )
                == "stale_session"
            ):
                raise ValueError("question_origin_binding_unavailable")
            self._require_chat_wake_binding(connection, task)
            # The answer is an ordinary turn: any artifact it changes in place
            # becomes that artifact's next version, as session tracking finds it.
            request = RunRequest.model_validate(
                {**task.request, "artifact_context": None, "artifact_edit": None}
            ).model_copy(
                update={
                    "browser_requested": self._chat_browser_requested(
                        connection, origin.project_id, origin.owner_id
                    ),
                    "session_id": origin.native_session_id,
                    "message": question.answer or "\n".join(question.chosen_choices),
                    "trigger": "human",
                    "chat_wake": None,
                    "attachments": [],
                    "references": [],
                    "attachment_batch_id": None,
                    "attachment_set_id": None,
                    "attachment_client_id": None,
                    "watcher_ids": [],
                    "check_in_watcher_ids": [],
                    "invoked_workflow_ids": [],
                    "invoked_skill_ids": [],
                    "invoked_provider_skill_names": [],
                    "resolved_provider_skills": [],
                }
            )
            now = self.now()
            followup = AgentTaskRecord(
                operation_id=operation_id,
                project_id=origin.project_id,
                kind=task.kind,
                status="queued",
                request=request.model_dump(mode="json"),
                created_at=now,
                updated_at=now,
                status_message="Queued question answer",
                native_session_id=origin.native_session_id,
                stage_machine_id=origin.stage_machine_id,
                stage_root=origin.stage_root,
                graph_target=origin.graph_target,
                authorized_by=task.authorized_by,
                dispatch_authority=task.dispatch_authority,
                runtime_id=task.runtime_id,
            )
            if self._has_active_chat_overlap(connection, followup):
                raise AgentTaskAdmissionConflict("question_session_occupied")
            if not self.claim_question_followup(
                connection,
                question_id,
                answer_revision=question.answer_revision,
                operation_id=operation_id,
            ):
                return None
            # This cause bypasses latest-session selection; ordinary admission
            # still checks current project, graph, session and stage constraints.
            self._insert_agent_task(connection, followup, continuation_cause="message_wake")
        return self.agent_task(operation_id)

    def _require_chat_wake_binding(
        self, connection: sqlite3.Connection, task: AgentTaskRecord
    ) -> None:
        chat_id = task.request.get("chat_id")
        if (
            task.status not in {"succeeded", "failed"}
            or task.history_only
            or task.authorized_by is None
            or task.kind not in {"node_chat", "project_chat"}
            or task.episode_id is not None
            or not isinstance(chat_id, str)
            or not task.native_session_id
            or not task.stage_root
            or task.dispatch_authority is None
            or self.failure_classification(
                task.operation_id, task.error or "", connection=connection
            )
            == "stale_session"
        ):
            raise ValueError("question_origin_binding_unavailable")
        if self._has_resumable_paused_chat_task(connection, task.project_id, task.kind, chat_id):
            raise AgentTaskAdmissionConflict("question_session_paused")
        if task.stage_machine_id and self._unresolved_remote_provider_passes(
            connection, task.stage_machine_id, task.stage_root
        ):
            raise AgentTaskAdmissionConflict("question_provider_liveness_unresolved")
        unavailable = connection.execute(
            """SELECT 1 FROM graph_run_receipts WHERE operation_id=? AND (
            category IN ('experiment_recovery_abandoned', 'auto_research_recovery_abandoned')
            OR (category='continuation_context_unavailable'
                AND json_extract(payload_json,'$.retry_required')=1)) LIMIT 1""",
            (task.operation_id,),
        ).fetchone()
        if unavailable is not None or cast("AppStore", self).provider_session_swept(
            task.native_session_id
        ):
            raise ValueError("question_origin_session_unavailable")
        cast("AppStore", self)._require_project_accepts_new_work(connection, task.project_id)

    def _chat_mail_suppression(
        self,
        connection: sqlite3.Connection,
        project_id: str,
        chat_id: str,
        rows: Sequence[sqlite3.Row],
        chains: dict[str, str],
        spent: dict[str, bool],
    ) -> dict[str, str]:
        """Why each item cannot wake its chat; an item absent from the result may.

        Parent-held questions may wake the parent even from wake-caused senders.
        A run's pause, ending or failure is never held back by its chain's wake cap.
        Member-answer notices, the recipient's own turns, spent chain budgets and
        non-parent-held questions remain suppressed; their mail rides along in the
        next ordinary turn.
        """
        senders = sorted({row["sender_task_id"] for row in rows} - {None})
        caused = {
            found[0]
            for found in connection.execute(
                "SELECT operation_id FROM graph_runs WHERE operation_id IN "
                f"({','.join('?' for _ in senders)}) AND {wake_caused_sql('graph_runs')}",
                (*senders,),
            )
        }
        own_turns = {
            found[0]
            for found in connection.execute(
                "SELECT operation_id FROM graph_runs WHERE operation_id IN "
                f"({','.join('?' for _ in senders)}) AND project_id=? AND episode_id IS NULL "
                "AND kind IN ('node_chat','project_chat') AND json_extract(request_json,'$.chat_id')=?",
                (*senders, project_id, chat_id),
            )
        }
        refs = [row["source_ref"] for row in rows if row["item_kind"] == "question"]
        open_questions = {
            found[0]
            for found in connection.execute(
                f"SELECT question_id FROM questions WHERE question_id IN "
                f"({','.join('?' for _ in refs)}) AND {PARENT_HELD_SQL}",
                tuple(refs),
            )
        }
        reasons: dict[str, str] = {}
        for row in rows:
            episode_id = row["episode_id"]
            if episode_id not in chains:
                chains[episode_id] = _chain_root(connection, project_id, episode_id)
            chain_id = chains[episode_id]
            if chain_id not in spent:
                ceiling = connection.execute(
                    "SELECT invocation_ceiling FROM episodes WHERE episode_id=?", (chain_id,)
                ).fetchone()[0]
                used = connection.execute(
                    "SELECT COUNT(*) FROM graph_runs, "
                    "json_each(request_json,'$.chat_wake.chains') "
                    "WHERE project_id=? AND json_extract(request_json,'$.chat_id')=? "
                    "AND json_each.value=?",
                    (project_id, chat_id, chain_id),
                ).fetchone()[0]
                spent[chain_id] = used >= ceiling
            if row["item_kind"] == "answer":
                reasons[row["message_id"]] = "chat_wake_answer_notice"
            elif row["sender_task_id"] in own_turns or (
                row["sender_task_id"] in caused
                and not (row["item_kind"] == "question" and row["source_ref"] in open_questions)
            ):
                reasons[row["message_id"]] = "chat_wake_self_caused"
            elif (
                spent[chain_id]
                and row["item_kind"] not in _RUN_STOP_MAIL
                and not (row["item_kind"] == "question" and row["source_ref"] in open_questions)
            ):
                reasons[row["message_id"]] = "chat_wake_chain_limit"
            elif row["item_kind"] == "question" and row["source_ref"] not in open_questions:
                reasons[row["message_id"]] = "chat_wake_question_resolved"
        return reasons

    def wake_eligible_chat_mail(
        self, project_id: str, chat_id: str
    ) -> tuple[list[str], dict[str, str]]:
        """The oldest pending items that may wake the chat, and suppressed ones seen.

        Pending items are read in keyset pages, so suppressed items never hide a
        newer wake-eligible one.
        """
        from rcp.limits import AUTO_RESEARCH_MAIL_MAX_MESSAGES

        eligible: list[str] = []
        suppressed: dict[str, str] = {}
        chains: dict[str, str] = {}
        spent: dict[str, bool] = {}
        after = ("", "")
        with self.connection() as connection:
            connection.execute("BEGIN")
            while len(eligible) < AUTO_RESEARCH_MAIL_MAX_MESSAGES:
                rows = connection.execute(
                    "SELECT mail.* FROM auto_research_messages AS mail "
                    "JOIN episodes AS episode ON episode.episode_id=mail.episode_id "
                    "WHERE mail.recipient_kind='chat' AND mail.recipient_chat_id=? "
                    "AND mail.delivered_at IS NULL AND episode.project_id=? "
                    "AND (mail.created_at,mail.message_id)>(?,?) "
                    "ORDER BY mail.created_at,mail.message_id LIMIT ?",
                    (chat_id, project_id, *after, AUTO_RESEARCH_MAIL_MAX_MESSAGES),
                ).fetchall()
                if not rows:
                    break
                reasons = self._chat_mail_suppression(
                    connection, project_id, chat_id, rows, chains, spent
                )
                eligible += [row["message_id"] for row in rows if row["message_id"] not in reasons]
                for message_id, reason in reasons.items():
                    if len(suppressed) < AUTO_RESEARCH_MAIL_MAX_MESSAGES:
                        suppressed[message_id] = reason
                after = (rows[-1]["created_at"], rows[-1]["message_id"])
        return eligible[:AUTO_RESEARCH_MAIL_MAX_MESSAGES], suppressed

    def chat_wake_cooldown_left(self, project_id: str, chat_id: str) -> float:
        """Seconds until this chat's next mail wake may start."""
        from rcp.limits import CHAT_WAKE_MIN_SECONDS

        with self.connection() as connection:
            last = connection.execute(
                "SELECT MAX(created_at) FROM graph_runs WHERE project_id=? "
                "AND json_extract(request_json,'$.chat_id')=? "
                "AND json_extract(request_json,'$.chat_wake') IS NOT NULL",
                (project_id, chat_id),
            ).fetchone()[0]
        if last is None:
            return 0.0
        elapsed = (
            datetime.fromisoformat(self.now()) - datetime.fromisoformat(last)
        ).total_seconds()
        return max(0.0, CHAT_WAKE_MIN_SECONDS - elapsed)

    def admit_chat_wake(
        self, project_id: str, chat_id: str, cause: str, item_ids: Sequence[str]
    ) -> AgentTaskRecord | None:
        """Atomically bind a bounded cause batch to one idle chat turn.

        ``episode_mail`` claims mailbox items; ``bulletin_mention`` records each
        post's one wake of this chat. Items a wake-caused turn wrote, and items of a
        child chain that used its wake budget, stay pending for the chat's next
        ordinary turn.
        """
        from rcp.limits import (
            AUTO_RESEARCH_MAIL_MAX_MESSAGES,
            BULLETIN_WAKE_MIN_SECONDS,
            CHAT_WAKE_MIN_SECONDS,
        )
        from rcp.service import RunRequest
        from rcp.storage.bulletin import bulletin_wake_posts

        if (
            cause not in {"episode_mail", "bulletin_mention"}
            or not item_ids
            or len(set(item_ids)) != len(item_ids)
        ):
            raise ValueError("chat_wake_items_invalid")
        if len(item_ids) > AUTO_RESEARCH_MAIL_MAX_MESSAGES:
            raise ValueError("chat_wake_batch_limit")
        operation_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                json.dumps(
                    ["chat-wake", project_id, chat_id, cause, sorted(item_ids)],
                    separators=(",", ":"),
                ),
            )
        )
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM graph_runs WHERE operation_id=?", (operation_id,)
            ).fetchone()
            if existing is not None:
                return self._agent_task_record(existing)
            row = connection.execute(
                "SELECT * FROM graph_runs WHERE project_id=? "
                "AND json_extract(request_json,'$.chat_id')=? "
                "AND kind IN ('node_chat','project_chat') AND episode_id IS NULL "
                "ORDER BY created_at DESC,operation_id DESC LIMIT 1",
                (project_id, chat_id),
            ).fetchone()
            if row is None:
                raise ValueError("chat_wake_binding_unavailable")
            task = self._agent_task_record(row)
            if self._has_active_chat_overlap(connection, task):
                raise AgentTaskAdmissionConflict("chat_wake_busy")
            self._require_chat_wake_binding(connection, task)
            if (
                task.request.get("mode", "work") != "work"
                or task.request.get("patch_kind", "work") != "work"
            ):
                raise ValueError("chat_wake_binding_unavailable")
            now = self.now()
            last = connection.execute(
                "SELECT created_at FROM graph_runs WHERE project_id=? "
                "AND json_extract(request_json,'$.chat_id')=? "
                "AND json_extract(request_json,'$.chat_wake') IS NOT NULL "
                "ORDER BY created_at DESC LIMIT 1",
                (project_id, chat_id),
            ).fetchone()
            cooling = _within_seconds(last and last[0], now, CHAT_WAKE_MIN_SECONDS)
            if cooling and cause == "bulletin_mention":
                raise AgentTaskAdmissionConflict("chat_wake_cooldown")
            chains: dict[str, str] = {}
            item_chains: dict[str, str] = {}
            actor_id = f"chat:{chat_id}"
            if cause == "bulletin_mention":
                last = connection.execute(
                    "SELECT MAX(created_at) FROM bulletin_mention_wakes "
                    "WHERE project_id=? AND actor_id=?",
                    (project_id, actor_id),
                ).fetchone()
                if _within_seconds(last[0], now, BULLETIN_WAKE_MIN_SECONDS):
                    raise AgentTaskAdmissionConflict("bulletin_wake_cooldown")
                claimed = bulletin_wake_posts(connection, project_id, actor_id, item_ids)
                if not claimed:
                    return None
            else:
                placeholders = ",".join("?" for _ in item_ids)
                items = connection.execute(
                    "SELECT mail.* FROM auto_research_messages AS mail "
                    "JOIN episodes AS episode ON episode.episode_id=mail.episode_id "
                    f"WHERE mail.message_id IN ({placeholders}) AND episode.project_id=? "
                    "ORDER BY mail.created_at,mail.message_id",
                    (*item_ids, project_id),
                ).fetchall()
                if len(items) != len(item_ids) or any(
                    item["recipient_kind"] != "chat"
                    or item["recipient_chat_id"] != chat_id
                    or item["delivered_at"] is not None
                    for item in items
                ):
                    raise ValueError("chat_wake_items_unavailable")
                if cooling and not any(
                    item["item_kind"] in _COOLDOWN_EXEMPT_MAIL for item in items
                ):
                    raise AgentTaskAdmissionConflict("chat_wake_cooldown")
                reasons = self._chat_mail_suppression(
                    connection, project_id, chat_id, items, chains, {}
                )
                items = [item for item in items if item["message_id"] not in reasons]
                if not items:
                    for code in ("chat_wake_self_caused", "chat_wake_chain_limit"):
                        if code in reasons.values():
                            raise AgentTaskAdmissionConflict(code)
                    return None
                items = cast("AppStore", self).episode_mail_claim_prefix(
                    items, "chat", chat_id, operation_id, now
                )
                claimed = [item["message_id"] for item in items]
                item_chains = {item["message_id"]: chains[item["episode_id"]] for item in items}
            request = RunRequest.model_validate(
                {**task.request, "artifact_context": None, "artifact_edit": None}
            ).model_copy(
                update={
                    "browser_requested": cast("AppStore", self)._chat_browser_requested(
                        connection, project_id, chat_id
                    ),
                    "session_id": task.native_session_id,
                    "message": "Read the episode mailbox."
                    if cause == "episode_mail"
                    else "Read your open Bulletin mentions.",
                    "trigger": "human",
                    "attachments": [],
                    "references": [],
                    "attachment_batch_id": None,
                    "attachment_set_id": None,
                    "attachment_client_id": None,
                    "watcher_ids": [],
                    "check_in_watcher_ids": [],
                    "invoked_workflow_ids": [],
                    "invoked_skill_ids": [],
                    "invoked_provider_skill_names": [],
                    "resolved_provider_skills": [],
                    "chat_wake": {
                        "kind": cause,
                        "item_ids": claimed,
                        "chains": sorted({item_chains[item_id] for item_id in item_chains}),
                    },
                }
            )
            wake = AgentTaskRecord(
                operation_id=operation_id,
                project_id=project_id,
                kind=task.kind,
                status="queued",
                request=request.model_dump(mode="json"),
                created_at=now,
                updated_at=now,
                status_message="Queued mailbox wake"
                if cause == "episode_mail"
                else "Queued Bulletin mention wake",
                native_session_id=task.native_session_id,
                stage_machine_id=task.stage_machine_id,
                stage_root=task.stage_root,
                graph_target=task.graph_target,
                authorized_by=task.authorized_by,
                dispatch_authority=task.dispatch_authority,
                runtime_id=task.runtime_id,
            )
            self._insert_agent_task(connection, wake, continuation_cause="message_wake")
            if cause == "episode_mail":
                connection.execute(
                    "UPDATE auto_research_messages SET delivered_at=?,delivery_operation_id=?,"
                    "delivery_diagnostic=NULL "
                    f"WHERE message_id IN ({','.join('?' for _ in claimed)})",
                    (now, operation_id, *claimed),
                )
            else:
                connection.executemany(
                    "INSERT INTO bulletin_mention_wakes"
                    "(project_id,post_id,actor_id,operation_id,notice_id,created_at) "
                    "VALUES(?,?,?,?,NULL,?)",
                    [(project_id, post_id, actor_id, operation_id, now) for post_id in claimed],
                )
        return self.agent_task(operation_id)

    def pending_chat_wakes(
        self,
        project_id: str | None = None,
        chat_id: str | None = None,
        after: tuple[str, str] = ("", ""),
    ) -> list[AgentTaskRecord]:
        """One page of committed chat wakes not yet launched, oldest first, after a keyset."""
        from rcp.limits import CHAT_MAIL_RECONCILE_LIMIT

        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM graph_runs WHERE status='queued' AND history_only=0 "
                "AND json_extract(request_json,'$.chat_wake.kind') IS NOT NULL "
                "AND kind IN ('node_chat','project_chat') "
                "AND (? IS NULL OR (project_id=? AND json_extract(request_json,'$.chat_id')=?)) "
                "AND (created_at,operation_id) > (?,?) "
                "ORDER BY created_at,operation_id LIMIT ?",
                (chat_id, project_id, chat_id, *after, CHAT_MAIL_RECONCILE_LIMIT),
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def every_pending_chat_wake(self) -> Iterator[AgentTaskRecord]:
        """Every committed chat wake not yet launched, read in bounded keyset pages."""
        after = ("", "")
        while page := self.pending_chat_wakes(after=after):
            yield from page
            after = (page[-1].created_at, page[-1].operation_id)

    def question_for_followup(self, operation_id: str) -> QuestionRecord | None:
        """Keep an answer's binding through recovery children as well as its first turn."""
        return self.questions_for_followups([operation_id]).get(operation_id)

    def questions_for_followups(self, operation_ids: Sequence[str]) -> dict[str, QuestionRecord]:
        """Resolve a page of answer turns and recovery descendants in one query."""
        from rcp.storage.questions import _question_record

        if not operation_ids:
            return {}
        placeholders = ",".join("(?)" for _ in operation_ids)
        with self.connection() as connection:
            rows = connection.execute(
                f"""WITH RECURSIVE requested(operation_id) AS (VALUES {placeholders}),
                lineage(requested_id, operation_id) AS (
                    SELECT operation_id, operation_id FROM requested
                    UNION SELECT lineage.requested_id, run.parent_operation_id
                    FROM graph_runs AS run
                    JOIN lineage ON run.operation_id=lineage.operation_id
                    WHERE run.parent_operation_id IS NOT NULL
                ) SELECT lineage.requested_id, question.* FROM questions AS question
                JOIN lineage ON question.followup_operation_id=lineage.operation_id
                """,  # noqa: S608 - placeholders are generated, never caller text
                tuple(operation_ids),
            ).fetchall()
        questions: dict[str, QuestionRecord] = {}
        for row in rows:
            data = dict(row)
            requested_id = data.pop("requested_id")
            questions.setdefault(requested_id, _question_record(data))
        return questions

    def create_artifact_edit_task(
        self,
        record: AgentTaskRecord,
        *,
        continuation_cause: str = "fresh",
        limit_auto_resume: bool = False,
    ) -> AgentTaskRecord:
        """Admit a file edit without spending or changing its episode."""

        if (
            record.kind not in {"artifact_edit", "node_chat", "project_chat"}
            or not isinstance(record.request.get("artifact_edit"), dict)
            or record.dispatch_authority is not None
            or record.episode_id is not None
        ):
            raise ValueError("An artifact edit requires its snapshot and no graph authority.")
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_project_accepts_new_work(connection, record.project_id)
            if self._has_active_chat_overlap(connection, record):
                raise AgentTaskAdmissionConflict(
                    "Another task is already active in this conversation."
                )
            self._insert_agent_task(connection, record, continuation_cause=continuation_cause)
            if limit_auto_resume:
                self._insert_agent_task_receipt(
                    connection,
                    record.operation_id,
                    "limit_auto_resume",
                    "{}",
                    tier="summary",
                    created_at=record.created_at,
                )
            edit = record.request.get("artifact_edit")
            reply_episode_id = edit.get("reply_episode_id") if isinstance(edit, dict) else None
            if reply_episode_id is not None:
                episode = connection.execute(
                    "SELECT root_operation_id FROM episodes WHERE episode_id = ? "
                    "AND project_id = ? AND mode = 'auto_research'",
                    (reply_episode_id, record.project_id),
                ).fetchone()
                if episode is None or reply_episode_id != edit.get("episode_id"):
                    raise ValueError("The artifact edit reply thread does not match its episode.")
                author = record.authorized_by
                connection.execute(
                    """
                    INSERT INTO auto_research_messages (
                        message_id, episode_id, sender_role, sender_task_id,
                        authorized_space_id, authorized_user_id, authorized_display_name,
                        recipient_task_id, control_node_id, body, created_at,
                        delivered_at, delivery_operation_id
                    ) VALUES (?, ?, 'human', NULL, ?, ?, ?, ?, NULL, ?, ?, ?, ?)
                    ON CONFLICT(message_id) DO UPDATE SET
                        delivery_operation_id = excluded.delivery_operation_id,
                        delivered_at = excluded.delivered_at
                    """,
                    (
                        str(
                            uuid.uuid5(
                                uuid.NAMESPACE_URL,
                                "artifact-edit:"
                                + str(edit.get("operation_id", record.operation_id)),
                            )
                        ),
                        reply_episode_id,
                        author.space_id if author else None,
                        author.user_id if author else None,
                        author.display_name if author else None,
                        episode["root_operation_id"],
                        record.request.get("message", ""),
                        record.created_at,
                        record.created_at,
                        record.operation_id,
                    ),
                )
        stored = self.agent_task(record.operation_id)
        assert stored is not None
        return stored

    def session_launch_unavailable_reason(self, record: AgentTaskRecord) -> str | None:
        """Explain a current collision; admission still checks atomically."""

        with self.connection() as connection:
            try:
                self._require_session_launch_available(connection, record)
            except AgentTaskAdmissionConflict as exc:
                return str(exc)
        return None

    @staticmethod
    def _require_session_launch_available(
        connection: sqlite3.Connection, record: AgentTaskRecord
    ) -> None:
        """Reserve the native session and scratch in the admission transaction."""

        if record.status not in ACTIVE_AGENT_TASK_STATUSES:
            return
        session_id = record.native_session_id or record.request.get("session_id")
        if not session_id and not record.stage_root:
            return
        held = connection.execute(
            """
            SELECT operation_id FROM graph_runs
            WHERE operation_id != ? AND status IN ('queued', 'running', 'pausing')
              AND COALESCE(stage_machine_id, '') = ?
              AND (
                (? IS NOT NULL AND ? != '' AND stage_root = ?)
                OR (? IS NOT NULL AND ? != ''
                    AND json_extract(request_json, '$.provider') IS ?
                    AND COALESCE(native_session_id,
                                 json_extract(request_json, '$.session_id')) = ?)
              )
            LIMIT 1
            """,
            (
                record.operation_id,
                record.stage_machine_id or "",
                record.stage_root,
                record.stage_root,
                record.stage_root,
                session_id,
                session_id,
                record.request.get("provider"),
                session_id,
            ),
        ).fetchone()
        if held is not None:
            raise NativeSessionBusy(
                "Another task is already using this native session or workspace."
            )

    def create_branch_merge_task(
        self, record: AgentTaskRecord, *, merge_effects: dict[str, object] | None = None
    ) -> AgentTaskRecord:
        """Admit a merge and its optional invocation allocation in one transaction."""

        if (
            record.kind != "branch_merge"
            or record.status != "queued"
            or not record.visible
            or record.parent_operation_id is not None
            or record.authorized_by is None
        ):
            raise ValueError("a branch merge requires one visible attributed branch root task")
        authority = record.dispatch_authority
        if (
            authority is None
            or authority.profile != "orchestrator"
            or authority.task_contract != "orchestrate"
            or authority.scope.episode_id != record.episode_id
            or authority.scope.patch_kind != "work"
        ):
            raise ValueError("a branch merge requires exact graph-only orchestrator authority")
        try:
            with self.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    "SELECT * FROM graph_runs WHERE operation_id = ?",
                    (record.operation_id,),
                ).fetchone()
                if existing is not None:
                    stored = self._agent_task_record(existing)
                    if record.request.get("merge_binding") is not None:
                        identity = {
                            "operation_id",
                            "project_id",
                            "episode_id",
                            "graph_target",
                            "kind",
                            "request",
                            "authorized_by",
                            "dispatch_authority",
                        }
                        matches = stored.model_dump(include=identity) == record.model_dump(
                            include=identity
                        )
                    else:
                        excluded = set(AGENT_TASK_PROJECTION_FIELDS)
                        matches = stored.model_dump(exclude=excluded) == record.model_dump(
                            exclude=excluded
                        )
                    if not matches:
                        raise ValueError("the branch merge task conflicts with its durable id")
                    return stored
                self._require_project_accepts_new_work(connection, record.project_id)
                binding = self._require_merge_binding(connection, record, admission=True)
                if binding is not None and binding.dispatcher_episode_id is not None:
                    dispatcher = connection.execute(
                        "SELECT status FROM graph_runs WHERE operation_id=?",
                        (binding.dispatcher_operation_id,),
                    ).fetchone()
                    if dispatcher is None or dispatcher["status"] != "running":
                        raise ValueError("merge_episode_not_accepting_work")
                member_source = (
                    binding.source
                    if binding is not None and binding.dispatcher_episode_id is None
                    else None
                )
                require_dispatch(authority, member_merge_source=member_source)
                stored_episode = None
                if record.episode_id is not None:
                    episode = connection.execute(
                        "SELECT * FROM episodes WHERE episode_id=?", (record.episode_id,)
                    ).fetchone()
                    if episode is None:
                        raise KeyError(record.episode_id)
                    stored_episode = cast("AppStore", self)._episode_record(episode)
                    if stored_episode.project_id != record.project_id:
                        raise ValueError("branch merge requires its exact owner episode")
                if binding is None:
                    owner = connection.execute(
                        "SELECT owner_episode_id FROM graph_branches WHERE project_id=? AND branch_id=?",
                        (record.project_id, record.graph_target.branch_id),
                    ).fetchone()
                    if (
                        stored_episode is None
                        or stored_episode.graph_target != record.graph_target
                        or (
                            record.graph_target.kind == "branch"
                            and (owner is None or owner[0] != record.episode_id)
                        )
                    ):
                        raise ValueError("branch merge requires its exact owner episode")
                self._require_merge_source_available(connection, record)
                self._insert_agent_task(connection, record, continuation_cause="fresh")
                connection.execute(
                    "UPDATE episode_merge_request_receipts SET accepted_task_id=? "
                    "WHERE project_id=? AND attempt_id=?",
                    (record.operation_id, record.project_id, record.operation_id),
                )
                effects = merge_effects or {
                    "source": record.graph_target.model_dump(mode="json"),
                    "source_head": binding.source_head.model_dump(mode="json") if binding else None,
                    "destination": (
                        binding.destination
                        if binding
                        else stored_episode.graph_base_head.target
                        if stored_episode and stored_episode.graph_base_head
                        else GraphTargetRef()
                    ).model_dump(mode="json"),
                }
                if record.graph_target.kind == "branch":
                    self._insert_agent_task_receipt(
                        connection,
                        record.operation_id,
                        "merge_effects_required",
                        self._bounded_receipt_payload(effects),
                        tier="summary",
                        created_at=self.now(),
                    )
                if (
                    binding is not None
                    and binding.dispatcher_episode_id is not None
                    and binding.requires_agent
                ):
                    assert stored_episode is not None
                    self._reserve_merge_invocation(connection, stored_episode, record)
        except sqlite3.IntegrityError as exc:
            raise ValueError("another merge is already active for this branch") from exc
        stored = self.agent_task(record.operation_id)
        assert stored is not None
        return stored

    def _require_merge_source_available(
        self, connection: sqlite3.Connection, record: AgentTaskRecord
    ) -> None:
        from rcp.runs.task_policy import task_graph_capable

        if record.graph_target.kind == "main":
            return  # Legacy code-only merge has no graph source.
        writers = self._unsettled_graph_target_tasks_in_connection(
            connection, record.project_id, record.graph_target
        )
        if any(
            task.operation_id != record.operation_id
            and task.status in {"queued", "running", "pausing"}
            and task_graph_capable(task.kind, task.request)
            for task in writers
        ):
            raise ValueError("merge_source_has_live_writer")

    def recoverable_bound_merge_tasks(self) -> list[AgentTaskRecord]:
        """Return bound recovery candidates once; canonical delivery decides failed recovery."""
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM graph_runs WHERE kind='branch_merge' "
                "AND status IN ('queued','interrupted','failed') "
                "AND json_type(request_json, '$.merge_binding')='object' "
                "ORDER BY created_at, operation_id"
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def _reserve_merge_invocation(
        self, connection, episode: EpisodeRecord, record: AgentTaskRecord
    ):
        if episode.invocations_used >= episode.invocation_ceiling:
            raise ValueError("merge_budget_exhausted")
        connection.execute(
            "INSERT INTO episode_invocations (episode_id, operation_id, invocation_number, created_at) VALUES (?, ?, ?, ?)",
            (
                record.episode_id,
                record.operation_id,
                episode.invocations_used + 1,
                record.created_at,
            ),
        )
        connection.execute(
            "UPDATE episodes SET invocations_used=invocations_used+1, updated_at=? WHERE episode_id=?",
            (record.created_at, record.episode_id),
        )

    def reserve_branch_merge_invocation(self, operation_id: str) -> AgentTaskRecord:
        """Reserve judgment once if the plan needs conflict answers or review cards."""
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM graph_runs WHERE operation_id=?", (operation_id,)
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            task = self._agent_task_record(row)
            if task.kind != "branch_merge" or task.status not in {"queued", "running"}:
                raise ValueError("merge_allocation_not_queued")
            binding = self._require_merge_binding(connection, task, admission=True)
            if binding is None:
                raise ValueError("merge_binding_required")
            if binding.requires_agent:
                return task
            if binding.dispatcher_episode_id is not None:
                row = connection.execute(
                    "SELECT * FROM episodes WHERE episode_id=?", (task.episode_id,)
                ).fetchone()
                self._reserve_merge_invocation(
                    connection, cast("AppStore", self)._episode_record(row), task
                )
            request = {
                **task.request,
                "merge_binding": binding.model_copy(update={"requires_agent": True}).model_dump(
                    mode="json"
                ),
            }
            now = self.now()
            connection.execute(
                "UPDATE graph_runs SET request_json=?, updated_at=? WHERE operation_id=?",
                (json.dumps(request), now, operation_id),
            )
            return task.model_copy(update={"request": request, "updated_at": now})

    def requeue_owned_merge_task(self, operation_id: str) -> AgentTaskRecord:
        """Resume interrupted delivery on its allocation, or settle a fenced recovery."""
        refusal = None
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM graph_runs WHERE operation_id=?", (operation_id,)
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            task = self._agent_task_record(row)
            if task.kind != "branch_merge" or task.status != "interrupted":
                raise ValueError("merge_recovery_not_interrupted")
            now = self.now()
            try:
                binding = self._require_merge_binding(connection, task, admission=True)
                if binding is None:
                    raise ValueError("merge_binding_required")
            except ValueError as exc:
                if str(exc) != "merge_episode_not_accepting_work":
                    raise
                refusal = exc
                # Generic failure deliberately refuses terminal->terminal changes;
                # this is the dedicated recovery decision on an interrupted merge.
                connection.execute(
                    "UPDATE graph_runs SET status='failed', phase='failed', updated_at=?, "
                    "finished_at=?, last_activity_at=?, error=?, status_message=? "
                    "WHERE operation_id=? AND status='interrupted'",
                    (now, now, now, str(exc), str(exc), operation_id),
                )
                self._insert_agent_task_receipt(
                    connection,
                    operation_id,
                    "operation_failed",
                    self._bounded_receipt_payload({"status": "failed", "code": str(exc)}),
                    tier="summary",
                    created_at=now,
                )
                self._insert_agent_task_event(
                    connection, operation_id, str(exc), level="error", created_at=now
                )
                append_task_failed(connection, operation_id, now, previous_status="interrupted")
            if refusal is None:
                cast("AppStore", self)._require_project_accepts_new_work(
                    connection, task.project_id
                )
                self._require_merge_source_available(connection, task)
                connection.execute(
                    "UPDATE graph_runs SET status='queued', attempt=attempt+1, updated_at=?, "
                    "started_at=NULL, finished_at=NULL, phase='queued', error=NULL, failure_kind=NULL, "
                    "native_session_id=NULL, stage_root=NULL, stage_machine_id=NULL, write_scope_fingerprint=NULL, "
                    "status_message='Recovering fork merge.' WHERE operation_id=?",
                    (now, operation_id),
                )
                self._insert_agent_task_receipt(
                    connection,
                    operation_id,
                    "operation_dispatch_reset",
                    self._bounded_receipt_payload({"reason": "owned_merge_recovery"}),
                    tier="summary",
                    created_at=now,
                )
        if refusal is not None:
            raise refusal
        result = self.agent_task(operation_id)
        assert result is not None
        return result

    @staticmethod
    def _require_merge_binding(
        connection: sqlite3.Connection, record: AgentTaskRecord, *, admission: bool = False
    ):
        """Recheck source, destination and dispatcher at admission and live Apply."""
        from rcp.runs.branch_merge_request import MergeBinding
        from rcp.storage.branch_names import _chain_root

        raw = record.request.get("merge_binding")
        if raw is None:
            # Old human-dispatched episode merges always target main.
            _require_merge_destination_open(connection, record, GraphTargetRef())
            return None
        binding = MergeBinding.model_validate(raw)
        if record.request.get("episode_id") != record.episode_id:
            raise ValueError("merge_dispatcher_mismatch")
        if binding.source != record.graph_target or binding.source_head.target != binding.source:
            raise ValueError("merge_source_mismatch")
        source = connection.execute(
            "SELECT * FROM graph_branches WHERE project_id=? AND branch_id=?",
            (record.project_id, binding.source.branch_id),
        ).fetchone()
        if (
            source is None
            or GraphTargetRef.model_validate_json(source["parent_target_json"])
            != binding.destination
        ):
            raise ValueError("merge_destination_not_source")
        destination = None
        if binding.destination.kind == "branch":
            destination = connection.execute(
                "SELECT owner_episode_id, archived FROM graph_branches WHERE project_id=? AND branch_id=?",
                (record.project_id, binding.destination.branch_id),
            ).fetchone()
            if destination is None:
                raise ValueError("merge_destination_missing")
            if destination["archived"]:
                raise ValueError("merge_destination_archived")
        _require_merge_destination_open(connection, record, binding.destination)
        if binding.dispatcher_episode_id is None:
            from rcp.storage.membership import live_project_member

            # A member merges any fork; an episode branch delivers through episode Merge.
            if record.episode_id is not None or source["branch_id"] == source["owner_episode_id"]:
                raise ValueError("merge_source_is_episode_branch")
            if record.authorized_by is None or not live_project_member(
                connection, record.project_id, record.authorized_by.user_id
            ):
                raise ValueError("merge_member_required")
            return binding
        if binding.destination.kind == "main":
            raise ValueError("merge_main_requires_human")
        if binding.dispatcher_episode_id != record.episode_id:
            raise ValueError("merge_dispatcher_mismatch")
        root = _chain_root(connection, record.project_id, binding.dispatcher_episode_id)
        if (
            source["owner_episode_id"] != root
            or destination is None
            or destination["owner_episode_id"] != root
        ):
            raise ValueError("merge_branch_not_owned")
        dispatcher = connection.execute(
            "SELECT run.*, invocation.role FROM graph_runs run "
            "JOIN auto_research_invocations invocation ON invocation.operation_id=run.operation_id "
            "WHERE run.operation_id=? AND run.project_id=? AND run.episode_id=?",
            (binding.dispatcher_operation_id, record.project_id, binding.dispatcher_episode_id),
        ).fetchone()
        if (
            dispatcher is None
            or dispatcher["kind"] != "auto_research"
            or dispatcher["role"] != "orchestrator"
        ):
            raise ValueError("merge_requires_owning_orchestrator")
        if record.authorized_by is None or (
            record.authorized_by.space_id != dispatcher["authorized_space_id"]
            or record.authorized_by.user_id != dispatcher["authorized_user_id"]
            or record.authorized_by.display_name != dispatcher["authorized_display_name"]
        ):
            raise ValueError("merge_dispatcher_mismatch")
        if admission:
            episode = connection.execute(
                "SELECT status, ending, stop_requested_at FROM episodes WHERE episode_id=?",
                (binding.dispatcher_episode_id,),
            ).fetchone()
            if (
                episode is None
                or episode["status"] != "running"
                or episode["ending"] is not None
                or episode["stop_requested_at"] is not None
            ):
                raise ValueError("merge_episode_not_accepting_work")
        return binding

    def _child_chat_owner(
        self, connection: sqlite3.Connection, project_id: str, chat_id: str
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT worker.episode_id, NULL AS child_episode_id FROM auto_research_child_work AS worker "
            "JOIN graph_runs AS root ON root.operation_id = worker.root_operation_id "
            "WHERE worker.project_id = ? AND (worker.worker_id = ? "
            "OR json_extract(root.request_json, '$.chat_id') = ?) "
            "UNION ALL SELECT auto_research_episode_id, child_episode_id "
            "FROM auto_research_child_experiments WHERE project_id = ? "
            "AND child_episode_id = ? LIMIT 1",
            (project_id, chat_id, chat_id, project_id, chat_id),
        ).fetchone()

    @staticmethod
    def _continuation_chain_ids(connection: sqlite3.Connection, root_episode_id: str) -> set[str]:
        """The episode and every Add N turns continuation that follows it."""

        rows = connection.execute(
            "WITH RECURSIVE chain(episode_id) AS (SELECT ? UNION "
            "SELECT next.episode_id FROM episodes AS next "
            "JOIN chain ON next.continues_episode_id = chain.episode_id) "
            "SELECT episode_id FROM chain",
            (root_episode_id,),
        ).fetchall()
        return {row["episode_id"] for row in rows}

    @staticmethod
    def _orchestrator_chat_target(
        connection: sqlite3.Connection, project_id: str, chat_id: str
    ) -> GraphTargetRef | None:
        """The branch of the Auto-research chain whose root episode is this chat."""

        row = connection.execute(
            "SELECT root.graph_target_json FROM episodes AS root "
            "JOIN graph_branches AS branch ON branch.project_id = root.project_id "
            "AND branch.owner_episode_id = root.episode_id "
            "AND branch.branch_id = json_extract(root.graph_target_json, '$.branch_id') "
            "WHERE root.project_id = ? AND root.episode_id = ? AND root.mode = 'auto_research'",
            (project_id, chat_id),
        ).fetchone()
        return GraphTargetRef.model_validate_json(row[0]) if row is not None else None

    @staticmethod
    def _auto_research_lineage_running(connection: sqlite3.Connection, episode_id: str) -> bool:
        """Whether any Auto-research episode on this episode's graph target is still live."""

        return (
            connection.execute(
                "SELECT 1 FROM episodes AS member JOIN episodes AS owner "
                "ON member.project_id = owner.project_id "
                "AND member.graph_target_json = owner.graph_target_json "
                "WHERE owner.episode_id = ? AND member.mode = 'auto_research' "
                "AND member.status NOT IN ('completed', 'failed', 'needs_action', 'stopped') "
                "LIMIT 1",
                (episode_id,),
            ).fetchone()
            is not None
        )

    def child_human_turn_refusal(self, project_id: str, chat_id: str) -> dict[str, str] | None:
        """Why a read-only Auto-research child or orchestrator chat refuses a human turn."""
        with self.connection() as connection:
            return self._child_human_turn_refusal(connection, project_id, chat_id)

    def _child_human_turn_refusal(
        self, connection: sqlite3.Connection, project_id: str, chat_id: str
    ) -> dict[str, str] | None:
        if self._orchestrator_chat_target(connection, project_id, chat_id) is not None:
            # An ended chain's orchestrator conversation takes ordinary human turns.
            if self._auto_research_lineage_running(connection, chat_id):
                return {
                    "code": "auto_research_orchestrator_running",
                    "detail": "This orchestrator is still running. Message orchestrator.",
                }
            return None
        owner = self._child_chat_owner(connection, project_id, chat_id)
        if owner is None:
            return None
        if self._auto_research_lineage_running(connection, owner["episode_id"]):
            return {
                "code": "auto_research_child_read_only",
                "detail": "This child belongs to a running orchestrator lineage. Message orchestrator.",
            }
        if owner["child_episode_id"] is not None:
            # A continuation of the child Experiment runs in the same chat.
            chain = self._continuation_chain_ids(connection, owner["child_episode_id"])
            statuses = [
                row["status"]
                for row in connection.execute(
                    f"SELECT status FROM episodes WHERE episode_id IN ({','.join('?' for _ in chain)})",
                    tuple(chain),
                )
            ]
            if not statuses or any(
                status not in {"completed", "failed", "needs_action", "stopped"}
                for status in statuses
            ):
                return {
                    "code": "auto_research_child_read_only",
                    "detail": "This child Experiment is still running. Message orchestrator.",
                }
        try:
            cast("AppStore", self).require_episode_binding_admission_open(
                connection, project_id, episode_id=owner["episode_id"]
            )
        except ValueError as exc:
            code = str(exc)
            return {
                "code": code,
                "detail": {
                    "episode_isolation_unavailable": "This episode's isolation is being removed or has been removed. This child chat cannot accept new turns.",
                    "episode_merge_reserved": "This episode's branch is being merged. Wait for the merge to finish.",
                }.get(code, code),
            }
        return None

    def _require_child_turn_admission(
        self, connection: sqlite3.Connection, record: AgentTaskRecord
    ) -> None:
        if record.kind not in {"node_chat", "project_chat"} or _origin_bound_edit(record.request):
            return
        chat_id = record.request.get("chat_id")
        if not isinstance(chat_id, str):
            return
        owner = self._child_chat_owner(connection, record.project_id, chat_id)
        if owner is None:
            refusal = self._child_human_turn_refusal(connection, record.project_id, chat_id)
            if refusal is not None:
                raise ValueError(refusal["code"])
            return
        parent = connection.execute(
            "SELECT episode_id FROM graph_runs WHERE operation_id = ?",
            (record.parent_operation_id,),
        ).fetchone()
        if record.episode_id is not None:
            # A child Experiment's Add N turns continuation keeps its chat, so
            # every member of that chain owns it; its first turn's parent is
            # the previous member's.
            child_chain = (
                self._continuation_chain_ids(connection, owner["child_episode_id"])
                if owner["child_episode_id"] is not None
                else set()
            )
            if record.episode_id != owner["episode_id"] and record.episode_id not in child_chain:
                raise ValueError("auto_research_child_episode_owned")
            if (
                parent is not None
                and parent["episode_id"] != record.episode_id
                and not {parent["episode_id"], record.episode_id} <= child_chain
            ):
                raise ValueError("auto_research_child_episode_owned")
            return
        # Episode recovery retains its owner; generic retries and watchers cannot
        # convert an orchestrator allocation into a human-owned turn.
        if self._child_turn_episode_owned(
            connection, parent["episode_id"] if parent is not None else None, record.request
        ):
            raise ValueError("auto_research_child_episode_owned")
        refusal = self._child_human_turn_refusal(connection, record.project_id, chat_id)
        if refusal is not None:
            raise ValueError(refusal["code"])

    def _child_turn_episode_owned(
        self,
        connection: sqlite3.Connection,
        parent_episode_id: str | None,
        request: Mapping[str, object],
    ) -> bool:
        """Whether a child-chat turn continues an orchestrator allocation."""

        if parent_episode_id is not None or request.get("trigger") == "orchestrator":
            return True
        watcher_ids = request.get("watcher_ids")
        if not isinstance(watcher_ids, list) or not watcher_ids:
            return False
        placeholders = ",".join("?" for _ in watcher_ids)
        return (
            connection.execute(
                f"SELECT 1 FROM watchers JOIN graph_runs AS origin "
                f"ON origin.operation_id = watchers.origin_turn_id "
                f"WHERE watchers.watcher_id IN ({placeholders}) "
                "AND origin.episode_id IS NOT NULL LIMIT 1",
                watcher_ids,
            ).fetchone()
            is not None
        )

    def episode_child_recovery_refusal(self, previous: AgentTaskRecord) -> str | None:
        """Why generic Retry or Resume cannot continue an orchestrator-started child turn.

        Child Work recovers only through its orchestrator, because a generic
        continuation has no episode and admission refuses it as episode-owned. A
        child Experiment turn keeps its episode, so its recovery is refused once
        the owning orchestrator has ended, unless the child Experiment's own Stop
        is still pending: that recovery only settles an already-paid turn behind
        the parent's Stop or ending fence.
        """

        if previous.kind not in {"node_chat", "project_chat"} or _origin_bound_edit(
            previous.request
        ):
            return None
        chat_id = previous.request.get("chat_id")
        if not isinstance(chat_id, str):
            return None
        with self.connection() as connection:
            owner = self._child_chat_owner(connection, previous.project_id, chat_id)
            if owner is None:
                return None
            # Any member of the child Experiment's continuation chain is that child.
            child_chain = (
                self._continuation_chain_ids(connection, owner["child_episode_id"])
                if owner["child_episode_id"] is not None
                else set()
            )
            if previous.episode_id is None or previous.episode_id not in child_chain:
                owned = self._child_turn_episode_owned(
                    connection, previous.episode_id, previous.request
                )
                return "auto_research_child_episode_owned" if owned else None
            rows = {
                row["episode_id"]: row
                for row in connection.execute(
                    "SELECT episode_id, status, stop_requested_at, stop_settled_at "
                    "FROM episodes WHERE episode_id IN (?, ?)",
                    (owner["episode_id"], previous.episode_id),
                ).fetchall()
            }
        parent = rows.get(owner["episode_id"])
        child = rows.get(previous.episode_id)
        if parent is not None and parent["status"] not in {
            "completed",
            "failed",
            "needs_action",
            "stopped",
        }:
            return None
        if (
            child is not None
            and child["stop_requested_at"] is not None
            and child["stop_settled_at"] is None
        ):
            return None
        return "auto_research_child_episode_owned"

    def _require_no_active_human_child_turn(
        self, connection: sqlite3.Connection, episode: EpisodeRecord
    ) -> None:
        root = _chain_root(connection, episode.project_id, episode.episode_id)
        rows = connection.execute(
            "WITH RECURSIVE chain(episode_id) AS (SELECT ? UNION "
            "SELECT next.episode_id FROM episodes AS next "
            "JOIN chain ON next.continues_episode_id = chain.episode_id), "
            "chats(chat_id) AS ("
            "SELECT worker.worker_id FROM auto_research_child_work AS worker "
            "JOIN chain ON chain.episode_id = worker.episode_id UNION "
            "SELECT json_extract(root.request_json, '$.chat_id') "
            "FROM auto_research_child_work AS worker "
            "JOIN chain ON chain.episode_id = worker.episode_id "
            "JOIN graph_runs AS root ON root.operation_id = worker.root_operation_id UNION "
            "SELECT child.child_episode_id FROM auto_research_child_experiments AS child "
            "JOIN chain ON chain.episode_id = child.auto_research_episode_id "
            # The chain's own orchestrator conversation.
            "UNION SELECT ?) "
            "SELECT run.request_json FROM graph_runs AS run "
            "JOIN chats ON chats.chat_id = json_extract(run.request_json, '$.chat_id') "
            "WHERE run.project_id = ? AND run.episode_id IS NULL "
            "AND run.kind IN ('node_chat', 'project_chat') "
            "AND run.status IN ('queued', 'running', 'pausing')",
            (root, root, episode.project_id),
        ).fetchall()
        for row in rows:
            request = json.loads(row["request_json"])
            if not _origin_bound_edit(request):
                raise ValueError(f"auto_research_child_turn_active:{request['chat_id']}")

    def _insert_agent_task(
        self,
        connection: sqlite3.Connection,
        record: AgentTaskRecord,
        *,
        continuation_cause: str,
    ) -> None:
        if continuation_cause not in _AGENT_TASK_CONTINUATION_CAUSES:
            raise ValueError("An agent task admission has an invalid continuation cause.")
        if self._contains_legacy_lineage_key(record.request):
            raise ValueError("agent task requests must use episode_id, not campaign_id")
        if refusal := cast("AppStore", self)._agent_task_turn_refusal(connection, record):
            raise AgentTaskAdmissionConflict(refusal)
        self._require_child_turn_admission(connection, record)
        self._validate_dispatch_authority_insert(connection, record)
        record, session_resolution = self._bind_chat_stage(connection, record, continuation_cause)
        self._require_session_launch_available(connection, record)
        self._validate_experiment_task_insert(connection, record)
        self._validate_graph_target_insert(connection, record)
        self._require_graph_branch_admission_open(connection, record)
        if record.kind == "branch_merge" and record.request.get("merge_binding") is None:
            reservation = connection.execute(
                "SELECT json_extract(state_json, '$.merge_reservation') "
                "FROM episode_isolation_states WHERE project_id = ? AND owner_episode_id = ?",
                (record.project_id, record.episode_id),
            ).fetchone()
            held = reservation[0] if reservation is not None else None
            # A code-only merge exists only inside its owner's Merge reservation.
            if (held is not None or record.graph_target.kind == "main") and (
                held != record.operation_id
            ):
                raise ValueError("episode_merge_reservation_changed")
        elif record.kind != "branch_merge" and not _origin_bound_edit(record.request):
            self.require_episode_binding_admission_open(
                connection,
                record.project_id,
                episode_id=record.episode_id,
                branch_id=record.graph_target.branch_id,
            )
        connection.execute(
            """
            INSERT INTO graph_runs (
                operation_id, project_id, episode_id, kind, status, request_json,
                created_at, updated_at, started_at, finished_at,
                status_message, error, applied_revision, result_json, attempt,
                parent_operation_id, runtime_id, native_session_id, login_id, stage_machine_id,
                history_only, stage_root, graph_target_json, write_scope_fingerprint,
                estimate_seconds, estimate_samples, phase,
                last_activity_at, dispatch_authority_json, authorized_space_id,
                authorized_user_id, authorized_display_name, visible, failure_kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.operation_id,
                record.project_id,
                record.episode_id,
                record.kind,
                record.status,
                json.dumps(record.request, separators=(",", ":")),
                record.created_at,
                record.updated_at,
                record.started_at,
                record.finished_at,
                record.status_message,
                record.error,
                record.applied_revision,
                self._bounded_result_json(record.result),
                record.attempt,
                record.parent_operation_id,
                record.runtime_id,
                record.native_session_id,
                record.login_id,
                record.stage_machine_id,
                int(record.history_only),
                record.stage_root,
                graph_target_json(record.graph_target),
                record.write_scope_fingerprint,
                record.estimate_seconds,
                record.estimate_samples,
                record.phase,
                record.last_activity_at,
                (
                    record.dispatch_authority.model_dump_json()
                    if record.dispatch_authority is not None
                    else None
                ),
                record.authorized_by.space_id if record.authorized_by is not None else None,
                record.authorized_by.user_id if record.authorized_by is not None else None,
                record.authorized_by.display_name if record.authorized_by is not None else None,
                int(record.visible),
                record.failure_kind,
            ),
        )
        initialize_task_chat_name(
            connection,
            record.project_id,
            record.kind,
            record.request,
            record.graph_target.branch_id,
        )
        chat_id = record.request.get("chat_id")
        ensure_turn_agent(
            connection,
            agent_id=chat_id if isinstance(chat_id, str) and chat_id else None,
            project_id=record.project_id,
            episode_id=record.episode_id,
            created_at=record.created_at,
        )
        record_client_request(self, connection, record)
        record_evidence_flag_address(self, connection, record)
        from rcp.storage.bulletin import bulletin_delta_operation

        bulletin_operation_id = record.operation_id
        if continuation_cause in {"retry", "resume"} and record.parent_operation_id:
            bulletin_operation_id = bulletin_delta_operation(connection, record.parent_operation_id)
        self._insert_agent_task_receipt(
            connection,
            record.operation_id,
            "operation_admitted",
            self._bounded_receipt_payload(
                {
                    "kind": record.kind,
                    "attempt": record.attempt,
                    "parent_operation_id": record.parent_operation_id,
                    "continuation_cause": continuation_cause,
                    "bulletin_operation_id": bulletin_operation_id,
                    "admission_committed": True,
                }
            ),
            tier="summary",
            created_at=record.created_at,
        )

        if session_resolution is not None:
            self._insert_agent_task_receipt(
                connection,
                record.operation_id,
                "chat_session_resolution",
                self._bounded_receipt_payload(session_resolution),
                tier="summary",
                created_at=record.created_at,
            )
        self._bind_agent_session(connection, record.operation_id)

    def validate_agent_task_graph_target(self, record: AgentTaskRecord) -> None:
        """Recheck the same durable target contract immediately before dispatch."""

        with self.connection() as connection:
            self._validate_graph_target_insert(connection, record)

    @staticmethod
    def _validate_graph_target_insert(
        connection: sqlite3.Connection,
        record: AgentTaskRecord,
    ) -> None:
        """Bind every graph-capable continuation to its durable target."""

        if record.kind == "branch_merge" and record.request.get("merge_binding") is not None:
            AgentTaskStoreMixin._require_merge_binding(connection, record)
            return

        if record.episode_id is None:
            if record.graph_target.kind == "branch":
                if (
                    record.kind not in {"node_chat", "project_chat", "artifact_edit"}
                    or record.request.get("patch_kind", "work") != "work"
                    or record.request.get("control_episode_id") is not None
                ):
                    raise ValueError(
                        "only an ordinary conversation may independently target a branch"
                    )
                branch = connection.execute(
                    "SELECT 1 FROM graph_branches WHERE project_id=? AND branch_id=?",
                    (record.project_id, record.graph_target.branch_id),
                ).fetchone()
                if branch is None:
                    raise ValueError(
                        "a branch conversation requires its exact project graph branch"
                    )
        else:
            episode = connection.execute(
                "SELECT project_id, mode, graph_target_json FROM episodes WHERE episode_id = ?",
                (record.episode_id,),
            ).fetchone()
            if episode is None:
                raise ValueError("an episode task requires its durable episode parent")
            if episode["project_id"] != record.project_id:
                raise ValueError("an episode task belongs to another project")
            if json.loads(episode["graph_target_json"])["kind"] != record.graph_target.kind or (
                json.loads(episode["graph_target_json"]).get("branch_id")
                != record.graph_target.branch_id
            ):
                branch = connection.execute(
                    "SELECT owner_episode_id FROM graph_branches WHERE project_id=? AND branch_id=?",
                    (record.project_id, record.graph_target.branch_id),
                ).fetchone()
                if not (
                    episode["mode"] == "auto_research"
                    and record.kind in {"node_chat", "project_chat"}
                    and record.request.get("trigger") == "orchestrator"
                    and record.request.get("patch_kind", "work") == "work"
                    and record.graph_target.kind == "branch"
                    and branch is not None
                    and branch["owner_episode_id"]
                    == _chain_root(connection, record.project_id, record.episode_id)
                ):
                    raise ValueError("an episode task cannot change its graph target")

        if record.parent_operation_id is None:
            return
        parent = connection.execute(
            "SELECT graph_target_json FROM graph_runs WHERE operation_id = ?",
            (record.parent_operation_id,),
        ).fetchone()
        if parent is None:
            return
        if json.loads(parent["graph_target_json"]) != record.graph_target.model_dump(mode="json"):
            raise ValueError("a task continuation cannot change its graph target")

    @staticmethod
    def _require_graph_branch_admission_open(
        connection: sqlite3.Connection, record: AgentTaskRecord
    ) -> None:
        """Refuse archived targets; serialize graph writers with an active merge."""

        from rcp.runs.task_policy import task_graph_capable

        if record.graph_target.kind != "branch":
            return
        archived = connection.execute(
            "SELECT archived FROM graph_branches WHERE project_id=? AND branch_id=?",
            (record.project_id, record.graph_target.branch_id),
        ).fetchone()
        if archived is not None and archived[0]:
            raise ValueError("graph_branch_archived")
        if record.kind == "branch_merge" or not task_graph_capable(record.kind, record.request):
            return
        merging = connection.execute(
            """
            SELECT 1 FROM graph_runs
            WHERE project_id = ? AND graph_target_json = ?
              AND kind = 'branch_merge' AND status IN ('queued', 'running', 'pausing')
            LIMIT 1
            """,
            (record.project_id, graph_target_json(record.graph_target)),
        ).fetchone()
        if merging is not None:
            raise AgentTaskAdmissionConflict(
                "The graph branch is being merged. Try again after the merge settles."
            )

    @classmethod
    def _contains_legacy_lineage_key(cls, value: object) -> bool:
        if isinstance(value, dict):
            return "campaign_id" in value or any(
                cls._contains_legacy_lineage_key(item) for item in value.values()
            )
        if isinstance(value, list):
            return any(cls._contains_legacy_lineage_key(item) for item in value)
        return False

    @staticmethod
    def _validate_dispatch_authority_insert(
        connection: sqlite3.Connection,
        record: AgentTaskRecord,
    ) -> None:
        """Keep a recovery or continuation on its parent's admitted authority."""

        if record.kind == "artifact_edit":
            if record.dispatch_authority is not None:
                raise ValueError("An artifact edit cannot carry graph authority.")
            return

        if record.kind == "episode_report":
            if record.episode_id is None or record.parent_operation_id is None:
                raise ValueError(
                    "An episode report allocation requires its concluding episode task."
                )
            if record.dispatch_authority is not None:
                raise ValueError("An episode report allocation cannot carry graph authority.")
            parent = connection.execute(
                """
                SELECT run.project_id, run.episode_id
                FROM graph_runs AS run
                WHERE run.operation_id = ? AND run.episode_id = ?
                  AND (
                    (run.visible = 1 AND run.kind != 'episode_report')
                    OR (run.visible = 0 AND run.kind = 'episode_report')
                  )
                """,
                (record.parent_operation_id, record.episode_id),
            ).fetchone()
            if parent is None or parent["project_id"] != record.project_id:
                raise ValueError(
                    "An episode report allocation must continue its exact concluding task "
                    "or the report task it retries."
                )
            return

        if record.kind == "auto_research":
            if record.episode_id is None:
                raise ValueError("An episode task requires its exact episode identity.")
            if (
                connection.execute(
                    "SELECT 1 FROM auto_research_episodes WHERE episode_id = ?",
                    (record.episode_id,),
                ).fetchone()
                is None
            ):
                raise ValueError("An Auto-research task requires its canonical mode state.")
            request = record.request
            role = TypeAdapter(AutoResearchRole).validate_python(request.get("role"))
            raw_actor = request.get("actor_operation_id")
            if not isinstance(raw_actor, str) or not raw_actor.strip():
                raise ValueError("An Auto-research task requires its canonical actor identity.")
            actor_operation_id = raw_actor.strip()
            is_root = record.parent_operation_id is None
            expected = AgentDispatchAuthority(
                profile="orchestrator" if role == "orchestrator" else "ordinary",
                task_contract="orchestrate" if role == "orchestrator" else "work_auto",
                scope=AgentDispatchScope(
                    run_truth_scope=sorted(set(request.get("run_truth_scope") or ())),
                    episode_id=record.episode_id,
                    patch_kind="work",
                ),
            )
            require_dispatch(expected)
            if record.dispatch_authority != expected:
                raise ValueError(
                    "An Auto-research task must carry its exact server-owned dispatch authority."
                )

            if is_root:
                if role != "orchestrator" or actor_operation_id != record.operation_id:
                    raise ValueError(
                        "An Auto-research root must be its sole canonical orchestrator actor."
                    )
                return

            parent = connection.execute(
                """
                SELECT run.*, invocation.role AS auto_research_role,
                       invocation.actor_operation_id
                FROM graph_runs AS run
                JOIN auto_research_invocations AS invocation
                  ON invocation.operation_id = run.operation_id
                WHERE run.operation_id = ? AND run.episode_id = ?
                """,
                (record.parent_operation_id, record.episode_id),
            ).fetchone()
            if (
                parent is None
                or parent["project_id"] != record.project_id
                or parent["kind"] != record.kind
            ):
                raise ValueError(
                    "An agent task continuation must preserve its parent's project and task kind."
                )

            if actor_operation_id == record.operation_id:
                parent_role = TypeAdapter(AutoResearchRole).validate_python(
                    parent["auto_research_role"]
                )
                if role != "worker" or parent_role != "orchestrator":
                    raise ValueError(
                        "Only the Auto-research orchestrator may admit a new worker actor."
                    )
                parent_json = parent["dispatch_authority_json"]
                if parent_json is None:
                    raise ValueError("A new Auto-research worker requires orchestrator authority.")
                parent_authority = AgentDispatchAuthority.model_validate_json(parent_json)
                assert record.dispatch_authority is not None
                if (
                    parent_authority.profile != "orchestrator"
                    or parent_authority.task_contract != "orchestrate"
                    or record.dispatch_authority.scope.episode_id
                    != parent_authority.scope.episode_id
                    or record.dispatch_authority.scope.run_truth_scope
                    != parent_authority.scope.run_truth_scope
                ):
                    raise ValueError("An Auto-research worker must inherit project-wide scope.")
                return

            origin = connection.execute(
                """
                SELECT run.dispatch_authority_json,
                       invocation.role AS auto_research_role
                FROM graph_runs AS run
                JOIN auto_research_invocations AS invocation
                  ON invocation.operation_id = run.operation_id
                WHERE run.operation_id = ? AND run.episode_id = ?
                """,
                (actor_operation_id, record.episode_id),
            ).fetchone()
            if origin is None:
                raise ValueError(
                    "An Auto-research continuation requires its canonical actor origin."
                )
            origin_role = TypeAdapter(AutoResearchRole).validate_python(
                origin["auto_research_role"]
            )
            if origin_role != role:
                raise ValueError(
                    "An Auto-research continuation cannot change its canonical actor role."
                )
            origin_json = origin["dispatch_authority_json"]
            if origin_json is not None:
                origin_authority = AgentDispatchAuthority.model_validate_json(origin_json)
                if record.dispatch_authority != origin_authority:
                    raise ValueError(
                        "An Auto-research continuation must preserve actor-origin authority."
                    )
                return

            # Migration-only: a same-allocation Resume/Retry of an actor recorded before
            # dispatch authority existed may bind today's closed contract. Paid continuations,
            # wakes, and reauthorization may not use this exception.
            parent_actor = parent["actor_operation_id"]
            if not (
                record.attempt == int(parent["attempt"]) + 1
                and parent_actor == actor_operation_id
                and parent["dispatch_authority_json"] is None
            ):
                raise ValueError(
                    "An Auto-research continuation cannot invent authority for an unbound actor."
                )
            return

        if record.parent_operation_id is None:
            return
        parent = connection.execute(
            """
            SELECT project_id, kind, dispatch_authority_json
            FROM graph_runs WHERE operation_id = ?
            """,
            (record.parent_operation_id,),
        ).fetchone()
        if parent is None:
            raise ValueError("An agent task continuation requires its existing parent task.")
        if parent["project_id"] != record.project_id or parent["kind"] != record.kind:
            raise ValueError(
                "An agent task continuation must preserve its parent's project and task kind."
            )
        if parent["dispatch_authority_json"] is None:
            # A task recorded before dispatch authority existed carries none. An
            # authorization that never happened cannot be invented retroactively,
            # and refusing here would strand every pre-upgrade Resume and Retry.
            # The child still resolves and gates its own binding at dispatch.
            return
        parent_authority = AgentDispatchAuthority.model_validate_json(
            parent["dispatch_authority_json"]
        )
        if record.dispatch_authority != parent_authority:
            raise ValueError(
                "An agent task continuation must preserve its parent's dispatch authority."
            )

    @staticmethod
    def _current_chat_session_row(
        connection: sqlite3.Connection, project_id: str, kind: str, chat_id: str
    ) -> sqlite3.Row | None:
        """The turn that bound the chat's current session: its conversation's newest binding."""
        kind_test, kinds = _kinds_in("run", kind)
        return connection.execute(
            "SELECT run.*, "
            + _SESSION_DROP_COLUMNS
            + " FROM agent_sessions AS session JOIN graph_runs AS run "
            "ON run.operation_id = session.operation_id "
            f"WHERE session.agent_id = ? AND session.project_id = ? AND {kind_test} "
            "ORDER BY run.created_at DESC, run.rowid DESC LIMIT 1",
            (chat_id, project_id, *kinds),
        ).fetchone()

    def _bind_agent_session(self, connection: sqlite3.Connection, operation_id: str) -> None:
        """Point the agent at this turn's native session, and receipt a replaced one."""
        row = connection.execute(
            "SELECT * FROM graph_runs WHERE operation_id = ?", (operation_id,)
        ).fetchone()
        request = json.loads(row["request_json"])
        chat_id = request.get("chat_id")
        if (
            row["kind"] not in SESSION_TASK_KINDS
            or not row["native_session_id"]
            or not isinstance(chat_id, str)
            or not chat_id
            or _origin_bound_edit(request)
        ):
            return
        now = self.now()
        replaced = bind_session(
            connection,
            AgentSessionRecord(
                agent_id=chat_id,
                project_id=row["project_id"],
                kind=row["kind"],
                provider=request.get("provider") or "",
                machine_id=request.get("run_on") or "",
                native_session_id=row["native_session_id"],
                bound_at=now,
                operation_id=operation_id,
            ),
        )
        if replaced is None:
            return
        self._insert_agent_task_receipt(
            connection,
            operation_id,
            "agent_session_replaced",
            self._bounded_receipt_payload(
                {
                    "replaced_operation_id": replaced.operation_id,
                    "replaced_provider": replaced.provider,
                    "replaced_machine_id": replaced.machine_id,
                    "reason": self._session_replacement_reason(connection, operation_id),
                }
            ),
            tier="summary",
            created_at=now,
        )

    @staticmethod
    def _session_replacement_reason(connection: sqlite3.Connection, operation_id: str) -> str:
        """Why this turn did not continue the bound session: its resolution, else its admission."""
        rows = {
            row["category"]: json.loads(row["payload_json"])
            for row in connection.execute(
                "SELECT category, payload_json FROM graph_run_receipts WHERE operation_id = ? "
                "AND category IN ('chat_session_resolution', 'operation_admitted') "
                "ORDER BY receipt_id",
                (operation_id,),
            )
        }
        resolved = rows.get("chat_session_resolution", {}).get("reason_code")
        return str(resolved or rows.get("operation_admitted", {}).get("continuation_cause") or "")

    def newest_chat_turn(self, project_id: str, chat_id: str) -> AgentTaskRecord | None:
        """The chat's newest visible non-Experiment turn, whose settings a plain wake continues.

        An Experiment loop turn in the same chat carries episode controls, which
        would make the wake skip the chat's session binding.
        """

        with self.connection() as connection:
            kinds = sorted(SESSION_TASK_KINDS)
            row = connection.execute(
                f"""
                SELECT * FROM graph_runs
                WHERE project_id = ? AND visible = 1
                  AND kind IN ({", ".join("?" for _ in kinds)})
                  AND json_extract(request_json, '$.chat_id') = ?
                  AND json_extract(request_json, '$.control_episode_id') IS NULL
                ORDER BY created_at DESC, rowid DESC LIMIT 1
                """,
                (project_id, *kinds, chat_id),
            ).fetchone()
        return self._agent_task_record(row) if row is not None else None

    def current_chat_agent(
        self, project_id: str, kind: str, chat_id: str
    ) -> dict[str, object] | None:
        """The machine and agent of the chat's current session, which a wake continues."""

        with self.connection() as connection:
            row = self._current_chat_session_row(connection, project_id, kind, chat_id)
        if row is None:
            return None
        profile = launch_profile(json.loads(row["request_json"]))
        return {key: profile[key] for key in ("run_on", *_WAKE_FOLLOWS_CHAT)}

    def _dropped_chat_session_reason(
        self, connection: sqlite3.Connection, row: sqlite3.Row
    ) -> str | None:
        """Why the provider can no longer continue this row's session, when it cannot.

        The classification Retry uses to refuse resuming a dropped session, except
        `session_limit`: it also matches account quota, after which the session
        itself can still continue.
        """

        classification = self.failure_classification(
            row["operation_id"], row["error"] or "", connection=connection
        )
        if classification == "stale_session":
            return "session_stale"
        return row["session_dropped"]

    def _chat_turn_branch_refusal(
        self, connection: sqlite3.Connection, row: sqlite3.Row
    ) -> str | None:
        """Why a member cannot branch this turn now, or None when they can.

        `row` carries the session-drop columns. Branch creation, a branch's first
        turn, and the task view's branch offer all ask this one question.
        """

        request = json.loads(row["request_json"])
        provider = request.get("provider")
        if (
            row["kind"] not in SESSION_TASK_KINDS
            or provider not in PROVIDERS
            or not PROVIDERS[provider].supports_session_fork
            or bool((request.get("artifact_edit") or {}).get("origin_bound"))
            or not row["native_session_id"]
            or not row["stage_root"]
            or row["status"] in ACTIVE_AGENT_TASK_STATUSES | {"paused"}
            or row["history_only"]
            or row["recovery_abandoned"]
            or not request.get("run_on")
        ):
            return "chat_turn_not_branchable"
        latest = connection.execute(
            "SELECT run.*, " + _SESSION_DROP_COLUMNS + " FROM graph_runs AS run "
            "WHERE project_id = ? AND native_session_id = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (row["project_id"], row["native_session_id"]),
        ).fetchone()
        if self._dropped_chat_session_reason(connection, row) is not None or (
            latest is not None and self._dropped_chat_session_reason(connection, latest) is not None
        ):
            return "chat_session_expired"
        if (
            not row["native_cut_point"]
            and cast("AppStore", self)._latest_session_turn_id(
                connection, row["project_id"], row["native_session_id"]
            )
            != row["operation_id"]
        ):
            return "chat_fork_source_moved"
        return None

    def _chat_turn_row(
        self, connection: sqlite3.Connection, operation_id: str
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT run.*, " + _SESSION_DROP_COLUMNS + " FROM graph_runs AS run "
            "WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()

    def branchable_chat_turns(self, operation_ids: list[str]) -> set[str]:
        """The listed turns a member can branch now."""

        with self.connection() as connection:
            rows = connection.execute(
                "SELECT run.*, " + _SESSION_DROP_COLUMNS + " FROM graph_runs AS run "
                "WHERE operation_id IN (SELECT value FROM json_each(?)) AND kind IN "
                "(SELECT value FROM json_each(?)) AND native_session_id IS NOT NULL",
                (json.dumps(operation_ids), json.dumps(sorted(SESSION_TASK_KINDS))),
            ).fetchall()
            return {
                row["operation_id"]
                for row in rows
                if self._chat_turn_branch_refusal(connection, row) is None
            }

    def current_chat_session(
        self, project_id: str, kind: str, chat_id: str
    ) -> AgentTaskRecord | None:
        """Read the latest binding, never looking back past an unusable session."""
        with self.connection() as connection:
            row = self._current_chat_session_row(connection, project_id, kind, chat_id)
            if row is None:
                return None
            dropped = self._dropped_chat_session_reason(connection, row)
        data = dict(row)
        data.pop("session_dropped")
        current = self._agent_task_record(data)
        if row["recovery_abandoned"] or dropped is not None:
            return current.model_copy(update={"native_session_id": None})
        return current

    def _orchestrator_session_seed(
        self, connection: sqlite3.Connection, record: AgentTaskRecord, chat_id: str
    ) -> tuple[str, sqlite3.Row | None, str | None] | None:
        """The orchestrator session an ended chain's first human turn resumes.

        None when the chat is no Auto-research chain root on this target. Otherwise
        the reason code, the newest chain member's orchestrator binding, or no
        binding when that session cannot continue on this turn's provider and machine,
        and the operation a provider switch summarizes.
        """

        if self._orchestrator_chat_target(connection, record.project_id, chat_id) != (
            record.graph_target
        ):
            return None
        member = connection.execute(
            "WITH RECURSIVE chain(episode_id) AS (SELECT ? UNION "
            "SELECT next.episode_id FROM episodes AS next "
            "JOIN chain ON next.continues_episode_id = chain.episode_id) "
            "SELECT episode.episode_id, episode.root_operation_id FROM episodes AS episode "
            "JOIN chain USING (episode_id) ORDER BY episode.created_at DESC, episode.rowid DESC "
            "LIMIT 1",
            (chat_id,),
        ).fetchone()
        latest = cast("AppStore", self)._auto_research_actor_latest_row(
            connection, member["episode_id"], member["root_operation_id"] or ""
        )
        binding = (
            None
            if latest is None
            else connection.execute(
                "SELECT run.*, " + _SESSION_DROP_COLUMNS + " FROM graph_runs AS run "
                "WHERE run.operation_id = ?",
                (latest["operation_id"],),
            ).fetchone()
        )
        if (
            binding is None
            or binding["history_only"]
            or not binding["native_session_id"]
            or not binding["stage_root"]
        ):
            return "orchestrator_session_unavailable", None, None
        # A session the provider already dropped cannot continue here either.
        if binding["recovery_abandoned"]:
            return "session_recovery_abandoned", None, None
        if (dropped := self._dropped_chat_session_reason(connection, binding)) is not None:
            return dropped, None, None
        previous = json.loads(binding["request_json"])
        reason = native_session_profile_reason(previous, record.request)
        if reason != "current_session":
            return reason, None, binding["operation_id"] if reason == "provider_mismatch" else None
        return "orchestrator_session", binding, binding["operation_id"]

    def _chat_fork_launch(
        self, connection: sqlite3.Connection, record: AgentTaskRecord, chat_id: str
    ) -> tuple[dict[str, str | None], str | None, str | None]:
        """The fork a branched chat's turn launches, its source turn, and any refusal.

        The first turn records the pinned source session and operation. Later
        turns carry them until the chat has its own session. A cut permits the
        source to continue; without a cut the source session must not have moved.
        """

        none: dict[str, str | None] = dict.fromkeys(_FORK_FIELDS)
        own = connection.execute(
            "SELECT request_json FROM graph_runs WHERE project_id = ? AND kind = ? "
            "AND json_extract(request_json, '$.chat_id') = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (record.project_id, record.kind, chat_id),
        ).fetchone()
        if own is not None:
            if self._current_chat_session_row(connection, record.project_id, record.kind, chat_id):
                return none, None, None
            carried = json.loads(own["request_json"])
            if not carried.get("fork_session_id"):
                return none, None, None
            fork = cast("AppStore", self)._chat_fork_record(connection, record.project_id, chat_id)
            if fork is None or fork.detached:
                return none, None, None
            if launch_profile(record.request) != launch_profile(carried):
                raise ValueError("A branched turn must use its source launch profile.")
            return (
                {field: carried.get(field) for field in _FORK_FIELDS},
                None,
                cast("AppStore", self)._chat_fork_refusal(connection, fork, carried),
            )
        pending = cast("AppStore", self)._pending_chat_fork(connection, record.project_id, chat_id)
        if pending is None:
            return none, None, None
        fork, source = pending
        source_request = json.loads(source["request_json"])
        if (
            record.graph_target != fork.graph_target
            or record.kind != fork.kind
            or record.request.get("node_id") != fork.node_id
        ):
            raise ValueError("The branched conversation must keep its graph target and scope.")
        if launch_profile(record.request) != launch_profile(source_request):
            raise ValueError("A branched turn must use its source launch profile.")
        return (
            {
                "fork_session_id": source["native_session_id"],
                "fork_source_machine_id": source["stage_machine_id"] or "",
                "fork_source_cwd": self._chat_stage_workspace(
                    connection,
                    project_id=source["project_id"],
                    kind=source["kind"],
                    chat_id=source_request["chat_id"],
                    stage_machine_id=source["stage_machine_id"] or "",
                    stage_root=source["stage_root"],
                ),
                # The source position a later attempt must still find to fork at all.
                "fork_source_operation_id": source["operation_id"],
            },
            source["operation_id"],
            None,
        )

    def _bind_chat_stage(
        self,
        connection: sqlite3.Connection,
        record: AgentTaskRecord,
        continuation_cause: str,
    ) -> tuple[AgentTaskRecord, dict[str, object] | None]:
        """Keep one exact scratch directory bound to a conversation.

        Every later task in the same chat inherits the prior machine/root pair
        while it is inserted under the same write transaction. This makes the
        task ledger authoritative even when project identity adoption rewrites
        ``graph_runs.project_id``; a provider's saved cwd is never renamed or
        re-derived. Multiple saved pairs mean the durable conversation binding
        is already ambiguous, so continuing would risk resuming a native
        session in the wrong directory.
        """

        edit = record.request.get("artifact_edit")
        if isinstance(edit, dict) and edit.get("stage_root"):
            origin = connection.execute(
                "SELECT project_id, native_session_id, stage_machine_id, stage_root "
                "FROM graph_runs WHERE operation_id = ? AND history_only = 0",
                (edit.get("origin_operation_id"),),
            ).fetchone()
            if (
                origin is None
                or origin["project_id"] != record.project_id
                or origin["stage_root"] != edit["stage_root"]
                or (origin["stage_machine_id"] or "") != (edit.get("stage_machine_id") or "")
                or origin["native_session_id"] != record.request.get("session_id")
            ):
                raise ValueError("The artifact edit no longer has its exact origin session.")
            return (
                record.model_copy(
                    update={
                        "native_session_id": origin["native_session_id"],
                        "stage_machine_id": origin["stage_machine_id"],
                        "stage_root": origin["stage_root"],
                    }
                ),
                None,
            )
        resolution: dict[str, object] | None = None
        if record.kind not in SESSION_TASK_KINDS:
            return record, resolution
        chat_id = record.request.get("chat_id")
        if not isinstance(chat_id, str) or not chat_id:
            return record, resolution
        login_switch = (
            continuation_cause == "handoff"
            and record.request.get("session_id") is None
            and record.parent_operation_id is not None
            and not record.request.get("fork_source_operation_id")
            and connection.execute(
                "SELECT 1 FROM graph_run_receipts WHERE operation_id = ? AND category = ?",
                (record.parent_operation_id, "codex_resume_refused"),
            ).fetchone()
            is not None
        )
        fork_fields: dict[str, str | None]
        if login_switch:
            fork_fields = dict.fromkeys(_FORK_FIELDS)
            fork_source_operation_id = None
            fork_refusal = None
            resolution = {"outcome": "fresh", "reason_code": "login_switch", "session_id": None}
        else:
            fork_fields, fork_source_operation_id, fork_refusal = self._chat_fork_launch(
                connection, record, chat_id
            )
        if fork_fields["fork_session_id"] or "fork_session_id" in record.request:
            record = record.model_copy(update={"request": {**record.request, **fork_fields}})
        prior_chat_targets = connection.execute(
            """
            SELECT DISTINCT graph_target_json
            FROM graph_runs
            WHERE project_id = ? AND kind = ?
              AND json_extract(request_json, '$.chat_id') = ?
            """,
            (record.project_id, record.kind, chat_id),
        ).fetchall()
        if any(
            GraphTargetRef.model_validate_json(row["graph_target_json"]) != record.graph_target
            for row in prior_chat_targets
        ):
            raise ValueError(
                "This conversation belongs to another graph target and cannot continue here."
            )
        if fork_refusal is not None:
            # Never a fresh session in its place: the turn fails before launch and
            # keeps the fork it was refused, so every later attempt refuses too.
            return record.model_copy(
                update={
                    "status": "failed",
                    "phase": "failed",
                    "error": fork_refusal,
                    "status_message": fork_refusal,
                    "finished_at": record.created_at,
                    "failure_kind": "session_refused",
                }
            ), {"outcome": "refused", "reason_code": fork_refusal}
        consolidation = connection.execute(
            "SELECT run_id FROM consolidation_runs WHERE operation_id = ?",
            (record.operation_id,),
        ).fetchone()
        if consolidation is not None:
            if self._has_resumable_paused_chat_task(
                connection, record.project_id, record.kind, chat_id
            ):
                raise AgentTaskAdmissionConflict("The consolidation chat has a paused turn.")
            record = record.model_copy(
                update={
                    "request": {**record.request, "session_id": None},
                    "native_session_id": None,
                }
            )
            return record, {"outcome": "fresh", "reason_code": "consolidation", "session_id": None}
        if (
            record.status == "queued"
            and record.parent_operation_id is None
            and record.request.get("patch_kind", "work") == "work"
            and record.request.get("control_episode_id") is None
            and (
                (
                    record.request.get("trigger", "human") in {"human", "watcher"}
                    and continuation_cause in {"fresh", "watcher_wake"}
                )
                or (
                    record.request.get("trigger") == "schedule"
                    and continuation_cause == "message_wake"
                )
            )
        ):
            if record.request.get(
                "trigger", "human"
            ) != "human" and self._has_resumable_paused_chat_task(
                connection, record.project_id, record.kind, chat_id
            ):
                raise AgentTaskAdmissionConflict(
                    "This conversation has a paused turn. Resume or retry it before starting a new turn."
                )
            current = self._current_chat_session_row(
                connection, record.project_id, record.kind, chat_id
            )
            reason = "no_session_yet"
            session_id = None
            source_operation_id = current["operation_id"] if current is not None else None
            if current is None and (
                seed := self._orchestrator_session_seed(connection, record, chat_id)
            ):
                reason, binding, source_operation_id = seed
                if binding is not None:
                    session_id = binding["native_session_id"]
                    record = record.model_copy(
                        update={
                            "stage_machine_id": binding["stage_machine_id"],
                            "stage_root": binding["stage_root"],
                        }
                    )
            if current is not None:
                previous = json.loads(current["request_json"])
                unresolved = current["status"] in {
                    "queued",
                    "running",
                    "pausing",
                    "paused",
                    "interrupted",
                }
                waking = record.request.get("trigger") == "watcher"
                # Only a wake waits on an unresolved turn; a human turn keeps the
                # overlap and paused-turn guards it always had.
                if (
                    waking
                    and unresolved
                    and not current["history_only"]
                    and not current["recovery_abandoned"]
                ):
                    raise AgentTaskAdmissionConflict(
                        "The current chat session has an unresolved turn. Resume or retry it before continuing."
                    )
                if current["kind"] == record.kind and previous.get("node_id") != (
                    record.request.get("node_id")
                ):
                    raise ValueError("This native session belongs to another chat node.")
                reason = "current_session"
                if waking and previous.get("run_on") == record.request.get("run_on"):
                    # A wake reaches the chat's current agent: the human may have switched
                    # its provider or model since the watcher was armed. The session it
                    # continues runs on that turn's runtime.
                    record = AgentTaskRecord.model_validate(
                        {
                            **record.model_dump(),
                            "runtime_id": current["runtime_id"],
                            "request": {
                                **record.request,
                                **{
                                    key: launch_profile(previous)[key] for key in _WAKE_FOLLOWS_CHAT
                                },
                            },
                        }
                    )
                reason = native_session_profile_reason(previous, record.request)
                if reason != "current_session" and waking:
                    message = (
                        f"Watcher wake refused: {reason}. The watcher's recorded machine "
                        "differs from the chat's current session. Stop this watcher and re-arm it "
                        "from the current chat on the intended machine."
                    )
                    return record.model_copy(
                        update={
                            "status": "failed",
                            "phase": "failed",
                            "error": message,
                            "status_message": message,
                            "finished_at": record.created_at,
                            "failure_kind": "session_refused",
                        }
                    ), {
                        "outcome": "refused",
                        "reason_code": reason,
                        "source_operation_id": current["operation_id"],
                    }
                if reason == "current_session":
                    if current["history_only"]:
                        reason = "session_history_only"
                    elif current["recovery_abandoned"]:
                        reason = "session_recovery_abandoned"
                    elif (
                        dropped := self._dropped_chat_session_reason(connection, current)
                    ) is not None:
                        reason = dropped
                    elif not current["stage_root"]:
                        reason = "session_stage_unavailable"
                    else:
                        session_id = current["native_session_id"]
                        if record.stage_root is not None and (
                            record.stage_root != current["stage_root"]
                            or (record.stage_machine_id or "")
                            != (current["stage_machine_id"] or "")
                        ):
                            raise ValueError(
                                "The current chat session has a different saved stage."
                            )
            supplied_session = record.request.get("session_id")
            if supplied_session and supplied_session != session_id:
                raise ValueError(
                    "A supplied native session cannot select another conversation or graph target; "
                    "this turn must use the chat's current binding."
                )
            if record.native_session_id not in {None, record.request.get("session_id")}:
                raise ValueError("The task's native session conflicts with its requested binding.")
            record = record.model_copy(
                update={
                    "request": {**record.request, "session_id": session_id},
                    "native_session_id": session_id,
                }
            )
            if reason == "provider_mismatch":
                reason = "provider_switch_tail"
            resolution = {
                "outcome": "continued" if session_id else "fresh",
                "reason_code": reason,
                "session_id": session_id,
                "source_operation_id": source_operation_id,
            }
            if fork_fields["fork_session_id"]:
                resolution.update(
                    {
                        "outcome": "forking",
                        "reason_code": "branched_chat",
                        "source_operation_id": fork_source_operation_id,
                    }
                )
                record = record.model_copy(
                    update={"status_message": "Forking the source chat session."}
                )
            elif session_id is None:
                record = record.model_copy(
                    update={
                        "status_message": f"Starting a fresh chat session: {reason}.",
                    }
                )
        # Recovery carries a server-owned stage, but must still prove that the
        # stable conversation has not moved to a different graph target.
        if record.stage_root is not None and resolution is None:
            return record, resolution
        session_id = record.request.get("session_id")
        watcher_ids = record.request.get("watcher_ids") or record.request.get(
            "check_in_watcher_ids"
        )
        if isinstance(session_id, str) and session_id:
            kind_test, kinds = _kinds_in(
                "graph_runs", record.kind, ordinary=record.episode_id is None
            )
            rows = connection.execute(
                f"""
                SELECT DISTINCT COALESCE(stage_machine_id, '') AS machine_id, stage_root AS root,
                                graph_target_json, request_json,
                                json_extract(request_json, '$.chat_id') AS chat_id
                FROM graph_runs
                WHERE project_id = ? AND {kind_test}
                  AND native_session_id = ?
                """,
                (record.project_id, *kinds, session_id),
            ).fetchall()
            if any(
                GraphTargetRef.model_validate_json(row["graph_target_json"]) != record.graph_target
                or row["chat_id"] != chat_id
                or json.loads(row["request_json"]).get("provider") != record.request.get("provider")
                or json.loads(row["request_json"]).get("run_on") != record.request.get("run_on")
                for row in rows
            ):
                raise ValueError(
                    "This native session belongs to another conversation or graph target."
                )
            rows = [row for row in rows if row["root"]]
        elif (
            record.request.get("trigger") == "watcher"
            and isinstance(watcher_ids, list)
            and watcher_ids
            and all(isinstance(item, str) and item for item in watcher_ids)
        ):
            placeholders = ",".join("?" for _ in watcher_ids)
            rows = connection.execute(
                f"""
                SELECT DISTINCT COALESCE(run.stage_machine_id, '') AS machine_id,
                                run.stage_root AS root
                FROM watchers AS watcher
                JOIN graph_runs AS run
                  ON run.operation_id = watcher.origin_turn_id
                WHERE watcher.watcher_id IN ({placeholders})
                  AND watcher.project_id = ?
                  AND run.kind = ?
                  AND watcher.agent_id = ?
                  AND run.stage_root IS NOT NULL AND run.stage_root != ''
                """,
                (*watcher_ids, record.project_id, record.kind, chat_id),
            ).fetchall()
        else:
            return record, resolution
        bindings = {(str(row["machine_id"]), str(row["root"])) for row in rows}
        if len(bindings) > 1:
            raise ValueError(
                "This conversation has conflicting saved workspace bindings and cannot "
                "continue safely."
            )
        if not bindings:
            return record, resolution
        saved_machine_id, saved_root = next(iter(bindings))
        return record.model_copy(
            update={"stage_machine_id": saved_machine_id or None, "stage_root": saved_root}
        ), resolution

    def chat_stage_layout(
        self,
        *,
        project_id: str,
        kind: Literal["node_chat", "project_chat", "space_chat"],
        chat_id: str,
        stage_machine_id: str,
        stage_root: str,
    ) -> Literal["split-v1"] | None:
        """Return the one immutable local-chat stage-layout marker for a binding."""

        with self.connection() as connection:
            return self._chat_stage_layout(
                connection,
                project_id=project_id,
                kind=kind,
                chat_id=chat_id,
                stage_machine_id=stage_machine_id,
                stage_root=stage_root,
            )

    def chat_stage_workspace(
        self,
        *,
        project_id: str,
        kind: str,
        chat_id: str,
        stage_machine_id: str,
        stage_root: str,
    ) -> str:
        """The provider cwd of a saved conversation stage, as every launch in it resolves it."""

        with self.connection() as connection:
            return self._chat_stage_workspace(
                connection,
                project_id=project_id,
                kind=kind,
                chat_id=chat_id,
                stage_machine_id=stage_machine_id,
                stage_root=stage_root,
            )

    def _chat_stage_workspace(self, connection: sqlite3.Connection, **binding: str) -> str:
        stage = PurePosixPath(binding["stage_root"])
        # A remote stage always runs in its workspace (`RemoteRunStage.workspace`); a
        # local one only when its layout marker says so.
        if binding["stage_machine_id"] != BACKEND_MACHINE_ID or self._chat_stage_layout(
            connection, **binding
        ):
            return str(stage / "workspace")
        return str(stage)

    @staticmethod
    def _chat_stage_layout(
        connection: sqlite3.Connection,
        *,
        project_id: str,
        kind: str,
        chat_id: str,
        stage_machine_id: str,
        stage_root: str,
    ) -> Literal["split-v1"] | None:
        rows = connection.execute(
            """
            SELECT receipt.payload_json
            FROM graph_run_receipts AS receipt
            JOIN graph_runs AS run ON run.operation_id = receipt.operation_id
            WHERE receipt.category = 'chat_stage_layout'
              AND run.project_id = ? AND run.kind = ?
              AND json_extract(run.request_json, '$.chat_id') = ?
              AND json_extract(receipt.payload_json, '$.stage_machine_id') = ?
              AND json_extract(receipt.payload_json, '$.stage_root') = ?
            ORDER BY receipt.receipt_id ASC
            """,
            (
                project_id,
                kind,
                chat_id,
                stage_machine_id,
                stage_root,
            ),
        ).fetchall()
        if not rows:
            return None
        if len(rows) != 1:
            raise ValueError("The conversation stage has multiple layout markers.")
        try:
            payload = json.loads(rows[0]["payload_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("The conversation stage layout marker is malformed.") from exc
        expected = {
            "layout": "split-v1",
            "stage_machine_id": stage_machine_id,
            "stage_root": stage_root,
            "workspace_root": str(PurePosixPath(stage_root) / "workspace"),
        }
        if payload != expected:
            raise ValueError("The conversation stage layout marker conflicts with its binding.")
        return "split-v1"

    def chat_stage_has_prior_binding(
        self,
        *,
        operation_id: str,
        project_id: str,
        kind: Literal["node_chat", "project_chat", "space_chat"],
        chat_id: str,
        stage_machine_id: str,
        stage_root: str,
    ) -> bool:
        """Return whether another task durably bound this exact conversation stage."""

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM graph_runs
                WHERE operation_id != ? AND project_id = ? AND kind = ?
                  AND json_extract(request_json, '$.chat_id') = ?
                  AND COALESCE(NULLIF(stage_machine_id, ''), 'backend') = ? AND stage_root = ?
                LIMIT 1
                """,
                (operation_id, project_id, kind, chat_id, stage_machine_id, stage_root),
            ).fetchone()
        return row is not None

    def record_chat_stage_layout(
        self,
        operation_id: str,
        *,
        stage_root: str,
        workspace_root: str,
    ) -> None:
        """Record one idempotent split-layout marker before stage checkpointing."""

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = connection.execute(
                """
                SELECT project_id, kind, json_extract(request_json, '$.chat_id') AS chat_id
                FROM graph_runs WHERE operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
            if (
                task is None
                or task["kind"] not in {"node_chat", "project_chat"}
                or not task["chat_id"]
            ):
                raise ValueError("The agent task has no durable chat stage binding.")
            payload = {
                "layout": "split-v1",
                "stage_machine_id": BACKEND_MACHINE_ID,
                "stage_root": stage_root,
                "workspace_root": workspace_root,
            }
            payload_json = self._bounded_receipt_payload(payload)
            rows = connection.execute(
                """
                SELECT receipt.receipt_id
                FROM graph_run_receipts AS receipt
                JOIN graph_runs AS run ON run.operation_id = receipt.operation_id
                WHERE receipt.category = 'chat_stage_layout'
                  AND run.project_id = ? AND run.kind = ?
                  AND json_extract(run.request_json, '$.chat_id') = ?
                  AND json_extract(receipt.payload_json, '$.stage_machine_id') = ?
                  AND json_extract(receipt.payload_json, '$.stage_root') = ?
                ORDER BY receipt.receipt_id ASC
                """,
                (task["project_id"], task["kind"], task["chat_id"], BACKEND_MACHINE_ID, stage_root),
            ).fetchall()
            if rows:
                duplicate_ids = [row["receipt_id"] for row in rows[1:]]
                if duplicate_ids:
                    placeholders = ",".join("?" for _ in duplicate_ids)
                    connection.execute(
                        f"DELETE FROM graph_run_receipts WHERE receipt_id IN ({placeholders})",
                        duplicate_ids,
                    )
                return
            legacy = connection.execute(
                """
                SELECT 1 FROM graph_runs
                WHERE operation_id != ? AND project_id = ? AND kind = ?
                  AND json_extract(request_json, '$.chat_id') = ?
                  AND stage_machine_id = ? AND stage_root = ?
                LIMIT 1
                """,
                (
                    operation_id,
                    task["project_id"],
                    task["kind"],
                    task["chat_id"],
                    BACKEND_MACHINE_ID,
                    stage_root,
                ),
            ).fetchone()
            if legacy is not None:
                raise ValueError("A legacy conversation stage cannot acquire a split layout.")
            self._insert_agent_task_receipt(
                connection,
                operation_id,
                "chat_stage_layout",
                payload_json,
                tier="summary",
                created_at=self.now(),
            )

    @staticmethod
    def _has_active_chat_overlap(
        connection: sqlite3.Connection,
        record: AgentTaskRecord,
    ) -> bool:
        if record.kind not in SESSION_TASK_KINDS:
            return False
        chat_id = record.request.get("chat_id")
        if not isinstance(chat_id, str) or not chat_id:
            return False
        kind_test, kinds = _kinds_in("graph_runs", record.kind, ordinary=record.episode_id is None)
        active = connection.execute(
            f"""
            SELECT 1 FROM graph_runs
            WHERE project_id = ? AND {kind_test}
              AND json_extract(request_json, '$.chat_id') = ?
              AND status IN ('queued', 'running', 'pausing')
            LIMIT 1
            """,
            (record.project_id, *kinds, chat_id),
        ).fetchone()
        return active is not None

    def running_chat_task(self, project_id: str, chat_id: str) -> AgentTaskRecord | None:
        """The chat's running turn, if any; chat overlap admits at most one."""
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM graph_runs
                WHERE project_id = ? AND kind IN ('node_chat', 'project_chat', 'space_chat')
                  AND json_extract(request_json, '$.chat_id') = ? AND status = 'running'
                ORDER BY created_at DESC LIMIT 1
                """,
                (project_id, chat_id),
            ).fetchone()
        return self._agent_task_record(row) if row else None

    def agent_task(self, operation_id: str) -> AgentTaskRecord | None:
        with self.connection() as connection:
            return self._agent_task_in(connection, operation_id)

    def _agent_task_in(
        self, connection: sqlite3.Connection, operation_id: str
    ) -> AgentTaskRecord | None:
        row = connection.execute(
            """
            SELECT graph_runs.*,
                   EXISTS (
                       SELECT 1 FROM graph_run_receipts AS receipt
                       WHERE receipt.operation_id = graph_runs.operation_id
                         AND receipt.category IN (
                             'experiment_recovery_abandoned',
                             'auto_research_recovery_abandoned'
                         )
                   ) AS recovery_abandoned
            FROM graph_runs WHERE operation_id = ?
            """,
            (operation_id,),
        ).fetchone()
        return self._agent_task_record(row) if row else None

    def agent_tasks_by_ids(self, operation_ids: Iterable[str]) -> dict[str, AgentTaskRecord]:
        """Read a set of tasks in one query; unknown ids are absent."""
        ids = list(dict.fromkeys(operation_ids))
        if not ids:
            return {}
        placeholders = ",".join("(?)" for _ in ids)
        with self.connection() as connection:
            rows = connection.execute(
                f"""
                WITH requested(operation_id) AS (VALUES {placeholders})
                SELECT graph_runs.*,
                       EXISTS (
                           SELECT 1 FROM graph_run_receipts AS receipt
                           WHERE receipt.operation_id = graph_runs.operation_id
                             AND receipt.category IN (
                                 'experiment_recovery_abandoned',
                                 'auto_research_recovery_abandoned'
                             )
                       ) AS recovery_abandoned
                FROM graph_runs JOIN requested USING (operation_id)
                """,  # noqa: S608 - placeholders are generated, never caller text
                ids,
            ).fetchall()
        return {row["operation_id"]: self._agent_task_record(row) for row in rows}

    def agent_task_continuation_session_id(
        self,
        project_id: str,
        operation_id: str,
    ) -> str | None:
        """Return the executable session binding for one non-historical task."""

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT native_session_id
                FROM graph_runs
                WHERE project_id = ? AND operation_id = ?
                  AND history_only = 0
                """,
                (project_id, operation_id),
            ).fetchone()
        if row is None or not row["native_session_id"]:
            return None
        return str(row["native_session_id"])

    @staticmethod
    def detach_agent_tasks_for_history(
        connection: sqlite3.Connection,
        operation_ids: list[str] | tuple[str, ...],
    ) -> int:
        """Fence selected terminal tasks and delete their continuation indexes.

        The caller owns the surrounding transaction so restore and import can
        combine this with their other concrete lifecycle owners atomically.
        Durable task rows keep their raw session ids as historical evidence;
        projection is what stops exporting them as executable continuations.
        """

        if not connection.in_transaction:
            raise ValueError("history-only task detachment requires an active transaction")
        selected = tuple(dict.fromkeys(operation_ids))
        if not selected:
            return 0
        if any(not isinstance(operation_id, str) or not operation_id for operation_id in selected):
            raise ValueError("history-only task identities must be non-empty strings")
        selected_json = json.dumps(selected, separators=(",", ":"))
        rows = connection.execute(
            """
            SELECT operation_id, status, native_session_id
            FROM graph_runs
            WHERE operation_id IN (SELECT value FROM json_each(?))
            """,
            (selected_json,),
        ).fetchall()
        found = {str(row["operation_id"]) for row in rows}
        missing = sorted(set(selected) - found)
        if missing:
            raise KeyError(missing[0])
        nonterminal = sorted(
            str(row["operation_id"])
            for row in rows
            if row["status"] not in {"succeeded", "failed", "interrupted"}
        )
        if nonterminal:
            raise ValueError(
                "Only terminal tasks can become history-only: " + ", ".join(nonterminal)
            )

        shared = connection.execute(
            """
            SELECT operation_id
            FROM graph_runs
            WHERE history_only = 0
              AND operation_id NOT IN (SELECT value FROM json_each(?))
              AND native_session_id IN (
                  SELECT native_session_id
                  FROM graph_runs
                  WHERE operation_id IN (SELECT value FROM json_each(?))
                    AND native_session_id IS NOT NULL
              )
            LIMIT 1
            """,
            (selected_json, selected_json),
        ).fetchone()
        if shared is not None:
            raise ValueError(
                "A selected task shares its native session with a task that remains live."
            )

        changed = connection.execute(
            """
            UPDATE graph_runs
            SET history_only = 1
            WHERE history_only = 0
              AND operation_id IN (SELECT value FROM json_each(?))
            """,
            (selected_json,),
        ).rowcount
        for table in ("writing_sessions", "chat_session_contexts", "graph_seen_heads"):
            connection.execute(
                f"""
                DELETE FROM {table}
                WHERE native_session_id IN (
                    SELECT native_session_id
                    FROM graph_runs
                    WHERE operation_id IN (SELECT value FROM json_each(?))
                      AND native_session_id IS NOT NULL
                )
                """,
                (selected_json,),
            )
        return changed

    def mark_agent_tasks_history_only(
        self,
        operation_ids: list[str] | tuple[str, ...],
    ) -> int:
        """Apply the history-only fence in one immediate transaction."""

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return self.detach_agent_tasks_for_history(connection, operation_ids)

    def detach_agent_tasks_for_restore(
        self,
        connection: sqlite3.Connection,
        *,
        diagnostic: str,
        now: str,
    ) -> None:
        """Interrupt and fence every task captured by an offline restore."""

        if not connection.in_transaction:
            raise ValueError("restored task detachment requires an active transaction")
        detail = " ".join(diagnostic.split())[:2000]
        if not detail:
            raise ValueError("restored task detachment requires a diagnostic")
        _required_timestamp(now)
        rows = connection.execute(
            "SELECT operation_id, status FROM graph_runs ORDER BY operation_id"
        ).fetchall()
        self.interrupt_agent_tasks(
            connection,
            [
                str(row["operation_id"])
                for row in rows
                if row["status"] not in {"succeeded", "failed", "interrupted"}
            ],
            detail=detail,
            reason="restore",
            now=now,
        )
        operation_ids = tuple(str(row["operation_id"]) for row in rows)
        self.detach_agent_tasks_for_history(connection, operation_ids)

    def warn_agent_tasks(
        self,
        connection: sqlite3.Connection,
        operation_ids: list[str],
        *,
        detail: str,
        now: str,
    ) -> None:
        """Add one warning event to each named task; unknown ids add nothing."""
        for operation_id in operation_ids:
            self._insert_agent_task_event(
                connection, operation_id, detail, level="warning", created_at=now
            )

    def interrupt_agent_tasks(
        self,
        connection: sqlite3.Connection,
        operation_ids: list[str],
        *,
        detail: str,
        reason: str,
        now: str,
    ) -> None:
        """Settle unfinished tasks as interrupted inside the caller's transaction.

        Each task gets the detail as its error and a warning event, plus an
        interruption receipt naming the reason.
        """
        if not operation_ids:
            return
        connection.execute(
            """
            UPDATE graph_runs
            SET status = 'interrupted', updated_at = ?, finished_at = COALESCE(finished_at, ?),
                status_message = ?, error = ?, phase = 'interrupted', last_activity_at = ?
            WHERE operation_id IN (SELECT value FROM json_each(?))
            """,
            (now, now, detail, detail, now, json.dumps(operation_ids, separators=(",", ":"))),
        )
        self.warn_agent_tasks(connection, operation_ids, detail=detail, now=now)
        for operation_id in operation_ids:
            settle_evidence_flag_address(connection, operation_id, "interrupted")
            self._insert_agent_task_receipt(
                connection,
                operation_id,
                "operation_interrupted",
                self._bounded_receipt_payload({"status": "interrupted", "reason": reason}),
                tier="summary",
                created_at=now,
            )

    def mark_agent_artifact_kept(
        self,
        operation_id: str,
        artifact_id: str,
        *,
        kept_filename: str | None = None,
        kept_at: str,
    ) -> AgentArtifactDescriptor:
        """Refresh the task projection after the stored artifact is kept."""

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT result_json FROM graph_runs WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            result = json.loads(row["result_json"]) if row["result_json"] else None
            if not isinstance(result, dict) or not isinstance(result.get("artifacts"), list):
                raise KeyError(artifact_id)
            updated: AgentArtifactDescriptor | None = None
            artifacts: list[dict[str, object]] = []
            for raw in result["artifacts"]:
                descriptor = AgentArtifactDescriptor.model_validate(raw)
                if descriptor.artifact_id == artifact_id:
                    if descriptor.is_kept():
                        updated = descriptor
                    else:
                        updated = descriptor.model_copy(
                            update={"kept_filename": kept_filename, "kept_at": kept_at}
                        )
                    descriptor = updated
                artifacts.append(descriptor.model_dump(mode="json"))
            if updated is None:
                raise KeyError(artifact_id)
            result = {**result, "artifacts": artifacts}
            connection.execute(
                "UPDATE graph_runs SET result_json = ?, updated_at = ? WHERE operation_id = ?",
                (self._bounded_result_json(result), self.now(), operation_id),
            )
        return updated

    def agent_task_authorizer(self, operation_id: str) -> AuthorizedHuman | None:
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT authorized_space_id, authorized_user_id, authorized_display_name
                FROM graph_runs
                WHERE operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
        if row is None:
            raise KeyError(operation_id)
        return self._authorized_human_snapshot(row)

    def agent_task_authority(
        self,
        project_id: str,
        operation_id: str,
    ) -> AgentTaskAuthority:
        """Resolve one direct task only inside the project applying its Patch."""

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM graph_runs
                WHERE operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
            if row is not None and row["kind"] == "space_chat":
                project_binding = connection.execute(
                    "SELECT * FROM space_turn_project_bindings "
                    "WHERE operation_id = ? AND project_id = ?",
                    (operation_id, project_id),
                ).fetchone()
                if project_binding is None:
                    raise KeyError(operation_id)
                target = GraphTargetRef.model_validate_json(project_binding["graph_target_json"])
                if target.kind != "main":
                    raise KeyError(operation_id)
                return AgentTaskAuthority(
                    operation_id=operation_id,
                    project_id=project_id,
                    apply_target=target,
                    authorized_by=self._authorized_human_snapshot(row),
                    dispatch_authority=AgentDispatchAuthority.model_validate_json(
                        project_binding["dispatch_authority_json"]
                    ),
                )
            if row is not None and row["project_id"] != project_id:
                raise KeyError(operation_id)
            binding = (
                self._require_merge_binding(connection, self._agent_task_record(row))
                if row is not None and row["kind"] == "branch_merge"
                else None
            )
        if row is None:
            raise KeyError(operation_id)
        dispatch_json = row["dispatch_authority_json"]
        stored_target = GraphTargetRef.model_validate_json(row["graph_target_json"])
        return AgentTaskAuthority(
            operation_id=str(row["operation_id"]),
            project_id=str(row["project_id"]),
            apply_target=(
                binding.destination
                if binding is not None
                else GraphTargetRef()
                if row["kind"] == "branch_merge"
                else stored_target
            ),
            authorized_by=self._authorized_human_snapshot(row),
            episode_id=row["episode_id"],
            merge_source=binding.source if binding is not None else None,
            merge_dispatcher=("member" if binding.dispatcher_episode_id is None else "orchestrator")
            if binding is not None
            else None,
            dispatch_authority=stored_dispatch_authority(dispatch_json),
        )

    def _claim_agent_task_graph_repair(
        self,
        connection: sqlite3.Connection,
        operation_id: str,
    ) -> sqlite3.Row:
        """Claim one repairable graph result inside its caller's transaction."""

        row = connection.execute(
            "SELECT * FROM graph_runs WHERE operation_id = ?", (operation_id,)
        ).fetchone()
        if row is None:
            raise KeyError(operation_id)
        data = dict(row)
        request = json.loads(data["request_json"])
        result = json.loads(data["result_json"]) if data.get("result_json") else None
        graph_update = result.get("graph_update") if isinstance(result, dict) else None
        eligible = (
            data["status"] == "succeeded"
            and not bool(data.get("history_only"))
            and data["kind"] in {"node_chat", "project_chat"}
            and isinstance(request, dict)
            and request.get("mode") == "work"
            and bool(data.get("native_session_id"))
            and bool(data.get("stage_root"))
            and isinstance(graph_update, dict)
            and graph_update.get("status") == "rejected"
            and graph_update.get("repairable") is True
        )
        if not eligible:
            raise ValueError(
                "This task has no repairable graph update. Start a new Work turn instead."
            )
        if request.get("patch_kind") == "experiment_loop":
            control_node_id = request.get("control_node_id")
            episode_id = request.get("control_episode_id")
            invocation = request.get("control_invocation")
            if (
                not isinstance(control_node_id, str)
                or not isinstance(episode_id, str)
                or not isinstance(invocation, int)
            ):
                raise ValueError("The Experiment graph repair lost its control binding.")
            self._validate_current_experiment_graph_repair(
                connection,
                project_id=data["project_id"],
                control_node_id=control_node_id,
                graph_target=GraphTargetRef.model_validate_json(data["graph_target_json"]),
                episode_id=episode_id,
                invocation=invocation,
                operation_id=operation_id,
            )
        assert isinstance(result, dict)
        assert isinstance(graph_update, dict)
        graph_update = {**graph_update, "repairable": False}
        claimed_result = {**result, "graph_update": graph_update}
        claimed_json = self._bounded_result_json(claimed_result)
        cursor = connection.execute(
            """
            UPDATE graph_runs
            SET result_json = ?, updated_at = ?
            WHERE operation_id = ? AND result_json = ?
            """,
            (claimed_json, self.now(), operation_id, data["result_json"]),
        )
        if cursor.rowcount != 1:
            raise ValueError("This graph update repair was already claimed.")
        claimed = connection.execute(
            "SELECT * FROM graph_runs WHERE operation_id = ?", (operation_id,)
        ).fetchone()
        assert claimed is not None
        return claimed

    def claim_agent_task_graph_repair(self, operation_id: str) -> AgentTaskRecord:
        """Atomically consume one rejected Work result's manual repair eligibility."""

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._claim_agent_task_graph_repair(connection, operation_id)
        claimed = self.agent_task(operation_id)
        assert claimed is not None
        return claimed

    def later_chat_turn_may_have_committed(self, record: AgentTaskRecord) -> bool:
        """Whether a later task in this exact chat committed, or may have committed, a graph update.

        An unavailable update whose commit is `present` landed; an `unknown` one may
        have, so it counts too rather than being treated as absent.
        """

        chat_id = record.request.get("chat_id")
        if not isinstance(chat_id, str) or not chat_id:
            return False
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM graph_runs
                WHERE project_id = ? AND kind = ? AND operation_id != ?
                  AND json_extract(request_json, '$.chat_id') = ?
                  AND created_at > ?
                  AND (
                    json_extract(result_json, '$.graph_update.status') = 'applied'
                    OR (
                      json_extract(result_json, '$.graph_update.status') = 'unavailable'
                      AND json_extract(result_json, '$.graph_update.commit_status')
                        IN ('present', 'unknown')
                    )
                  )
                LIMIT 1
                """,
                (
                    record.project_id,
                    record.kind,
                    record.operation_id,
                    chat_id,
                    record.created_at,
                ),
            ).fetchone()
        return row is not None

    def replace_agent_task_graph_update(
        self,
        operation_id: str,
        *,
        expected: dict[str, object],
        graph_update: dict[str, object],
    ) -> None:
        """Replace a succeeded task's graph update, only if it still reads `expected`."""

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status, result_json FROM graph_runs WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            result = json.loads(row["result_json"]) if row and row["result_json"] else None
            if (
                row is None
                or row["status"] != "succeeded"
                or not isinstance(result, dict)
                or result.get("graph_update") != expected
            ):
                raise ValueError("This task's graph update changed. Reload the task.")
            applied_revision = graph_update.get("applied_revision")
            status = graph_update.get("status")
            now = self.now()
            connection.execute(
                """
                UPDATE graph_runs
                SET result_json = ?, applied_revision = COALESCE(?, applied_revision),
                    status_message = ?, updated_at = ?
                WHERE operation_id = ?
                """,
                (
                    self._bounded_result_json({**result, "graph_update": graph_update}),
                    applied_revision,
                    f"Project graph updated to revision {applied_revision}."
                    if applied_revision is not None
                    else _completed_graph_status_message(graph_update),
                    now,
                    operation_id,
                ),
            )
            if status not in {"rejected", "unavailable"}:
                # Invariant 9: retained Patch text is dropped only once it applied; a failed or
                # unavailable run keeps it for repair and Apply again
                # (tests/test_agent_task_lifecycle.py::test_agent_task_lifecycle_matrix).
                connection.execute(
                    "DELETE FROM graph_run_outputs WHERE operation_id = ?",
                    (operation_id,),
                )

    def create_agent_task_graph_repair(
        self,
        parent_operation_id: str,
        record: AgentTaskRecord,
    ) -> AgentTaskRecord:
        """Atomically claim an ordinary Work repair and admit its child task."""

        if (
            record.status != "queued"
            or not record.visible
            or record.parent_operation_id != parent_operation_id
            or record.kind not in {"node_chat", "project_chat"}
            or record.episode_id is not None
            or record.request.get("mode") != "work"
            or record.request.get("patch_kind") != "work"
        ):
            raise ValueError("An ordinary Work graph repair requires a queued child task.")
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._claim_agent_task_graph_repair(connection, parent_operation_id)
            if self._has_active_chat_overlap(connection, record):
                raise AgentTaskAdmissionConflict(
                    "Another task is already active in this conversation."
                )
            self._insert_agent_task(
                connection,
                record,
                continuation_cause="graph_repair",
            )
            stored = connection.execute(
                "SELECT * FROM graph_runs WHERE operation_id = ?", (record.operation_id,)
            ).fetchone()
            assert stored is not None
        return self._agent_task_record(stored)

    def agent_task_status_signal(self, project_id: str) -> str:
        """Read the transactional task status counter."""
        with self.connection() as connection:
            row = connection.execute(
                "SELECT generation FROM resource_versions "
                "WHERE scope=? AND resource='tasks.status' AND entity=''",
                (project_id,),
            ).fetchone()
        return str(row[0] if row else 0)

    def agent_tasks(
        self,
        project_id: str,
        *,
        limit: int = AGENT_TASK_LIST_DEFAULT_LIMIT,
        include_hidden: bool = False,
        user_id: str | None = None,
        graph_target: GraphTargetRef | None = None,
    ) -> list[AgentTaskRecord]:
        """The newest tasks, plus every chat whose latest turn is still open.

        A chat turn that is running or waiting on a person stays listed after
        newer tasks push it past ``limit``, so the Chats panel can always show
        it. An Auto-research orchestrator turn is a turn of its chain's
        conversation, which its branch names, so its children cannot push it out. Only a chat's latest turn counts: a failure followed by a later turn
        in the same chat is history, not an open item. A latest turn that
        finished recently stays too, so a client that saw it open also sees it
        end.
        """
        target_json = graph_target_json(graph_target) if graph_target is not None else None
        open_statuses = sorted(ACTIVE_AGENT_TASK_STATUSES | AWAITING_HUMAN_AGENT_TASK_STATUSES)
        finished_since = (
            datetime.fromisoformat(self.now())
            - timedelta(seconds=AGENT_TASK_LIST_FINISHED_CHAT_SECONDS)
        ).isoformat()
        # Each branch is index-backed (graph_runs_project, graph_runs_status,
        # graph_runs_finished, graph_runs_chat_turn), so the list never ranks a
        # project's whole chat history; the active-task poll calls it every second.
        scope = (
            "{run}.project_id = :project AND (:hidden OR {run}.visible = 1)"
            " AND (:target IS NULL OR {run}.graph_target_json = :target)"
            " AND (:viewer IS NULL OR NOT EXISTS (SELECT 1 FROM agent_threads AS private_thread"
            " WHERE private_thread.thread_id=json_extract({run}.request_json, '$.chat_id')"
            " AND private_thread.user_id != :viewer))"
        )
        own_scope, later_scope = scope.format(run="graph_runs"), scope.format(run="later")
        chat_turn = (
            "(kind IN ('node_chat', 'project_chat') OR (kind = 'auto_research' "
            "AND json_extract(request_json, '$.role') = 'orchestrator'))"
        )
        statuses = ",".join(f":status{index}" for index in range(len(open_statuses)))
        with self.connection() as connection:
            rows = connection.execute(
                f"""
                WITH recent AS (
                    SELECT operation_id FROM graph_runs
                    WHERE {own_scope}
                    ORDER BY created_at DESC
                    LIMIT :limit
                ),
                candidates AS (
                    SELECT operation_id, created_at, 1 AS still_open, kind, graph_target_json,
                           json_extract(request_json, '$.chat_id') AS chat_id
                    FROM graph_runs
                    WHERE {own_scope} AND status IN ({statuses})
                      AND {chat_turn} AND history_only = 0
                    UNION ALL
                    SELECT operation_id, created_at, 0 AS still_open, kind, graph_target_json,
                           json_extract(request_json, '$.chat_id') AS chat_id
                    FROM graph_runs
                    WHERE {own_scope} AND finished_at >= :finished_since
                      AND status NOT IN ({statuses})
                      AND {chat_turn} AND history_only = 0
                ),
                open_chats AS (
                    SELECT operation_id FROM candidates
                    WHERE (
                        candidates.kind = 'auto_research' OR (
                            chat_id IS NOT NULL AND NOT EXISTS (
                                SELECT 1 FROM graph_runs AS later
                                WHERE {later_scope}
                                  AND json_extract(later.request_json, '$.chat_id')
                                      = candidates.chat_id
                                  AND later.kind IN ('node_chat', 'project_chat')
                                  AND (later.created_at, later.operation_id)
                                      > (candidates.created_at, candidates.operation_id)
                            )
                        )
                    ) AND (
                        candidates.kind != 'auto_research' OR NOT EXISTS (
                            SELECT 1 FROM graph_runs AS later
                            WHERE {later_scope}
                              AND later.graph_target_json = candidates.graph_target_json
                              AND later.kind = 'auto_research'
                              AND json_extract(later.request_json, '$.role') = 'orchestrator'
                              AND (later.created_at, later.operation_id)
                                  > (candidates.created_at, candidates.operation_id)
                        )
                    )
                    ORDER BY still_open DESC, created_at DESC, operation_id DESC
                    LIMIT :open_limit
                )
                SELECT graph_runs.*,
                       EXISTS (
                           SELECT 1 FROM graph_run_receipts AS receipt
                           WHERE receipt.operation_id = graph_runs.operation_id
                             AND receipt.category IN (
                                 'experiment_recovery_abandoned',
                                 'auto_research_recovery_abandoned'
                             )
                       ) AS recovery_abandoned
                FROM graph_runs
                WHERE operation_id IN (SELECT operation_id FROM recent)
                   OR operation_id IN (SELECT operation_id FROM open_chats)
                ORDER BY created_at DESC
                """,
                {
                    "project": project_id,
                    "viewer": user_id,
                    "hidden": int(include_hidden),
                    "target": target_json,
                    "limit": max(1, min(limit, AGENT_TASK_LIST_MAX_LIMIT)),
                    **{f"status{index}": status for index, status in enumerate(open_statuses)},
                    "finished_since": finished_since,
                    "open_limit": AGENT_TASK_LIST_OPEN_CHAT_LIMIT,
                },
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def project_tasks_with_kept_artifacts(self, project_id: str) -> list[AgentTaskRecord]:
        """Retained chat outputs across complete history, without decoding unrelated tasks."""
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT graph_runs.* FROM graph_runs
                WHERE project_id = ? AND kind IN ('node_chat', 'project_chat', 'artifact_edit')
                  AND EXISTS (
                      SELECT 1 FROM json_each(graph_runs.result_json, '$.artifacts') AS artifact
                      WHERE artifact.type = 'object'
                        AND (json_extract(artifact.value, '$.kept_at') IS NOT NULL
                             OR json_extract(artifact.value, '$.kept_filename') IS NOT NULL)
                  )
                ORDER BY created_at DESC, operation_id
                """,
                (project_id,),
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def all_project_agent_tasks(self, project_id: str) -> list[AgentTaskRecord]:
        """Return the complete typed task set for durable project capture."""

        return self._project_agent_tasks(project_id, active_only=False)

    def active_project_agent_tasks(self, project_id: str) -> list[AgentTaskRecord]:
        """Return only queued, running, and pausing tasks, without the history scan."""

        return self._project_agent_tasks(project_id, active_only=True)

    def _project_agent_tasks(self, project_id: str, *, active_only: bool) -> list[AgentTaskRecord]:
        try:
            canonical_project_id = _canonical_uuid4(
                project_id,
                label="project identity",
            )
        except RuntimeError as exc:
            raise ValueError(str(exc)) from exc
        # A literal predicate, so SQLite can use the (project_id, status) index.
        active = "AND status IN ('queued', 'running', 'pausing')" if active_only else ""
        with self.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT graph_runs.*,
                       EXISTS (
                           SELECT 1 FROM graph_run_receipts AS receipt
                           WHERE receipt.operation_id = graph_runs.operation_id
                             AND receipt.category IN (
                                 'experiment_recovery_abandoned',
                                 'auto_research_recovery_abandoned'
                             )
                       ) AS recovery_abandoned
                FROM graph_runs
                WHERE project_id = ? {active}
                ORDER BY created_at, operation_id
                """,
                (canonical_project_id,),
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def graph_target_tasks(
        self,
        project_id: str,
        graph_target: GraphTargetRef,
        *,
        include_hidden: bool = False,
    ) -> list[AgentTaskRecord]:
        """Return every task bound to one exact graph target without a list-page limit."""

        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT graph_runs.*,
                       EXISTS (
                           SELECT 1 FROM graph_run_receipts AS receipt
                           WHERE receipt.operation_id = graph_runs.operation_id
                             AND receipt.category IN (
                                 'experiment_recovery_abandoned',
                                 'auto_research_recovery_abandoned'
                             )
                       ) AS recovery_abandoned
                FROM graph_runs
                WHERE project_id = ? AND graph_target_json = ? AND (? OR visible = 1)
                ORDER BY created_at, operation_id
                """,
                (
                    project_id,
                    graph_target_json(graph_target),
                    int(include_hidden),
                ),
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def unsettled_graph_target_tasks(
        self,
        project_id: str,
        graph_target: GraphTargetRef,
    ) -> list[AgentTaskRecord]:
        """Return live tasks and recoverable paused leaves on one exact target."""

        with self.connection() as connection:
            return self._unsettled_graph_target_tasks_in_connection(
                connection, project_id, graph_target
            )

    def _unsettled_graph_target_tasks_in_connection(
        self,
        connection: sqlite3.Connection,
        project_id: str,
        graph_target: GraphTargetRef,
    ) -> list[AgentTaskRecord]:
        rows = connection.execute(
            """
            SELECT run.* FROM graph_runs AS run
            WHERE run.project_id = ?
              AND (
                run.graph_target_json = ?
                OR (
                  run.kind = 'branch_merge'
                  AND json_extract(run.request_json, '$.merge_binding.destination.kind') = ?
                  AND json_extract(run.request_json, '$.merge_binding.destination.branch_id') IS ?
                )
              )
              AND (
                run.status IN ('queued', 'running', 'pausing')
                OR (
                  run.status = 'paused'
                  AND NOT EXISTS (
                    SELECT 1 FROM graph_runs AS child
                    WHERE child.parent_operation_id = run.operation_id
                      AND child.episode_id IS run.episode_id
                      AND child.attempt = run.attempt + 1
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM graph_run_receipts AS receipt
                    WHERE receipt.operation_id = run.operation_id
                      AND receipt.category IN (
                        'auto_research_recovery_abandoned',
                        'experiment_recovery_abandoned',
                        'auto_research_orchestrator_failure'
                      )
                  )
                )
              )
            ORDER BY run.created_at, run.operation_id
            """,
            (
                project_id,
                graph_target_json(graph_target),
                graph_target.kind,
                graph_target.branch_id,
            ),
        ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def episode_tasks(
        self,
        episode_id: str,
        *,
        include_hidden: bool = False,
        newest: int | None = None,
    ) -> list[AgentTaskRecord]:
        """Return one episode's tasks without exposing hidden wrap-up work by default.

        ``newest`` keeps only that many of the most recent tasks, still in creation order.
        """

        with self.connection() as connection:
            return self._episode_tasks_in(
                connection, episode_id, include_hidden=include_hidden, newest=newest
            )

    def _episode_tasks_in(
        self,
        connection: sqlite3.Connection,
        episode_id: str,
        *,
        include_hidden: bool = False,
        newest: int | None = None,
    ) -> list[AgentTaskRecord]:
        rows = connection.execute(
            """
            SELECT * FROM (
                SELECT graph_runs.*,
                       EXISTS (
                           SELECT 1 FROM graph_run_receipts AS receipt
                           WHERE receipt.operation_id = graph_runs.operation_id
                             AND receipt.category IN (
                                 'experiment_recovery_abandoned',
                                 'auto_research_recovery_abandoned'
                             )
                       ) AS recovery_abandoned
                FROM graph_runs
                WHERE episode_id = ?
                  AND (? OR visible = 1)
                ORDER BY created_at DESC, operation_id DESC
            """
            + ("    LIMIT ?" if newest is not None else "")
            + """
            ) ORDER BY created_at, operation_id
            """,
            (episode_id, int(include_hidden)) + (() if newest is None else (newest,)),
        ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def branch_merge_tasks(self, project_id: str, source: GraphTargetRef) -> list[AgentTaskRecord]:
        """Every merge out of one branch, whoever dispatched it, in creation order."""

        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM graph_runs WHERE project_id=? AND kind='branch_merge' "
                "AND graph_target_json=? ORDER BY created_at, operation_id",
                (project_id, graph_target_json(source)),
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def episode_artifact_edit_tasks(self, episode_id: str) -> list[AgentTaskRecord]:
        """Read edits for display without granting episode operational membership."""

        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM graph_runs
                WHERE json_extract(request_json, '$.artifact_edit.episode_id') = ?
                  AND visible = 1
                ORDER BY created_at, operation_id
                """,
                (episode_id,),
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def has_active_chat_task(
        self,
        project_id: str,
        kind: Literal["node_chat", "project_chat", "space_chat"],
        chat_id: str,
    ) -> bool:
        """Return whether one exact chat already owns an active task."""

        kind_test, kinds = _kinds_in("graph_runs", kind)
        with self.connection() as connection:
            row = connection.execute(
                f"""
                SELECT 1 FROM graph_runs
                WHERE project_id = ? AND {kind_test}
                  AND json_extract(request_json, '$.chat_id') = ?
                  AND status IN ('queued', 'running', 'pausing')
                LIMIT 1
                """,
                (project_id, *kinds, chat_id),
            ).fetchone()
        return row is not None

    def native_session_origin(
        self, project_id: str, kind: AgentTaskKind, native_session_id: str
    ) -> str | None:
        """The task that started a native session; its later turns share its folder."""

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT operation_id FROM graph_runs
                WHERE project_id = ? AND kind = ? AND native_session_id = ?
                ORDER BY created_at, rowid
                LIMIT 1
                """,
                (project_id, kind, native_session_id),
            ).fetchone()
        return row[0] if row is not None else None

    def turns_missed_by_session(self, operation_id: str, native_session_id: str) -> set[str]:
        """The conversation's turns that ran in another native session since this one's last.

        Empty when no earlier turn of the conversation ran in `native_session_id`,
        so a session the conversation never used is never told it missed anything.
        An ordinary turn reads ordinary turns only: an episode turn resuming the
        session got no catch-up, so it settles nothing the chat missed.
        """

        with self.connection() as connection:
            turn = connection.execute(
                "SELECT project_id, kind, episode_id, "
                "json_extract(request_json, '$.chat_id') AS chat_id "
                "FROM graph_runs WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if turn is None or not turn["chat_id"]:
                return set()
            ordinary = turn["episode_id"] is None
            kind_test, kinds = _kinds_in("graph_runs", turn["kind"], ordinary=ordinary)
            rows = connection.execute(
                f"""
                SELECT operation_id, native_session_id FROM graph_runs
                WHERE project_id = ? AND {kind_test}
                  AND (? = 0 OR episode_id IS NULL)
                  AND json_extract(request_json, '$.chat_id') = ?
                  AND operation_id != ? AND native_session_id IS NOT NULL
                ORDER BY created_at, rowid
                """,
                (turn["project_id"], *kinds, ordinary, turn["chat_id"], operation_id),
            ).fetchall()
        missed: set[str] | None = None
        for row in rows:
            if row["native_session_id"] == native_session_id:
                missed = set()
            elif missed is not None:
                missed.add(row["operation_id"])
        return missed or set()

    def has_chat_native_session_origin(
        self,
        project_id: str,
        kind: Literal["node_chat", "project_chat", "space_chat"],
        chat_id: str,
        node_id: str | None,
        provider: str,
        machine_id: str,
        native_session_id: str,
    ) -> bool:
        """Prove that RCP previously observed this session on the exact chat binding.

        A chat's ordinary turn in its other scope also proves it, as a baseline does.
        """

        kind_test, kinds = _kinds_in("graph_runs", kind)
        with self.connection() as connection:
            row = connection.execute(
                f"""
                SELECT 1 FROM graph_runs
                WHERE project_id = ? AND {kind_test}
                  AND json_extract(request_json, '$.chat_id') = ?
                  AND (kind != ? OR json_extract(request_json, '$.node_id') IS ?)
                  AND json_extract(request_json, '$.provider') = ?
                  AND json_extract(request_json, '$.run_on') = ?
                  AND native_session_id = ?
                  AND history_only = 0
                LIMIT 1
                """,
                (
                    project_id,
                    *kinds,
                    chat_id,
                    kind,
                    node_id,
                    provider,
                    machine_id,
                    native_session_id,
                ),
            ).fetchone()
        return row is not None

    def chat_graph_target(self, project_id: str, chat_id: str) -> GraphTargetRef | None:
        """Resolve a conversation's target from durable task and native-session bindings."""

        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT graph_target_json FROM graph_runs
                WHERE project_id = ? AND kind IN ('node_chat', 'project_chat')
                  AND json_extract(request_json, '$.chat_id') = ?
                UNION
                SELECT run.graph_target_json FROM chat_session_contexts AS context
                JOIN graph_runs AS run ON run.operation_id = context.committed_operation_id
                WHERE context.project_id = ? AND context.chat_id = ?
                UNION
                SELECT json_extract(record_json, '$.graph_target') AS graph_target_json
                FROM chat_forks WHERE project_id = ? AND chat_id = ?
                """,
                (project_id, chat_id, project_id, chat_id, project_id, chat_id),
            ).fetchall()
            # An Auto-research chain's orchestrator conversation lives on its branch.
            orchestrator = self._orchestrator_chat_target(connection, project_id, chat_id)
        targets = {
            target.key: target
            for row in rows
            for target in [GraphTargetRef.model_validate_json(row["graph_target_json"])]
        }
        if orchestrator is not None:
            targets[orchestrator.key] = orchestrator
        if len(targets) > 1:
            raise ValueError("This conversation has conflicting graph target bindings.")
        return next(iter(targets.values()), None)

    def chat_session_context(
        self,
        provider: str,
        machine_id: str,
        native_session_id: str,
    ) -> ChatSessionContextRecord | None:
        """Read the durable baseline for one exact native provider session."""

        with self.connection() as connection:
            row = self._chat_session_context_row(
                connection,
                provider,
                machine_id,
                native_session_id,
            )
        return self._chat_session_context_record(row) if row is not None else None

    def validate_chat_session_context_binding(
        self,
        provider: str,
        machine_id: str,
        native_session_id: str,
        *,
        project_id: str,
        kind: Literal["node_chat", "project_chat", "space_chat"],
        chat_id: str,
        node_id: str | None,
    ) -> ChatSessionContextRecord | None:
        """Return an existing baseline only when its complete binding matches."""

        with self.connection() as connection:
            row = self._chat_session_context_row(
                connection,
                provider,
                machine_id,
                native_session_id,
            )
            if row is None:
                return None
            self._validate_chat_session_context_binding(
                row,
                project_id=project_id,
                kind=kind,
                chat_id=chat_id,
                node_id=node_id,
            )
        return self._chat_session_context_record(row)

    def commit_chat_session_context(
        self,
        *,
        provider: str,
        machine_id: str,
        native_session_id: str,
        project_id: str,
        kind: Literal["node_chat", "project_chat", "space_chat"],
        chat_id: str,
        node_id: str | None,
        protocol_version: int,
        snapshot_json: str,
        snapshot_sha256: str,
        committed_operation_id: str,
        expected_snapshot_sha256: str | None,
    ) -> ChatSessionContextRecord:
        """CAS one session baseline, inserting only when no prior digest is expected."""

        now = self.now()
        ChatSessionContextRecord.model_validate(
            {
                "provider": provider,
                "machine_id": machine_id,
                "native_session_id": native_session_id,
                "project_id": project_id,
                "kind": kind,
                "chat_id": chat_id,
                "node_id": node_id,
                "protocol_version": protocol_version,
                "snapshot_json": snapshot_json,
                "snapshot_sha256": snapshot_sha256,
                "committed_operation_id": committed_operation_id,
                "created_at": now,
                "updated_at": now,
            }
        )
        try:
            json.loads(snapshot_json)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Chat session context snapshot must be valid JSON.") from exc
        actual_sha256 = hashlib.sha256(snapshot_json.encode("utf-8")).hexdigest()
        if snapshot_sha256 != actual_sha256:
            raise ValueError("Chat session context snapshot SHA-256 does not match its JSON.")

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._chat_session_context_row(
                    connection,
                    provider,
                    machine_id,
                    native_session_id,
                )
                if row is None:
                    if expected_snapshot_sha256 is not None:
                        raise ValueError(
                            "Chat session context compare-and-swap failed: prior baseline is missing."
                        )
                    connection.execute(
                        """
                        INSERT INTO chat_session_contexts (
                            provider, machine_id, native_session_id,
                            project_id, kind, chat_id, node_id, protocol_version,
                            snapshot_json, snapshot_sha256, committed_operation_id,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            provider,
                            machine_id,
                            native_session_id,
                            project_id,
                            kind,
                            chat_id,
                            node_id,
                            protocol_version,
                            snapshot_json,
                            snapshot_sha256,
                            committed_operation_id,
                            now,
                            now,
                        ),
                    )
                else:
                    self._validate_chat_session_context_binding(
                        row,
                        project_id=project_id,
                        kind=kind,
                        chat_id=chat_id,
                        node_id=node_id,
                    )
                    if expected_snapshot_sha256 != row["snapshot_sha256"]:
                        raise ValueError(
                            "Chat session context compare-and-swap failed: prior digest changed."
                        )
                    changed = connection.execute(
                        """
                        UPDATE chat_session_contexts
                        SET protocol_version = ?, snapshot_json = ?, snapshot_sha256 = ?,
                            committed_operation_id = ?, updated_at = ?
                        WHERE provider = ? AND machine_id = ? AND native_session_id = ?
                          AND snapshot_sha256 = ?
                        """,
                        (
                            protocol_version,
                            snapshot_json,
                            snapshot_sha256,
                            committed_operation_id,
                            now,
                            provider,
                            machine_id,
                            native_session_id,
                            expected_snapshot_sha256,
                        ),
                    ).rowcount
                    if changed != 1:
                        raise ValueError(
                            "Chat session context compare-and-swap failed: prior digest changed."
                        )
            except Exception:
                connection.rollback()
                raise

        stored = self.chat_session_context(provider, machine_id, native_session_id)
        assert stored is not None
        return stored

    def graph_seen_head(
        self, project_id: str, owner_id: str, native_session_id: str, target: GraphTargetRef
    ) -> GraphHeadRef | None:
        """Last committed snapshot for this logical owner; missing means unknown."""

        record = self.graph_seen_head_record(project_id, owner_id, native_session_id, target)
        return record[0] if record is not None else None

    def graph_seen_head_record(
        self, project_id: str, owner_id: str, native_session_id: str, target: GraphTargetRef
    ) -> tuple[GraphHeadRef, str] | None:
        with self.connection() as connection:
            row = connection.execute(
                """SELECT head_json, committed_operation_id FROM graph_seen_heads
                   WHERE project_id = ? AND owner_id = ? AND native_session_id = ?
                     AND graph_target = ?""",
                (project_id, owner_id, native_session_id, target.key),
            ).fetchone()
        if row is None:
            return None
        return GraphHeadRef.model_validate_json(row["head_json"]), row["committed_operation_id"]

    def commit_graph_seen_head(
        self,
        *,
        project_id: str,
        owner_id: str,
        native_session_id: str,
        head: GraphHeadRef,
        operation_id: str,
        expected_operation_id: str | None,
    ) -> None:
        """Generalized conversation CAS: only the observed predecessor may be replaced."""

        key = (project_id, owner_id, native_session_id, head.target.key)
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT head_json, committed_operation_id FROM graph_seen_heads
                   WHERE project_id = ? AND owner_id = ? AND native_session_id = ?
                     AND graph_target = ?""",
                key,
            ).fetchone()
            previous = row["committed_operation_id"] if row is not None else None
            if previous == operation_id and row is not None:
                recorded = GraphHeadRef.model_validate_json(row["head_json"])
                if recorded.revision >= head.revision:
                    return
            if previous != expected_operation_id and previous != operation_id:
                raise ValueError("Graph seen head compare-and-swap failed: prior turn changed.")
            connection.execute(
                """INSERT INTO graph_seen_heads VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(project_id, owner_id, native_session_id, graph_target)
                   DO UPDATE SET head_json = excluded.head_json,
                                 committed_operation_id = excluded.committed_operation_id""",
                (*key, head.model_dump_json(), operation_id),
            )

    def record_agent_usage(
        self,
        operation_id: str,
        usage: ProviderUsage,
        *,
        idempotent: bool = False,
        provider: str | None = None,
        model: str | None = None,
    ) -> AgentUsageRecord:
        """Persist one provider usage report and mark duplicate reports excluded."""

        task = self.agent_task(operation_id)
        if task is None:
            raise ValueError(f"Cannot attribute provider usage to unknown task {operation_id!r}")
        usage_id = str(uuid.uuid4())
        recorded_usage_id = usage_id
        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            duplicate = connection.execute(
                """
                SELECT usage_id FROM agent_usage
                WHERE operation_id = ? AND provider_profile = ? AND dedupe_key = ?
                    AND counted = 1
                LIMIT 1
                """,
                (operation_id, usage.provider_profile, usage.dedupe_key),
            ).fetchone()
            if duplicate is not None and idempotent:
                recorded_usage_id = str(duplicate["usage_id"])
            else:
                counted = duplicate is None
                count_reason: AgentUsageCountReason = "counted" if counted else "duplicate"
                connection.execute(
                    """
                    INSERT INTO agent_usage (
                        usage_id, project_id, operation_id, provider, model,
                        task_kind, provider_profile, provider_event_type, dedupe_key, counted,
                        count_reason, created_at, processed_input_tokens,
                        generated_tokens, cached_input_tokens,
                        cache_creation_input_tokens, cache_write_input_tokens,
                        reasoning_output_tokens, reported_input_tokens,
                        reported_output_tokens, reported_total_tokens,
                        provider_fields_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        usage_id,
                        task.project_id,
                        operation_id,
                        provider or task.request.get("provider") or "unknown",
                        model if provider is not None else task.request.get("model"),
                        task.kind,
                        usage.provider_profile,
                        usage.provider_event_type,
                        usage.dedupe_key,
                        int(counted),
                        count_reason,
                        now,
                        usage.processed_input_tokens,
                        usage.generated_tokens,
                        usage.cached_input_tokens,
                        usage.cache_creation_input_tokens,
                        usage.cache_write_input_tokens,
                        usage.reasoning_output_tokens,
                        usage.reported_input_tokens,
                        usage.reported_output_tokens,
                        usage.reported_total_tokens,
                        json.dumps(usage.provider_fields, separators=(",", ":")),
                    ),
                )
        record = self.agent_usage_record(recorded_usage_id)
        assert record is not None
        return record

    def agent_usage_record(self, usage_id: str) -> AgentUsageRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM agent_usage WHERE usage_id = ?", (usage_id,)
            ).fetchone()
        return self._agent_usage_record(row) if row else None

    def agent_usage(self, project_id: str) -> list[AgentUsageRecord]:
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM agent_usage
                WHERE project_id = ?
                ORDER BY created_at ASC, usage_id ASC
                """,
                (project_id,),
            ).fetchall()
        return [self._agent_usage_record(row) for row in rows]

    def agent_usage_snapshot(self, project_id: str) -> AgentUsageSnapshot:
        # Hidden report generation is an internal episode wrap-up, not an
        # operational task or usage cell on the user-facing meter.
        records = [
            record
            for record in self.agent_usage(project_id)
            if record.task_kind != "episode_report"
        ]
        input_processed, generated, counted_records, excluded_records = self._agent_usage_metrics(
            records
        )
        return AgentUsageSnapshot(
            project_id=project_id,
            input_processed=input_processed,
            generated=generated,
            counted_records=counted_records,
            excluded_records=excluded_records,
            records=records,
        )

    def _agent_usage_metrics(
        self,
        records: list[AgentUsageRecord],
    ) -> tuple[AgentUsageMetric, AgentUsageMetric, int, int]:
        counted = [record for record in records if record.counted]
        # Input reports describe the full context of one request. For a resumed
        # native session, later reports supersede earlier context sizes; generated
        # output is newly produced content and remains additive.
        latest_input_by_session: dict[tuple[str, str], AgentUsageRecord] = {}
        input_cells: dict[tuple[AgentTaskKind, str], AgentUsageCell] = {}
        generated_cells: dict[tuple[AgentTaskKind, str], AgentUsageCell] = {}
        tasks: dict[str, AgentTaskRecord | None] = {}
        for record in counted:
            if record.operation_id not in tasks:
                tasks[record.operation_id] = self.agent_task(record.operation_id)
            task = tasks[record.operation_id]
            if task is None:
                continue
            native_session_id = task.native_session_id or task.request.get("session_id")
            session_key = (
                (record.provider, native_session_id)
                if isinstance(native_session_id, str) and native_session_id
                else (record.provider, f"usage:{record.usage_id}")
            )
            previous = latest_input_by_session.get(session_key)
            if previous is None or (record.created_at, record.usage_id) > (
                previous.created_at,
                previous.usage_id,
            ):
                latest_input_by_session[session_key] = record

            key = (task.kind, record.provider)
            generated_cell = generated_cells.setdefault(
                key,
                AgentUsageCell(task_kind=task.kind, provider=record.provider),
            )
            generated_cell.generated_tokens += record.generated_tokens
            generated_cell.counted_records += 1

        for record in latest_input_by_session.values():
            task = tasks[record.operation_id]
            if task is None:
                continue
            key = (task.kind, record.provider)
            input_cell = input_cells.setdefault(
                key,
                AgentUsageCell(task_kind=task.kind, provider=record.provider),
            )
            input_cell.processed_input_tokens += record.processed_input_tokens
            input_cell.cached_input_tokens += record.cached_input_tokens
            input_cell.counted_records += 1

        input_total = sum(cell.processed_input_tokens for cell in input_cells.values())
        generated_total = sum(cell.generated_tokens for cell in generated_cells.values())
        cached_total = sum(cell.cached_input_tokens for cell in input_cells.values())
        return (
            AgentUsageMetric(
                total_tokens=input_total,
                cached_tokens=cached_total,
                cache_share=cached_total / input_total if input_total else 0.0,
                block_tokens=input_total / 20 if input_total else 0.0,
                cells=sorted(
                    input_cells.values(),
                    key=lambda cell: (cell.task_kind, cell.provider),
                ),
            ),
            AgentUsageMetric(
                total_tokens=generated_total,
                block_tokens=generated_total / 20 if generated_total else 0.0,
                cells=sorted(
                    generated_cells.values(),
                    key=lambda cell: (cell.task_kind, cell.provider),
                ),
            ),
            len(counted),
            len(records) - len(counted),
        )

    def has_resumable_paused_chat_task(
        self,
        project_id: str,
        kind: Literal["node_chat", "project_chat", "space_chat"],
        chat_id: str,
    ) -> bool:
        """Whether this conversation has a paused attempt awaiting a decision.

        A Resume or Retry creates a child operation immediately, and a member's
        next message starts a later turn in the same conversation, of either chat
        scope. Either closes the paused attempt; a later turn that itself pauses is
        found by this query.
        Server-bound consolidation operations are never resumable.
        """

        with self.connection() as connection:
            return self._has_resumable_paused_chat_task(connection, project_id, kind, chat_id)

    @staticmethod
    def _has_resumable_paused_chat_task(
        connection: sqlite3.Connection, project_id: str, kind: str, chat_id: str
    ) -> bool:
        paused_kind, kinds = _kinds_in("paused", kind)
        group = conversation_kinds(kind)
        later_kind = (
            "(later.kind = paused.kind OR (paused.episode_id IS NULL AND later.episode_id IS NULL "
            f"AND later.kind IN ({', '.join('?' for _ in group)})))"
        )
        row = connection.execute(
            f"""
            SELECT 1
            FROM graph_runs AS paused
            WHERE paused.project_id = ?
                AND {paused_kind}
                AND paused.status = 'paused'
                AND paused.history_only = 0
                AND paused.native_session_id IS NOT NULL
                AND (paused.stage_machine_id IS NULL OR paused.stage_machine_id = ?
                     OR paused.stage_root IS NOT NULL)
                AND json_extract(paused.request_json, '$.chat_id') = ?
                AND NOT EXISTS (
                    SELECT 1
                    FROM consolidation_runs AS consolidation
                    WHERE consolidation.operation_id = paused.operation_id
                )
                AND NOT EXISTS (
                    SELECT 1
                    FROM graph_runs AS child
                    WHERE child.parent_operation_id = paused.operation_id
                )
                AND NOT EXISTS (
                    SELECT 1
                    FROM graph_runs AS later
                    WHERE later.project_id = paused.project_id
                      AND {later_kind}
                      AND json_extract(later.request_json, '$.chat_id') = ?
                      AND (later.created_at, later.rowid) > (paused.created_at, paused.rowid)
                )
                AND NOT EXISTS (
                    SELECT 1
                    FROM graph_run_receipts AS receipt
                    WHERE receipt.operation_id = paused.operation_id
                      AND receipt.category = 'experiment_recovery_abandoned'
                )
            LIMIT 1
            """,
            (project_id, *kinds, BACKEND_MACHINE_ID, chat_id, *group, chat_id),
        ).fetchone()
        return row is not None

    def has_any_active_agent_task(self) -> bool:
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM graph_runs
                WHERE status IN ('queued', 'running', 'pausing')
                LIMIT 1
                """
            ).fetchone()
        return row is not None

    def has_active_agent_task(self, project_id: str) -> bool:
        with self.connection() as connection:
            canonical_project_id = self._resolve_project_id_from_connection(connection, project_id)
            row = connection.execute(
                """
                SELECT 1 FROM graph_runs
                WHERE project_id = ?
                  AND status IN ('queued', 'running', 'pausing')
                LIMIT 1
                """,
                (canonical_project_id,),
            ).fetchone()
        return row is not None

    def agent_task_events(
        self,
        operation_id: str,
        *,
        limit: int = AGENT_TASK_EVENT_LIST_DEFAULT_LIMIT,
        after_event: int | None = None,
    ) -> list[AgentTaskEventRecord]:
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM graph_run_events
                WHERE operation_id = ? AND event_id > ?
                ORDER BY event_id ASC
                LIMIT ?
                """,
                (
                    operation_id,
                    -1 if after_event is None else after_event,
                    max(1, min(limit, AGENT_TASK_EVENT_LIST_MAX_LIMIT)),
                ),
            ).fetchall()
        return [self._agent_task_event_record(row) for row in rows]

    def record_agent_task_event(
        self,
        operation_id: str,
        message: str,
        *,
        level: Literal["info", "warning", "error"] = "info",
    ) -> None:
        detail = " ".join(message.split())[:2000]
        if not detail:
            return
        with self.connection() as connection:
            self._insert_agent_task_event(
                connection,
                operation_id,
                detail,
                level=level,
                created_at=self.now(),
            )

    @staticmethod
    def _insert_agent_task_event(
        connection: sqlite3.Connection,
        operation_id: str,
        detail: str,
        *,
        level: Literal["info", "warning", "error"],
        created_at: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO graph_run_events (
                operation_id, created_at, level, message, episode_id
            )
            SELECT operation_id, ?, ?, ?, episode_id
            FROM graph_runs WHERE operation_id = ?
            """,
            (created_at, level, detail, operation_id),
        )
        connection.execute(
            """
            DELETE FROM graph_run_events
            WHERE operation_id = ? AND event_kind = 'message' AND event_id NOT IN (
                SELECT event_id FROM graph_run_events
                WHERE operation_id = ? AND event_kind = 'message'
                ORDER BY event_id DESC
                LIMIT ?
            )
            """,
            (operation_id, operation_id, AGENT_TASK_EVENT_RETENTION_COUNT),
        )

    def failure_classification(
        self,
        operation_id: str,
        error: str = "",
        *,
        connection: sqlite3.Connection | None = None,
    ) -> str:
        if connection is None:
            with self.connection() as active:
                return self.failure_classification(operation_id, error, connection=active)
        receipt = connection.execute(
            "SELECT payload_json FROM graph_run_receipts WHERE operation_id=? "
            "AND category='provider_terminal_error' ORDER BY receipt_id DESC LIMIT 1",
            (operation_id,),
        ).fetchone()
        if receipt is not None:
            return str(json.loads(receipt[0]).get("classification", "provider_error"))
        return classify_terminal_error(error)

    def agent_task_receipts(
        self, operation_id: str, *, limit: int = AGENT_TASK_RECEIPT_LIST_LIMIT
    ) -> list[AgentTaskReceiptRecord]:
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM graph_run_receipts
                WHERE operation_id = ?
                ORDER BY receipt_id ASC
                LIMIT ?
                """,
                (operation_id, max(1, min(limit, AGENT_TASK_RECEIPT_LIST_LIMIT))),
            ).fetchall()
        receipts = []
        for row in rows:
            data = dict(row)
            data["payload"] = json.loads(data.pop("payload_json"))
            receipts.append(AgentTaskReceiptRecord.model_validate(data))
        return receipts

    def agent_task_receipts_by_category(
        self, operation_id: str, category: str
    ) -> list[AgentTaskReceiptRecord]:
        """Read durable internal receipts without the task display limit."""
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM graph_run_receipts
                WHERE operation_id = ? AND category = ?
                ORDER BY receipt_id ASC
                """,
                (operation_id, category),
            ).fetchall()
        receipts = []
        for row in rows:
            data = dict(row)
            data["payload"] = json.loads(data.pop("payload_json"))
            receipts.append(AgentTaskReceiptRecord.model_validate(data))
        return receipts

    def pending_experiment_card_tasks(self) -> list[AgentTaskRecord]:
        """Succeeded Work turns with a requested plan card not yet raised, oldest first."""
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT DISTINCT run.* FROM graph_run_receipts k "
                "JOIN graph_runs run ON run.operation_id=k.operation_id "
                "WHERE k.category IN ('work_experiment_kickoff', 'work_auto_research_kickoff') "
                "AND json_extract(k.payload_json,'$.phase')='card_pending' "
                "AND run.status='succeeded' "
                "AND NOT EXISTS (SELECT 1 FROM graph_run_receipts r "
                "WHERE r.operation_id=k.operation_id AND r.category='work_experiment_card_raised' "
                "AND json_extract(r.payload_json,'$.kickoff_id')="
                "json_extract(k.payload_json,'$.kickoff_id')) "
                "ORDER BY run.created_at, run.operation_id LIMIT ?",
                (PLAN_CARD_RECOVERY_BATCH_LIMIT,),
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def pending_episode_restart_tasks(self) -> list[AgentTaskRecord]:
        """Succeeded Work turns with a scheduled episode restart not yet settled, oldest first.

        A receipt without ``action`` predates restart recovery and is never replayed.
        """
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT DISTINCT run.* FROM graph_run_receipts k "
                "JOIN graph_runs run ON run.operation_id=k.operation_id "
                "WHERE k.category='work_experiment_resume' "
                "AND json_extract(k.payload_json,'$.action') IS NOT NULL "
                "AND run.status='succeeded' "
                "AND NOT EXISTS (SELECT 1 FROM graph_run_receipts r "
                "WHERE r.operation_id=k.operation_id "
                "AND r.category='work_experiment_resume_settled' "
                "AND json_extract(r.payload_json,'$.request_id')="
                "json_extract(k.payload_json,'$.request_id')) "
                "ORDER BY run.created_at, run.operation_id LIMIT ?",
                (PLAN_CARD_RECOVERY_BATCH_LIMIT,),
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def pending_merge_effect_tasks(self, project_id: str | None = None) -> list[AgentTaskRecord]:
        """Uncapped recovery inventory, including succeeded/no-change deliveries."""
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT run.* FROM graph_runs run WHERE run.kind='branch_merge' "
                "AND (? IS NULL OR run.project_id=?) "
                "AND EXISTS (SELECT 1 FROM graph_run_receipts r WHERE r.operation_id=run.operation_id "
                "AND r.category='merge_effects_required') "
                "AND NOT EXISTS (SELECT 1 FROM graph_run_receipts r WHERE r.operation_id=run.operation_id "
                "AND r.category='merge_effects_complete') ORDER BY run.created_at,run.operation_id",
                (project_id, project_id),
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def complete_terminal_merge_effects_without_delivery(self, operation_id: str) -> bool:
        """Close terminal effects after caller-held canonical non-delivery proof."""
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = connection.execute(
                "SELECT kind,status FROM graph_runs WHERE operation_id=?", (operation_id,)
            ).fetchone()
            if (
                task is None
                or task["kind"] != "branch_merge"
                or task["status"] not in {"failed", "succeeded"}
            ):
                return False
            completed = connection.execute(
                "SELECT 1 FROM graph_run_receipts WHERE operation_id=? AND category='merge_effects_complete'",
                (operation_id,),
            ).fetchone()
            if completed is None:
                self._insert_agent_task_receipt(
                    connection,
                    operation_id,
                    "merge_effects_complete",
                    self._bounded_receipt_payload(
                        {
                            "outcome": "not_applicable",
                            "reason": f"{task['status']}_without_canonical_delivery",
                        }
                    ),
                    tier="summary",
                    created_at=self.now(),
                )
            return True

    def legacy_merge_effect_tasks(self, project_id: str) -> list[AgentTaskRecord]:
        """Old successful merges with no durable effects receipt, without a UI cap."""
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT run.* FROM graph_runs run WHERE run.project_id=? AND run.kind='branch_merge' "
                "AND run.status='succeeded' AND json_extract(run.graph_target_json,'$.kind')='branch' "
                "AND NOT EXISTS (SELECT 1 FROM graph_run_receipts r "
                "WHERE r.operation_id=run.operation_id AND r.category='merge_effects_required') "
                "ORDER BY run.created_at,run.operation_id",
                (project_id,),
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def agent_task_artifact_discoveries(
        self, operation_ids: Sequence[str]
    ) -> dict[str, AgentTaskReceiptRecord]:
        """Read the latest discovery receipt for each projected task in one query."""
        return self._latest_agent_task_receipts(operation_ids, "artifact_discovery")

    def agent_task_session_resolutions(
        self, operation_ids: Sequence[str]
    ) -> dict[str, AgentTaskReceiptRecord]:
        """Read the latest session resolution for each projected task."""
        return self._latest_agent_task_receipts(operation_ids, "chat_session_resolution")

    def _latest_agent_task_receipts(
        self, operation_ids: Sequence[str], category: str
    ) -> dict[str, AgentTaskReceiptRecord]:
        if not operation_ids:
            return {}
        placeholders = ",".join("?" for _ in operation_ids)
        with self.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM graph_run_receipts WHERE receipt_id IN (
                    SELECT MAX(receipt_id) FROM graph_run_receipts
                    WHERE operation_id IN ({placeholders}) AND category = ?
                    GROUP BY operation_id
                )
                """,  # noqa: S608 - placeholders are generated, never caller text
                (*operation_ids, category),
            ).fetchall()
        receipts = {}
        for row in rows:
            data = dict(row)
            data["payload"] = json.loads(data.pop("payload_json"))
            receipt = AgentTaskReceiptRecord.model_validate(data)
            receipts[receipt.operation_id] = receipt
        return receipts

    def agent_task_artifact_edit_outcomes(
        self, operation_ids: Sequence[str]
    ) -> dict[str, list[AgentTaskReceiptRecord]]:
        """Read each operation's artifact outcome receipts, oldest first, in one query."""
        if not operation_ids:
            return {}
        placeholders = ",".join("?" for _ in operation_ids)
        with self.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM graph_run_receipts
                WHERE operation_id IN ({placeholders}) AND category IN (
                    'artifact_edit_published', 'artifact_edit_publish_failed',
                    'artifact_edit_unchanged'
                )
                ORDER BY receipt_id
                """,  # noqa: S608 - placeholders are generated, never caller text
                tuple(operation_ids),
            ).fetchall()
        receipts: dict[str, list[AgentTaskReceiptRecord]] = {}
        for row in rows:
            data = dict(row)
            data["payload"] = json.loads(data.pop("payload_json"))
            receipt = AgentTaskReceiptRecord.model_validate(data)
            receipts.setdefault(receipt.operation_id, []).append(receipt)
        return receipts

    def agent_task_degradations(self, operation_ids: Sequence[str]) -> dict[str, str]:
        """Return the named tasks' provider-degradation notes, keyed by operation.

        Read from the exit receipt that already records it rather than from a
        task column: the receipt is the durable original. Callers pass the tasks
        they are about to project, so the read stays on the receipt index and
        costs what that page of tasks costs. Those ids carry their own project
        check: every caller resolves its tasks through a project-scoped read
        before asking for their notes. A correction round records a second exit
        for the same task, so the newest note wins; it describes the pass that
        actually stands.
        """

        if not operation_ids:
            return {}
        placeholders = ",".join("?" for _ in operation_ids)
        with self.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT operation_id, payload_json
                FROM graph_run_receipts
                WHERE operation_id IN ({placeholders}) AND category = 'provider_exit'
                ORDER BY receipt_id ASC
                """,  # noqa: S608 - placeholders are generated, never caller text
                tuple(operation_ids),
            ).fetchall()
        notes: dict[str, str] = {}
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except json.JSONDecodeError:
                continue
            note = payload.get("degradation") if isinstance(payload, dict) else None
            if isinstance(note, str) and note:
                notes[str(row["operation_id"])] = note
        return notes

    def agent_task_continuation_cause(self, operation_id: str) -> str | None:
        """Return the durable launch cause for one task attempt.

        Recovery must preserve patch-only graph-repair semantics instead of
        inferring a full Work turn from the request shape alone.
        """

        intent = self.agent_task_admission_intent(operation_id)
        if intent is not None:
            cause = intent["continuation_cause"]
            assert isinstance(cause, str)
            return cause

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT payload_json FROM graph_run_receipts
                WHERE operation_id = ? AND category = 'operation_created'
                ORDER BY receipt_id ASC
                LIMIT 1
                """,
                (operation_id,),
            ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload_json"])
        cause = payload.get("continuation_cause") if isinstance(payload, dict) else None
        return cause if isinstance(cause, str) and cause else None

    def agent_task_continuation_causes(self, operation_ids: Sequence[str]) -> dict[str, str | None]:
        """Return the durable launch cause of many tasks in one read.

        The read-model twin of ``agent_task_continuation_cause``: the admission
        intent's cause where one was recorded, else the creation receipt's. It
        does not re-validate each intent against its task; a projection reads
        causes, it does not launch on them.
        """

        ids = list(dict.fromkeys(operation_ids))
        causes: dict[str, str | None] = {operation_id: None for operation_id in ids}
        if not ids:
            return causes
        admitted: dict[str, str | None] = {}
        created: dict[str, str | None] = {}
        with self.connection() as connection:
            for start in range(0, len(ids), 500):
                chunk = ids[start : start + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows = connection.execute(
                    f"""
                    SELECT operation_id, category, payload_json FROM graph_run_receipts
                    WHERE operation_id IN ({placeholders})
                      AND category IN ('operation_admitted', 'operation_created')
                    ORDER BY receipt_id ASC
                    """,
                    chunk,
                ).fetchall()
                for row in rows:
                    try:
                        payload = json.loads(row["payload_json"])
                    except (TypeError, json.JSONDecodeError):
                        continue
                    if not isinstance(payload, dict):
                        continue
                    cause = payload.get("continuation_cause")
                    cause = cause if isinstance(cause, str) and cause else None
                    operation_id = str(row["operation_id"])
                    if row["category"] == "operation_admitted" or (
                        payload.get("admission_committed") is True
                    ):
                        admitted.setdefault(operation_id, cause)
                    else:
                        created.setdefault(operation_id, cause)
        for operation_id in ids:
            if operation_id in admitted:
                causes[operation_id] = admitted[operation_id]
            elif operation_id in created:
                causes[operation_id] = created[operation_id]
        return causes

    def agent_task_admission_intent(self, operation_id: str) -> dict[str, object] | None:
        """Return one exact durable launch intent, including the legacy recovery form."""

        with self.connection() as connection:
            task = connection.execute(
                """
                SELECT kind, attempt, parent_operation_id
                FROM graph_runs WHERE operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
            admitted_rows = connection.execute(
                """
                SELECT payload_json FROM graph_run_receipts
                WHERE operation_id = ? AND category = 'operation_admitted'
                ORDER BY receipt_id ASC
                """,
                (operation_id,),
            ).fetchall()
            legacy_rows = (
                []
                if admitted_rows
                else connection.execute(
                    """
                    SELECT payload_json FROM graph_run_receipts
                    WHERE operation_id = ? AND category = 'operation_created'
                    ORDER BY receipt_id ASC
                    """,
                    (operation_id,),
                ).fetchall()
            )
        if len(admitted_rows) > 1:
            raise ValueError("The agent task has multiple admission intents.")
        if admitted_rows:
            intent = self._validated_agent_task_admission_payload(
                admitted_rows[0]["payload_json"],
                legacy=False,
            )
        else:
            legacy_intents: list[dict[str, object]] = []
            for row in legacy_rows:
                try:
                    payload = json.loads(row["payload_json"])
                except (TypeError, json.JSONDecodeError):
                    continue
                if isinstance(payload, dict) and payload.get("admission_committed") is True:
                    legacy_intents.append(
                        self._validated_agent_task_admission_payload(
                            row["payload_json"],
                            legacy=True,
                        )
                    )
            if len(legacy_intents) > 1:
                raise ValueError("The agent task has multiple legacy admission intents.")
            intent = legacy_intents[0] if legacy_intents else None
        if intent is None:
            return None
        if task is None or (
            intent["kind"] != task["kind"]
            or intent["attempt"] != task["attempt"]
            or (
                "parent_operation_id" in intent
                and intent["parent_operation_id"] != task["parent_operation_id"]
            )
            or (
                "has_parent" in intent
                and intent["has_parent"] != (task["parent_operation_id"] is not None)
            )
        ):
            raise ValueError("The agent task admission intent does not match its task.")
        return intent

    @staticmethod
    def _validated_agent_task_admission_payload(
        payload_json: str,
        *,
        legacy: bool,
    ) -> dict[str, object]:
        try:
            payload = json.loads(payload_json)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("The agent task admission intent is malformed.") from exc
        if not isinstance(payload, dict):
            raise ValueError("The agent task admission intent is malformed.")
        if not legacy and "bulletin_operation_id" in payload:
            bulletin_operation_id = payload.pop("bulletin_operation_id")
            if not isinstance(bulletin_operation_id, str) or not bulletin_operation_id:
                raise ValueError("The agent task admission intent is malformed.")
        kind = payload.get("kind")
        attempt = payload.get("attempt")
        cause = payload.get("continuation_cause")
        expected_keys = (
            {
                "kind",
                "attempt",
                "has_parent",
                "continuation_cause",
                "resumed",
                "admission_committed",
            }
            if legacy
            else {
                "kind",
                "attempt",
                "parent_operation_id",
                "continuation_cause",
                "admission_committed",
            }
        )
        if (
            set(payload) != expected_keys
            or not isinstance(kind, str)
            or not kind
            or not isinstance(attempt, int)
            or isinstance(attempt, bool)
            or attempt < 1
            or not isinstance(cause, str)
            or cause not in _AGENT_TASK_CONTINUATION_CAUSES
            or payload.get("admission_committed") is not True
        ):
            raise ValueError("The agent task admission intent is malformed.")
        if legacy:
            if not isinstance(payload.get("has_parent"), bool) or not isinstance(
                payload.get("resumed"), bool
            ):
                raise ValueError("The legacy agent task admission intent is malformed.")
        elif "parent_operation_id" not in payload or not (
            payload["parent_operation_id"] is None
            or (
                isinstance(payload["parent_operation_id"], str)
                and bool(payload["parent_operation_id"])
            )
        ):
            raise ValueError("The agent task admission intent is malformed.")
        return payload

    @staticmethod
    def _unresolved_remote_provider_passes(
        connection: sqlite3.Connection, stage_machine_id: str, stage_root: str
    ) -> list[tuple[str, str]]:
        rows = connection.execute(
            """
            SELECT started.operation_id,
                   json_extract(started.payload_json, '$.pid_file') AS pid_file
            FROM graph_run_receipts AS started
            WHERE started.category = 'remote_provider_started'
              AND json_extract(started.payload_json, '$.stage_machine_id') = ?
              AND json_extract(started.payload_json, '$.stage_root') = ?
              AND NOT EXISTS (
                  SELECT 1 FROM graph_run_receipts AS stopped
                  WHERE stopped.category = 'remote_provider_stopped'
                    AND stopped.operation_id = started.operation_id
                    AND json_extract(stopped.payload_json, '$.pid_file') =
                        json_extract(started.payload_json, '$.pid_file')
              )
            ORDER BY started.receipt_id
            """,
            (stage_machine_id, stage_root),
        ).fetchall()
        return [(str(row["operation_id"]), str(row["pid_file"])) for row in rows]

    def unresolved_remote_provider_passes(
        self, stage_machine_id: str, stage_root: str
    ) -> list[tuple[str, str]]:
        """Return passes whose remote process group has not been confirmed absent."""
        with self.connection() as connection:
            return self._unresolved_remote_provider_passes(connection, stage_machine_id, stage_root)

    def begin_remote_provider_pass(
        self,
        operation_id: str,
        stage_machine_id: str,
        stage_root: str,
        pid_file: str,
        *,
        supervised: bool = False,
    ) -> None:
        """Atomically reserve an exact remote stage before launching one provider pass.

        `supervised` says a turn supervisor is writing a journal under this
        pidfile. It is what lets a restart tell a pass whose result is still
        recoverable from a pass whose only record died with the process.
        """
        root = PurePosixPath(stage_root)
        pid = PurePosixPath(pid_file)
        if (
            stage_machine_id in {"", BACKEND_MACHINE_ID}
            or not root.is_absolute()
            or not pid.is_relative_to(root)
            or pid == root
            or ".." in pid.parts
        ):
            raise ValueError(
                "A remote provider pass requires its exact machine, stage and pidfile."
            )
        payload = self._bounded_receipt_payload(
            {
                "stage_machine_id": stage_machine_id,
                "stage_root": stage_root,
                "pid_file": pid_file,
                "supervised": supervised,
            }
        )
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._unresolved_remote_provider_passes(connection, stage_machine_id, stage_root):
                raise AgentTaskAdmissionConflict(
                    "A provider call in this remote stage is live or its exit is unconfirmed."
                )
            if (
                connection.execute(
                    """
                SELECT 1 FROM graph_run_receipts
                WHERE category = 'remote_provider_started'
                  AND (json_extract(payload_json, '$.stage_machine_id') = ? OR operation_id = ?)
                  AND json_extract(payload_json, '$.pid_file') = ?
                LIMIT 1
                """,
                    (stage_machine_id, operation_id, pid_file),
                ).fetchone()
                is not None
            ):
                raise ValueError("A remote provider pass must use a new pidfile identity.")
            self._insert_agent_task_receipt(
                connection,
                operation_id,
                "remote_provider_started",
                payload,
                tier="summary",
                created_at=self.now(),
            )

    def finish_remote_provider_pass(self, operation_id: str, pid_file: str) -> None:
        """Record confirmed absence for exactly one previously reserved process group."""
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._finish_remote_provider_pass(connection, operation_id, pid_file)

    def _finish_remote_provider_pass(
        self,
        connection: sqlite3.Connection,
        operation_id: str,
        pid_file: str,
    ) -> None:
        started = connection.execute(
            """
            SELECT payload_json FROM graph_run_receipts
            WHERE operation_id = ? AND category = 'remote_provider_started'
              AND json_extract(payload_json, '$.pid_file') = ?
            """,
            (operation_id, pid_file),
        ).fetchone()
        if started is None:
            raise ValueError("The remote provider pass has no matching start receipt.")
        if (
            connection.execute(
                """
                SELECT 1 FROM graph_run_receipts
                WHERE operation_id = ? AND category = 'remote_provider_stopped'
                  AND json_extract(payload_json, '$.pid_file') = ?
                """,
                (operation_id, pid_file),
            ).fetchone()
            is not None
        ):
            return
        self._insert_agent_task_receipt(
            connection,
            operation_id,
            "remote_provider_stopped",
            started["payload_json"],
            tier="summary",
            created_at=self.now(),
        )

    def record_agent_task_receipt(
        self,
        operation_id: str,
        category: str,
        payload: dict[str, object],
        *,
        tier: AgentTaskReceiptTier = "summary",
    ) -> None:
        safe_category = " ".join(category.split())[:100]
        if not safe_category:
            return
        if safe_category in {
            "operation_admitted",
            "operation_dispatch_reset",
            "remote_provider_started",
            "remote_provider_stopped",
        }:
            raise ValueError(f"{safe_category} is reserved for an atomic task transition")
        if tier not in AGENT_TASK_RECEIPT_RETENTION_COUNTS:
            raise ValueError(f"Unknown agent-task receipt tier: {tier}")
        payload_json = self._bounded_receipt_payload(payload)
        with self.connection() as connection:
            self._insert_agent_task_receipt(
                connection,
                operation_id,
                safe_category,
                payload_json,
                tier=tier,
                created_at=self.now(),
            )

    @staticmethod
    def _insert_agent_task_receipt(
        connection: sqlite3.Connection,
        operation_id: str,
        category: str,
        payload_json: str,
        *,
        tier: AgentTaskReceiptTier,
        created_at: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO graph_run_receipts (
                operation_id, created_at, tier, category, payload_json
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (operation_id, created_at, tier, category, payload_json),
        )
        protected_count = int(
            connection.execute(
                f"""
                SELECT COUNT(*) FROM graph_run_receipts
                WHERE operation_id = ? AND tier = ?
                  AND category IN ({_PROTECTED_AGENT_TASK_RECEIPT_PLACEHOLDERS})
                """,
                (operation_id, tier, *_PROTECTED_AGENT_TASK_RECEIPT_CATEGORIES),
            ).fetchone()[0]
        )
        ordinary_limit = max(0, AGENT_TASK_RECEIPT_RETENTION_COUNTS[tier] - protected_count)
        connection.execute(
            f"""
            DELETE FROM graph_run_receipts
            WHERE operation_id = ? AND tier = ?
              AND category NOT IN ({_PROTECTED_AGENT_TASK_RECEIPT_PLACEHOLDERS})
              AND receipt_id NOT IN (
                SELECT receipt_id FROM graph_run_receipts
                WHERE operation_id = ? AND tier = ?
                  AND category NOT IN ({_PROTECTED_AGENT_TASK_RECEIPT_PLACEHOLDERS})
                ORDER BY receipt_id DESC
                LIMIT ?
            )
            """,
            (
                operation_id,
                tier,
                *_PROTECTED_AGENT_TASK_RECEIPT_CATEGORIES,
                operation_id,
                tier,
                *_PROTECTED_AGENT_TASK_RECEIPT_CATEGORIES,
                ordinary_limit,
            ),
        )

    def record_agent_task_contract(
        self, operation_id: str, role: str, content: str, sha256: str
    ) -> None:
        """Persist immutable contract content outside bounded diagnostic receipts."""
        safe_role = " ".join(role.split())[:200]
        if not safe_role:
            raise ValueError("agent-task contract role is empty")
        with self.connection() as connection:
            existing = connection.execute(
                """
                SELECT sha256, content FROM graph_run_contracts
                WHERE operation_id = ? AND role = ?
                """,
                (operation_id, safe_role),
            ).fetchone()
            if existing is not None:
                if existing["sha256"] != sha256 or existing["content"] != content:
                    raise ValueError("immutable agent-task contract already differs")
                return
            connection.execute(
                """
                INSERT INTO graph_run_contracts (
                    operation_id, role, created_at, sha256, content
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (operation_id, safe_role, self.now(), sha256, content),
            )

    def agent_task_contract(self, operation_id: str, role: str) -> str | None:
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT content FROM graph_run_contracts
                WHERE operation_id = ? AND role = ?
                """,
                (operation_id, role),
            ).fetchone()
        return str(row["content"]) if row is not None else None

    def agent_task_contracts(self, operation_id: str) -> list[AgentTaskContractRecord]:
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT operation_id, role, created_at, sha256, content
                FROM graph_run_contracts
                WHERE operation_id = ?
                ORDER BY rowid
                """,
                (operation_id,),
            ).fetchall()
        return [AgentTaskContractRecord.model_validate(dict(row)) for row in rows]

    def latest_session_master(
        self,
        project_id: str,
        native_session_id: str,
    ) -> tuple[str, str, str | None] | None:
        """Return the newest master a succeeded turn delivered in one native session.

        Only a succeeded operation counts: a master recorded by an attempt that failed,
        paused, or was interrupted may never have reached the provider, so the session is
        not known to hold it and the next launch must bootstrap again. The session id alone
        selects the master: an owner that gives each turn a fresh stage restores it into
        the current one. The result is the recording operation, the master's digest, and the key it
        was rendered under (None for a master recorded without one).
        """

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT master.operation_id, master.sha256, key.content AS master_key
                FROM graph_run_contracts AS master
                JOIN graph_runs AS run ON run.operation_id = master.operation_id
                LEFT JOIN graph_run_contracts AS key
                  ON key.operation_id = master.operation_id AND key.role = 'session_master_key'
                WHERE master.role = 'session_master'
                  AND run.status = 'succeeded'
                  AND run.project_id = ? AND run.native_session_id = ?
                ORDER BY master.rowid DESC
                LIMIT 1
                """,
                (project_id, native_session_id),
            ).fetchone()
        if row is None:
            return None
        return str(row["operation_id"]), str(row["sha256"]), row["master_key"]

    @staticmethod
    def _bounded_receipt_payload(payload: dict[str, object]) -> str:
        keys = [str(key)[:80] for key in list(payload)[:32]]
        try:
            encoded = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
                allow_nan=False,
            )
        except (TypeError, ValueError):
            return json.dumps(
                {
                    "omitted": True,
                    "reason": "payload_not_json_serializable",
                    "keys": keys,
                },
                separators=(",", ":"),
            )
        byte_length = len(encoded.encode("utf-8"))
        if byte_length <= AGENT_TASK_RECEIPT_MAX_BYTES:
            return encoded
        return json.dumps(
            {
                "omitted": True,
                "reason": "payload_exceeded_limit",
                "byte_length": byte_length,
                "keys": keys,
            },
            separators=(",", ":"),
        )

    @staticmethod
    def _bounded_command_payload(payload: dict[str, object]) -> str:
        try:
            encoded = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("agent command event payload is not valid JSON") from exc
        if len(encoded.encode("utf-8")) > AGENT_COMMAND_EVENT_MAX_BYTES:
            raise ValueError("agent command event payload exceeds the configured size limit")
        return encoded

    @staticmethod
    def _bounded_graph_update(
        raw_graph_update: object,
        *,
        concise: bool = False,
    ) -> dict[str, object] | None:
        if isinstance(raw_graph_update, dict) and raw_graph_update.get("status") in {
            "none",
            "applied",
            "rejected",
            "unavailable",
        }:
            raw_change_summary = raw_graph_update.get("change_summary")
            raw_proposal_ids = raw_graph_update.get("proposal_ids")
            raw_validation_messages = raw_graph_update.get("validation_messages")
            change_count, change_length = (2, 200) if concise else (32, 1600)
            proposal_count, proposal_length = (8, 100) if concise else (32, 400)
            validation_count, validation_length = (2, 200) if concise else (8, 1600)
            commit_status = raw_graph_update.get("commit_status")
            return {
                "status": raw_graph_update["status"],
                "applied_revision": (
                    raw_graph_update.get("applied_revision")
                    if isinstance(raw_graph_update.get("applied_revision"), int)
                    and not isinstance(raw_graph_update.get("applied_revision"), bool)
                    else None
                ),
                "change_summary": [
                    item[:change_length]
                    for item in (
                        raw_change_summary[:change_count]
                        if isinstance(raw_change_summary, list)
                        else []
                    )
                    if isinstance(item, str)
                ],
                "proposal_ids": [
                    item[:proposal_length]
                    for item in (
                        raw_proposal_ids[:proposal_count]
                        if isinstance(raw_proposal_ids, list)
                        else []
                    )
                    if isinstance(item, str)
                ],
                "validation_messages": [
                    item[:validation_length]
                    for item in (
                        raw_validation_messages[:validation_count]
                        if isinstance(raw_validation_messages, list)
                        else []
                    )
                    if isinstance(item, str)
                ],
                "correction_rounds": (
                    raw_graph_update.get("correction_rounds")
                    if isinstance(raw_graph_update.get("correction_rounds"), int)
                    and not isinstance(raw_graph_update.get("correction_rounds"), bool)
                    else 0
                ),
                "repairable": raw_graph_update.get("repairable") is True,
                **(
                    {"commit_status": commit_status}
                    if commit_status in {"absent", "present", "unknown"}
                    else {}
                ),
            }
        return None

    @classmethod
    def _bounded_result_json(cls, result: dict[str, object] | None) -> str | None:
        if result is None:
            return None
        raw_artifacts = result.get("artifacts")
        artifacts: list[dict[str, object]] = []
        if isinstance(raw_artifacts, list):
            for raw_artifact in raw_artifacts[:CHAT_ARTIFACT_MAX_COUNT]:
                try:
                    descriptor = AgentArtifactDescriptor.model_validate(raw_artifact)
                except (TypeError, ValueError):
                    continue
                artifacts.append(descriptor.model_dump(mode="json"))
        payload: dict[str, object] = {"messages": []}
        if result.get("turn_outcome") is not None:
            with suppress(TypeError, ValueError):
                payload["turn_outcome"] = TurnOutcome.model_validate(
                    result["turn_outcome"]
                ).model_dump(mode="json")
        if artifacts:
            payload["artifacts"] = artifacts
        raw_project_results = result.get("project_results")
        if isinstance(raw_project_results, dict):
            # A Space turn's per-project Apply status, keyed by project id.
            payload["project_results"] = {
                str(key)[:200]: value[:32]
                for key, value in list(raw_project_results.items())[
                    :SPACE_PROJECT_RESULTS_MAX_COUNT
                ]
                if isinstance(value, str)
            }

        graph_update = cls._bounded_graph_update(result.get("graph_update"))
        raw_graph_updates = result.get("graph_updates")
        graph_updates: list[dict[str, object]] = []
        latest_history_update: dict[str, object] | None = None
        if isinstance(raw_graph_updates, list):
            reverse_updates: list[dict[str, object]] = []
            for raw_update in reversed(raw_graph_updates):
                full_update = cls._bounded_graph_update(raw_update)
                if full_update is None:
                    continue
                if latest_history_update is None:
                    latest_history_update = full_update
                concise_update = cls._bounded_graph_update(full_update, concise=True)
                assert concise_update is not None
                reverse_updates.append(concise_update)
                if len(reverse_updates) == GRAPH_UPDATE_HISTORY_MAX_COUNT:
                    break
            graph_updates = list(reversed(reverse_updates))
        if graph_update is None:
            graph_update = latest_history_update
        if graph_update is not None:
            payload["graph_update"] = graph_update

        def encoded_size() -> int:
            return len(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            )

        result_limit = AGENT_TASK_RESULT_MAX_BYTES - 1
        base_limit = (
            result_limit - _GRAPH_UPDATE_HISTORY_RESERVE_BYTES if graph_updates else result_limit
        )
        while encoded_size() > base_limit:
            trimmed = False
            if graph_update is not None:
                for field in ("change_summary", "proposal_ids", "validation_messages"):
                    values = graph_update[field]
                    assert isinstance(values, list)
                    if values:
                        values.pop()
                        trimmed = True
                        break
            if not trimmed and artifacts:
                artifacts.pop()
                if not artifacts:
                    payload.pop("artifacts", None)
                trimmed = True
            if not trimmed:
                break

        retained_updates: list[dict[str, object]] = []
        for raw_update in reversed(graph_updates):
            update = {
                **raw_update,
                "change_summary": list(raw_update["change_summary"]),
                "proposal_ids": list(raw_update["proposal_ids"]),
                "validation_messages": list(raw_update["validation_messages"]),
            }
            candidate = [update, *retained_updates]
            payload["graph_updates"] = candidate
            while encoded_size() > result_limit:
                trimmed = False
                for field in ("change_summary", "proposal_ids", "validation_messages"):
                    values = update[field]
                    assert isinstance(values, list)
                    if values:
                        values.pop()
                        trimmed = True
                        break
                if not trimmed:
                    break
            if encoded_size() > result_limit:
                break
            retained_updates = candidate
        if retained_updates:
            payload["graph_updates"] = retained_updates
        else:
            payload.pop("graph_updates", None)

        raw_messages = result.get("messages")
        messages = raw_messages if isinstance(raw_messages, list) else []
        bounded: list[str] = []
        for raw_message in messages[:32]:
            if not isinstance(raw_message, str):
                continue
            message = raw_message.strip()
            if not message:
                continue
            bounded.append(message[:16_000])
            payload["messages"] = bounded
            encoded = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if len(encoded.encode("utf-8")) > result_limit:
                bounded.pop()
                break
        payload["messages"] = bounded
        return json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    def agent_task_patch_output(self, operation_id: str) -> str | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT patch_json FROM graph_run_outputs WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
        return str(row["patch_json"]) if row else None

    def record_agent_task_patch_output(self, operation_id: str, patch_json: str) -> None:
        if len(patch_json.encode("utf-8")) > 2_000_000:
            raise ValueError("direct patch output exceeds the 2 MB recovery limit")
        with self.connection() as connection:
            connection.execute(
                """
                INSERT INTO graph_run_outputs (operation_id, created_at, patch_json)
                VALUES (?, ?, ?)
                ON CONFLICT(operation_id) DO UPDATE SET
                    created_at = excluded.created_at,
                    patch_json = excluded.patch_json
                """,
                (operation_id, self.now(), patch_json),
            )

    def agent_task_estimate(
        self,
        project_id: str,
        kind: AgentTaskKind,
        request: dict[str, object],
    ) -> tuple[float, int]:
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT request_json, started_at, finished_at
                FROM graph_runs
                WHERE project_id = ? AND kind = ? AND status = 'succeeded'
                    AND started_at IS NOT NULL AND finished_at IS NOT NULL
                ORDER BY finished_at DESC
                LIMIT ?
                """,
                (project_id, kind, AGENT_TASK_ESTIMATE_HISTORY_LIMIT),
            ).fetchall()
        durations: list[float] = []
        for row in rows:
            saved_request = json.loads(row["request_json"])
            if saved_request.get("provider") != request.get("provider"):
                continue
            if (saved_request.get("model") or "") != (request.get("model") or ""):
                continue
            try:
                started = datetime.fromisoformat(row["started_at"])
                finished = datetime.fromisoformat(row["finished_at"])
            except (TypeError, ValueError):
                continue
            duration = (finished - started).total_seconds()
            if duration > 0:
                durations.append(duration)
            if len(durations) == AGENT_TASK_ESTIMATE_SAMPLE_LIMIT:
                break
        if durations:
            return max(1.0, float(median(durations))), len(durations)
        return 300.0, 0

    @staticmethod
    def _transition_agent_task(
        connection: sqlite3.Connection,
        operation_id: str,
        target_status: AgentTaskStatus,
        *,
        assignments: str = "",
        parameters: tuple[object, ...] = (),
    ) -> _AgentTaskTransitionResult:
        """Apply one guarded status transition and report its database outcome.

        The immediate transaction fences the status observation and guarded
        update together. Callers keep the same connection for every event,
        receipt, notice, and cleanup belonging to the result.
        """

        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT status FROM graph_runs WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        if row is None:
            return _AgentTaskTransitionResult("missing")
        observed_status: AgentTaskStatus = row["status"]
        allowed_statuses = tuple(sorted(AGENT_TASK_TRANSITIONS[target_status]))
        if observed_status not in AGENT_TASK_TRANSITIONS[target_status]:
            return _AgentTaskTransitionResult("refused", observed_status)

        status_placeholders = ", ".join("?" for _ in allowed_statuses)
        set_clause = "status = ?"
        if assignments:
            set_clause = f"{set_clause}, {assignments}"
        changed = connection.execute(
            f"""
            UPDATE graph_runs
            SET {set_clause}
            WHERE operation_id = ? AND status IN ({status_placeholders})
            """,
            (target_status, *parameters, operation_id, *allowed_statuses),
        ).rowcount
        if changed != 1:
            return _AgentTaskTransitionResult("refused", observed_status)
        if target_status in {"succeeded", "failed", "interrupted", "paused"}:
            settle_evidence_flag_address(connection, operation_id, target_status)
        return _AgentTaskTransitionResult("applied", observed_status)

    @staticmethod
    def _agent_task_refusal_message(operation: str, status: AgentTaskStatus) -> str:
        labels = {
            "start": "Start",
            "pause": "Pause",
            "complete": "Completion",
            "fail": "Failure",
            "interrupt": "Interruption",
        }
        return f"{labels[operation]} refused: this task already {status}."

    @staticmethod
    def _agent_task_status(
        connection: sqlite3.Connection,
        operation_id: str,
    ) -> AgentTaskStatus | None:
        row = connection.execute(
            "SELECT status FROM graph_runs WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        return row["status"] if row is not None else None

    @staticmethod
    def _require_agent_task_transition(
        operation_id: str,
        transition: _AgentTaskTransitionResult,
    ) -> None:
        if transition.outcome == "missing":
            raise KeyError(operation_id)

    def mark_agent_task_running(self, operation_id: str) -> bool:
        """Atomically claim a queued task and report whether dispatch may proceed."""

        now = self.now()
        with self.connection() as connection:
            transition = self._transition_agent_task(
                connection,
                operation_id,
                "running",
                assignments=(
                    "started_at = ?, updated_at = ?, last_activity_at = ?, "
                    "phase = 'preparing', status_message = 'Preparing agent task.', "
                    # A requeued operation starts its live status afresh.
                    "agent_status_json = NULL"
                ),
                parameters=(now, now, now),
            )
            self._require_agent_task_transition(operation_id, transition)
            if transition.outcome == "applied":
                self._insert_agent_task_event(
                    connection,
                    operation_id,
                    "Preparing agent task.",
                    level="info",
                    created_at=now,
                )
            else:
                assert transition.observed_status is not None
                self._insert_agent_task_event(
                    connection,
                    operation_id,
                    self._agent_task_refusal_message("start", transition.observed_status),
                    level="warning",
                    created_at=now,
                )
        return transition.outcome == "applied"

    def update_agent_task_message(
        self,
        operation_id: str,
        message: str,
        *,
        phase: str | None = None,
        event: bool = False,
    ) -> None:
        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            status = self._agent_task_status(connection, operation_id)
            if status is None:
                raise KeyError(operation_id)
            changed = connection.execute(
                """
                UPDATE graph_runs
                SET status_message = ?, updated_at = ?, last_activity_at = ?,
                    phase = COALESCE(?, phase)
                WHERE operation_id = ? AND status IN ('running', 'pausing')
                """,
                (message, now, now, phase, operation_id),
            ).rowcount
            if changed == 1 and event:
                self._insert_agent_task_event(
                    connection,
                    operation_id,
                    message,
                    level="info",
                    created_at=now,
                )

    def update_agent_task_status(self, operation_id: str, status: AgentStatus) -> None:
        """Replace the live status snapshot of a running task; display only (4b)."""

        with self.connection() as connection:
            connection.execute(
                "UPDATE graph_runs SET agent_status_json = ? "
                "WHERE operation_id = ? AND status IN ('running', 'pausing')",
                (status.model_dump_json(), operation_id),
            )

    def checkpoint_agent_task(
        self,
        operation_id: str,
        *,
        native_session_id: str | None = None,
        stage_machine_id: str | None = None,
        stage_root: str | None = None,
    ) -> None:
        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM graph_runs WHERE operation_id = ?", (operation_id,)
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            record = self._agent_task_record(row)
            if (
                native_session_id is not None
                and record.native_session_id is None
                and record.request.get("fork_session_id")
            ):
                # The provider has read the source session by the time it names the
                # fork, so a source turn admitted after this check is never inherited.
                refusal = cast("AppStore", self)._carried_chat_fork_refusal(
                    connection, record.project_id, record.request
                )
                if refusal is not None:
                    raise ChatForkRefused(refusal)
            self._require_session_launch_available(
                connection,
                record.model_copy(
                    update={
                        "native_session_id": native_session_id or record.native_session_id,
                        "stage_machine_id": stage_machine_id or record.stage_machine_id,
                        "stage_root": stage_root or record.stage_root,
                    }
                ),
            )
            updated = connection.execute(
                """
                UPDATE graph_runs
                SET native_session_id = COALESCE(?, native_session_id),
                    stage_machine_id = COALESCE(?, stage_machine_id),
                    stage_root = COALESCE(?, stage_root),
                    updated_at = ?, last_activity_at = ?
                WHERE operation_id = ?
                  AND (
                      ? IS NULL
                      OR native_session_id IS NULL
                      OR native_session_id = ?
                  )
                """,
                (
                    native_session_id,
                    stage_machine_id,
                    stage_root,
                    now,
                    now,
                    operation_id,
                    native_session_id,
                    native_session_id,
                ),
            ).rowcount
            if updated == 1:
                self._bind_agent_session(connection, operation_id)
                return
            existing = connection.execute(
                "SELECT native_session_id FROM graph_runs WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if existing is None:
                raise KeyError(operation_id)
            raise ValueError("Agent task native session conflicts with its saved RCP checkpoint.")

    def checkpoint_agent_task_runtime(
        self,
        operation_id: str,
        *,
        provider: str,
        runtime_id: str,
    ) -> None:
        """Record the runtime selected immediately before provider prompt delivery."""

        require_runtime_id(provider, runtime_id)
        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT request_json FROM graph_runs WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            request = json.loads(row["request_json"])
            if not isinstance(request, dict) or request.get("provider") != provider:
                raise ValueError("Agent task runtime does not match its admitted provider.")
            receipts = connection.execute(
                """
                SELECT payload_json FROM graph_run_receipts
                WHERE operation_id = ? AND category = 'provider_runtime_selected'
                ORDER BY receipt_id ASC
                """,
                (operation_id,),
            ).fetchall()
            if receipts:
                if len(receipts) != 1:
                    raise ValueError("Agent task has multiple provider runtime receipts.")
                payload = json.loads(receipts[0]["payload_json"])
                if isinstance(payload, dict) and payload.get("runtime_id") == runtime_id:
                    return
                raise ValueError("Agent task changed runtime after provider prompt delivery.")
            connection.execute(
                """
                UPDATE graph_runs
                SET runtime_id = ?, updated_at = ?, last_activity_at = ?
                WHERE operation_id = ?
                """,
                (runtime_id, now, now, operation_id),
            )
            self._insert_agent_task_receipt(
                connection,
                operation_id,
                "provider_runtime_selected",
                self._bounded_receipt_payload({"provider": provider, "runtime_id": runtime_id}),
                tier="summary",
                created_at=now,
            )

    def bind_agent_task_write_scope(
        self,
        operation_id: str,
        *,
        project_id: str,
        stage_machine_id: str,
        stage_root: str,
        fingerprint: str,
    ) -> None:
        """Record the filesystem scope this launch runs with, before the provider starts.

        A launch hands the provider exactly the scope it built, so the record
        describes this attempt; it is never compared with another turn's.
        """

        if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise ValueError("agent task write-scope fingerprint must be lowercase SHA-256")
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT project_id, COALESCE(stage_machine_id, '') AS stage_machine_id, stage_root
                FROM graph_runs WHERE operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            if row["project_id"] != project_id:
                raise ValueError("agent task write scope belongs to a different project")
            if (
                row["stage_machine_id"] != (stage_machine_id or "")
                or row["stage_root"] != stage_root
            ):
                raise ValueError("agent task write scope does not match its saved execution stage")
            connection.execute(
                "UPDATE graph_runs SET write_scope_fingerprint = ?, updated_at = ? "
                "WHERE operation_id = ?",
                (fingerprint, self.now(), operation_id),
            )

    def agent_task_has_receipt(self, operation_id: str, category: str) -> bool:
        """Whether this task recorded one receipt of the given category."""

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM graph_run_receipts
                WHERE operation_id = ? AND category = ? LIMIT 1
                """,
                (operation_id, category),
            ).fetchone()
        return row is not None

    def owed_transport_retry_operation_ids(self) -> list[str]:
        """Turns whose reattempt was armed but never fired.

        The receipt that promises one is durable and the wait that keeps it is
        not, so a process that stops mid-wait leaves turns owed a reattempt that
        would never come. A turn something else already continued is not owed
        one.
        """

        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT run.operation_id FROM graph_runs AS run
                WHERE run.status = 'failed'
                  AND run.failure_kind = 'transport_lost'
                  AND EXISTS (
                      SELECT 1 FROM graph_run_receipts AS receipt
                      WHERE receipt.operation_id = run.operation_id
                        AND receipt.category = 'transport_auto_retry'
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM graph_runs AS child
                      WHERE child.parent_operation_id = run.operation_id
                  )
                ORDER BY run.created_at, run.operation_id
                """
            ).fetchall()
        return [str(row["operation_id"]) for row in rows]

    def agent_task_has_continuation(self, operation_id: str) -> bool:
        """Whether some later task already continues this one.

        A retry, a recovery and a correction all record themselves as a child of
        the task they follow, so this answers "has anything already taken this
        turn over" without knowing which of them did.
        """

        with self.connection() as connection:
            row = connection.execute(
                "SELECT 1 FROM graph_runs WHERE parent_operation_id = ? LIMIT 1",
                (operation_id,),
            ).fetchone()
        return row is not None

    def agent_task_continuation(self, operation_id: str) -> AgentTaskRecord | None:
        """The first attempt that took this task over, as `agent_task_has_continuation` reads it."""

        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM graph_runs WHERE parent_operation_id = ? "
                "ORDER BY created_at ASC, rowid ASC LIMIT 1",
                (operation_id,),
            ).fetchone()
        return None if row is None else self._agent_task_record(row)

    def agent_task_provider_exit(self, operation_id: str) -> ProviderExit | None:
        """How this task's last provider process ended, if it reported.

        Failure classification needs more than the code: a revoked login and a
        dropped link can both end a turn, and a provider that reached its own
        terminal event or reported its own error exits through ssh the same way
        a lost link does. Only the code and what the provider managed to say
        together name what happened.
        """

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT payload_json FROM graph_run_receipts
                WHERE operation_id = ? AND category = 'provider_exit'
                ORDER BY receipt_id DESC LIMIT 1
                """,
                (operation_id,),
            ).fetchone()
        if row is None:
            return None
        payload: object = None
        with suppress(ValueError, TypeError):
            payload = json.loads(row["payload_json"])
        if not isinstance(payload, dict):
            return None
        code = payload.get("return_code")
        counts = payload.get("event_counts")
        errors = counts.get("error") if isinstance(counts, dict) else None
        return ProviderExit(
            return_code=code if isinstance(code, int) and not isinstance(code, bool) else None,
            spoke_for_itself=(
                payload.get("explicit_terminal_event") is True
                or (isinstance(errors, int) and not isinstance(errors, bool) and errors > 0)
            ),
        )

    def clear_agent_task_stage(self, operation_id: str) -> None:
        now = self.now()
        with self.connection() as connection:
            connection.execute(
                """
                UPDATE graph_runs
                SET stage_machine_id = NULL, stage_root = NULL, updated_at = ?
                WHERE operation_id = ?
                """,
                (now, operation_id),
            )

    def run_stage_lifecycles(
        self,
        *,
        as_of: datetime | None = None,
    ) -> tuple[RunStageLifecycleRecord, ...]:
        """Project every durable owner onto its exact run-stage lifecycle."""

        aggregates: dict[tuple[str, str], _RunStageLifecycleAggregate] = {}

        def add(
            *,
            stage_machine_id: object,
            stage_root: object,
            owner_ref: str,
            must_exist: bool,
            protect_from_cleanup: bool,
        ) -> None:
            if not isinstance(stage_root, str) or not stage_root:
                return
            machine_id = stage_machine_id if isinstance(stage_machine_id, str) else ""
            aggregate = aggregates.setdefault(
                (machine_id, stage_root),
                _RunStageLifecycleAggregate(owner_refs=set()),
            )
            aggregate.owner_refs.add(owner_ref)
            aggregate.must_exist = aggregate.must_exist or must_exist
            aggregate.protect_from_cleanup = aggregate.protect_from_cleanup or protect_from_cleanup

        with self.connection() as connection:
            remote_pass_rows = connection.execute(
                """
                SELECT started.operation_id,
                       json_extract(started.payload_json, '$.stage_machine_id') AS stage_machine_id,
                       json_extract(started.payload_json, '$.stage_root') AS stage_root
                FROM graph_run_receipts AS started
                WHERE started.category = 'remote_provider_started'
                  AND NOT EXISTS (
                      SELECT 1 FROM graph_run_receipts AS stopped
                      WHERE stopped.category = 'remote_provider_stopped'
                        AND stopped.operation_id = started.operation_id
                        AND json_extract(stopped.payload_json, '$.pid_file') =
                            json_extract(started.payload_json, '$.pid_file')
                  )
                """
            ).fetchall()
            task_rows = connection.execute(
                """
                SELECT run.operation_id, COALESCE(run.stage_machine_id, '') AS stage_machine_id,
                       run.stage_root,
                       (
                         run.status IN ('queued', 'running', 'pausing')
                         OR episode.status IN ('queued', 'running', 'stopping', 'wrapping_up')
                       ) AS live
                FROM graph_runs AS run
                LEFT JOIN episodes AS episode ON episode.episode_id = run.episode_id
                WHERE run.stage_root IS NOT NULL AND run.stage_root != ''
                """
            ).fetchall()
            episode_rows = connection.execute(
                """
                SELECT state.episode_id, COALESCE(state.stage_machine_id, '') AS stage_machine_id,
                       state.stage_root,
                       episode.status IN ('queued', 'running', 'stopping', 'wrapping_up') AS live
                FROM experiment_episode_state AS state
                JOIN episodes AS episode ON episode.episode_id = state.episode_id
                WHERE state.stage_root IS NOT NULL AND state.stage_root != ''
                """
            ).fetchall()
            wrapup_rows = connection.execute(
                """
                SELECT wrapup.episode_id, COALESCE(wrapup.stage_machine_id, '') AS stage_machine_id,
                       wrapup.stage_root,
                       wrapup.state IN ('pending', 'running') AS live
                FROM episode_wrapups AS wrapup
                WHERE wrapup.stage_root IS NOT NULL AND wrapup.stage_root != ''
                """
            ).fetchall()
            chat_rows = connection.execute(
                """
                SELECT context.native_session_id,
                       COALESCE(run.stage_machine_id, '') AS stage_machine_id, run.stage_root
                FROM chat_session_contexts AS context
                JOIN graph_runs AS run
                  ON run.operation_id = context.committed_operation_id
                WHERE run.stage_root IS NOT NULL AND run.stage_root != ''
                """
            ).fetchall()
            artifact_revision_rows = connection.execute(
                """
                SELECT candidate.candidate_id, candidate.source_artifact_id,
                       candidate.artifact_scope_id, candidate.source_name,
                       candidate.stage_machine_id, candidate.stage_root, candidate.status,
                       COALESCE(source.stage_machine_id, '') AS source_stage_machine_id,
                       source.stage_root AS source_stage_root,
                       NOT EXISTS (
                           SELECT 1
                           FROM json_each(source.result_json, '$.artifacts') AS artifact
                           WHERE json_extract(artifact.value, '$.artifact_id') =
                                 candidate.source_artifact_id
                             AND (json_extract(artifact.value, '$.kept_at') IS NOT NULL
                             OR json_extract(artifact.value, '$.kept_filename') IS NOT NULL)
                       ) AS source_stage_required
                FROM artifact_revision_candidates AS candidate
                JOIN graph_runs AS source
                  ON source.operation_id = candidate.source_operation_id
                WHERE candidate.stage_root != '' OR source.stage_root != ''
                """
            ).fetchall()

        for row in remote_pass_rows:
            add(
                stage_machine_id=row["stage_machine_id"],
                stage_root=row["stage_root"],
                owner_ref=f"remote_provider:{row['operation_id']}",
                must_exist=True,
                protect_from_cleanup=True,
            )
        for row in task_rows:
            live = bool(row["live"])
            add(
                stage_machine_id=row["stage_machine_id"],
                stage_root=row["stage_root"],
                owner_ref=f"graph_runs:{row['operation_id']}",
                must_exist=live,
                protect_from_cleanup=live,
            )
        for row in episode_rows:
            live = bool(row["live"])
            add(
                stage_machine_id=row["stage_machine_id"],
                stage_root=row["stage_root"],
                owner_ref=f"experiment_episode_state:{row['episode_id']}",
                must_exist=live,
                protect_from_cleanup=live,
            )
        for row in wrapup_rows:
            live = bool(row["live"])
            add(
                stage_machine_id=row["stage_machine_id"],
                stage_root=row["stage_root"],
                owner_ref=f"episode_wrapups:{row['episode_id']}",
                must_exist=live,
                protect_from_cleanup=live,
            )
        for row in chat_rows:
            add(
                stage_machine_id=row["stage_machine_id"],
                stage_root=row["stage_root"],
                owner_ref=f"chat_session_contexts:{row['native_session_id']}",
                must_exist=False,
                protect_from_cleanup=True,
            )
        legacy_imports = self.legacy_artifact_import_ids()
        for row in artifact_revision_rows:
            unresolved = (
                scoped_artifact_id(row["artifact_scope_id"], row["source_name"]) in legacy_imports
            )
            add(
                stage_machine_id=row["stage_machine_id"],
                stage_root=row["stage_root"],
                owner_ref=f"artifact_import_candidates:{row['candidate_id']}",
                must_exist=unresolved,
                protect_from_cleanup=unresolved,
            )
            source_required = row["source_artifact_id"] in legacy_imports and bool(
                row["source_stage_required"]
            )
            add(
                stage_machine_id=row["source_stage_machine_id"],
                stage_root=row["source_stage_root"],
                owner_ref=f"artifact_import_sources:{row['candidate_id']}",
                must_exist=source_required,
                protect_from_cleanup=source_required,
            )

        return tuple(
            RunStageLifecycleRecord(
                stage_machine_id=machine_id,
                stage_root=root,
                owner_refs=tuple(sorted(aggregate.owner_refs)),
                must_exist=aggregate.must_exist,
                protect_from_cleanup=aggregate.protect_from_cleanup,
            )
            for (machine_id, root), aggregate in sorted(aggregates.items())
        )

    def record_agent_task_hidden_read(self, operation_id: str, fingerprint: str) -> None:
        """Name the hidden-read folder this launch staged, so the sweep keeps it while live."""

        with self.connection() as connection:
            connection.execute(
                "UPDATE graph_runs SET hidden_read_fingerprint = ? WHERE operation_id = ?",
                (fingerprint, operation_id),
            )

    def protected_hidden_read_fingerprints(self) -> tuple[str, ...]:
        """Hidden-read folders a queued, running, pausing or paused launch still runs under."""

        with self.connection() as connection:
            rows = connection.execute(
                "SELECT DISTINCT hidden_read_fingerprint FROM graph_runs "
                "WHERE hidden_read_fingerprint IS NOT NULL "
                "AND status IN ('queued', 'running', 'pausing', 'paused') "
                "ORDER BY hidden_read_fingerprint"
            ).fetchall()
        return tuple(row[0] for row in rows)

    def protected_run_stage_roots(self, stage_machine_id: str) -> tuple[str, ...]:
        """Return exact stages whose durable lifecycle still depends on them."""

        if not isinstance(stage_machine_id, str):
            raise ValueError("run-stage protection requires one execution machine")
        return tuple(
            record.stage_root
            for record in self.run_stage_lifecycles()
            if record.stage_machine_id == stage_machine_id and record.protect_from_cleanup
        )

    def request_agent_task_pause(
        self,
        operation_id: str,
        *,
        requested_by: Literal["human", "shutdown", "member_removal", "project_deletion"] = "human",
    ) -> AgentTaskRecord:
        now = self.now()
        with self.connection() as connection:
            transition = self._transition_agent_task(
                connection,
                operation_id,
                "pausing",
                assignments=(
                    "updated_at = ?, last_activity_at = ?, phase = 'pausing', "
                    "status_message = 'Pausing at the current checkpoint.'"
                ),
                parameters=(now, now),
            )
            if requested_by == "human":
                episode = connection.execute(
                    """
                    SELECT episode.stop_requested_at, episode.ending
                    FROM graph_runs AS run
                    JOIN episodes AS episode ON episode.episode_id = run.episode_id
                    WHERE run.operation_id = ?
                    """,
                    (operation_id,),
                ).fetchone()
                if episode is not None and (
                    episode["stop_requested_at"] is not None or episode["ending"] is not None
                ):
                    raise ValueError(
                        "This task's parent episode is stopping or ended and cannot be paused."
                    )
            self._require_agent_task_transition(operation_id, transition)
            if transition.outcome == "refused":
                raise ValueError("Only a queued or running operation can be paused.")
            self._insert_agent_task_event(
                connection,
                operation_id,
                {
                    "human": "Pause requested by the human.",
                    "shutdown": "Paused for RCP shutdown or reload.",
                    "member_removal": (
                        "Pause requested because the authorizing member is being removed."
                    ),
                    "project_deletion": "Stopped because the project is being deleted.",
                }[requested_by],
                level="info",
                created_at=now,
            )
        record = self.agent_task(operation_id)
        assert record is not None
        return record

    def pause_agent_task(
        self,
        operation_id: str,
        *,
        detail: str | None = None,
        result: dict[str, object] | None = None,
    ) -> None:
        now = self.now()
        detail = (
            detail or "Paused. Resume from the saved agent session, or retry from the beginning."
        )
        result_json = self._bounded_result_json(result) if result is not None else None
        with self.connection() as connection:
            transition = self._transition_agent_task(
                connection,
                operation_id,
                "paused",
                assignments=(
                    "updated_at = ?, finished_at = ?, last_activity_at = ?, "
                    "phase = 'paused', status_message = ?, error = NULL, "
                    "result_json = COALESCE(?, result_json)"
                ),
                parameters=(now, now, now, detail, result_json),
            )
            self._require_agent_task_transition(operation_id, transition)
            if transition.outcome == "refused":
                assert transition.observed_status is not None
                self._insert_agent_task_event(
                    connection,
                    operation_id,
                    self._agent_task_refusal_message("pause", transition.observed_status),
                    level="warning",
                    created_at=now,
                )
            else:
                self._insert_agent_task_event(
                    connection,
                    operation_id,
                    detail,
                    level="warning",
                    created_at=now,
                )
                self._insert_agent_task_receipt(
                    connection,
                    operation_id,
                    "operation_paused",
                    self._bounded_receipt_payload({"status": "paused"}),
                    tier="summary",
                    created_at=now,
                )
                self._insert_auto_research_task_lifecycle_notice(
                    connection,
                    operation_id=operation_id,
                    status="paused",
                    created_at=now,
                    diagnostic=detail,
                )

    def reconcile_agentless_merge_task(
        self,
        operation_id: str,
        receipt: BranchMergeReceipt,
    ) -> None:
        """Repair a task verdict only from its caller-verified canonical merge receipt."""
        if receipt.provenance.merge_task_id != operation_id:
            raise ValueError("episode_merge_receipt_mismatch")
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM graph_runs WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            task = self._agent_task_record(row)
            state_row = connection.execute(
                "SELECT state_json FROM episode_isolation_states WHERE project_id = ? AND owner_episode_id = ?",
                (task.project_id, task.episode_id),
            ).fetchone()
            state = EpisodeIsolationState.model_validate_json(state_row[0]) if state_row else None
            attempt = state.merge_attempt if state else None
            from rcp.runs.branch_merge_request import MergeBinding

            raw_binding = task.request.get("merge_binding")
            binding = MergeBinding.model_validate(raw_binding) if raw_binding is not None else None
            if (
                task.kind != "branch_merge"
                or task.authorized_by != receipt.authorized_by
                or (
                    binding is not None
                    and (
                        binding.source_head != receipt.provenance.branch_head
                        or binding.destination != receipt.result_main_head.target
                    )
                )
                or (
                    binding is None
                    and (
                        task.episode_id != receipt.provenance.episode_id
                        or attempt is None
                        or attempt.attempt_id != operation_id
                        or attempt.graph_task_id is not None
                    )
                )
            ):
                raise ValueError("episode_merge_receipt_mismatch")
            if task.status == "succeeded":
                return
            now = self.now()
            revision = receipt.result_main_head.revision if receipt.outcome == "committed" else None
            connection.execute(
                "UPDATE graph_runs SET status = 'succeeded', updated_at = ?, finished_at = ?, "
                "status_message = 'Agentless merge completed.', error = NULL, applied_revision = ?, "
                "result_json = ?, phase = 'complete', last_activity_at = ? WHERE operation_id = ?",
                (
                    now,
                    now,
                    revision,
                    self._bounded_result_json(
                        {"agentless": binding is None or not binding.requires_agent}
                    ),
                    now,
                    operation_id,
                ),
            )
            self._insert_agent_task_receipt(
                connection,
                operation_id,
                "operation_completed",
                self._bounded_receipt_payload(
                    {"status": "succeeded", "applied_revision": revision}
                ),
                tier="summary",
                created_at=now,
            )

    def complete_agent_task(
        self,
        operation_id: str,
        *,
        applied_revision: int | None,
        result: dict[str, object],
        remote_pid_file: str | None = None,
        native_cut_point: str | None = None,
    ) -> None:
        now = self.now()
        result_json = self._bounded_result_json(result)
        graph_update = result.get("graph_update")
        if not isinstance(graph_update, dict):
            graph_updates = result.get("graph_updates")
            if isinstance(graph_updates, list):
                graph_update = next(
                    (item for item in reversed(graph_updates) if isinstance(item, dict)),
                    None,
                )
        graph_status = graph_update.get("status") if isinstance(graph_update, dict) else None
        graph_unavailable = graph_status == "unavailable"
        # Invariant 9: both keep the retained Patch text, a rejection for repair and an
        # unavailable Apply for Apply again.
        graph_rejected = graph_status == "rejected" or graph_unavailable
        status_message = _completed_graph_status_message(graph_update)
        message = (
            f"Project graph updated to revision {applied_revision}."
            if applied_revision is not None
            else "Operational work completed; its graph update could not reach canonical state."
            if graph_unavailable
            else "Operational work completed, but its graph update was rejected."
            if graph_rejected
            else "Turn completed."
        )
        payload: dict[str, object] = {"status": "succeeded"}
        if applied_revision is not None:
            payload["applied_revision"] = applied_revision
        if isinstance(graph_update, dict):
            payload["graph_update_status"] = str(graph_update.get("status") or "none")
        with self.connection() as connection:
            transition = self._transition_agent_task(
                connection,
                operation_id,
                "succeeded",
                assignments=(
                    "updated_at = ?, finished_at = ?, status_message = ?, error = NULL, "
                    "applied_revision = ?, result_json = ?, phase = 'complete', "
                    "last_activity_at = ?, native_cut_point = ?"
                ),
                parameters=(
                    now,
                    now,
                    status_message,
                    applied_revision,
                    result_json,
                    now,
                    native_cut_point,
                ),
            )
            self._require_agent_task_transition(operation_id, transition)
            if transition.outcome == "refused":
                assert transition.observed_status is not None
                self._insert_agent_task_event(
                    connection,
                    operation_id,
                    self._agent_task_refusal_message("complete", transition.observed_status),
                    level="warning",
                    created_at=now,
                )
            else:
                if remote_pid_file is not None:
                    self._finish_remote_provider_pass(connection, operation_id, remote_pid_file)
                if not graph_rejected:
                    connection.execute(
                        "DELETE FROM graph_run_outputs WHERE operation_id = ?",
                        (operation_id,),
                    )
                self._insert_agent_task_event(
                    connection,
                    operation_id,
                    message,
                    level="info",
                    created_at=now,
                )
                self._insert_agent_task_receipt(
                    connection,
                    operation_id,
                    "operation_completed",
                    self._bounded_receipt_payload(payload),
                    tier="summary",
                    created_at=now,
                )
                self._insert_auto_research_task_lifecycle_notice(
                    connection,
                    operation_id=operation_id,
                    status="succeeded",
                    created_at=now,
                )

    def fail_agent_task(
        self,
        operation_id: str,
        error: str,
        *,
        status: Literal["failed", "interrupted"] = "failed",
        result: dict[str, object] | None = None,
        failure_kind: AgentFailureKind | None = None,
        remote_pid_file: str | None = None,
    ) -> None:
        """Record a failure, keeping any output the task produced before it.

        A chat turn that answered and then had its graph change rejected has
        already earned its reply; failing must not throw that away.

        `failure_kind` is what recovery reads to decide whether another attempt
        is worth making, so the projection can offer the right next step instead
        of offering Retry for a login no retry will fix.
        """
        now = self.now()
        detail = " ".join(error.split())[:2000] or "The background agent task failed."
        result_json = self._bounded_result_json(result) if result is not None else None
        with self.connection() as connection:
            transition = self._transition_agent_task(
                connection,
                operation_id,
                status,
                assignments=(
                    "updated_at = ?, finished_at = ?, status_message = ?, error = ?, "
                    "phase = ?, last_activity_at = ?, result_json = COALESCE(?, result_json), "
                    "failure_kind = ?"
                ),
                parameters=(now, now, detail, detail, status, now, result_json, failure_kind),
            )
            self._require_agent_task_transition(operation_id, transition)
            if transition.outcome == "refused":
                assert transition.observed_status is not None
                self._insert_agent_task_event(
                    connection,
                    operation_id,
                    self._agent_task_refusal_message(
                        "interrupt" if status == "interrupted" else "fail",
                        transition.observed_status,
                    ),
                    level="warning",
                    created_at=now,
                )
            else:
                if remote_pid_file is not None:
                    self._finish_remote_provider_pass(connection, operation_id, remote_pid_file)
                self._insert_agent_task_event(
                    connection,
                    operation_id,
                    detail,
                    level="error",
                    created_at=now,
                )
                self._insert_agent_task_receipt(
                    connection,
                    operation_id,
                    "operation_failed",
                    self._bounded_receipt_payload({"status": status, "error_length": len(detail)}),
                    tier="summary",
                    created_at=now,
                )
                self._insert_auto_research_task_lifecycle_notice(
                    connection,
                    operation_id=operation_id,
                    status=status,
                    created_at=now,
                    diagnostic=detail,
                )
                append_task_failed(
                    connection, operation_id, now, previous_status=transition.observed_status
                )

    def agent_task_dispatch_was_proven_not_started(self, operation_id: str) -> bool:
        """Return whether a queued task has durable proof no worker thread began."""

        try:
            admission_intent = self.agent_task_admission_intent(operation_id)
        except ValueError:
            return False
        if admission_intent is None:
            return False
        has_new_admission = "parent_operation_id" in admission_intent
        with self.connection() as connection:
            task = connection.execute(
                "SELECT status FROM graph_runs WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if task is None or task["status"] != "queued":
                return False
            latest_attempt = connection.execute(
                """
                SELECT receipt_id, payload_json FROM graph_run_receipts
                WHERE operation_id = ? AND category = 'operation_dispatch_attempt'
                ORDER BY receipt_id DESC LIMIT 1
                """,
                (operation_id,),
            ).fetchone()
            latest_outcome = connection.execute(
                """
                SELECT receipt_id, category, payload_json FROM graph_run_receipts
                WHERE operation_id = ? AND category IN (
                    'operation_dispatch_failed_before_start',
                    'operation_dispatch_started'
                )
                ORDER BY receipt_id DESC LIMIT 1
                """,
                (operation_id,),
            ).fetchone()
            latest_reset = connection.execute(
                """
                SELECT receipt_id FROM graph_run_receipts
                WHERE operation_id = ? AND category = 'operation_dispatch_reset'
                ORDER BY receipt_id DESC LIMIT 1
                """,
                (operation_id,),
            ).fetchone()
        if latest_reset is not None and (
            (latest_attempt is None or latest_reset["receipt_id"] > latest_attempt["receipt_id"])
            and (
                latest_outcome is None or latest_reset["receipt_id"] > latest_outcome["receipt_id"]
            )
        ):
            # A concrete owner may atomically requeue a task whose previous
            # worker was interrupted. The reset receipt is the new dispatch
            # fence: all attempts before it belong to the completed prior
            # process and cannot make this queued restart ambiguous.
            return True
        if latest_attempt is None:
            # New admission is atomically written before dispatch and its
            # permanent receipt means absence of an attempt is positive proof.
            # Legacy operation_created receipts predate that retention guarantee,
            # so a missing attempt is ambiguous and cannot authorize retry.
            if latest_outcome is not None:
                return False
            return has_new_admission
        attempt_id = self._dispatch_attempt_id(latest_attempt["payload_json"])
        if attempt_id is None or latest_outcome is None:
            return False
        outcome_id = self._dispatch_attempt_id(latest_outcome["payload_json"])
        if outcome_id is None:
            return False
        return (
            latest_outcome["category"] == "operation_dispatch_failed_before_start"
            and outcome_id == attempt_id
        )

    @staticmethod
    def _dispatch_attempt_id(payload_json: str) -> str | None:
        """Read a dispatch receipt ID without treating malformed JSON as proof."""

        try:
            payload = json.loads(payload_json)
        except (TypeError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        dispatch_attempt_id = payload.get("dispatch_attempt_id")
        if not isinstance(dispatch_attempt_id, str) or not dispatch_attempt_id.strip():
            return None
        return dispatch_attempt_id

    def operation_ids_awaiting_remote_result(self) -> list[str]:
        """Tasks nobody is watching, whose remote pass is still outstanding.

        Narrower than what the restart sweep preserves, and deliberately so. That
        set includes a turn a live worker is streaming right now: its pass is
        unresolved because it has not finished, not because it was abandoned. A
        reconciler let loose on those would race the worker to finalize the same
        task the moment a provider stopped before its consumer wrote the stop
        down. The durable phase is what says no one is watching.
        """

        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT operation_id FROM graph_runs
                WHERE phase = 'awaiting_remote_result'
                  AND status IN ('queued', 'running', 'pausing')
                ORDER BY operation_id
                """
            ).fetchall()
        outstanding = self._supervised_remote_pass_operation_ids()
        return [str(row["operation_id"]) for row in rows if str(row["operation_id"]) in outstanding]

    def claim_recorded_finalization(self, operation_id: str) -> bool:
        """Take sole ownership of finalizing this task, or report someone else has.

        A pass receipt describes a remote process. It does not say who may settle
        the task, and two settlers would apply one turn twice. This moves the
        durable phase in a single statement, so exactly one caller sees it move.
        """

        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            changed = connection.execute(
                """
                UPDATE graph_runs
                SET phase = 'finalizing_recorded_result', updated_at = ?
                WHERE operation_id = ? AND phase = 'awaiting_remote_result'
                """,
                (now, operation_id),
            ).rowcount
        return changed == 1

    def release_recorded_finalization(self, operation_id: str) -> None:
        """Hand the claim back when finalization did not settle the task.

        Only the claim's holder calls this, and settling may have moved the phase
        on (say, to applying) before an outage stopped it; any still-active
        task goes back to waiting.
        """

        now = self.now()
        with self.connection() as connection:
            connection.execute(
                """
                UPDATE graph_runs
                SET phase = 'awaiting_remote_result', updated_at = ?
                WHERE operation_id = ? AND status IN ('queued', 'running', 'pausing')
                """,
                (now, operation_id),
            )

    def _supervised_remote_pass_operation_ids(self) -> set[str]:
        """Tasks whose provider may still be working under a journal on its host.

        The two preserved sets mean opposite things and both have to survive a
        restart. One is work proven never to have started. This is work that may
        well have finished: the process watching it is the one that died, and its
        result is sitting on a host waiting to be read. Interrupting these would
        throw away exactly what this design exists to keep.
        """

        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT started.operation_id
                FROM graph_run_receipts AS started
                JOIN graph_runs AS run ON run.operation_id = started.operation_id
                WHERE started.category = 'remote_provider_started'
                  AND json_extract(started.payload_json, '$.supervised') = 1
                  AND run.status IN ('queued', 'running', 'pausing')
                  AND NOT EXISTS (
                      SELECT 1 FROM graph_run_receipts AS stopped
                      WHERE stopped.category = 'remote_provider_stopped'
                        AND stopped.operation_id = started.operation_id
                        AND json_extract(stopped.payload_json, '$.pid_file') =
                            json_extract(started.payload_json, '$.pid_file')
                  )
                """
            ).fetchall()
        return {str(row["operation_id"]) for row in rows}

    def interrupt_active_agent_tasks(
        self,
        *,
        preserve_operation_ids: set[str] | None = None,
    ) -> None:
        now = self.now()
        detail = (
            "RCP restarted before this operation finished. Resume from its saved session "
            "when available, or retry from the beginning."
        )
        preserved = sorted(
            {
                *(
                    operation_id
                    for operation_id in (preserve_operation_ids or set())
                    if self.agent_task_dispatch_was_proven_not_started(operation_id)
                ),
                *self._supervised_remote_pass_operation_ids(),
            }
        )
        preserve_clause = ""
        preserve_arguments: tuple[str, ...] = ()
        if preserved:
            placeholders = ",".join("?" for _ in preserved)
            preserve_clause = f" AND operation_id NOT IN ({placeholders})"
            preserve_arguments = tuple(preserved)
        waiting = sorted(self._supervised_remote_pass_operation_ids())
        active_statuses = tuple(sorted(AGENT_TASK_TRANSITIONS["interrupted"]))
        active_placeholders = ",".join("?" for _ in active_statuses)
        active_clause = f"status IN ({active_placeholders}){preserve_clause}"
        interrupted: list[str] = []
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if waiting:
                # These kept their status because their provider may still be
                # working. Say so, so nothing reads the spinner as a worker this
                # process is running: there is no local worker, only a host with
                # the answer on it.
                connection.execute(
                    f"""
                    UPDATE graph_runs
                    SET phase = 'awaiting_remote_result', status_message = ?, updated_at = ?
                    WHERE operation_id IN ({",".join("?" for _ in waiting)})
                    """,
                    (
                        "Waiting for the remote result of a turn RCP stopped watching.",
                        now,
                        *waiting,
                    ),
                )
            interrupted = [
                str(row["operation_id"])
                for row in connection.execute(
                    f"SELECT operation_id FROM graph_runs WHERE {active_clause}",
                    (*active_statuses, *preserve_arguments),
                ).fetchall()
            ]
            connection.execute(
                f"""
                UPDATE graph_runs
                SET status = 'interrupted', updated_at = ?, finished_at = ?,
                    status_message = ?, error = ?, phase = 'interrupted', last_activity_at = ?
                WHERE {active_clause}
                """,
                (
                    now,
                    now,
                    detail,
                    detail,
                    now,
                    *active_statuses,
                    *preserve_arguments,
                ),
            )
            for operation_id in interrupted:
                settle_evidence_flag_address(connection, operation_id, "interrupted")
                self._insert_auto_research_task_lifecycle_notice(
                    connection,
                    operation_id=operation_id,
                    status="interrupted",
                    created_at=now,
                    diagnostic=detail,
                )
                self._insert_agent_task_event(
                    connection,
                    operation_id,
                    detail,
                    level="warning",
                    created_at=now,
                )
                self._insert_agent_task_receipt(
                    connection,
                    operation_id,
                    "operation_interrupted",
                    self._bounded_receipt_payload(
                        {"status": "interrupted", "reason": "process_restart"}
                    ),
                    tier="summary",
                    created_at=now,
                )
            adopt_legacy_evidence_flag_requests(connection)
            settle_ended_evidence_flag_addresses(connection)

    def prune_operational_storage(self, *, now: datetime | None = None) -> dict[str, int]:
        """Age out bulky run payloads. `graph_runs` rows are never deleted, so
        resume ancestry stays walkable for the life of a project."""

        current = _retention_reference_time(now)
        inactive = """
            operation_id NOT IN (
                SELECT operation_id FROM graph_runs
                WHERE status IN ('queued', 'running', 'pausing')
            )
        """
        patch_cutoff = (current - timedelta(days=PATCH_OUTPUT_RETENTION_DAYS)).isoformat()
        trace_cutoff = (current - timedelta(days=RUN_TRACE_RETENTION_DAYS)).isoformat()
        with self.connection() as connection:
            outputs = connection.execute(
                f"DELETE FROM graph_run_outputs WHERE created_at < ? AND {inactive}",
                (patch_cutoff,),
            ).rowcount
            events = connection.execute(
                f"""
                DELETE FROM graph_run_events
                WHERE event_kind = 'message' AND created_at < ? AND {inactive}
                """,
                (trace_cutoff,),
            ).rowcount
            # Summary receipts carry the resume freshness proof (`operation_created`,
            # `chat_context_assembled`); only the bulky lower tiers age out.
            receipts = connection.execute(
                f"""
                DELETE FROM graph_run_receipts
                WHERE created_at < ? AND tier IN ('diagnostic', 'trace') AND {inactive}
                """,
                (trace_cutoff,),
            ).rowcount

            writing_cutoff = current - timedelta(days=WRITING_SESSION_RETENTION_DAYS)
            writing_rows = connection.execute(
                """
                SELECT native_session_id, project_id, last_resumed_at
                FROM writing_sessions
                ORDER BY project_id, last_resumed_at DESC
                """
            ).fetchall()
            delete_writing: list[str] = []
            writing_by_project: dict[str, list[sqlite3.Row]] = {}
            for row in writing_rows:
                writing_by_project.setdefault(str(row["project_id"]), []).append(row)
            for rows in writing_by_project.values():
                for index, row in enumerate(rows):
                    resumed_at = self._parse_time(row["last_resumed_at"])
                    if (
                        index >= WRITING_SESSIONS_PER_PROJECT
                        and resumed_at is not None
                        and resumed_at < writing_cutoff
                    ):
                        delete_writing.append(str(row["native_session_id"]))
            for session_id in delete_writing:
                connection.execute(
                    "DELETE FROM writing_sessions WHERE native_session_id = ?", (session_id,)
                )

        return {
            "artifacts": self.expire_artifacts(
                as_of=current,
                protected_artifact_ids=(
                    self.protected_edit_artifact_ids() | self.legacy_artifact_import_ids()
                ),
            ),
            "outputs": outputs,
            "events": events,
            "receipts": receipts,
            "writing_sessions": len(delete_writing),
        }

    @staticmethod
    def _chat_session_context_row(
        connection: sqlite3.Connection,
        provider: str,
        machine_id: str,
        native_session_id: str,
    ) -> sqlite3.Row | None:
        rows = connection.execute(
            "SELECT * FROM chat_session_contexts WHERE native_session_id = ?",
            (native_session_id,),
        ).fetchall()
        conflicts = [
            row for row in rows if row["provider"] != provider or row["machine_id"] != machine_id
        ]
        if conflicts:
            raise ValueError(
                "Chat session context provider or execution-machine conflict for native session."
            )
        return next(
            (
                row
                for row in rows
                if row["provider"] == provider and row["machine_id"] == machine_id
            ),
            None,
        )

    @staticmethod
    def _validate_chat_session_context_binding(
        row: sqlite3.Row,
        *,
        project_id: str,
        kind: Literal["node_chat", "project_chat", "space_chat"],
        chat_id: str,
        node_id: str | None,
    ) -> None:
        """A session's baseline stays with its chat; a chat's other scope may continue it."""
        expected: dict[str, object] = {"project_id": project_id, "chat_id": chat_id}
        if row["kind"] == kind or row["kind"] not in conversation_kinds(kind):
            expected |= {"kind": kind, "node_id": node_id}
        conflicts = [name for name, value in expected.items() if row[name] != value]
        if conflicts:
            raise ValueError(
                "Chat session context immutable binding conflict: " + ", ".join(conflicts)
            )


def _require_merge_destination_open(
    connection: sqlite3.Connection, record: AgentTaskRecord, destination: GraphTargetRef
) -> None:
    """A destination is busy while a merge leaves it or another merge enters it.

    An unbound episode merge always enters main.
    """
    if (
        connection.execute(
            "SELECT 1 FROM graph_runs WHERE project_id=? AND kind='branch_merge' "
            "AND status IN ('queued','running','pausing') AND operation_id != ? "
            # A second merge of the same source is the source's own refusal.
            "AND graph_target_json != ? "
            "AND (graph_target_json=? "
            "OR (json_extract(request_json, '$.merge_binding.destination.kind')=? "
            "AND json_extract(request_json, '$.merge_binding.destination.branch_id') IS ?) "
            "OR (?='main' AND json_extract(request_json, '$.merge_binding') IS NULL)) "
            "LIMIT 1",
            (
                record.project_id,
                record.operation_id,
                graph_target_json(record.graph_target),
                graph_target_json(destination),
                destination.kind,
                destination.branch_id,
                destination.kind,
            ),
        ).fetchone()
        is not None
    ):
        raise ValueError("merge_destination_merging")


_FORK_FIELDS = (
    "fork_session_id",
    "fork_source_cwd",
    "fork_source_machine_id",
    "fork_source_operation_id",
)

# Why a run's native session can no longer continue, from its receipts.
_SESSION_DROP_COLUMNS = """
    EXISTS (
        SELECT 1 FROM graph_run_receipts AS receipt
        WHERE receipt.operation_id = run.operation_id
          AND receipt.category IN (
              'experiment_recovery_abandoned', 'auto_research_recovery_abandoned'
          )
    ) AS recovery_abandoned, (
        SELECT CASE
            WHEN EXISTS (
                SELECT 1 FROM provider_session_sweeps AS sweep
                WHERE sweep.native_session_id = run.native_session_id
            ) THEN 'session_swept'
            WHEN SUM(receipt.category = 'continuation_context_unavailable'
                     AND json_extract(receipt.payload_json, '$.retry_required') = 1)
                THEN 'session_context_unavailable'
        END
        FROM graph_run_receipts AS receipt
        WHERE receipt.operation_id = run.operation_id
    ) AS session_dropped"""
