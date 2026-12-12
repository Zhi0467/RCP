"""Auto-research episode storage and one-way legacy Campaign migration."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Sequence
from datetime import timedelta
from typing import TYPE_CHECKING, Literal, cast

from pydantic import BaseModel, ConfigDict, TypeAdapter

from rcp.core.transition_models import GraphTargetRef
from rcp.limits import (
    AGENT_MAIL_DISPLAY_LIMIT,
    AUTO_RESEARCH_LIFECYCLE_MAX_NOTICES,
    AUTO_RESEARCH_MAIL_MAX_MESSAGES,
    WATCHER_ERROR_BACKOFF_SECONDS,
)
from rcp.storage.branch_names import _chain_root, _insert_graph_branch
from rcp.storage.digest import append_episode_ended
from rcp.storage.episodes import _UNSETTLED_ORCHESTRATOR_FAILURES, compact_episode_receipt
from rcp.storage.mixin_base import StoreMixinBase
from rcp.storage.models import (
    ACTIVE_AGENT_TASK_STATUSES,
    AgentCommandInvocationRecord,
    AgentTaskEventRecord,
    AgentTaskRecord,
    AutoResearchActorBinding,
    AutoResearchActorBusy,
    AutoResearchChildAdmissionRecord,
    AutoResearchCommandFileRecord,
    AutoResearchInvocationRecord,
    AutoResearchLifecycleNoticeRecord,
    AutoResearchMessageRecord,
    AutoResearchRecoveryMode,
    AutoResearchRecoveryRecord,
    AutoResearchRecoveryStatus,
    AutoResearchRole,
    AutoResearchStateRecord,
    EpisodeEnding,
    EpisodeInvocationCeilingReached,
    EpisodeNotRunning,
    EpisodeRecord,
    EpisodeReportConflict,
    EpisodeWrapupRecord,
    GraphBranchRecord,
    _required_timestamp,
)

if TYPE_CHECKING:
    from rcp.storage import AppStore

_LEGACY_AUTO_RESEARCH_TABLES: tuple[tuple[str, str], ...] = (
    ("campaign_invocations", "_legacy_campaign_invocations_archive"),
    ("campaign_reports", "_legacy_campaign_reports_archive"),
    ("campaign_messages", "_legacy_campaign_messages_archive"),
    ("campaign_recoveries", "_legacy_campaign_recoveries_archive"),
    ("campaigns", "_legacy_campaigns_archive"),
)

_CHAT_EPISODES = (
    "FROM episodes AS e WHERE e.episode_id IN ("
    "SELECT episode_id FROM episodes WHERE agent_id=:chat AND project_id=:project "
    "UNION SELECT continued.episode_id FROM episodes AS chat "
    "JOIN episodes AS continued ON continued.continues_episode_id=chat.episode_id "
    "WHERE chat.agent_id=:chat AND chat.project_id=:project AND continued.agent_id IS NULL)"
)


def migrate_agent_mail(connection: sqlite3.Connection) -> None:
    """Index the episodes a chat runs, and move the chat's watermarks on its mail."""
    from rcp.storage.resource_versions import migrate_agent_mail_chat_versions

    connection.execute(
        "CREATE INDEX IF NOT EXISTS episodes_chat ON episodes(agent_id, project_id) "
        "WHERE agent_id IS NOT NULL"
    )
    migrate_agent_mail_chat_versions(connection)


class AgentMail(BaseModel):
    """One member's message to the Experiment agent a chat runs, as that chat shows it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: str
    sender_name: str
    body: str
    created_at: str
    delivered_at: str | None = None
    delivery_operation_id: str | None = None


class EpisodeLifecycleMail(BaseModel):
    """A pause, ending, or failed turn of an episode, as mail to the chat that started it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: str
    episode_id: str
    item_kind: Literal["pause", "ending", "failure"]
    ending: EpisodeEnding | None = None
    created_at: str


class AutoResearchStoreMixin(StoreMixinBase):
    """Auto-research policy state attached to the generic episode ledger."""

    def auto_research_chain_root(self, project_id: str, episode_id: str) -> str:
        """The root episode of a continuation chain, which names its orchestrator agent."""

        with self.connection() as connection:
            return _chain_root(connection, project_id, episode_id)

    def create_auto_research_episode_with_root_task(
        self,
        episode: EpisodeRecord,
        state: AutoResearchStateRecord,
        task: AgentTaskRecord,
        *,
        activate: bool = True,
    ) -> tuple[EpisodeRecord, AgentTaskRecord]:
        """Create the Auto child, parent, first allocation, and root task atomically."""

        self._validate_new_episode(episode)
        if episode.mode != "auto_research" or episode.control_node_id is not None:
            raise ValueError("an Auto-research root requires an Auto-research episode")
        if state.episode_id != episode.episode_id:
            raise ValueError("Auto-research state must belong to its episode")
        if task.episode_id != episode.episode_id or task.project_id != episode.project_id:
            raise ValueError("the Auto-research root task must belong to its episode")
        if task.kind != "auto_research" or task.parent_operation_id is not None:
            raise ValueError("the Auto-research root must be a root Auto-research task")
        if task.status != "queued" or not task.visible:
            raise ValueError("the Auto-research root must be a visible queued task")
        if task.authorized_by != episode.authorized_by:
            raise ValueError("Auto-research tasks retain the root human authorizer snapshot")
        if episode.root_operation_id not in {None, task.operation_id}:
            raise ValueError("the episode root operation does not match its task")

        episode = episode.model_copy(
            update={
                "root_operation_id": task.operation_id,
                "status": "running" if activate else "queued",
            }
        )
        try:
            with self.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                self._require_project_accepts_new_work(connection, episode.project_id)
                self._insert_episode(
                    connection, episode, branch_name=task.request.get("branch_name")
                )
                connection.execute(
                    """
                    INSERT INTO auto_research_episodes (
                        episode_id, starting_instruction, created_at, updated_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        state.episode_id,
                        state.starting_instruction,
                        state.created_at,
                        state.updated_at,
                    ),
                )
                actor_operation_id, control_node_id = self._bind_auto_research_actor(
                    connection, episode, task, "orchestrator"
                )
                self._insert_agent_task(connection, task, continuation_cause="fresh")
                connection.execute(
                    """
                    INSERT INTO episode_invocations (
                        episode_id, operation_id, invocation_number, created_at
                    ) VALUES (?, ?, 1, ?)
                    """,
                    (episode.episode_id, task.operation_id, task.created_at),
                )
                self._insert_auto_research_invocation(
                    connection,
                    episode_id=episode.episode_id,
                    operation_id=task.operation_id,
                    allocation_operation_id=task.operation_id,
                    role="orchestrator",
                    actor_operation_id=actor_operation_id,
                    control_node_id=control_node_id,
                    created_at=task.created_at,
                )
                connection.execute(
                    """
                    UPDATE episodes
                    SET invocations_used = 1, updated_at = ?
                    WHERE episode_id = ? AND invocations_used = 0
                    """,
                    (task.created_at, episode.episode_id),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Only one live Auto-research episode may run per branch.") from exc
        stored_episode = self.episode(episode.episode_id)
        stored_task = self.agent_task(task.operation_id)
        assert stored_episode is not None and stored_task is not None
        return stored_episode, stored_task

    def create_auto_research_continuation(
        self,
        episode: EpisodeRecord,
        state: AutoResearchStateRecord,
        task: AgentTaskRecord,
        notice: AutoResearchLifecycleNoticeRecord,
        message: AutoResearchMessageRecord | None = None,
        question_answers: Sequence[AutoResearchMessageRecord] = (),
    ) -> tuple[EpisodeRecord, AgentTaskRecord, bool]:
        """Add turns to an ended Auto-research episode in one transaction.

        The continuation is a new episode on the source's graph branch. Its root
        task resumes the source orchestrator's exact native session as a
        lifecycle wake that claims the ``reauthorized`` notice, spending
        invocation 1 of the new ceiling. Live child Experiment routes move to the
        continuation so their endings reach the resumed orchestrator; every other
        row of the source stays exactly as it was. A repeated request id returns
        the continuation it already created, flagged by the third value.
        ``question_answers`` are answers held since the source ended; the root
        claims them with the notice, each under its human resolver.
        """

        self._validate_new_episode(episode)
        source_id = episode.continues_episode_id
        if (
            episode.mode != "auto_research"
            or episode.control_node_id is not None
            or source_id is None
            or episode.continuation_request_id is None
        ):
            raise ValueError("an Auto-research continuation names its source and request id")
        if state.episode_id != episode.episode_id:
            raise ValueError("Auto-research state must belong to its episode")
        if task.episode_id != episode.episode_id or task.project_id != episode.project_id:
            raise ValueError("the Auto-research continuation root must belong to its episode")
        if task.kind != "auto_research" or task.parent_operation_id is not None:
            raise ValueError("the Auto-research continuation root must be a root task")
        if task.status != "queued" or not task.visible:
            raise ValueError("the Auto-research continuation root must be a visible queued task")
        if task.authorized_by != episode.authorized_by:
            raise ValueError("Auto-research tasks retain the root human authorizer snapshot")
        if episode.root_operation_id not in {None, task.operation_id}:
            raise ValueError("the episode root operation does not match its task")
        if not task.native_session_id or not task.stage_root:
            raise ValueError("an Auto-research continuation resumes an exact session and stage")
        if (
            notice.episode_id != episode.episode_id
            or notice.source_kind != "episode"
            or notice.source_id != source_id
            or notice.source_event != "reauthorized"
        ):
            raise ValueError("an Auto-research continuation records its reauthorized notice")
        started = episode.model_copy(
            update={"root_operation_id": task.operation_id, "status": "running"}
        )
        try:
            with self.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                replay = connection.execute(
                    """
                    SELECT * FROM episodes
                    WHERE project_id = ? AND continuation_request_id = ?
                    """,
                    (episode.project_id, episode.continuation_request_id),
                ).fetchone()
                if replay is not None:
                    stored = self._episode_record(replay)
                    if stored.continues_episode_id != source_id:
                        raise ValueError("the continuation request id names another episode")
                    saved_mail = connection.execute(
                        "SELECT * FROM auto_research_messages WHERE message_id = ?",
                        (message.message_id if message is not None else "",),
                    ).fetchone()
                    if message is not None and (
                        saved_mail is None
                        or saved_mail["body"] != message.body
                        or stored.invocation_ceiling != episode.invocation_ceiling
                        or message.authorized_by is None
                        or not message.authorized_by.is_same_member(
                            self._auto_research_message_record(saved_mail).authorized_by
                        )
                    ):
                        raise ValueError("message_request_conflict")
                    connection.rollback()
                    root = self.agent_task(stored.root_operation_id or "")
                    assert root is not None
                    return stored, root, True
                source = self._load_auto_research_episode(connection, source_id)
                self._require_continuable_source(connection, source, episode)
                self.require_auto_research_continuation_available(connection, source)
                # Ownership stays with the chain root across continuations.
                current = source
                seen = {episode.episode_id}
                while current.continues_episode_id is not None:
                    if current.episode_id in seen:
                        raise ValueError("the continuation chain is cyclic")
                    seen.add(current.episode_id)
                    current = self._load_auto_research_episode(
                        connection, current.continues_episode_id
                    )
                branch = connection.execute(
                    "SELECT owner_episode_id FROM graph_branches WHERE project_id=? AND branch_id=?",
                    (episode.project_id, episode.graph_target.branch_id),
                ).fetchone()
                if branch is None or current.episode_id != branch[0]:
                    raise ValueError("the continuation chain does not reach its graph branch owner")
                self._require_project_accepts_new_work(connection, episode.project_id)
                if self._live_episode_row(connection, started) is not None:
                    raise ValueError("Only one live Auto-research episode may run per branch.")
                self._insert_episode(connection, started)
                connection.execute(
                    """
                    INSERT INTO auto_research_episodes (
                        episode_id, starting_instruction, created_at, updated_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        state.episode_id,
                        state.starting_instruction,
                        state.created_at,
                        state.updated_at,
                    ),
                )
                # A live child Experiment keeps running across the boundary; its
                # ending must reach the orchestrator that now owns the branch.
                connection.execute(
                    """
                    UPDATE auto_research_child_experiments
                    SET auto_research_episode_id = ?, updated_at = ?
                    WHERE auto_research_episode_id = ? AND state IN ('pending', 'running')
                    """,
                    (episode.episode_id, task.created_at, source_id),
                )
                self._insert_auto_research_lifecycle_notice(connection, notice)
                self._insert_paid_auto_research_task(
                    connection,
                    started,
                    task,
                    "orchestrator",
                    continuation_cause="lifecycle_wake",
                )
                if message is not None:
                    if (
                        message.episode_id != started.episode_id
                        or message.recipient_task_id != task.operation_id
                        or message.authorized_by != episode.authorized_by
                        or message.sender_role != "human"
                        or message.sender_task_id is not None
                    ):
                        raise ValueError("invalid continuation message ownership")
                    self._insert_auto_research_message(connection, message)
                claimed_mail: list[AutoResearchMessageRecord] = [
                    *([message] if message is not None else []),
                    *question_answers,
                ]
                for answer in question_answers:
                    self._require_held_question_answer(connection, answer, started, task)
                    self._insert_auto_research_message(connection, answer)
                # Answers mailed before the ending but never delivered move to
                # this first turn too, within the same wake bound.
                chain = sorted((seen - {episode.episode_id}) | {current.episode_id})
                claimed_mail.extend(
                    self._auto_research_message_record(row)
                    for row in connection.execute(
                        f"""
                        UPDATE auto_research_messages SET episode_id = ?, recipient_task_id = ?
                        WHERE message_id IN (
                            SELECT message_id FROM auto_research_messages
                            WHERE message_id LIKE 'question:%'
                              AND delivered_at IS NULL AND delivery_operation_id IS NULL
                              AND episode_id IN ({",".join("?" for _ in chain)})
                            ORDER BY created_at, message_id LIMIT ?
                        )
                        RETURNING *
                        """,
                        (
                            started.episode_id,
                            task.operation_id,
                            *chain,
                            AUTO_RESEARCH_MAIL_MAX_MESSAGES - len(claimed_mail),
                        ),
                    ).fetchall()
                )
                if not self._claim_auto_research_root_inputs(
                    connection,
                    started,
                    task,
                    lifecycle_notice_ids=[notice.notice_id],
                    # The claim matches the pending prefix in mail order.
                    message_ids=[
                        item.message_id
                        for item in sorted(
                            claimed_mail, key=lambda item: (item.created_at, item.message_id)
                        )
                    ],
                ):
                    raise ValueError("the continuation could not claim its reauthorized notice")
        except sqlite3.IntegrityError as exc:
            raise ValueError(
                "Only one live Auto-research episode may run per branch, and an episode "
                "is continued at most once."
            ) from exc
        stored_episode = self.episode(episode.episode_id)
        stored_task = self.agent_task(task.operation_id)
        assert stored_episode is not None and stored_task is not None
        return stored_episode, stored_task, False

    def _require_held_question_answer(
        self,
        connection: sqlite3.Connection,
        answer: AutoResearchMessageRecord,
        episode: EpisodeRecord,
        task: AgentTaskRecord,
    ) -> None:
        """A held answer is its question's current answer, sent by its resolver."""

        question = connection.execute(
            "SELECT * FROM questions WHERE question_id=?",
            (json.loads(answer.body).get("question_id"),),
        ).fetchone()
        if (
            question is None
            or question["project_id"] != episode.project_id
            or question["state"] != "answered"
            or answer.message_id
            != f"question:{question['question_id']}:answer:{question['answer_revision']}"
            or answer.episode_id != episode.episode_id
            or answer.recipient_task_id != task.operation_id
            or answer.sender_role != "human"
            or answer.sender_task_id is not None
            or answer.authorized_by is None
            or answer.authorized_by.model_dump() != json.loads(question["resolved_by_json"])
        ):
            raise ValueError("invalid continuation question answer")

    def require_auto_research_continuation_available(
        self, connection: sqlite3.Connection, source: EpisodeRecord
    ) -> None:
        """Shared durable admission for continuation and its message composer."""

        store = cast("AppStore", self)
        if source.status not in {"completed", "failed", "needs_action", "stopped"}:
            raise ValueError("auto_research_not_ended")
        if (
            connection.execute(
                "SELECT 1 FROM episodes WHERE continues_episode_id = ?", (source.episode_id,)
            ).fetchone()
            is not None
        ):
            raise ValueError("auto_research_already_continued")
        binding = self._auto_research_actor_latest_row(
            connection, source.episode_id, source.root_operation_id or ""
        )
        if binding is None or not binding["native_session_id"] or not binding["stage_root"]:
            raise ValueError("auto_research_session_unavailable")
        if binding["history_only"] or store.provider_session_swept(binding["native_session_id"]):
            raise ValueError("auto_research_session_unavailable")
        if (
            connection.execute(
                "SELECT 1 FROM graph_runs WHERE episode_id = ? "
                "AND status IN ('queued', 'running', 'pausing') LIMIT 1",
                (source.episode_id,),
            ).fetchone()
            is not None
        ):
            raise ValueError("auto_research_turn_active")
        if store._active_branch_merge_exists(connection, source.project_id, source.graph_target):
            raise ValueError("episode_merge_reserved")
        store.require_episode_binding_admission_open(
            connection,
            source.project_id,
            episode_id=source.episode_id,
            branch_id=source.graph_target.branch_id,
        )
        store._require_no_active_human_child_turn(connection, source)

    def _require_continuable_source(
        self,
        connection: sqlite3.Connection,
        source: EpisodeRecord,
        continuation: EpisodeRecord,
    ) -> None:
        """Refuse a continuation whose source is live, occupied, or on another target.

        Shared by Auto-research and Experiment continuations; each mode adds its
        own structural checks around this rule.
        """

        if source.project_id != continuation.project_id:
            raise ValueError("a continuation stays in its source's project")
        if source.status not in {"completed", "failed", "needs_action", "stopped"}:
            raise ValueError("only an ended episode can be continued")
        if (
            source.graph_target != continuation.graph_target
            or source.graph_base_head != continuation.graph_base_head
        ):
            raise ValueError("a continuation keeps its source's graph branch and base head")
        if (
            connection.execute(
                "SELECT 1 FROM episodes WHERE continues_episode_id = ?",
                (source.episode_id,),
            ).fetchone()
            is not None
        ):
            raise ValueError("this episode has already been continued")
        if (
            connection.execute(
                """
                SELECT 1 FROM graph_runs
                WHERE episode_id = ? AND status IN ('queued', 'running', 'pausing')
                LIMIT 1
                """,
                (source.episode_id,),
            ).fetchone()
            is not None
        ):
            raise ValueError("the episode still has a live turn")
        if self._active_branch_merge_exists(connection, source.project_id, source.graph_target):
            raise ValueError("the graph branch is being merged")

    def activate_auto_research_reservation(
        self,
        episode_id: str,
        operation_id: str,
    ) -> EpisodeRecord:
        """Mark a reserved root runnable only after its exact graph branch exists."""

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            episode_row = connection.execute(
                "SELECT * FROM episodes WHERE episode_id = ?",
                (episode_id,),
            ).fetchone()
            task_row = connection.execute(
                "SELECT * FROM graph_runs WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if episode_row is None or task_row is None:
                raise KeyError(episode_id)
            episode = self._episode_record(episode_row)
            task = self._agent_task_record(task_row)
            if (
                episode.mode != "auto_research"
                or episode.root_operation_id != operation_id
                or task.episode_id != episode_id
                or task.kind != "auto_research"
                or task.parent_operation_id is not None
                or task.status != "queued"
            ):
                raise ValueError("Auto-research reservation lost its queued root binding.")
            if episode.status == "running":
                return episode
            if episode.status != "queued" or episode.ending is not None:
                raise ValueError("Auto-research reservation is no longer runnable.")
            connection.execute(
                "UPDATE episodes SET status = 'running', updated_at = ? WHERE episode_id = ?",
                (self.now(), episode_id),
            )
        activated = self.episode(episode_id)
        assert activated is not None
        return activated

    def auto_research_state(self, episode_id: str) -> AutoResearchStateRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM auto_research_episodes WHERE episode_id = ?", (episode_id,)
            ).fetchone()
        return self._auto_research_state_record(row) if row is not None else None

    def create_auto_research_agent_task(
        self,
        record: AgentTaskRecord,
        *,
        role: AutoResearchRole,
        continuation_cause: str = "fresh",
    ) -> AgentTaskRecord:
        """Spend one operational invocation and admit one Auto-research task."""

        if record.episode_id is None:
            raise ValueError("an Auto-research task must carry its episode id")
        try:
            with self.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                episode = self._load_auto_research_episode(connection, record.episode_id)
                self._insert_paid_auto_research_task(
                    connection,
                    episode,
                    record,
                    role,
                    continuation_cause=continuation_cause,
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Could not create the Auto-research task.") from exc
        stored = self.agent_task(record.operation_id)
        assert stored is not None
        return stored

    def create_auto_research_recovery_task(
        self,
        record: AgentTaskRecord,
        *,
        continuation_cause: str = "resume",
    ) -> AgentTaskRecord:
        """Create one exact same-allocation recovery without moving the episode meter."""

        if record.episode_id is None or record.parent_operation_id is None:
            raise ValueError("an Auto-research recovery needs its episode and exact parent")
        try:
            with self.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                episode = self._load_auto_research_episode(connection, record.episode_id)
                parent = connection.execute(
                    """
                    SELECT run.*, invocation.role, invocation.actor_operation_id,
                           invocation.control_node_id, invocation.allocation_operation_id
                    FROM graph_runs AS run
                    JOIN auto_research_invocations AS invocation
                      ON invocation.operation_id = run.operation_id
                    WHERE run.operation_id = ? AND run.episode_id = ?
                    """,
                    (record.parent_operation_id, record.episode_id),
                ).fetchone()
                if parent is None:
                    raise ValueError("Auto-research recovery parent is outside its episode")
                if parent["status"] not in {"paused", "interrupted", "failed"}:
                    raise ValueError("only a paused, interrupted, or failed task can recover")
                if record.project_id != parent["project_id"] or record.kind != parent["kind"]:
                    raise ValueError("Auto-research recovery must preserve its task scope")
                if record.attempt != int(parent["attempt"]) + 1:
                    raise ValueError("Auto-research recovery must advance its attempt lineage")
                if record.authorized_by != episode.authorized_by:
                    raise ValueError(
                        "Auto-research tasks retain the root human authorizer snapshot"
                    )
                role = TypeAdapter(AutoResearchRole).validate_python(parent["role"])
                if episode.status not in {"running", "stopping"}:
                    raise EpisodeNotRunning(
                        "the episode cannot recover after its ending is durable"
                    )
                if episode.wrapup_state in {"running", "ready", "failed", "skipped"}:
                    raise EpisodeNotRunning("episode report settlement already closed recovery")

                child = connection.execute(
                    """
                    SELECT 1 FROM graph_runs AS child
                    JOIN auto_research_invocations AS invocation
                      ON invocation.operation_id = child.operation_id
                    WHERE child.parent_operation_id = ? AND child.episode_id = ?
                      AND child.attempt = ?
                    LIMIT 1
                    """,
                    (record.parent_operation_id, record.episode_id, record.attempt),
                ).fetchone()
                if child is not None:
                    raise ValueError("Auto-research task already has a recovery child")
                abandoned = connection.execute(
                    """
                    SELECT 1 FROM graph_run_receipts
                    WHERE operation_id = ?
                      AND category = 'auto_research_recovery_abandoned'
                    LIMIT 1
                    """,
                    (record.parent_operation_id,),
                ).fetchone()
                if abandoned is not None:
                    raise ValueError("episode Stop already abandoned recovery of this task")

                clean_actor_retry = (
                    (
                        role == "orchestrator"
                        or _human_refused_worker_retry(connection, parent["operation_id"])
                    )
                    and record.native_session_id is None
                    and record.request.get("session_id") is None
                    and (
                        role == "worker"
                        or parent["actor_operation_id"] == episode.root_operation_id
                    )
                )
                if episode.stop_requested_at is not None and clean_actor_retry:
                    raise EpisodeNotRunning(
                        "a stopping episode only admits recovery through its exact saved "
                        "session and stage"
                    )
                if clean_actor_retry:
                    if (record.stage_machine_id or "") != (parent["stage_machine_id"] or ""):
                        raise ValueError(
                            "a clean Retry must preserve its actor-owned stage machine"
                        )
                    if record.stage_root != parent["stage_root"]:
                        raise ValueError("a clean Retry must preserve its actor-owned stage")
                elif (
                    not parent["native_session_id"]
                    or not parent["stage_root"]
                    or record.native_session_id != parent["native_session_id"]
                    or (record.stage_machine_id or "") != (parent["stage_machine_id"] or "")
                    or record.stage_root != parent["stage_root"]
                    or record.request.get("session_id") != parent["native_session_id"]
                ):
                    raise ValueError(
                        "Auto-research recovery must preserve its exact saved session and stage"
                    )

                actor_operation_id, control_node_id = self._bind_auto_research_actor(
                    connection,
                    episode,
                    record,
                    role,
                    same_allocation_recovery=True,
                )
                self._insert_agent_task(
                    connection,
                    record,
                    continuation_cause=continuation_cause,
                )
                self._insert_auto_research_invocation(
                    connection,
                    episode_id=episode.episode_id,
                    operation_id=record.operation_id,
                    allocation_operation_id=str(parent["allocation_operation_id"]),
                    role=role,
                    actor_operation_id=actor_operation_id,
                    control_node_id=control_node_id,
                    created_at=record.created_at,
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Could not create the Auto-research recovery task.") from exc
        stored = self.agent_task(record.operation_id)
        assert stored is not None
        return stored

    def create_auto_research_message_wake_task(
        self,
        record: AgentTaskRecord,
        *,
        role: AutoResearchRole,
        recipient_task_id: str,
        message_ids: list[str],
    ) -> AgentTaskRecord | None:
        """Spend one invocation and claim a bounded mail prefix in one transaction."""

        if record.episode_id is None:
            raise ValueError("an Auto-research mail wake must carry its episode id")
        if not recipient_task_id or not message_ids or len(message_ids) != len(set(message_ids)):
            raise ValueError("an Auto-research mail wake needs one recipient and unique messages")
        if len(message_ids) > AUTO_RESEARCH_MAIL_MAX_MESSAGES:
            raise ValueError(
                "an Auto-research mail wake may claim at most "
                f"{AUTO_RESEARCH_MAIL_MAX_MESSAGES} messages"
            )
        placeholders = ",".join("?" for _ in message_ids)
        try:
            with self.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                episode = self._load_auto_research_episode(connection, record.episode_id)
                messages = connection.execute(
                    f"""
                    SELECT message_id, episode_id, recipient_task_id,
                           delivered_at, delivery_operation_id
                    FROM auto_research_messages
                    WHERE message_id IN ({placeholders})
                    """,
                    message_ids,
                ).fetchall()
                if {item["message_id"] for item in messages} != set(message_ids):
                    raise ValueError("Auto-research mail delivery names a missing message")
                if any(
                    item["episode_id"] != record.episode_id
                    or item["recipient_task_id"] != recipient_task_id
                    for item in messages
                ):
                    raise ValueError("Auto-research mail delivery crosses an episode or recipient")
                if any(
                    item["delivered_at"] is not None or item["delivery_operation_id"] is not None
                    for item in messages
                ):
                    return None
                pending_prefix = connection.execute(
                    """
                    SELECT message_id FROM auto_research_messages
                    WHERE episode_id = ? AND recipient_task_id = ?
                      AND delivered_at IS NULL AND delivery_operation_id IS NULL
                    ORDER BY created_at, message_id LIMIT ?
                    """,
                    (record.episode_id, recipient_task_id, len(message_ids)),
                ).fetchall()
                if [item["message_id"] for item in pending_prefix] != message_ids:
                    return None
                self._insert_paid_auto_research_task(
                    connection,
                    episode,
                    record,
                    role,
                    continuation_cause="message_wake",
                )
                connection.execute(
                    f"""
                    UPDATE auto_research_messages
                    SET delivered_at = ?, delivery_operation_id = ?
                    WHERE message_id IN ({placeholders})
                    """,
                    (record.created_at, record.operation_id, *message_ids),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Could not create the Auto-research mail wake task.") from exc
        stored = self.agent_task(record.operation_id)
        assert stored is not None
        return stored

    def create_auto_research_lifecycle_wake_task(
        self,
        record: AgentTaskRecord,
        *,
        lifecycle_notice_ids: list[str],
        message_ids: list[str] | None = None,
        expected_pending_notice_ids: list[str] | None = None,
        expected_pending_message_ids: list[str] | None = None,
    ) -> AgentTaskRecord | None:
        """Spend one root allocation and bind one exact lifecycle/mail prefix to it."""

        if record.episode_id is None:
            raise ValueError("an Auto-research lifecycle wake must carry its episode id")
        if not lifecycle_notice_ids:
            raise ValueError("an Auto-research lifecycle wake requires a non-empty notice prefix")
        try:
            with self.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                episode = self._load_auto_research_episode(connection, record.episode_id)
                self._insert_paid_auto_research_task(
                    connection,
                    episode,
                    record,
                    "orchestrator",
                    continuation_cause="lifecycle_wake",
                )
                if not self._claim_auto_research_root_inputs(
                    connection,
                    episode,
                    record,
                    lifecycle_notice_ids=lifecycle_notice_ids,
                    message_ids=list(message_ids or []),
                    expected_pending_notice_ids=expected_pending_notice_ids,
                    expected_pending_message_ids=expected_pending_message_ids,
                ):
                    connection.rollback()
                    return None
        except sqlite3.IntegrityError as exc:
            raise ValueError("Could not create the Auto-research lifecycle wake task.") from exc
        stored = self.agent_task(record.operation_id)
        assert stored is not None
        return stored

    def create_auto_research_watcher_wake_task(
        self,
        record: AgentTaskRecord,
        agent_id: str,
        watcher_ids: list[str],
        *,
        continuation_cause: str,
        lifecycle_notice_ids: list[str] | None = None,
        message_ids: list[str] | None = None,
        expected_pending_notice_ids: list[str] | None = None,
        expected_pending_message_ids: list[str] | None = None,
    ) -> AgentTaskRecord | None:
        """Spend one actor allocation and give it the agent's ready watchers.

        A root orchestrator wake also claims its pending lifecycle and mail
        prefixes. A stopped or ending episode, a busy actor, or a changed
        watcher set writes nothing.
        """

        claims_root_inputs = lifecycle_notice_ids is not None or message_ids is not None
        if claims_root_inputs and record.request.get("role") != "orchestrator":
            raise ValueError("only a root Auto-research watcher wake may claim lifecycle and mail")
        if record.episode_id is None or record.request.get("watcher_ids") != watcher_ids:
            raise ValueError("an Auto-research watcher wake must name its episode and watchers")
        try:
            with self.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                episode = self._load_auto_research_episode(connection, record.episode_id)
                if (
                    episode.status != "running"
                    or episode.ending is not None
                    or episode.stop_requested_at is not None
                ):
                    return None
                role = TypeAdapter(AutoResearchRole).validate_python(record.request.get("role"))
                self._insert_paid_auto_research_task(
                    connection, episode, record, role, continuation_cause=continuation_cause
                )
                if claims_root_inputs and not self._claim_auto_research_root_inputs(
                    connection,
                    episode,
                    record,
                    lifecycle_notice_ids=list(lifecycle_notice_ids or []),
                    message_ids=list(message_ids or []),
                    expected_pending_notice_ids=expected_pending_notice_ids,
                    expected_pending_message_ids=expected_pending_message_ids,
                ):
                    connection.rollback()
                    return None
                if not cast("AppStore", self).claim_watcher_wake(
                    connection, agent_id, watcher_ids, record.operation_id
                ):
                    connection.rollback()
                    return None
        except AutoResearchActorBusy:
            return None
        except sqlite3.IntegrityError as exc:
            raise ValueError("Could not create the Auto-research watcher wake task.") from exc
        stored = cast("AppStore", self).agent_task(record.operation_id)
        assert stored is not None
        return stored

    def _claim_auto_research_root_inputs(
        self,
        connection: sqlite3.Connection,
        episode: EpisodeRecord,
        record: AgentTaskRecord,
        *,
        lifecycle_notice_ids: list[str],
        message_ids: list[str],
        expected_pending_notice_ids: list[str] | None = None,
        expected_pending_message_ids: list[str] | None = None,
    ) -> bool:
        """Verify and claim bounded root inputs; False requires admission rollback.

        ``expected_pending_*`` is the caller's whole pending snapshot when the
        delivery bounds did not cut its prefix. Any row that appeared since then
        would fit in this wake, so the claim is refused and a later pass re-reads.
        """

        if episode.root_operation_id is None:
            raise ValueError("the Auto-research wake has no root recipient")
        if (
            len(lifecycle_notice_ids) != len(set(lifecycle_notice_ids))
            or len(lifecycle_notice_ids) > AUTO_RESEARCH_LIFECYCLE_MAX_NOTICES
        ):
            raise ValueError(
                "an Auto-research root wake needs at most "
                f"{AUTO_RESEARCH_LIFECYCLE_MAX_NOTICES} unique notices"
            )
        if len(message_ids) != len(set(message_ids)):
            raise ValueError("an Auto-research root wake requires unique mail ids")
        if len(message_ids) > AUTO_RESEARCH_MAIL_MAX_MESSAGES:
            raise ValueError(
                "an Auto-research root wake may claim at most "
                f"{AUTO_RESEARCH_MAIL_MAX_MESSAGES} messages"
            )
        notice_placeholders = ",".join("?" for _ in lifecycle_notice_ids)
        message_placeholders = ",".join("?" for _ in message_ids)
        notices = connection.execute(
            f"""
            SELECT notice_id, episode_id, delivered_at, delivery_operation_id,
                   acknowledged_at, wake_suppressed
            FROM auto_research_lifecycle_notices
            WHERE notice_id IN ({notice_placeholders})
            """,
            lifecycle_notice_ids,
        ).fetchall()
        if {str(item["notice_id"]) for item in notices} != set(lifecycle_notice_ids):
            raise ValueError("Auto-research lifecycle delivery names a missing notice")
        if any(item["episode_id"] != record.episode_id for item in notices):
            raise ValueError("Auto-research lifecycle delivery crosses an episode")
        if any(
            item["wake_suppressed"] is not None
            or item["delivered_at"] is not None
            or item["delivery_operation_id"] is not None
            or item["acknowledged_at"] is not None
            for item in notices
        ):
            # Another delivery or an in-turn harvest won the race; a later pass re-reads.
            return False
        pending_notice_prefix = connection.execute(
            """
            SELECT notice_id FROM auto_research_lifecycle_notices
            WHERE episode_id = ? AND delivered_at IS NULL
              AND acknowledged_at IS NULL AND wake_suppressed IS NULL
            ORDER BY created_at, notice_id LIMIT ?
            """,
            (record.episode_id, len(lifecycle_notice_ids)),
        ).fetchall()
        if [str(item["notice_id"]) for item in pending_notice_prefix] != (lifecycle_notice_ids):
            return False
        if expected_pending_notice_ids is not None:
            pending_notices = connection.execute(
                """
                SELECT notice_id FROM auto_research_lifecycle_notices
                WHERE episode_id = ? AND delivered_at IS NULL AND acknowledged_at IS NULL
                  AND wake_suppressed IS NULL
                """,
                (record.episode_id,),
            ).fetchall()
            if {str(item["notice_id"]) for item in pending_notices} != set(
                expected_pending_notice_ids
            ):
                return False
        if message_ids:
            messages = connection.execute(
                f"""
                SELECT message_id, episode_id, recipient_task_id,
                       delivered_at, delivery_operation_id
                FROM auto_research_messages
                WHERE message_id IN ({message_placeholders})
                """,
                message_ids,
            ).fetchall()
            if {str(item["message_id"]) for item in messages} != set(message_ids):
                raise ValueError("Auto-research mail delivery names a missing message")
            if any(
                item["episode_id"] != record.episode_id
                or item["recipient_task_id"] != episode.root_operation_id
                for item in messages
            ):
                raise ValueError(
                    "Auto-research lifecycle mail crosses an episode or root recipient"
                )
            if any(
                item["delivered_at"] is not None or item["delivery_operation_id"] is not None
                for item in messages
            ):
                return False
            pending_message_prefix = connection.execute(
                """
                SELECT message_id FROM auto_research_messages
                WHERE episode_id = ? AND recipient_task_id = ?
                  AND delivered_at IS NULL AND delivery_operation_id IS NULL
                ORDER BY created_at, message_id LIMIT ?
                """,
                (
                    record.episode_id,
                    episode.root_operation_id,
                    len(message_ids),
                ),
            ).fetchall()
            if [str(item["message_id"]) for item in pending_message_prefix] != (message_ids):
                return False
        if expected_pending_message_ids is not None:
            pending_messages = connection.execute(
                """
                SELECT message_id FROM auto_research_messages
                WHERE episode_id = ? AND recipient_task_id = ?
                  AND delivered_at IS NULL AND delivery_operation_id IS NULL
                """,
                (record.episode_id, episode.root_operation_id),
            ).fetchall()
            if {str(item["message_id"]) for item in pending_messages} != set(
                expected_pending_message_ids
            ):
                return False
        connection.execute(
            f"""
            UPDATE auto_research_lifecycle_notices
            SET state = 'delivered', delivered_at = ?, delivery_operation_id = ?
            WHERE notice_id IN ({notice_placeholders})
              AND delivered_at IS NULL AND acknowledged_at IS NULL
            """,
            (
                record.created_at,
                record.operation_id,
                *lifecycle_notice_ids,
            ),
        )
        if message_ids:
            connection.execute(
                f"""
                UPDATE auto_research_messages
                SET delivered_at = ?, delivery_operation_id = ?
                WHERE message_id IN ({message_placeholders})
                  AND delivered_at IS NULL
                """,
                (
                    record.created_at,
                    record.operation_id,
                    *message_ids,
                ),
            )
        return True

    def _insert_paid_auto_research_task(
        self,
        connection: sqlite3.Connection,
        episode: EpisodeRecord,
        record: AgentTaskRecord,
        role: AutoResearchRole,
        *,
        continuation_cause: str,
    ) -> None:
        if episode.status != "running" or episode.ending is not None:
            raise EpisodeNotRunning("the Auto-research episode is not accepting new work")
        if episode.stop_requested_at is not None:
            raise EpisodeNotRunning("the Auto-research episode is stopping")
        if episode.invocations_used >= episode.invocation_ceiling:
            raise EpisodeInvocationCeilingReached(
                "the Auto-research operational invocation ceiling is exhausted"
            )
        if record.episode_id != episode.episode_id or record.project_id != episode.project_id:
            raise ValueError("Auto-research task lineage does not match the episode")
        if record.kind != "auto_research":
            raise ValueError("Auto-research admission requires an Auto-research task")
        if record.authorized_by != episode.authorized_by:
            raise ValueError("Auto-research tasks retain the root human authorizer snapshot")
        actor_operation_id, control_node_id = self._bind_auto_research_actor(
            connection, episode, record, role
        )
        self._insert_agent_task(
            connection,
            record,
            continuation_cause=continuation_cause,
        )
        invocation_number = episode.invocations_used + 1
        connection.execute(
            """
            INSERT INTO episode_invocations (
                episode_id, operation_id, invocation_number, created_at
            ) VALUES (?, ?, ?, ?)
            """,
            (episode.episode_id, record.operation_id, invocation_number, record.created_at),
        )
        self._insert_auto_research_invocation(
            connection,
            episode_id=episode.episode_id,
            operation_id=record.operation_id,
            allocation_operation_id=record.operation_id,
            role=role,
            actor_operation_id=actor_operation_id,
            control_node_id=control_node_id,
            created_at=record.created_at,
        )
        cursor = connection.execute(
            """
            UPDATE episodes
            SET invocations_used = invocations_used + 1, updated_at = ?
            WHERE episode_id = ? AND invocations_used = ? AND status = 'running'
              AND ending IS NULL AND stop_requested_at IS NULL
            """,
            (record.created_at, episode.episode_id, episode.invocations_used),
        )
        if cursor.rowcount != 1:
            raise ValueError("the episode budget changed during task admission")

    def _bind_auto_research_actor(
        self,
        connection: sqlite3.Connection,
        episode: EpisodeRecord,
        record: AgentTaskRecord,
        role: AutoResearchRole,
        *,
        same_allocation_recovery: bool = False,
    ) -> tuple[str, str | None]:
        request = dict(record.request)
        if request.get("episode_id") != episode.episode_id:
            raise ValueError("Auto-research task request must carry its exact episode id")
        if request.get("role") != role:
            raise ValueError("Auto-research task request role does not match its canonical role")
        requested_actor = request.get("actor_operation_id")
        if requested_actor is not None and (
            not isinstance(requested_actor, str) or not requested_actor.strip()
        ):
            raise ValueError("Auto-research actor operation id must be nonblank")
        requested_actor = requested_actor.strip() if isinstance(requested_actor, str) else None
        is_root = (
            record.operation_id == episode.root_operation_id and record.parent_operation_id is None
        )
        if is_root:
            if role != "orchestrator" or requested_actor not in {None, record.operation_id}:
                raise ValueError("the Auto-research root is its sole orchestrator actor")
            actor_operation_id = record.operation_id
            control_node_id = None
        else:
            if record.parent_operation_id is None:
                raise ValueError("a non-root Auto-research task must preserve parent lineage")
            parent = connection.execute(
                """
                SELECT run.*, invocation.role, invocation.actor_operation_id,
                       invocation.control_node_id
                FROM graph_runs AS run
                JOIN auto_research_invocations AS invocation
                  ON invocation.operation_id = run.operation_id
                WHERE run.operation_id = ? AND run.episode_id = ?
                """,
                (record.parent_operation_id, episode.episode_id),
            ).fetchone()
            if parent is None:
                raise ValueError("an Auto-research continuation has no canonical parent actor")
            parent_role = TypeAdapter(AutoResearchRole).validate_python(parent["role"])
            parent_actor = str(parent["actor_operation_id"])
            if requested_actor is None:
                if role == "orchestrator":
                    actor_operation_id = episode.root_operation_id
                elif parent_role == role:
                    actor_operation_id = parent_actor
                else:
                    actor_operation_id = record.operation_id
            else:
                actor_operation_id = requested_actor
            if actor_operation_id is None:
                raise ValueError("Auto-research actor identity is unavailable")
            if actor_operation_id == record.operation_id:
                if role != "worker" or parent_role != "orchestrator":
                    raise ValueError("only the orchestrator may seat a new worker actor")
                if request.get("wake_cause") is not None:
                    raise ValueError("an Auto-research wake must preserve an existing actor")
                control_node_id = request.get("control_node_id")
            else:
                actor = connection.execute(
                    """
                    SELECT role, control_node_id
                    FROM auto_research_invocations
                    WHERE episode_id = ? AND operation_id = ?
                    """,
                    (episode.episode_id, actor_operation_id),
                ).fetchone()
                if actor is None:
                    raise ValueError("Auto-research continuation names an unknown actor")
                actor_role = TypeAdapter(AutoResearchRole).validate_python(actor["role"])
                if actor_role != role or parent_role != role or parent_actor != actor_operation_id:
                    raise ValueError("Auto-research continuation cannot cross actor lineage")
                control_node_id = actor["control_node_id"]
                if request.get("control_node_id") != control_node_id:
                    raise ValueError("Auto-research continuation cannot change its control seat")
                latest = self._auto_research_actor_latest_row(
                    connection, episode.episode_id, actor_operation_id
                )
                clean_retry = (
                    latest is not None
                    and same_allocation_recovery
                    and (
                        role == "orchestrator"
                        or _human_refused_worker_retry(connection, record.parent_operation_id)
                    )
                    and record.native_session_id is None
                    and request.get("session_id") is None
                    and (record.stage_machine_id or "") == (latest["stage_machine_id"] or "")
                    and record.stage_root == latest["stage_root"]
                )
                if (
                    latest is not None
                    and (
                        latest["native_session_id"] is not None or latest["stage_root"] is not None
                    )
                    and not clean_retry
                    and (
                        record.native_session_id != latest["native_session_id"]
                        or (record.stage_machine_id or "") != (latest["stage_machine_id"] or "")
                        or record.stage_root != latest["stage_root"]
                    )
                ):
                    raise ValueError(
                        "Auto-research continuation must preserve its actor session and stage"
                    )

        if role == "orchestrator":
            if actor_operation_id != episode.root_operation_id:
                raise ValueError("Auto-research cannot replace its orchestrator actor")
            if request.get("control_node_id") is not None:
                raise ValueError("the Auto-research orchestrator has no worker control seat")
        elif not isinstance(control_node_id, str) or not control_node_id:
            raise ValueError("an Auto-research worker must retain its control seat")

        request["actor_operation_id"] = actor_operation_id
        record.request = request
        unresolved = connection.execute(
            """
            SELECT run.operation_id
            FROM graph_runs AS run
            JOIN auto_research_invocations AS invocation
              ON invocation.operation_id = run.operation_id
            WHERE invocation.episode_id = ? AND invocation.actor_operation_id = ?
              AND (
                run.status IN ('queued', 'running', 'pausing')
                OR (
                  run.status IN ('paused', 'interrupted', 'failed')
                  AND (? = 0 OR run.operation_id != ?)
                  AND NOT EXISTS (
                    SELECT 1 FROM graph_run_receipts AS receipt
                    WHERE receipt.operation_id = run.operation_id
                      AND receipt.category = 'auto_research_recovery_abandoned'
                  )
                )
              )
              AND NOT EXISTS (
                SELECT 1 FROM graph_runs AS child
                JOIN auto_research_invocations AS child_invocation
                  ON child_invocation.operation_id = child.operation_id
                WHERE child.parent_operation_id = run.operation_id
                  AND child.episode_id = run.episode_id
                  AND child.attempt = run.attempt + 1
                  AND child_invocation.actor_operation_id = invocation.actor_operation_id
              )
            ORDER BY run.rowid DESC LIMIT 1
            """,
            (
                episode.episode_id,
                actor_operation_id,
                int(same_allocation_recovery),
                record.parent_operation_id or "",
            ),
        ).fetchone()
        if unresolved is not None:
            raise AutoResearchActorBusy(actor_operation_id, str(unresolved["operation_id"]))
        return actor_operation_id, control_node_id

    @staticmethod
    def _insert_auto_research_invocation(
        connection: sqlite3.Connection,
        *,
        episode_id: str,
        operation_id: str,
        allocation_operation_id: str,
        role: AutoResearchRole,
        actor_operation_id: str,
        control_node_id: str | None,
        created_at: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO auto_research_invocations (
                episode_id, operation_id, allocation_operation_id, role,
                actor_operation_id, control_node_id, handoffs_cleared_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                episode_id,
                operation_id,
                allocation_operation_id,
                role,
                actor_operation_id,
                control_node_id,
                created_at,
            ),
        )

    def _load_auto_research_episode(
        self, connection: sqlite3.Connection, episode_id: str
    ) -> EpisodeRecord:
        row = connection.execute(
            """
            SELECT episode.* FROM episodes AS episode
            JOIN auto_research_episodes AS auto
              ON auto.episode_id = episode.episode_id
            WHERE episode.episode_id = ? AND episode.mode = 'auto_research'
            """,
            (episode_id,),
        ).fetchone()
        if row is None:
            raise KeyError(episode_id)
        return self._episode_record(row)

    @staticmethod
    def _auto_research_actor_latest_row(
        connection: sqlite3.Connection,
        episode_id: str,
        actor_operation_id: str,
    ) -> sqlite3.Row | None:
        return connection.execute(
            """
            SELECT run.* FROM graph_runs AS run
            JOIN auto_research_invocations AS invocation
              ON invocation.operation_id = run.operation_id
            WHERE invocation.episode_id = ? AND invocation.actor_operation_id = ?
            ORDER BY run.rowid DESC LIMIT 1
            """,
            (episode_id, actor_operation_id),
        ).fetchone()

    def auto_research_invocation(self, operation_id: str) -> AutoResearchInvocationRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM auto_research_invocations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
        return self._auto_research_invocation_record(row) if row is not None else None

    def auto_research_invocations(
        self,
        operation_ids: list[str],
    ) -> dict[str, AutoResearchInvocationRecord]:
        """Load one bounded episode task set's durable actor lineage in one read."""

        unique_ids = list(dict.fromkeys(operation_ids))
        if not unique_ids:
            return {}
        placeholders = ", ".join("?" for _ in unique_ids)
        with self.connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM auto_research_invocations WHERE operation_id IN ({placeholders})",
                unique_ids,
            ).fetchall()
        records = [self._auto_research_invocation_record(row) for row in rows]
        return {record.operation_id: record for record in records}

    def auto_research_invocation_role(self, operation_id: str) -> AutoResearchRole | None:
        invocation = self.auto_research_invocation(operation_id)
        return invocation.role if invocation is not None else None

    def auto_research_actor_binding(self, operation_id: str) -> AutoResearchActorBinding:
        with self.connection() as connection:
            invocation = connection.execute(
                "SELECT * FROM auto_research_invocations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if invocation is None:
                raise KeyError(operation_id)
            latest = self._auto_research_actor_latest_row(
                connection,
                str(invocation["episode_id"]),
                str(invocation["actor_operation_id"]),
            )
            if latest is None:
                raise RuntimeError("Auto-research actor has no task binding")
        return AutoResearchActorBinding(
            episode_id=str(invocation["episode_id"]),
            actor_operation_id=str(invocation["actor_operation_id"]),
            role=TypeAdapter(AutoResearchRole).validate_python(invocation["role"]),
            control_node_id=invocation["control_node_id"],
            current_operation_id=str(latest["operation_id"]),
            native_session_id=latest["native_session_id"],
            stage_machine_id=latest["stage_machine_id"],
            stage_root=latest["stage_root"],
        )

    def auto_research_tasks(
        self, episode_id: str, *, newest: int | None = None
    ) -> list[AgentTaskRecord]:
        """The episode's paid tasks in creation order; ``newest`` keeps only that suffix."""

        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM (
                    SELECT run.*,
                           EXISTS (
                             SELECT 1 FROM graph_run_receipts AS receipt
                             WHERE receipt.operation_id = run.operation_id
                               AND receipt.category IN (
                                 'auto_research_recovery_abandoned',
                                 'experiment_recovery_abandoned'
                               )
                           ) AS recovery_abandoned
                    FROM graph_runs AS run
                    JOIN auto_research_invocations AS invocation
                      ON invocation.operation_id = run.operation_id
                    WHERE invocation.episode_id = ?
                    ORDER BY run.created_at DESC, run.operation_id DESC
                """
                + ("    LIMIT ?" if newest is not None else "")
                + """
                ) ORDER BY created_at, operation_id
                """,
                (episode_id,) if newest is None else (episode_id, newest),
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def auto_research_task_history(
        self, episode_id: str, *, limit: int
    ) -> tuple[int, dict[str, int], dict[str, int], list[AgentTaskRecord]]:
        if limit < 1:
            raise ValueError("Auto-research task history limit must be positive")
        with self.connection() as connection:
            status_rows = connection.execute(
                """
                SELECT run.status, COUNT(*) AS count
                FROM graph_runs AS run
                JOIN auto_research_invocations AS invocation
                  ON invocation.operation_id = run.operation_id
                WHERE invocation.episode_id = ? GROUP BY run.status ORDER BY run.status
                """,
                (episode_id,),
            ).fetchall()
            role_rows = connection.execute(
                """
                SELECT invocation.role, COUNT(*) AS count
                FROM auto_research_invocations AS invocation
                WHERE invocation.episode_id = ? GROUP BY invocation.role ORDER BY invocation.role
                """,
                (episode_id,),
            ).fetchall()
            rows = connection.execute(
                """
                SELECT run.* FROM graph_runs AS run
                JOIN auto_research_invocations AS invocation
                  ON invocation.operation_id = run.operation_id
                WHERE invocation.episode_id = ?
                ORDER BY run.created_at DESC, run.operation_id DESC LIMIT ?
                """,
                (episode_id, limit),
            ).fetchall()
        status_counts = {str(row["status"]): int(row["count"]) for row in status_rows}
        role_counts = {str(row["role"]): int(row["count"]) for row in role_rows}
        total = sum(status_counts.values())
        return (
            total,
            status_counts,
            role_counts,
            [self._agent_task_record(row) for row in reversed(rows)],
        )

    def auto_research_event_history(
        self, episode_id: str, *, limit: int
    ) -> tuple[int, list[AgentTaskEventRecord]]:
        if limit < 1:
            raise ValueError("Auto-research event history limit must be positive")
        with self.connection() as connection:
            total = int(
                connection.execute(
                    "SELECT COUNT(*) AS count FROM graph_run_events WHERE episode_id = ?",
                    (episode_id,),
                ).fetchone()["count"]
            )
            rows = connection.execute(
                """
                SELECT * FROM graph_run_events WHERE episode_id = ?
                ORDER BY event_id DESC LIMIT ?
                """,
                (episode_id, limit),
            ).fetchall()
        return total, [self._agent_task_event_record(row) for row in reversed(rows)]

    def auto_research_handoffs_cleared(self, operation_id: str) -> bool:
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT invocation.*, run.attempt
                FROM auto_research_invocations AS invocation
                JOIN graph_runs AS run ON run.operation_id = invocation.operation_id
                WHERE invocation.operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
        if row is None:
            raise KeyError(operation_id)
        self._require_paid_auto_research_allocation(row)
        return row["handoffs_cleared_at"] is not None

    def mark_auto_research_handoffs_cleared(self, operation_id: str) -> None:
        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT invocation.*, run.attempt
                FROM auto_research_invocations AS invocation
                JOIN graph_runs AS run ON run.operation_id = invocation.operation_id
                WHERE invocation.operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            self._require_paid_auto_research_allocation(row)
            connection.execute(
                """
                UPDATE auto_research_invocations
                SET handoffs_cleared_at = COALESCE(handoffs_cleared_at, ?)
                WHERE operation_id = ?
                """,
                (now, operation_id),
            )

    @staticmethod
    def _require_paid_auto_research_allocation(row: sqlite3.Row) -> None:
        if row["operation_id"] != row["allocation_operation_id"] or int(row["attempt"]) != 1:
            raise ValueError("handoff clearing requires a paid Auto-research allocation")

    def schedule_auto_research_task_recovery(
        self,
        operation_id: str,
        *,
        failure_kind: str,
        retry_mode: AutoResearchRecoveryMode,
        diagnostic: str,
        max_attempts: int = 3,
    ) -> AutoResearchRecoveryRecord:
        if max_attempts < 1:
            raise ValueError("Auto-research recovery max attempts must be positive")
        detail = " ".join(diagnostic.split())[:2000] or "Auto-research recovery is required."
        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            invocation = connection.execute(
                """
                SELECT invocation.*, episode.status AS episode_status
                FROM auto_research_invocations AS invocation
                JOIN episodes AS episode ON episode.episode_id = invocation.episode_id
                WHERE invocation.operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
            if invocation is None:
                raise ValueError("Auto-research recovery requires an Auto-research task")
            if invocation["episode_status"] not in {"running", "stopping"}:
                raise EpisodeNotRunning("the Auto-research episode no longer accepts recovery work")
            recovery_id = f"task:{invocation['allocation_operation_id']}"
            existing = connection.execute(
                "SELECT * FROM auto_research_recoveries WHERE recovery_id = ?",
                (recovery_id,),
            ).fetchone()
            if existing is None:
                attempts = 0
                status: AutoResearchRecoveryStatus = (
                    "blocked" if retry_mode == "blocked" else "pending"
                )
                next_attempt_at = (
                    self._auto_research_recovery_next_attempt_at(now, attempts)
                    if status == "pending"
                    else None
                )
                connection.execute(
                    """
                    INSERT INTO auto_research_recoveries (
                        recovery_id, episode_id, operation_id, failure_kind, retry_mode,
                        attempts, max_attempts, status, next_attempt_at, diagnostic,
                        admitted_operation_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (
                        recovery_id,
                        invocation["episode_id"],
                        operation_id,
                        failure_kind,
                        retry_mode,
                        max_attempts,
                        status,
                        next_attempt_at,
                        detail,
                        now,
                        now,
                    ),
                )
            else:
                attempts = int(existing["attempts"])
                new_failed_attempt = existing["operation_id"] != operation_id
                already_counted = existing["admitted_operation_id"] == operation_id
                if new_failed_attempt and not already_counted:
                    attempts = min(attempts + 1, max_attempts)
                if existing["status"] in {"blocked", "exhausted"}:
                    status = existing["status"]
                elif existing["status"] == "admitted" and not new_failed_attempt:
                    status = "admitted"
                elif retry_mode == "blocked":
                    status = "blocked"
                elif attempts >= max_attempts:
                    status = "exhausted"
                else:
                    status = "pending"
                next_attempt_at = (
                    self._auto_research_recovery_next_attempt_at(now, attempts)
                    if status == "pending"
                    else None
                )
                connection.execute(
                    """
                    UPDATE auto_research_recoveries
                    SET operation_id = ?, failure_kind = ?, retry_mode = ?, attempts = ?,
                        max_attempts = ?, status = ?, next_attempt_at = ?, diagnostic = ?,
                        admitted_operation_id = CASE WHEN ? = 'pending' THEN NULL
                                                     ELSE admitted_operation_id END,
                        updated_at = ?
                    WHERE recovery_id = ?
                    """,
                    (
                        operation_id,
                        failure_kind,
                        retry_mode,
                        attempts,
                        max_attempts,
                        status,
                        next_attempt_at,
                        detail,
                        status,
                        now,
                        recovery_id,
                    ),
                )
            stored = connection.execute(
                "SELECT * FROM auto_research_recoveries WHERE recovery_id = ?",
                (recovery_id,),
            ).fetchone()
        assert stored is not None
        return self._auto_research_recovery_record(stored)

    def blocked_provider_auth_recoveries(self) -> list[AutoResearchRecoveryRecord]:
        with self.connection() as connection:
            rows = connection.execute("""
                SELECT recovery.* FROM auto_research_recoveries AS recovery
                JOIN episodes AS episode USING (episode_id)
                WHERE recovery.status = 'blocked' AND recovery.failure_kind = 'provider_auth'
                  AND episode.status = 'running'
            """).fetchall()
        return [self._auto_research_recovery_record(row) for row in rows]

    def release_provider_auth_recoveries(self, tasks: list[tuple[str, str]]) -> list[str]:
        released = []
        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for episode_id, operation_id in tasks:
                rows = connection.execute(
                    """
                    UPDATE auto_research_recoveries
                    SET status = 'pending', retry_mode = 'exact', next_attempt_at = ?, updated_at = ?
                    WHERE episode_id = ? AND operation_id = ?
                      AND status = 'blocked' AND failure_kind = 'provider_auth'
                      AND EXISTS (SELECT 1 FROM episodes WHERE episode_id = ? AND status = 'running')
                    RETURNING recovery_id
                """,
                    (now, now, episode_id, operation_id, episode_id),
                ).fetchall()
                released.extend(row[0] for row in rows)
        return released

    def due_auto_research_recoveries(
        self, *, as_of: str | None = None
    ) -> list[AutoResearchRecoveryRecord]:
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT recovery.* FROM auto_research_recoveries AS recovery
                JOIN episodes AS episode ON episode.episode_id = recovery.episode_id
                WHERE recovery.status = 'pending' AND recovery.next_attempt_at <= ?
                  AND episode.status IN ('running', 'stopping')
                ORDER BY recovery.next_attempt_at, recovery.created_at, recovery.recovery_id
                """,
                (as_of or self.now(),),
            ).fetchall()
        return [self._auto_research_recovery_record(row) for row in rows]

    def detach_auto_research_for_restore(
        self,
        connection: sqlite3.Connection,
        *,
        diagnostic: str,
        now: str,
    ) -> None:
        """Block automatic recovery and stop every captured live Auto-research parent."""

        if not connection.in_transaction:
            raise ValueError("restored Auto-research detachment requires an active transaction")
        detail = " ".join(diagnostic.split())[:2000]
        if not detail:
            raise ValueError("restored Auto-research detachment requires a diagnostic")
        _required_timestamp(now)
        connection.execute(
            """
            UPDATE auto_research_recoveries
            SET status = 'blocked', next_attempt_at = NULL, diagnostic = ?, updated_at = ?
            WHERE status = 'pending'
            """,
            (detail, now),
        )
        episodes = connection.execute(
            """
            SELECT * FROM episodes
            WHERE mode = 'auto_research'
              AND status IN ('queued', 'running', 'stopping', 'wrapping_up')
            ORDER BY episode_id
            """
        ).fetchall()
        for episode in episodes:
            episode_id = str(episode["episode_id"])
            receipt_json, receipt_sha256 = compact_episode_receipt(
                {
                    "diagnostic": detail,
                    "ending": "stopped",
                    "episode_id": episode_id,
                    "reason": "restore",
                }
            )
            wrapup = connection.execute(
                "SELECT * FROM episode_wrapups WHERE episode_id = ?",
                (episode_id,),
            ).fetchone()
            if wrapup is None:
                concluding = connection.execute(
                    """
                    SELECT operation_id FROM episode_invocations
                    WHERE episode_id = ? ORDER BY invocation_number DESC LIMIT 1
                    """,
                    (episode_id,),
                ).fetchone()
                self._insert_episode_wrapup(
                    connection,
                    EpisodeWrapupRecord(
                        episode_id=episode_id,
                        ending="stopped",
                        partial=True,
                        concluding_operation_id=(
                            str(concluding["operation_id"]) if concluding is not None else None
                        ),
                        receipt_json=receipt_json,
                        receipt_sha256=receipt_sha256,
                        state="skipped",
                        diagnostic=detail,
                        created_at=now,
                        updated_at=now,
                        finished_at=now,
                    ),
                )
            else:
                if wrapup["state"] not in {"pending", "running"}:
                    raise EpisodeReportConflict(
                        "a nonterminal restored Auto-research episode has a terminal report wrap-up"
                    )
                connection.execute(
                    """
                    UPDATE episode_wrapups
                    SET ending = 'stopped', partial = 1, native_session_id = NULL,
                        stage_machine_id = NULL, stage_root = NULL, receipt_json = ?,
                        receipt_sha256 = ?, state = 'skipped', diagnostic = ?,
                        updated_at = ?, finished_at = COALESCE(finished_at, ?)
                    WHERE episode_id = ?
                    """,
                    (receipt_json, receipt_sha256, detail, now, now, episode_id),
                )
            connection.execute(
                """
                UPDATE episodes
                SET status = 'stopped', stop_requested_at = COALESCE(stop_requested_at, ?),
                    stop_initiated_by = CASE WHEN stop_requested_at IS NULL
                        THEN 'system:restore' ELSE stop_initiated_by END,
                    stop_settled_at = COALESCE(stop_settled_at, ?), ending = 'stopped',
                    ending_diagnostic = ?, wrapup_state = 'skipped', wrapup_error = NULL,
                    updated_at = ?, ended_at = COALESCE(ended_at, ?)
                WHERE episode_id = ?
                """,
                (now, now, detail, now, now, episode_id),
            )
            append_episode_ended(connection, episode_id, now)

    def auto_research_recovery(self, recovery_id: str) -> AutoResearchRecoveryRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM auto_research_recoveries WHERE recovery_id = ?",
                (recovery_id,),
            ).fetchone()
        return self._auto_research_recovery_record(row) if row is not None else None

    def auto_research_recoveries(
        self, episode_id: str, *, newest: int | None = None
    ) -> list[AutoResearchRecoveryRecord]:
        """Read an episode's recovery history in creation order.

        ``newest`` keeps only the most recently updated rows, since a recovery is
        an event at its last update, not at its creation.
        """
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM ("
                "SELECT * FROM auto_research_recoveries WHERE episode_id = ? "
                "ORDER BY updated_at DESC, recovery_id DESC"
                + (" LIMIT ?" if newest is not None else "")
                + ") ORDER BY created_at, recovery_id",
                (episode_id,) if newest is None else (episode_id, newest),
            ).fetchall()
        return [self._auto_research_recovery_record(row) for row in rows]

    def auto_research_control_recovery(
        self, episode_id: str, operation_id: str
    ) -> AutoResearchRecoveryRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM auto_research_recoveries
                WHERE episode_id = ?
                  AND (operation_id = ? OR admitted_operation_id = ?)
                ORDER BY updated_at DESC, recovery_id DESC LIMIT 1
                """,
                (episode_id, operation_id, operation_id),
            ).fetchone()
        return self._auto_research_recovery_record(row) if row is not None else None

    def auto_research_task_recovery_child(self, operation_id: str) -> AgentTaskRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT child.* FROM graph_runs AS parent
                JOIN graph_runs AS child ON child.parent_operation_id = parent.operation_id
                JOIN auto_research_invocations AS parent_invocation
                  ON parent_invocation.operation_id = parent.operation_id
                JOIN auto_research_invocations AS child_invocation
                  ON child_invocation.operation_id = child.operation_id
                WHERE parent.operation_id = ?
                  AND child.episode_id = parent.episode_id
                  AND child.attempt = parent.attempt + 1
                  AND child_invocation.actor_operation_id = parent_invocation.actor_operation_id
                LIMIT 1
                """,
                (operation_id,),
            ).fetchone()
        return self._agent_task_record(row) if row is not None else None

    def release_settled_auto_research_recovery(
        self, operation_id: str
    ) -> tuple[AutoResearchRecoveryStatus, int] | None:
        """Retire a verdict the ladder reached, for an attempt a human is starting.

        A blocked or exhausted row judges the failure that produced it, and a
        human Retry is the answer that verdict was waiting for. Left settled, it
        would keep the run parked on a failure that is no longer the current one
        and deny the next, different one its bounded ladder.

        This runs before the attempt exists. The new turn can settle the instant
        it is spawned, and its settlement is what writes the next verdict, so
        releasing afterwards would either miss the row it had already moved or
        overwrite the answer that turn had just given. Running first means it
        can also run for an attempt that never starts, so it returns the verdict
        it retired for `restore_settled_auto_research_recovery` to put back.
        """

        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT status, attempts FROM auto_research_recoveries
                WHERE status IN ('blocked', 'exhausted')
                  AND (operation_id = ? OR admitted_operation_id = ?)
                ORDER BY updated_at DESC LIMIT 1
                """,
                (operation_id, operation_id),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """
                UPDATE auto_research_recoveries
                SET status = 'admitted', next_attempt_at = NULL, attempts = 0,
                    updated_at = ?
                WHERE status IN ('blocked', 'exhausted')
                  AND (operation_id = ? OR admitted_operation_id = ?)
                """,
                (now, operation_id, operation_id),
            )
        return (
            TypeAdapter(AutoResearchRecoveryStatus).validate_python(row["status"]),
            int(row["attempts"]),
        )

    def restore_settled_auto_research_recovery(
        self,
        operation_id: str,
        released: tuple[AutoResearchRecoveryStatus, int],
    ) -> None:
        """Put a verdict back when the Retry it was retired for never started.

        A released row names no attempt, and an episode whose orchestrator failed
        with a recovery that names no attempt is never quiescent, so a Stop after
        a refused Retry would wait on a turn that does not exist. Matching the
        zeroed attempt count is what proves nothing has happened since the
        release; the row may still name the child of an earlier automatic one.
        """

        status, attempts = released
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                UPDATE auto_research_recoveries
                SET status = ?, attempts = ?, updated_at = ?
                WHERE status = 'admitted' AND attempts = 0
                  AND (operation_id = ? OR admitted_operation_id = ?)
                """,
                (status, attempts, self.now(), operation_id, operation_id),
            )

    def complete_auto_research_recovery(
        self,
        recovery_id: str,
        *,
        admitted_operation_id: str | None = None,
        expected_operation_id: str | None = None,
    ) -> AutoResearchRecoveryRecord:
        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            updated = connection.execute(
                """
                UPDATE auto_research_recoveries
                SET attempts = attempts + 1, status = 'admitted', next_attempt_at = NULL,
                    admitted_operation_id = COALESCE(?, admitted_operation_id), updated_at = ?
                WHERE recovery_id = ? AND status = 'pending' AND attempts < max_attempts
                  AND (? IS NULL OR operation_id = ?)
                """,
                (
                    admitted_operation_id,
                    now,
                    recovery_id,
                    expected_operation_id,
                    expected_operation_id,
                ),
            ).rowcount
            row = connection.execute(
                "SELECT * FROM auto_research_recoveries WHERE recovery_id = ?",
                (recovery_id,),
            ).fetchone()
            if row is None:
                raise KeyError(recovery_id)
            if updated != 1:
                already_admitted = (
                    row["status"] == "admitted"
                    and (
                        expected_operation_id is None
                        or row["operation_id"] == expected_operation_id
                    )
                    and (
                        admitted_operation_id is None
                        or row["admitted_operation_id"] == admitted_operation_id
                    )
                )
                # The launched child may fail immediately and schedule its next
                # attempt before the admitting thread reaches this checkpoint.
                # Its exact operation id and consumed attempt prove this same
                # admission already happened; do not count or reject it twice.
                already_settled = (
                    admitted_operation_id is not None
                    and row["operation_id"] == admitted_operation_id
                    and int(row["attempts"]) > 0
                )
                if not already_admitted and not already_settled:
                    raise ValueError("Auto-research recovery is no longer pending")
        return self._auto_research_recovery_record(row)

    def defer_auto_research_recovery(
        self, recovery_id: str, *, diagnostic: str
    ) -> AutoResearchRecoveryRecord:
        now = self.now()
        detail = " ".join(diagnostic.split())[:2000] or "Auto-research recovery attempt failed."
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM auto_research_recoveries WHERE recovery_id = ?",
                (recovery_id,),
            ).fetchone()
            if row is None:
                raise KeyError(recovery_id)
            if row["status"] != "pending":
                return self._auto_research_recovery_record(row)
            attempts = int(row["attempts"]) + 1
            exhausted = attempts >= int(row["max_attempts"])
            next_attempt_at = (
                None if exhausted else self._auto_research_recovery_next_attempt_at(now, attempts)
            )
            connection.execute(
                """
                UPDATE auto_research_recoveries
                SET attempts = ?, status = ?, next_attempt_at = ?, diagnostic = ?, updated_at = ?
                WHERE recovery_id = ? AND status = 'pending'
                """,
                (
                    attempts,
                    "exhausted" if exhausted else "pending",
                    next_attempt_at,
                    detail,
                    now,
                    recovery_id,
                ),
            )
            stored = connection.execute(
                "SELECT * FROM auto_research_recoveries WHERE recovery_id = ?",
                (recovery_id,),
            ).fetchone()
        assert stored is not None
        return self._auto_research_recovery_record(stored)

    def _auto_research_recovery_next_attempt_at(self, now: str, attempts: int) -> str:
        parsed = self._parse_time(now)
        assert parsed is not None
        delay = WATCHER_ERROR_BACKOFF_SECONDS[min(attempts, len(WATCHER_ERROR_BACKOFF_SECONDS) - 1)]
        return (parsed + timedelta(seconds=delay)).isoformat()

    def auto_research_recovery_candidates(self) -> list[AgentTaskRecord]:
        with self.connection() as connection:
            rows = connection.execute(
                f"{_UNSETTLED_ORCHESTRATOR_FAILURES} ORDER BY run.created_at, run.operation_id"
            ).fetchall()
        return [self._agent_task_record(row) for row in rows]

    def abandon_auto_research_recovery(
        self, operation_id: str, *, diagnostic: str
    ) -> AgentTaskRecord:
        detail = " ".join(diagnostic.split())[:2000]
        if not detail:
            raise ValueError("recovery abandonment requires a diagnostic")
        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._abandon_auto_research_recovery_in_connection(
                connection,
                operation_id,
                diagnostic=detail,
                now=now,
            )
        stored = self.agent_task(operation_id)
        assert stored is not None
        return stored

    def abandon_auto_research_recovery_and_settle_if_stopping(
        self,
        operation_id: str,
        *,
        diagnostic: str,
    ) -> EpisodeRecord | None:
        """Atomically abandon known-unusable recovery only behind a durable Stop."""

        detail = " ".join(diagnostic.split())[:2000]
        if not detail:
            raise ValueError("recovery abandonment requires a diagnostic")
        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            episode_id = self._auto_research_recovery_episode_id_in_connection(
                connection,
                operation_id,
            )
            episode = self._load_auto_research_episode(connection, episode_id)
            if episode.stop_requested_at is None:
                return None
            self._abandon_auto_research_recovery_in_connection(
                connection,
                operation_id,
                diagnostic=detail,
                now=now,
            )
            if self._auto_research_is_quiescent_in_connection(connection, episode_id):
                return self._mark_episode_stop_skipped_in_connection(
                    connection,
                    episode_id,
                    diagnostic=detail,
                    now=now,
                )
            return episode

    @staticmethod
    def _auto_research_recovery_episode_id_in_connection(
        connection: sqlite3.Connection,
        operation_id: str,
    ) -> str:
        row = connection.execute(
            """
            SELECT run.status, invocation.episode_id
            FROM graph_runs AS run
            JOIN auto_research_invocations AS invocation
              ON invocation.operation_id = run.operation_id
            WHERE run.operation_id = ?
            """,
            (operation_id,),
        ).fetchone()
        if row is None:
            raise KeyError(operation_id)
        if row["status"] not in {"paused", "interrupted", "failed"}:
            raise ValueError("only a paused, interrupted, or failed task can be abandoned")
        return str(row["episode_id"])

    def _abandon_auto_research_recovery_in_connection(
        self,
        connection: sqlite3.Connection,
        operation_id: str,
        *,
        diagnostic: str,
        now: str,
    ) -> str:
        episode_id = self._auto_research_recovery_episode_id_in_connection(
            connection,
            operation_id,
        )
        connection.execute(
            """
            INSERT INTO graph_run_receipts (
                operation_id, created_at, tier, category, payload_json
            ) SELECT ?, ?, 'diagnostic', 'auto_research_recovery_abandoned', ?
              WHERE NOT EXISTS (
                SELECT 1 FROM graph_run_receipts
                WHERE operation_id = ?
                  AND category = 'auto_research_recovery_abandoned'
              )
            """,
            (
                operation_id,
                now,
                json.dumps({"diagnostic": diagnostic}, separators=(",", ":")),
                operation_id,
            ),
        )
        connection.execute(
            """
            UPDATE auto_research_recoveries
            SET status = 'blocked', next_attempt_at = NULL, diagnostic = ?, updated_at = ?
            WHERE operation_id = ? OR admitted_operation_id = ?
            """,
            (diagnostic, now, operation_id, operation_id),
        )
        return episode_id

    def settle_auto_research_watchers(self, episode_id: str) -> int:
        """Retain every current Auto watcher once any parent ending is fenced."""

        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return self._settle_auto_research_watchers_in_connection(
                connection,
                episode_id=episode_id,
                now=now,
            )

    def request_auto_research_stop_and_settle_watchers(
        self, episode_id: str, *, initiated_by: str | None = None
    ) -> EpisodeRecord:
        """Persist Auto-research Stop and retire its watchers in one transaction."""

        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            episode = self._request_episode_stop_in_connection(
                connection, episode_id, now=now, initiated_by=initiated_by
            )
            children = connection.execute(
                """
                SELECT child.episode_id FROM auto_research_child_experiments AS route
                JOIN episodes AS child ON child.episode_id = route.child_episode_id
                WHERE route.auto_research_episode_id = ? AND child.ending IS NULL
                  AND child.status IN ('queued', 'running', 'stopping')
                """,
                (episode_id,),
            ).fetchall()
            for child in children:
                self._request_episode_stop_in_connection(
                    connection, str(child["episode_id"]), now=now, initiated_by=initiated_by
                )
            self._settle_auto_research_watchers_in_connection(
                connection,
                episode_id=episode_id,
                now=now,
            )
        return episode

    def fence_auto_research_ending_and_settle_watchers(
        self,
        episode_id: str,
        ending: EpisodeEnding,
        *,
        diagnostic: str | None = None,
    ) -> EpisodeRecord:
        """Fence an Auto-research ending and settle its watcher delivery atomically."""

        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            episode = self._fence_episode_ending_in_connection(
                connection,
                episode_id,
                ending,
                diagnostic=diagnostic,
                now=now,
            )
            self._settle_auto_research_watchers_in_connection(
                connection,
                episode_id=episode_id,
                now=now,
            )
        return episode

    def _settle_auto_research_watchers_in_connection(
        self,
        connection: sqlite3.Connection,
        *,
        episode_id: str,
        now: str,
    ) -> int:
        episode = self._load_auto_research_episode(connection, episode_id)
        if episode.stop_requested_at is None and episode.ending is None:
            raise EpisodeNotRunning("the episode ending fence must be durable first")
        stopped = episode.stop_requested_at is not None
        if stopped:
            reason = "Auto-research episode stopped."
        else:
            reason = f"Auto-research episode ended ({episode.ending})."
        retain_child_observers = episode.ending == "exhausted" and not stopped
        return cast("AppStore", self)._cancel_where(
            """
            (
                origin_turn_id IN (SELECT operation_id FROM graph_runs WHERE episode_id = ?)
                OR (? AND (
                    origin_turn_id IN (
                        SELECT run.operation_id FROM graph_runs AS run
                        JOIN auto_research_child_experiments AS route
                          ON route.child_episode_id = run.episode_id
                        WHERE route.auto_research_episode_id = ?
                    )
                    OR agent_id IN (
                        SELECT state.chat_id FROM experiment_episode_state AS state
                        JOIN auto_research_child_experiments AS route
                          ON route.child_episode_id = state.episode_id
                        WHERE route.auto_research_episode_id = ?
                    )
                ))
            )
            AND NOT (? AND origin_turn_id IN (
                SELECT operation_id FROM auto_research_child_work_attempts
            ))
            """,
            (episode_id, stopped, episode_id, episode_id, retain_child_observers),
            by="rcp",
            reason=reason,
            connection=connection,
            at=episode.stop_requested_at or episode.updated_at or now,
        )

    def auto_research_is_quiescent(self, episode_id: str) -> bool:
        """Whether all mode tasks are settled enough for the generic ending manager."""

        with self.connection() as connection:
            return self._auto_research_is_quiescent_in_connection(connection, episode_id)

    def auto_research_report_has_later_child_work(self, episode_id: str) -> bool:
        """Detect old report snapshots taken before a child Experiment settled."""

        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT wrapup.created_at AS frozen_at, task.finished_at,
                       child.ended_at AS child_ended_at,
                       task.rowid > report.rowid AS later_task
                FROM episode_wrapups AS wrapup
                JOIN graph_runs AS report
                  ON report.operation_id = wrapup.allocation_operation_id
                JOIN auto_research_child_experiments AS route
                  ON route.auto_research_episode_id = wrapup.episode_id
                JOIN episodes AS child ON child.episode_id = route.child_episode_id
                JOIN graph_runs AS task ON task.episode_id = child.episode_id
                WHERE wrapup.episode_id = ?
                """,
                (episode_id,),
            ).fetchall()
        for row in rows:
            frozen_at = self._parse_time(row["frozen_at"])
            assert frozen_at is not None
            if row["later_task"] or any(
                (finished := self._parse_time(row[field])) is not None and finished > frozen_at
                for field in ("finished_at", "child_ended_at")
            ):
                return True
        return False

    @staticmethod
    def _auto_research_is_quiescent_in_connection(
        connection: sqlite3.Connection,
        episode_id: str,
    ) -> bool:
        rows = connection.execute(
            """
            SELECT run.operation_id, run.status,
                   COALESCE(invocation.role, CASE WHEN run.kind='branch_merge' THEN 'merge' ELSE 'experiment' END) AS role,
                   experiment.ending AS experiment_ending,
                   EXISTS (
                     SELECT 1 FROM graph_runs AS child
                     WHERE child.parent_operation_id = run.operation_id
                       AND child.episode_id = run.episode_id
                       AND child.attempt = run.attempt + 1
                   ) AS has_recovery_child,
                   EXISTS (
                     SELECT 1 FROM graph_run_receipts AS receipt
                     WHERE receipt.operation_id = run.operation_id
                       AND receipt.category IN (
                         'auto_research_recovery_abandoned', 'experiment_recovery_abandoned'
                       )
                   ) AS recovery_abandoned,
                   EXISTS (
                     SELECT 1 FROM graph_run_receipts AS receipt
                     WHERE receipt.operation_id = run.operation_id
                       AND receipt.category = 'auto_research_orchestrator_failure'
                   ) AS terminal_failure,
                   (
                     SELECT recovery.status FROM auto_research_recoveries AS recovery
                     WHERE recovery.episode_id = invocation.episode_id
                       AND (recovery.operation_id = run.operation_id
                            OR recovery.admitted_operation_id = run.operation_id)
                     ORDER BY recovery.updated_at DESC LIMIT 1
                   ) AS recovery_status
            FROM graph_runs AS run
            LEFT JOIN auto_research_invocations AS invocation
              ON invocation.operation_id = run.operation_id
            LEFT JOIN auto_research_child_experiments AS route
              ON route.child_episode_id = run.episode_id
            LEFT JOIN episodes AS experiment ON experiment.episode_id = route.child_episode_id
            WHERE (invocation.episode_id = ? OR route.auto_research_episode_id = ?
                   OR (run.episode_id = ? AND run.kind = 'branch_merge'
                       AND json_extract(run.request_json, '$.merge_binding.dispatcher_episode_id') = ?))
            """,
            (episode_id, episode_id, episode_id, episode_id),
        ).fetchall()
        for row in rows:
            if row["has_recovery_child"] or row["recovery_abandoned"] or row["terminal_failure"]:
                continue
            status = str(row["status"])
            if status in ACTIVE_AGENT_TASK_STATUSES or status == "paused":
                return False
            if status in {"failed", "interrupted"} and (
                (
                    row["role"] == "orchestrator"
                    and row["recovery_status"] not in {"blocked", "exhausted"}
                )
                or (row["role"] == "experiment" and row["experiment_ending"] is None)
                or (row["role"] == "merge" and status == "interrupted")
            ):
                return False
        return True

    def record_episode_message(
        self, record: AutoResearchMessageRecord
    ) -> AutoResearchMessageRecord:
        if record.recipient_kind == "actor":
            return self.record_auto_research_message(record)
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            episode = connection.execute(
                "SELECT * FROM episodes WHERE episode_id=?", (record.episode_id,)
            ).fetchone()
            if episode is None:
                raise KeyError(record.episode_id)
            paused_for_human = (
                episode["ending"] == "human_pause"
                and record.sender_role == "human"
                and connection.execute(
                    "SELECT 1 FROM episodes WHERE continues_episode_id=?", (record.episode_id,)
                ).fetchone()
                is None
            )
            if record.recipient_kind == "episode" and (
                episode["control_node_id"] is None
                or episode["stop_requested_at"] is not None
                or not (
                    paused_for_human
                    or (episode["status"] in {"queued", "running"} and episode["ending"] is None)
                )
            ):
                raise EpisodeNotRunning("episode_not_running")
            existing = connection.execute(
                "SELECT * FROM auto_research_messages WHERE message_id=?", (record.message_id,)
            ).fetchone()
            if existing is not None:
                return self._auto_research_message_record(existing)
            self._insert_auto_research_message(connection, record)
        return record

    def pending_episode_mail(
        self, recipient_kind: str, recipient_id: str
    ) -> list[AutoResearchMessageRecord]:
        with self.connection() as connection:
            scope, params, _claimable = self._episode_mail_scope(
                connection, recipient_kind, recipient_id
            )
            rows = connection.execute(
                f"SELECT * FROM auto_research_messages WHERE recipient_kind=? AND {scope} "
                "AND delivered_at IS NULL ORDER BY created_at,message_id LIMIT ?",
                (recipient_kind, *params, AUTO_RESEARCH_MAIL_MAX_MESSAGES),
            ).fetchall()
        return [self._auto_research_message_record(row) for row in rows]

    @staticmethod
    def _episode_mail_scope(
        connection: sqlite3.Connection, recipient_kind: str, recipient_id: str
    ) -> tuple[str, tuple[str, ...], bool]:
        """Where a recipient's mail lives, and whether a new batch may be claimed now.

        An Experiment's mail is addressed to the chain: a message accepted during
        the final invocation of one episode reaches the invocation of its
        human-authorized continuation. A Stop-fenced episode claims nothing new.
        """
        if recipient_kind == "chat":
            return "recipient_chat_id=?", (recipient_id,), True
        if recipient_kind != "episode":
            raise ValueError("mail_recipient_invalid")
        rows = connection.execute(
            """WITH RECURSIVE chain(episode_id, continues_episode_id) AS (
                SELECT episode_id, continues_episode_id FROM episodes WHERE episode_id=?
                UNION
                SELECT episode.episode_id, episode.continues_episode_id
                FROM episodes AS episode JOIN chain
                  ON episode.episode_id=chain.continues_episode_id
            ) SELECT episode_id FROM chain""",
            (recipient_id,),
        ).fetchall()
        current = connection.execute(
            "SELECT stop_requested_at,ending FROM episodes WHERE episode_id=?", (recipient_id,)
        ).fetchone()
        chain = tuple(row[0] for row in rows) or (recipient_id,)
        claimable = (
            current is not None
            and current["stop_requested_at"] is None
            and current["ending"] is None
        )
        return f"episode_id IN ({','.join('?' for _ in chain)})", chain, claimable

    def episode_mail_claim_prefix(
        self,
        rows: Sequence[sqlite3.Row],
        recipient_kind: str,
        recipient_id: str,
        operation_id: str,
        delivered_at: str,
    ) -> list[sqlite3.Row]:
        from rcp.limits import AUTO_RESEARCH_MAIL_MAX_BYTES

        selected: list[sqlite3.Row] = []
        messages: list[dict[str, object]] = []
        for row in rows:
            message = self._auto_research_message_record(row).model_dump(mode="json")
            message.update(delivery_operation_id=operation_id, delivered_at=delivered_at)
            envelope = {
                "version": 1,
                "recipient_kind": recipient_kind,
                "recipient_id": recipient_id,
                "delivery_operation_id": operation_id,
                "graph_authority": "none",
                "epistemic_status": "hearsay",
                "messages": [*messages, message],
            }
            if (
                len(
                    (
                        json.dumps(envelope, ensure_ascii=False, separators=(",", ":")) + "\n"
                    ).encode()
                )
                > AUTO_RESEARCH_MAIL_MAX_BYTES
            ):
                if not selected:
                    raise ValueError("episode_mail_item_too_large")
                break
            messages.append(message)
            selected.append(row)
        return selected

    def claim_episode_mail(
        self, recipient_kind: str, recipient_id: str, lineage: Sequence[str]
    ) -> list[AutoResearchMessageRecord]:
        """Re-render a batch this turn's lineage already claimed, or claim the next one."""
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            scope, params, claimable = self._episode_mail_scope(
                connection, recipient_kind, recipient_id
            )
            claimed_sql = (
                f"SELECT * FROM auto_research_messages WHERE recipient_kind=? AND {scope} "
                f"AND delivery_operation_id IN ({','.join('?' for _ in lineage)}) "
                "ORDER BY created_at,message_id LIMIT ?"
            )
            claimed_params = (recipient_kind, *params, *lineage, AUTO_RESEARCH_MAIL_MAX_MESSAGES)
            rows = connection.execute(claimed_sql, claimed_params).fetchall()
            if not rows and claimable:
                self._claim_next_episode_mail(
                    connection, recipient_kind, recipient_id, scope, params, lineage[0]
                )
                rows = connection.execute(claimed_sql, claimed_params).fetchall()
        return [self._auto_research_message_record(row) for row in rows]

    def claim_steered_episode_mail(
        self, recipient_kind: str, recipient_id: str, operation_id: str
    ) -> list[AutoResearchMessageRecord]:
        """Claim the recipient's next mail batch for a steer into its running turn."""
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            scope, params, claimable = self._episode_mail_scope(
                connection, recipient_kind, recipient_id
            )
            if not claimable:
                return []
            message_ids = self._claim_next_episode_mail(
                connection, recipient_kind, recipient_id, scope, params, operation_id
            )
            rows = connection.execute(
                f"SELECT * FROM auto_research_messages WHERE message_id IN "
                f"({','.join('?' for _ in message_ids)}) ORDER BY created_at,message_id",
                message_ids,
            ).fetchall()
        return [self._auto_research_message_record(row) for row in rows]

    def release_steered_episode_mail(self, message_ids: Sequence[str], operation_id: str) -> None:
        """Return mail a refused steer claimed to the recipient's next turn."""
        with self.connection() as connection:
            connection.executemany(
                "UPDATE auto_research_messages SET delivered_at=NULL,delivery_operation_id=NULL "
                "WHERE message_id=? AND delivery_operation_id=?",
                [(message_id, operation_id) for message_id in message_ids],
            )

    def _claim_next_episode_mail(
        self,
        connection: sqlite3.Connection,
        recipient_kind: str,
        recipient_id: str,
        scope: str,
        params: tuple[str, ...],
        operation_id: str,
    ) -> list[str]:
        now = self.now()
        rows = self.episode_mail_claim_prefix(
            connection.execute(
                f"SELECT * FROM auto_research_messages WHERE recipient_kind=? "
                f"AND {scope} AND delivered_at IS NULL "
                "ORDER BY created_at,message_id LIMIT ?",
                (recipient_kind, *params, AUTO_RESEARCH_MAIL_MAX_MESSAGES),
            ).fetchall(),
            recipient_kind,
            recipient_id,
            operation_id,
            now,
        )
        message_ids = [str(row["message_id"]) for row in rows]
        connection.executemany(
            "UPDATE auto_research_messages SET delivered_at=?,delivery_operation_id=?,"
            "delivery_diagnostic=NULL WHERE message_id=? AND delivered_at IS NULL",
            [(now, operation_id, message_id) for message_id in message_ids],
        )
        return message_ids

    def release_failed_wake_mail(self, operation_id: str | None = None) -> int:
        """Return mail failed or interrupted chat wakes claimed, one wake or all, to the next turn."""
        with self.connection() as connection:
            return connection.execute(
                "UPDATE auto_research_messages SET delivered_at=NULL,delivery_operation_id=NULL "
                "WHERE recipient_kind='chat' AND delivered_at IS NOT NULL "
                "AND (? IS NULL OR delivery_operation_id=?) AND EXISTS ("
                "SELECT 1 FROM graph_runs WHERE operation_id=delivery_operation_id "
                "AND status IN ('failed','interrupted') "
                "AND json_extract(request_json,'$.chat_wake') IS NOT NULL)",
                (operation_id, operation_id),
            ).rowcount

    def pending_chat_mail_recipients(
        self, after: tuple[str, str, str] = ("", "", "")
    ) -> list[tuple[str, str, str]]:
        """One keyset page of chats with pending mail, the longest-waiting first.

        Each row is (oldest pending item time, project, chat); pass the last row
        back as ``after`` for the next page.
        """
        from rcp.limits import CHAT_MAIL_RECONCILE_LIMIT

        with self.connection() as connection:
            return [
                (row[0], row[1], row[2])
                for row in connection.execute(
                    "SELECT MIN(mail.created_at) AS oldest,episode.project_id,"
                    "mail.recipient_chat_id FROM auto_research_messages AS mail "
                    "JOIN episodes AS episode ON episode.episode_id=mail.episode_id "
                    "WHERE mail.recipient_kind='chat' AND mail.delivered_at IS NULL "
                    "GROUP BY episode.project_id,mail.recipient_chat_id "
                    "HAVING (oldest,episode.project_id,mail.recipient_chat_id)>(?,?,?) "
                    "ORDER BY oldest,episode.project_id,mail.recipient_chat_id LIMIT ?",
                    (*after, CHAT_MAIL_RECONCILE_LIMIT),
                )
            ]

    def episodes_with_pending_mail(self) -> list[str]:
        """Open episodes holding undelivered mail, the longest-waiting first."""
        with self.connection() as connection:
            return [
                row[0]
                for row in connection.execute(
                    "SELECT mail.episode_id FROM auto_research_messages AS mail "
                    "JOIN episodes AS episode ON episode.episode_id=mail.episode_id "
                    "WHERE mail.recipient_kind='episode' AND mail.delivered_at IS NULL "
                    "AND episode.ended_at IS NULL "
                    "GROUP BY mail.episode_id ORDER BY MIN(mail.created_at),mail.episode_id"
                )
            ]

    def claimed_episode_mail(self, operation_id: str) -> list[AutoResearchMessageRecord]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM auto_research_messages WHERE delivery_operation_id=? "
                "AND recipient_kind IN ('chat','episode') ORDER BY created_at,message_id LIMIT ?",
                (operation_id, AUTO_RESEARCH_MAIL_MAX_MESSAGES),
            ).fetchall()
        return [self._auto_research_message_record(row) for row in rows]

    def record_episode_mail_diagnostic(self, message_ids: Sequence[str], code: str) -> None:
        """Keep the latest delivery refusal on the items it held back; repeats are no-ops."""
        if not message_ids:
            return
        with self.connection() as connection:
            connection.execute(
                "UPDATE auto_research_messages SET delivery_diagnostic=? "
                f"WHERE message_id IN ({','.join('?' for _ in message_ids)}) "
                "AND delivery_diagnostic IS NOT ?",
                (code, *message_ids, code),
            )

    def record_auto_research_message(
        self, record: AutoResearchMessageRecord
    ) -> AutoResearchMessageRecord:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            episode = connection.execute(
                """
                SELECT * FROM episodes
                WHERE episode_id = ? AND mode = 'auto_research'
                """,
                (record.episode_id,),
            ).fetchone()
            if episode is None:
                raise KeyError(record.episode_id)
            recipient = connection.execute(
                """
                SELECT role, actor_operation_id FROM auto_research_invocations
                WHERE episode_id = ? AND operation_id = ?
                """,
                (record.episode_id, record.recipient_task_id),
            ).fetchone()
            child_recipient = connection.execute(
                """
                SELECT worker_id, control_node_id FROM auto_research_child_work
                WHERE episode_id = ? AND worker_id = ?
                """,
                (record.episode_id, record.recipient_task_id),
            ).fetchone()
            if recipient is None and child_recipient is None:
                raise ValueError("Auto-research mail recipient is outside the episode")
            if recipient is not None and child_recipient is not None:
                raise ValueError("Auto-research mail recipient identity is ambiguous")
            if record.sender_role == "human":
                if episode["status"] != "running" or episode["ending"] is not None:
                    raise EpisodeNotRunning("the episode is not accepting new human mail")
                if record.sender_task_id is not None:
                    raise ValueError("a human Auto-research message cannot claim a task sender")
                if record.authorized_by is None:
                    raise ValueError("a human Auto-research message requires its sender snapshot")
                if record.recipient_task_id != episode["root_operation_id"]:
                    raise ValueError("a human may message only the Auto-research orchestrator")
            else:
                if record.sender_task_id is None:
                    raise ValueError("an agent Auto-research message must name its sender task")
                sender = connection.execute(
                    """
                    SELECT role, actor_operation_id FROM auto_research_invocations
                    WHERE episode_id = ? AND operation_id = ?
                    """,
                    (record.episode_id, record.sender_task_id),
                ).fetchone()
                child_sender = connection.execute(
                    """
                    SELECT route.episode_id, route.control_node_id
                    FROM auto_research_child_work_attempts AS attempt
                    JOIN auto_research_child_work AS route
                      ON route.worker_id = attempt.worker_id
                    WHERE attempt.operation_id = ? AND route.episode_id = ?
                    """,
                    (record.sender_task_id, record.episode_id),
                ).fetchone()
                if sender is not None and child_sender is not None:
                    raise ValueError("Auto-research mail sender identity is ambiguous")
                if child_sender is not None:
                    if record.sender_role != "worker":
                        raise ValueError("ordinary child Work mail must use the worker role")
                    if record.recipient_task_id != episode["root_operation_id"]:
                        raise ValueError(
                            "an ordinary child Work attempt may reply only to its orchestrator"
                        )
                    if record.control_node_id not in {
                        None,
                        child_sender["control_node_id"],
                    }:
                        raise ValueError("ordinary child Work mail changed its control seat")
                elif sender is None or sender["role"] != record.sender_role:
                    raise ValueError("Auto-research mail sender role does not match its task")
                elif (
                    record.sender_role == "worker"
                    and record.recipient_task_id != episode["root_operation_id"]
                ):
                    raise ValueError("a worker may reply only to the Auto-research orchestrator")
                elif record.sender_role == "orchestrator":
                    if (
                        episode["status"] != "running"
                        or episode["ending"] is not None
                        or episode["stop_requested_at"] is not None
                    ):
                        raise EpisodeNotRunning(
                            "the episode is no longer accepting orchestrator mail"
                        )
                    if sender["actor_operation_id"] != episode["root_operation_id"]:
                        raise ValueError("only the canonical orchestrator may address workers")
                    if child_recipient is not None:
                        if record.control_node_id not in {
                            None,
                            child_recipient["control_node_id"],
                        }:
                            raise ValueError(
                                "ordinary child Work mail changed its recipient control seat"
                            )
                    elif recipient is None or recipient["role"] != "worker":
                        raise ValueError("the orchestrator may address only one of its workers")
            self._insert_auto_research_message(connection, record)
        stored = self.auto_research_message(record.message_id)
        assert stored is not None
        return stored

    @staticmethod
    def _insert_auto_research_message(
        connection: sqlite3.Connection, record: AutoResearchMessageRecord
    ) -> None:
        connection.execute(
            """
            INSERT INTO auto_research_messages (
                message_id, episode_id, sender_role, sender_task_id,
                authorized_space_id, authorized_user_id, authorized_display_name,
                recipient_task_id, control_node_id, body, created_at,
                delivered_at, delivery_operation_id, recipient_kind, recipient_chat_id,
                item_kind, source_ref
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.message_id,
                record.episode_id,
                record.sender_role,
                record.sender_task_id,
                record.authorized_by.space_id if record.authorized_by is not None else None,
                record.authorized_by.user_id if record.authorized_by is not None else None,
                record.authorized_by.display_name if record.authorized_by is not None else None,
                record.recipient_task_id,
                record.control_node_id,
                record.body,
                record.created_at,
                record.delivered_at,
                record.delivery_operation_id,
                record.recipient_kind,
                record.recipient_chat_id,
                record.item_kind,
                record.source_ref,
            ),
        )

    def readdress_auto_research_question_answer(
        self, question_id: str
    ) -> AutoResearchMessageRecord | None:
        """Carry only undelivered question answers to their running continuation.

        Ordinary mail stays on its source episode. Question origins and the human
        sender remain unchanged; wake admission still owns delivery and budget.
        """
        with self.connection() as connection:
            settled, question, message = self._question_answer_mail(connection, question_id)
            if settled:
                return message
            connection.execute("BEGIN IMMEDIATE")
            settled, question, message = self._question_answer_mail(connection, question_id)
            if settled:
                return message
            assert question is not None and message is not None
            message_id = message.message_id
            episode = connection.execute(
                "SELECT * FROM episodes WHERE episode_id=?", (question["owner_id"],)
            ).fetchone()
            chain = {}
            while episode is not None:
                episode_id = str(episode["episode_id"])
                if (
                    episode_id in chain
                    or episode["project_id"] != question["project_id"]
                    or episode["mode"] != "auto_research"
                ):
                    raise ValueError("question answer mail requires its original episode chain")
                chain[episode_id] = episode
                continuation = connection.execute(
                    "SELECT * FROM episodes WHERE continues_episode_id=?", (episode_id,)
                ).fetchone()
                if continuation is None:
                    break
                episode = continuation
            source = chain.get(message.episode_id)
            if source is None or message.recipient_task_id != source["root_operation_id"]:
                raise ValueError("question answer mail is outside its original orchestrator chain")
            if (
                question["withdrawn_readonly"]
                or episode["status"] != "running"
                or episode["ending"] is not None
                or episode["stop_requested_at"] is not None
                or episode["root_operation_id"] is None
            ):
                return message
            recipient = connection.execute(
                """SELECT 1 FROM auto_research_invocations
                WHERE episode_id=? AND operation_id=? AND role='orchestrator'
                AND actor_operation_id=?""",
                (episode["episode_id"], episode["root_operation_id"], episode["root_operation_id"]),
            ).fetchone()
            if recipient is None:
                raise ValueError("the continuation has no canonical orchestrator recipient")
            connection.execute(
                """UPDATE auto_research_messages SET episode_id=?,recipient_task_id=?
                WHERE message_id=? AND delivered_at IS NULL AND delivery_operation_id IS NULL""",
                (episode["episode_id"], episode["root_operation_id"], message_id),
            )
            updated = connection.execute(
                "SELECT * FROM auto_research_messages WHERE message_id=?", (message_id,)
            ).fetchone()
            return self._auto_research_message_record(updated)

    def _question_answer_mail(
        self, connection: sqlite3.Connection, question_id: str
    ) -> tuple[bool, sqlite3.Row | None, AutoResearchMessageRecord | None]:
        """Whether readdressing is already settled, with the question and its answer mail."""
        question = connection.execute(
            "SELECT * FROM questions WHERE question_id=?", (question_id,)
        ).fetchone()
        if question is None:
            raise KeyError(question_id)
        if question["owner_kind"] != "episode" or question["state"] != "answered":
            return True, question, None
        message_id = f"question:{question_id}:answer:{question['answer_revision']}"
        row = connection.execute(
            "SELECT * FROM auto_research_messages WHERE message_id=?", (message_id,)
        ).fetchone()
        if row is None:
            return True, question, None
        message = self._auto_research_message_record(row)
        if (
            message.sender_role != "human"
            or message.sender_task_id is not None
            or message.authorized_by is None
            or message.authorized_by.model_dump() != json.loads(question["resolved_by_json"])
        ):
            raise ValueError("question answer mail must retain its human resolver")
        delivered = message.delivered_at is not None or message.delivery_operation_id is not None
        return delivered, question, message

    def auto_research_message(self, message_id: str) -> AutoResearchMessageRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM auto_research_messages WHERE message_id = ?", (message_id,)
            ).fetchone()
        return self._auto_research_message_record(row) if row is not None else None

    def agent_mail(self, project_id: str, chat_id: str, *, delivered: bool) -> list[AgentMail]:
        """Human mail to the Experiment episodes this chat runs, delivered or still waiting,
        newest window, oldest first.

        Question answers are excluded; they show on their question cards.
        """

        state = "IS NOT NULL" if delivered else "IS NULL"
        with self.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM (
                    SELECT mail.message_id, mail.authorized_display_name, mail.body,
                           mail.created_at, mail.delivered_at, mail.delivery_operation_id
                    FROM auto_research_messages AS mail
                    WHERE mail.episode_id IN (SELECT e.episode_id {_CHAT_EPISODES})
                      AND mail.recipient_kind='episode' AND mail.sender_role='human'
                      AND mail.delivered_at {state}
                      AND mail.message_id NOT LIKE 'question:%'
                    ORDER BY mail.created_at DESC, mail.message_id DESC LIMIT :limit
                ) ORDER BY created_at, message_id
                """,
                {"project": project_id, "chat": chat_id, "limit": AGENT_MAIL_DISPLAY_LIMIT},
            ).fetchall()
        return [
            AgentMail(
                message_id=row["message_id"],
                sender_name=row["authorized_display_name"] or "Member",
                body=row["body"],
                created_at=row["created_at"],
                delivered_at=row["delivered_at"],
                delivery_operation_id=row["delivery_operation_id"],
            )
            for row in rows
        ]

    def episode_lifecycle_mail(self, project_id: str, chat_id: str) -> list[EpisodeLifecycleMail]:
        """The lifecycle mail this chat's child episodes sent it, delivered or not, newest
        window, oldest first."""

        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM (
                    SELECT mail.message_id, mail.episode_id, mail.item_kind, mail.body,
                           mail.created_at
                    FROM auto_research_messages AS mail
                    JOIN episodes AS episode ON episode.episode_id = mail.episode_id
                    WHERE mail.recipient_kind='chat' AND mail.recipient_chat_id=:chat
                      AND episode.project_id=:project
                      AND mail.item_kind IN ('pause', 'ending', 'failure')
                    ORDER BY mail.created_at DESC, mail.message_id DESC LIMIT :limit
                ) ORDER BY created_at, message_id
                """,
                {"project": project_id, "chat": chat_id, "limit": AGENT_MAIL_DISPLAY_LIMIT},
            ).fetchall()
        return [
            EpisodeLifecycleMail(
                message_id=row["message_id"],
                episode_id=row["episode_id"],
                item_kind=row["item_kind"],
                ending=json.loads(row["body"]).get("ending"),
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def chat_newest_experiment_episode(self, project_id: str, chat_id: str) -> EpisodeRecord | None:
        """The newest Experiment episode this chat runs, a continuation included."""

        with self.connection() as connection:
            row = connection.execute(
                f"SELECT e.* {_CHAT_EPISODES} AND e.control_node_id IS NOT NULL "
                "ORDER BY e.created_at DESC, e.episode_id DESC LIMIT 1",
                {"project": project_id, "chat": chat_id},
            ).fetchone()
        return cast("AppStore", self)._episode_record(row) if row is not None else None

    def auto_research_messages(
        self, episode_id: str, *, newest: int | None = None
    ) -> list[AutoResearchMessageRecord]:
        """Every message oldest first, or only the `newest` of them in the same order."""

        with self.connection() as connection:
            if newest is None:
                rows = connection.execute(
                    """
                    SELECT * FROM auto_research_messages WHERE episode_id = ?
                    ORDER BY created_at, message_id
                    """,
                    (episode_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM (
                        SELECT * FROM auto_research_messages WHERE episode_id = ?
                        ORDER BY created_at DESC, message_id DESC LIMIT ?
                    ) ORDER BY created_at, message_id
                    """,
                    (episode_id, newest),
                ).fetchall()
        return [self._auto_research_message_record(row) for row in rows]

    def auto_research_message_history(
        self, episode_id: str, *, limit: int
    ) -> tuple[int, list[AutoResearchMessageRecord]]:
        if limit < 1:
            raise ValueError("Auto-research message history limit must be positive")
        with self.connection() as connection:
            total = int(
                connection.execute(
                    "SELECT COUNT(*) AS count FROM auto_research_messages WHERE episode_id = ?",
                    (episode_id,),
                ).fetchone()["count"]
            )
            rows = connection.execute(
                """
                SELECT * FROM auto_research_messages WHERE episode_id = ?
                ORDER BY created_at DESC, message_id DESC LIMIT ?
                """,
                (episode_id, limit),
            ).fetchall()
        return total, [self._auto_research_message_record(row) for row in reversed(rows)]

    def pending_auto_research_messages(
        self, episode_id: str, recipient_task_id: str
    ) -> list[AutoResearchMessageRecord]:
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM auto_research_messages
                WHERE episode_id = ? AND recipient_task_id = ? AND delivered_at IS NULL
                  AND recipient_kind = 'actor'
                ORDER BY created_at, message_id
                """,
                (episode_id, recipient_task_id),
            ).fetchall()
        return [self._auto_research_message_record(row) for row in rows]

    def mark_auto_research_messages_delivered(
        self, message_ids: list[str], *, operation_id: str
    ) -> None:
        if not message_ids:
            return
        if len(message_ids) != len(set(message_ids)):
            raise ValueError("Auto-research message ids must be unique")
        now = self.now()
        placeholders = ",".join("?" for _ in message_ids)
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                f"""
                SELECT message_id FROM auto_research_messages
                WHERE message_id IN ({placeholders}) AND delivered_at IS NULL
                """,
                message_ids,
            ).fetchall()
            if {row["message_id"] for row in rows} != set(message_ids):
                raise ValueError("Auto-research message delivery is stale or already claimed")
            connection.execute(
                f"""
                UPDATE auto_research_messages
                SET delivered_at = ?, delivery_operation_id = ?
                WHERE message_id IN ({placeholders})
                """,
                (now, operation_id, *message_ids),
            )

    def start_agent_command(
        self,
        *,
        operation_id: str,
        command_id: str,
        episode_id: str | None,
        verb: str,
        idempotency_key: str | None,
        payload: dict[str, object],
        file_snapshot: AutoResearchCommandFileRecord | None = None,
        child_admission: AutoResearchChildAdmissionRecord | None = None,
        apply_admission_limit: int | None = None,
        fork_reservation: GraphBranchRecord | None = None,
        seed_snapshot: AutoResearchCommandFileRecord | None = None,
    ) -> AgentCommandInvocationRecord:
        if not command_id or not verb:
            raise ValueError("command identity and verb must not be blank")
        if idempotency_key is not None and episode_id is None:
            raise ValueError("a mutating command key requires an episode binding")
        if file_snapshot is not None and (
            file_snapshot.command_id != command_id
            or file_snapshot.operation_id != operation_id
            or file_snapshot.episode_id != episode_id
        ):
            raise ValueError("the command file snapshot does not match its command binding")
        if child_admission is not None and child_admission.episode_id != episode_id:
            raise ValueError("the child admission does not match its command episode")
        if apply_admission_limit is not None and (
            verb != "apply"
            or idempotency_key is None
            or child_admission is not None
            or apply_admission_limit < 1
        ):
            raise ValueError("an Apply admission limit requires one keyed Apply command")
        if fork_reservation is not None and (child_admission is None or idempotency_key is None):
            raise ValueError("a fork reservation requires a keyed child admission")
        if seed_snapshot is not None and (
            fork_reservation is None
            or seed_snapshot.operation_id != operation_id
            or seed_snapshot.episode_id != episode_id
            or seed_snapshot.kind != "apply"
            or seed_snapshot.command_id == command_id
            or payload.get("fork_seed")
            != {
                "snapshot_id": seed_snapshot.command_id,
                "filename": seed_snapshot.filename,
                "sha256": seed_snapshot.sha256,
            }
        ):
            raise ValueError("the fork seed snapshot does not match its command binding")
        now = self.now()
        try:
            with self.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                task = connection.execute(
                    "SELECT episode_id, project_id FROM graph_runs WHERE operation_id = ?",
                    (operation_id,),
                ).fetchone()
                if task is None:
                    raise KeyError(operation_id)
                if task["episode_id"] != episode_id:
                    raise ValueError("command episode binding does not match its task")
                if child_admission is not None and task["project_id"] != child_admission.project_id:
                    raise ValueError("the child admission does not match its command project")
                if idempotency_key is not None:
                    existing = self._agent_command_by_key_from_connection(
                        connection, episode_id=episode_id, idempotency_key=idempotency_key
                    )
                    if existing is not None:
                        if existing.verb != verb:
                            raise ValueError("idempotency key was already used for another verb")
                        return existing
                resolved_payload = payload
                resolved_file_snapshot = file_snapshot
                if apply_admission_limit is not None:
                    admitted_count = self._auto_research_apply_admission_count_from_connection(
                        connection,
                        operation_id,
                    )
                    if admitted_count >= apply_admission_limit:
                        resolved_payload = {
                            **payload,
                            "apply_admitted": False,
                            "apply_admission_limit": apply_admission_limit,
                        }
                        resolved_file_snapshot = None
                    else:
                        resolved_payload = {
                            **payload,
                            "apply_admitted": True,
                            "apply_admission_limit": apply_admission_limit,
                        }
                payload_json = self._bounded_command_payload(resolved_payload)
                admit_child = child_admission
                if child_admission is not None:
                    parent = self._load_auto_research_episode(
                        connection,
                        child_admission.episode_id,
                    )
                    if (
                        parent.status != "running"
                        or parent.ending is not None
                        or parent.stop_requested_at is not None
                    ):
                        admit_child = None
                    else:
                        target = GraphTargetRef.model_validate(
                            payload.get("resolved_graph_target", parent.graph_target.model_dump())
                        )
                        owner = _chain_root(connection, parent.project_id, parent.episode_id)
                        if fork_reservation is not None:
                            branch_id = uuid.UUID(fork_reservation.branch_id)
                            if (
                                branch_id.version != 4
                                or str(branch_id) != fork_reservation.branch_id
                                or fork_reservation.project_id != parent.project_id
                                or fork_reservation.owner_episode_id != owner
                                or fork_reservation.created_by != operation_id
                                or fork_reservation.archived
                                or not fork_reservation.auto_archive
                                or target != GraphTargetRef(kind="branch", branch_id=str(branch_id))
                            ):
                                raise ValueError(
                                    "the fork reservation does not match its child binding"
                                )
                            cast("AppStore", self)._require_project_accepts_new_work(
                                connection, parent.project_id
                            )
                            _insert_graph_branch(
                                connection,
                                project_id=fork_reservation.project_id,
                                branch_id=fork_reservation.branch_id,
                                owner_episode_id=fork_reservation.owner_episode_id,
                                parent_head=fork_reservation.parent_head,
                                created_by=fork_reservation.created_by,
                                created_at=fork_reservation.created_at,
                                name=fork_reservation.name,
                                auto_archive=fork_reservation.auto_archive,
                            )
                        if target.kind == "branch":
                            branch = connection.execute(
                                "SELECT owner_episode_id, archived FROM graph_branches "
                                "WHERE project_id=? AND branch_id=?",
                                (parent.project_id, target.branch_id),
                            ).fetchone()
                            if branch is None or branch["owner_episode_id"] != owner:
                                raise ValueError("child_target_not_owned")
                            if branch["archived"]:
                                raise ValueError("graph_branch_archived")
                        elif target != parent.graph_target:
                            raise ValueError("child_target_not_owned")
                self._insert_agent_command_event(
                    connection,
                    operation_id=operation_id,
                    command_id=command_id,
                    episode_id=episode_id,
                    verb=verb,
                    phase="start",
                    idempotency_key=idempotency_key,
                    payload_json=payload_json,
                    message=f"Agent command {verb} started.",
                    level="info",
                    created_at=now,
                )
                if resolved_file_snapshot is not None:
                    self._insert_auto_research_command_file(
                        connection,
                        resolved_file_snapshot,
                    )
                if admit_child is not None:
                    self._insert_auto_research_child_admission(connection, admit_child)
                    if seed_snapshot is not None:
                        cast("AppStore", self)._insert_auto_research_command_file(
                            connection, seed_snapshot
                        )
        except sqlite3.IntegrityError:
            if episode_id is None or idempotency_key is None:
                raise
            existing = self.agent_command_by_key(episode_id, idempotency_key)
            if existing is None:
                raise
            if existing.verb != verb:
                raise ValueError("idempotency key was already used for another verb") from None
            return existing
        stored = self.agent_command(command_id)
        assert stored is not None
        return stored

    def auto_research_apply_admission_count(self, operation_id: str) -> int:
        with self.connection() as connection:
            return self._auto_research_apply_admission_count_from_connection(
                connection,
                operation_id,
            )

    @staticmethod
    def _auto_research_apply_admission_count_from_connection(
        connection: sqlite3.Connection,
        operation_id: str,
    ) -> int:
        row = connection.execute(
            """
            SELECT COUNT(*) AS count
            FROM graph_run_events
            WHERE operation_id = ? AND event_kind = 'command'
              AND command_phase = 'start' AND command_verb = 'apply'
              AND idempotency_key IS NOT NULL
              AND COALESCE(json_extract(payload_json, '$.apply_admitted'), 1) = 1
            """,
            (operation_id,),
        ).fetchone()
        assert row is not None
        return int(row["count"])

    def finish_agent_command(
        self,
        command_id: str,
        *,
        status: Literal["ok", "invalid", "unavailable"],
        payload: dict[str, object],
        message: str,
    ) -> AgentCommandInvocationRecord:
        now = self.now()
        if "status" in payload:
            raise ValueError("command exit payload may not override its status")
        exit_payload: dict[str, object] = {"status": status, **payload}
        payload_json = self._bounded_command_payload(exit_payload)
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = self._agent_command_from_connection(connection, command_id)
            if current is None:
                raise KeyError(command_id)
            if current.exited_at is not None:
                if current.status != status or current.exit_payload != exit_payload:
                    raise ValueError("command exit already recorded with a different result")
                return current
            self._insert_agent_command_event(
                connection,
                operation_id=current.operation_id,
                command_id=command_id,
                episode_id=current.episode_id,
                verb=current.verb,
                phase="exit",
                idempotency_key=current.idempotency_key,
                payload_json=payload_json,
                message=message,
                level="info" if status == "ok" else "warning",
                created_at=now,
            )
        stored = self.agent_command(command_id)
        assert stored is not None
        return stored

    def agent_command(self, command_id: str) -> AgentCommandInvocationRecord | None:
        with self.connection() as connection:
            return self._agent_command_from_connection(connection, command_id)

    def agent_command_by_key(
        self, episode_id: str, idempotency_key: str
    ) -> AgentCommandInvocationRecord | None:
        with self.connection() as connection:
            return self._agent_command_by_key_from_connection(
                connection, episode_id=episode_id, idempotency_key=idempotency_key
            )

    def auto_research_child_resume_command_owns_operation(
        self,
        episode_id: str,
        *,
        child_kind: Literal["work", "experiment"],
        child_id: str,
        operation_id: str,
    ) -> bool:
        """Prove a queued recovery was admitted by one exact keyed CLI Resume intent."""

        if child_kind == "work":
            verb = "resume"
            planned_field = "planned_resume_operation_id"
            expected_arguments = {"worker_id": child_id}
        else:
            verb = "episode"
            planned_field = "planned_episode_effect_id"
            expected_arguments = {"action": "resume", "episode_id": child_id}
        with self.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT payload_json FROM graph_run_events
                WHERE event_kind = 'command' AND command_phase = 'start'
                  AND episode_id = ? AND command_verb = ?
                  AND idempotency_key IS NOT NULL
                  AND json_extract(payload_json, '$.{planned_field}') = ?
                ORDER BY event_id
                """,
                (episode_id, verb, operation_id),
            ).fetchall()
        if len(rows) != 1:
            return False
        payload = json.loads(rows[0]["payload_json"])
        arguments = payload.get("arguments")
        return isinstance(arguments, dict) and all(
            arguments.get(key) == value for key, value in expected_arguments.items()
        )

    @staticmethod
    def _agent_command_by_key_from_connection(
        connection: sqlite3.Connection,
        *,
        episode_id: str,
        idempotency_key: str,
    ) -> AgentCommandInvocationRecord | None:
        row = connection.execute(
            """
            SELECT command_id FROM graph_run_events
            WHERE event_kind = 'command' AND command_phase = 'start'
              AND episode_id = ? AND idempotency_key = ?
            ORDER BY event_id LIMIT 1
            """,
            (episode_id, idempotency_key),
        ).fetchone()
        if row is None:
            return None
        return AutoResearchStoreMixin._agent_command_from_connection(connection, row["command_id"])

    @staticmethod
    def _agent_command_from_connection(
        connection: sqlite3.Connection, command_id: str
    ) -> AgentCommandInvocationRecord | None:
        rows = connection.execute(
            """
            SELECT * FROM graph_run_events
            WHERE event_kind = 'command' AND command_id = ?
            ORDER BY event_id
            """,
            (command_id,),
        ).fetchall()
        if not rows:
            return None
        starts = [row for row in rows if row["command_phase"] == "start"]
        exits = [row for row in rows if row["command_phase"] == "exit"]
        if len(starts) != 1 or len(exits) > 1:
            raise RuntimeError("agent command ledger is inconsistent")
        start = starts[0]
        exit_row = exits[0] if exits else None
        exit_payload = json.loads(exit_row["payload_json"]) if exit_row else None
        status = exit_payload.get("status") if isinstance(exit_payload, dict) else None
        return AgentCommandInvocationRecord(
            command_id=command_id,
            episode_id=start["episode_id"],
            operation_id=start["operation_id"],
            verb=start["command_verb"],
            idempotency_key=start["idempotency_key"],
            started_at=start["created_at"],
            start_payload=json.loads(start["payload_json"]),
            exited_at=exit_row["created_at"] if exit_row else None,
            status=status,
            exit_payload=exit_payload,
        )

    @staticmethod
    def _insert_agent_command_event(
        connection: sqlite3.Connection,
        *,
        operation_id: str,
        command_id: str,
        episode_id: str | None,
        verb: str,
        phase: Literal["start", "exit"],
        idempotency_key: str | None,
        payload_json: str,
        message: str,
        level: Literal["info", "warning", "error"],
        created_at: str,
    ) -> None:
        detail = " ".join(message.split())[:2000]
        if not detail:
            raise ValueError("command event message must not be blank")
        connection.execute(
            """
            INSERT INTO graph_run_events (
                operation_id, created_at, level, message, event_kind,
                command_id, episode_id, command_verb, command_phase,
                idempotency_key, payload_json
            ) VALUES (?, ?, ?, ?, 'command', ?, ?, ?, ?, ?, ?)
            """,
            (
                operation_id,
                created_at,
                level,
                detail,
                command_id,
                episode_id,
                verb,
                phase,
                idempotency_key,
                payload_json,
            ),
        )

    def request_auto_research_worker_pause(
        self, operation_id: str, episode_id: str
    ) -> AgentTaskRecord:
        now = self.now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE graph_runs
                SET status = 'pausing', updated_at = ?, last_activity_at = ?,
                    phase = 'pausing', status_message = 'Pausing at the current checkpoint.'
                WHERE operation_id = ? AND episode_id = ?
                  AND status IN ('queued', 'running')
                  AND EXISTS (
                    SELECT 1 FROM auto_research_invocations AS invocation
                    WHERE invocation.operation_id = graph_runs.operation_id
                      AND invocation.role = 'worker'
                  )
                  AND EXISTS (
                    SELECT 1 FROM episodes AS episode
                    WHERE episode.episode_id = graph_runs.episode_id
                      AND episode.mode = 'auto_research'
                      AND episode.status = 'running'
                      AND episode.ending IS NULL
                      AND episode.stop_requested_at IS NULL
                  )
                """,
                (now, now, operation_id, episode_id),
            )
            if cursor.rowcount == 0:
                raise EpisodeNotRunning(
                    "the episode is no longer accepting worker-control commands"
                )
            self._insert_agent_task_event(
                connection,
                operation_id,
                "Pause requested by the Auto-research orchestrator.",
                level="info",
                created_at=now,
            )
        record = self.agent_task(operation_id)
        assert record is not None
        return record

    @staticmethod
    def _auto_research_state_record(row: sqlite3.Row) -> AutoResearchStateRecord:
        return AutoResearchStateRecord.model_validate(dict(row))

    @staticmethod
    def _auto_research_invocation_record(row: sqlite3.Row) -> AutoResearchInvocationRecord:
        data = dict(row)
        data.pop("handoffs_cleared_at", None)
        return AutoResearchInvocationRecord.model_validate(data)

    @staticmethod
    def _auto_research_recovery_record(row: sqlite3.Row) -> AutoResearchRecoveryRecord:
        return AutoResearchRecoveryRecord.model_validate(dict(row))

    def _auto_research_message_record(self, row: sqlite3.Row) -> AutoResearchMessageRecord:
        data = dict(row)
        data["authorized_by"] = self._authorized_human_snapshot(data)
        data.pop("authorized_space_id", None)
        data.pop("authorized_user_id", None)
        data.pop("authorized_display_name", None)
        data.pop("delivery_diagnostic", None)
        return AutoResearchMessageRecord.model_validate(data)


def migrate_legacy_auto_research(connection: sqlite3.Connection) -> None:
    """Copy legacy Campaign mode data once, then move all sources out of live names."""

    if not _table_exists(connection, "campaigns"):
        return
    for live, archive in _LEGACY_AUTO_RESEARCH_TABLES:
        if _table_exists(connection, archive):
            raise RuntimeError(
                f"legacy Auto-research migration found both {live} and its archive {archive}"
            )

    campaigns = connection.execute(
        "SELECT * FROM campaigns ORDER BY created_at, campaign_id"
    ).fetchall()
    for campaign in campaigns:
        episode_id = str(campaign["campaign_id"])
        connection.execute(
            """
            INSERT INTO auto_research_episodes (
                episode_id, starting_instruction, created_at, updated_at
            ) VALUES (?, ?, ?, ?) ON CONFLICT(episode_id) DO NOTHING
            """,
            (
                episode_id,
                campaign["starting_instruction"],
                campaign["created_at"],
                campaign["updated_at"],
            ),
        )
        invocation_rows = (
            connection.execute(
                """
                SELECT invocation.*, run.request_json, run.parent_operation_id, run.attempt
                FROM campaign_invocations AS invocation
                JOIN graph_runs AS run ON run.operation_id = invocation.operation_id
                WHERE invocation.campaign_id = ?
                  AND invocation.role IN ('orchestrator', 'worker')
                ORDER BY invocation.created_at, invocation.rowid
                """,
                (episode_id,),
            ).fetchall()
            if _table_exists(connection, "campaign_invocations")
            else []
        )
        for invocation in invocation_rows:
            request = _json_object(invocation["request_json"])
            actor_operation_id = request.get("actor_operation_id")
            if not isinstance(actor_operation_id, str) or not actor_operation_id:
                actor_operation_id = str(invocation["operation_id"])
            allocation_operation_id = _legacy_allocation_operation_id(
                connection,
                episode_id,
                str(invocation["operation_id"]),
                invocation["parent_operation_id"],
            )
            connection.execute(
                """
                INSERT INTO auto_research_invocations (
                    episode_id, operation_id, allocation_operation_id, role,
                    actor_operation_id, control_node_id, handoffs_cleared_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(operation_id) DO NOTHING
                """,
                (
                    episode_id,
                    invocation["operation_id"],
                    allocation_operation_id,
                    invocation["role"],
                    actor_operation_id,
                    request.get("control_node_id"),
                    _legacy_handoffs_cleared_at(connection, invocation["operation_id"]),
                    invocation["created_at"],
                ),
            )

    if _table_exists(connection, "campaign_messages"):
        connection.execute(
            """
            INSERT INTO auto_research_messages (
                message_id, episode_id, sender_role, sender_task_id,
                authorized_space_id, authorized_user_id, authorized_display_name,
                recipient_task_id, control_node_id, body, created_at,
                delivered_at, delivery_operation_id
            )
                SELECT message_id, campaign_id, sender_role, sender_task_id,
                       authorized_space_id, authorized_user_id, authorized_display_name,
                       recipient_task_id, control_node_id, body, created_at,
                       delivered_at, delivery_operation_id
                FROM campaign_messages
                WHERE 1
                ON CONFLICT(message_id) DO NOTHING
            """
        )
    if _table_exists(connection, "campaign_recoveries"):
        recovery_rows = connection.execute(
            """
            SELECT * FROM campaign_recoveries
            WHERE purpose = 'task' AND operation_id IS NOT NULL
            ORDER BY created_at, recovery_id
            """
        ).fetchall()
        for recovery in recovery_rows:
            retry_mode = recovery["retry_mode"]
            if retry_mode not in {"exact", "clean", "blocked"}:
                retry_mode = "blocked"
            connection.execute(
                """
                INSERT INTO auto_research_recoveries (
                    recovery_id, episode_id, operation_id, failure_kind, retry_mode,
                    attempts, max_attempts, status, next_attempt_at, diagnostic,
                    admitted_operation_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(recovery_id) DO NOTHING
                """,
                (
                    recovery["recovery_id"],
                    recovery["campaign_id"],
                    recovery["operation_id"],
                    recovery["failure_kind"],
                    retry_mode,
                    recovery["attempts"],
                    recovery["max_attempts"],
                    recovery["status"],
                    recovery["next_attempt_at"],
                    recovery["diagnostic"],
                    recovery["admitted_operation_id"],
                    recovery["created_at"],
                    recovery["updated_at"],
                ),
            )

    for index in (
        "campaigns_project",
        "campaigns_one_live_project",
        "campaign_invocations_campaign",
        "campaign_reports_campaign",
        "campaign_messages_campaign",
        "campaign_recoveries_due",
    ):
        connection.execute(f"DROP INDEX IF EXISTS {index}")
    for live, archive in _LEGACY_AUTO_RESEARCH_TABLES:
        if _table_exists(connection, live):
            # A data-only archive deliberately carries no live foreign keys or
            # indexes. It is never consulted by runtime behavior and cannot
            # hold canonical task/project deletion hostage after migration.
            connection.execute(f"CREATE TABLE {archive} AS SELECT * FROM {live}")
            connection.execute(f"DROP TABLE {live}")


def _legacy_allocation_operation_id(
    connection: sqlite3.Connection,
    episode_id: str,
    operation_id: str,
    parent_operation_id: object,
) -> str:
    candidate = operation_id
    parent = parent_operation_id if isinstance(parent_operation_id, str) else None
    while True:
        allocated = connection.execute(
            """
            SELECT 1 FROM episode_invocations
            WHERE episode_id = ? AND operation_id = ?
            """,
            (episode_id, candidate),
        ).fetchone()
        if allocated is not None:
            return candidate
        if not parent:
            raise RuntimeError(
                f"legacy Auto-research task {operation_id} has no metered allocation"
            )
        row = connection.execute(
            """
            SELECT operation_id, parent_operation_id FROM graph_runs
            WHERE operation_id = ? AND episode_id = ?
            """,
            (parent, episode_id),
        ).fetchone()
        if row is None:
            raise RuntimeError(
                f"legacy Auto-research task {operation_id} has broken recovery lineage"
            )
        candidate = str(row["operation_id"])
        parent = row["parent_operation_id"]


def _legacy_handoffs_cleared_at(connection: sqlite3.Connection, operation_id: object) -> object:
    columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(graph_runs)")}
    if "campaign_worker_handoffs_cleared_at" not in columns:
        return None
    row = connection.execute(
        """
        SELECT campaign_worker_handoffs_cleared_at FROM graph_runs
        WHERE operation_id = ?
        """,
        (operation_id,),
    ).fetchone()
    return row[0] if row is not None else None


def _json_object(value: object) -> dict[str, object]:
    try:
        data = json.loads(value) if isinstance(value, str) else {}
    except json.JSONDecodeError as exc:
        raise RuntimeError("legacy Auto-research task request is invalid JSON") from exc
    if not isinstance(data, dict):
        raise RuntimeError("legacy Auto-research task request is not an object")
    return data


def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        is not None
    )


def _human_refused_worker_retry(connection: sqlite3.Connection, operation_id: str | None) -> bool:
    """Only the explicit card Retry may retire a worker's refused transcript."""
    if operation_id is None:
        return False
    return (
        connection.execute(
            "SELECT 1 FROM graph_run_receipts WHERE operation_id = ? "
            "AND category = 'codex_resume_refused'",
            (operation_id,),
        ).fetchone()
        is not None
        and connection.execute(
            "SELECT 1 FROM graph_run_receipts WHERE operation_id = ? "
            "AND category = 'codex_fresh_session_retry' "
            "AND json_extract(payload_json, '$.human_retry') = 1",
            (operation_id,),
        ).fetchone()
        is not None
    )


__all__ = ["AutoResearchStoreMixin", "migrate_legacy_auto_research"]
