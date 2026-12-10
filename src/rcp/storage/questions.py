"""Questions are operational records; each resolution preserves its origin binding."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from rcp.core.models import AuthorizedHuman
from rcp.limits import ASK_ANSWER_MAX_LENGTH, PARENT_QUESTION_HOLD_SECONDS
from rcp.storage.approval_cards import insert_approval_card
from rcp.storage.digest import PARKED_CARD_SQL, append_question_attention
from rcp.storage.mixin_base import StoreMixinBase
from rcp.storage.models import AgentTaskRecord
from rcp.storage.question_models import (
    HUMAN_OPEN_SQL,
    QuestionArgumentConflict,
    QuestionOrigin,
    QuestionRecord,
    QuestionStateConflict,
)
from rcp.storage.wake_inputs import queue_wake_input

_EPISODE_ANCESTORS = """
    WITH RECURSIVE ancestors(episode_id, project_id, continues_episode_id) AS (
        SELECT episode_id, project_id, continues_episode_id FROM episodes WHERE episode_id=?
        UNION
        SELECT episode.episode_id, episode.project_id, episode.continues_episode_id
        FROM episodes AS episode JOIN ancestors
          ON episode.episode_id=ancestors.continues_episode_id
         AND episode.project_id=ancestors.project_id
    )
"""


def question_receiver_binds(origin: QuestionOrigin, task: AgentTaskRecord) -> bool:
    """Whether a turn runs under the asking turn's exact binding.

    Continuation receipt and a live steer of the answer share this rule, so a
    steered answer can only land where its receipt will later be accepted.
    """
    if (
        task.project_id != origin.project_id
        or task.request.get("provider") != origin.provider
        or task.request.get("mode") != ("discuss" if origin.capability == "discuss" else "work")
        or task.native_session_id != origin.native_session_id
        or task.stage_root != origin.stage_root
        or (task.stage_machine_id or "") != (origin.stage_machine_id or "")
        or task.graph_target != origin.graph_target
        or task.dispatch_authority is None
        or task.dispatch_authority.profile != "ordinary"
        or task.dispatch_authority.task_contract != origin.capability
    ):
        return False
    return origin.owner_kind != "chat" or (
        task.kind in {"node_chat", "project_chat"}
        and task.episode_id is None
        and task.request.get("chat_id") == origin.owner_id
    )


def migrate_questions(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS questions (
            question_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            owner_kind TEXT NOT NULL CHECK(owner_kind IN ('chat','episode')),
            owner_id TEXT NOT NULL,
            key TEXT NOT NULL,
            origin_json TEXT NOT NULL,
            argument_hash TEXT NOT NULL,
            question TEXT NOT NULL,
            choices_json TEXT NOT NULL,
            multiple INTEGER NOT NULL CHECK(multiple IN (0,1)),
            state TEXT NOT NULL CHECK(state IN ('pending','answered','dismissed')),
            answer TEXT,
            chosen_choices_json TEXT NOT NULL DEFAULT '[]',
            resolved_by_json TEXT,
            resolved_at TEXT,
            answer_revision INTEGER NOT NULL DEFAULT 0,
            client_receipt_revision INTEGER,
            client_receipt_operation_id TEXT,
            client_receipt_request_id TEXT,
            client_receipt_at TEXT,
            followup_operation_id TEXT,
            followup_claimed_at TEXT,
            dismissal_delivered_at TEXT,
            withdrawn_readonly INTEGER NOT NULL DEFAULT 0 CHECK(withdrawn_readonly IN (0,1)),
            created_at TEXT NOT NULL,
            UNIQUE(project_id, owner_kind, owner_id, key)
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS questions_open ON questions(project_id,state,withdrawn_readonly)"
    )


def _notify_parent_of_member_answer(
    connection: sqlite3.Connection, question: QuestionRecord, now: str
) -> None:
    """Tell the child's parent chat a member answered; the notice never wakes it."""
    from rcp.storage.episodes import append_episode_parent_mail

    assert question.resolved_by is not None
    lines = [question.display_question]
    if question.answer:
        lines.append(f"Answer: {question.answer}")
    if question.chosen_choices:
        lines.append(f"Chosen: {', '.join(question.chosen_choices)}")
    append_episode_parent_mail(
        connection,
        question.origin.owner_id,
        "answer",
        question.question_id,
        "\n".join(lines),
        now,
        None,
        message_suffix=str(question.answer_revision),
        human=question.resolved_by,
    )


def migrate_parent_mail_senders(connection: sqlite3.Connection) -> None:
    """Sent-back questions once reached the parent without their asking turn."""
    connection.execute(
        """UPDATE auto_research_messages SET sender_task_id=(
               SELECT json_extract(questions.origin_json,'$.operation_id') FROM questions
               WHERE questions.question_id=auto_research_messages.source_ref)
           WHERE sender_task_id IS NULL AND sender_role!='human'
             AND recipient_kind='chat' AND item_kind='question'"""
    )


def migrate_parent_first_questions(connection: sqlite3.Connection) -> None:
    from rcp.storage.resource_versions import migrate_question_holder_versions

    columns = (
        ("held_by", "TEXT NOT NULL DEFAULT 'human'"),
        ("held_at", "TEXT"),
        ("sent_back", "INTEGER NOT NULL DEFAULT 0"),
        ("handed_by", "TEXT"),
        ("shown_question", "TEXT"),
        ("shown_details", "TEXT"),
        ("details", "TEXT"),
        ("resolved_via", "TEXT"),
    )
    present = {row[1] for row in connection.execute("PRAGMA table_info(questions)")}
    for name, declaration in columns:
        if name not in present:
            connection.execute(f"ALTER TABLE questions ADD COLUMN {name} {declaration}")
    migrate_question_holder_versions(connection, tuple(name for name, _ in columns))
    rows = connection.execute(
        "UPDATE questions SET withdrawn_readonly=1 WHERE state='pending' "
        "AND relays_question_id IS NOT NULL RETURNING *"
    ).fetchall()
    for row in rows:
        append_question_attention(connection, row, datetime.now(UTC).isoformat())


def _question_record(row: sqlite3.Row | Mapping[str, Any]) -> QuestionRecord:
    data = dict(row)
    for name in ("project_id", "owner_kind", "owner_id"):
        data.pop(name)
    for name in ("origin", "choices", "chosen_choices", "resolved_by"):
        value = data.pop(f"{name}_json")
        data[name] = json.loads(value) if value is not None else None
    return QuestionRecord.model_validate(data)


_HOLD_READ = """EXISTS (SELECT 1 FROM auto_research_messages mail
    JOIN graph_runs run ON run.operation_id=mail.delivery_operation_id
    WHERE mail.item_kind='question' AND mail.source_ref=questions.question_id
    AND mail.created_at>=questions.held_at
    AND run.status IN {statuses})"""
_HOLD_READING = _HOLD_READ.format(statuses="('queued','running','pausing')")
_HOLD_READ_DONE = _HOLD_READ.format(statuses="('succeeded')")


class QuestionStoreMixin(StoreMixinBase):
    def create_or_get_question(
        self,
        *,
        origin: QuestionOrigin,
        key: str,
        question: str,
        choices: list[str] | None = None,
        multiple: bool = False,
        card: dict[str, Any] | None = None,
        details: str | None = None,
        details_file: str | None = None,
    ) -> QuestionRecord:
        """Reuse owner+key across turns; never replace the first origin binding."""
        arguments = {"question": question, "choices": choices or [], "multiple": multiple}
        argument_hash = hashlib.sha256(
            json.dumps(
                {
                    **arguments,
                    **({"details_file": details_file} if details_file is not None else {}),
                    **({"action": card["action"]} if card else {}),
                },
                sort_keys=True,
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
        record = QuestionRecord(
            question_id=uuid.uuid4().hex,
            origin=origin,
            key=key,
            argument_hash=argument_hash,
            created_at=self.now(),
            details=details,
            **arguments,
        )
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM questions WHERE project_id=? AND owner_kind=? AND owner_id=? AND key=?",
                (origin.project_id, origin.owner_kind, origin.owner_id, key),
            ).fetchone()
            if row is not None:
                if row["argument_hash"] != argument_hash:
                    raise QuestionArgumentConflict("question key already names different arguments")
                return _question_record(row)
            connection.execute(
                """INSERT INTO questions
                (question_id,project_id,owner_kind,owner_id,key,origin_json,argument_hash,
                 question,choices_json,multiple,state,created_at,details)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record.question_id,
                    origin.project_id,
                    origin.owner_kind,
                    origin.owner_id,
                    key,
                    origin.model_dump_json(),
                    argument_hash,
                    question,
                    json.dumps(record.choices),
                    multiple,
                    record.state,
                    record.created_at,
                    details,
                ),
            )
            if origin.owner_kind == "episode":
                from rcp.storage.chat_display import ChatDisplayStoreMixin
                from rcp.storage.episodes import EpisodeStoreMixin, append_episode_parent_mail

                parent = EpisodeStoreMixin._episode_started_from_chats(
                    connection, [origin.owner_id]
                ).get(origin.owner_id)
                inserted = append_episode_parent_mail(
                    connection,
                    origin.owner_id,
                    "question",
                    record.question_id,
                    question,
                    record.created_at,
                    origin.operation_id,
                )
                if (
                    inserted
                    and parent is not None
                    and ChatDisplayStoreMixin.chat_turn_refusal_in(
                        connection, origin.project_id, parent.chat_id
                    )
                    is None
                ):
                    connection.execute(
                        "UPDATE questions SET held_by='parent',held_at=? WHERE question_id=?",
                        (record.created_at, record.question_id),
                    )
                    queue_wake_input(
                        connection, origin.project_id, "parent_question_holds", record.question_id
                    )
            if card is not None:
                insert_approval_card(connection, record.question_id, card, self.now())
            append_question_attention(
                connection,
                connection.execute(
                    "SELECT * FROM questions WHERE question_id=?", (record.question_id,)
                ).fetchone(),
                self.now(),
            )
            record = _question_record(
                connection.execute(
                    "SELECT * FROM questions WHERE question_id=?", (record.question_id,)
                ).fetchone()
            )
        return record

    def get_question(self, question_id: str) -> QuestionRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM questions WHERE question_id=?", (question_id,)
            ).fetchone()
        return _question_record(row) if row is not None else None

    def list_questions(
        self,
        *,
        project_id: str | None = None,
        owner_kind: str | None = None,
        owner_id: str | None = None,
        open_only: bool = False,
    ) -> list[QuestionRecord]:
        """Open means pending, answerable and not a parked plan card; withdrawn episode cards
        remain in history."""
        clauses, parameters = [], []
        for column, value in (
            ("project_id", project_id),
            ("owner_kind", owner_kind),
            ("owner_id", owner_id),
        ):
            if value is not None:
                clauses.append(f"{column}=?")
                parameters.append(value)
        if open_only:
            clauses.append(f"{HUMAN_OPEN_SQL} AND NOT {PARKED_CARD_SQL}")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM questions" + where + " ORDER BY created_at,question_id", parameters
            ).fetchall()
        return [_question_record(row) for row in rows]

    def episode_questions_asked_in_chat(
        self, project_id: str, chat_id: str
    ) -> list[QuestionRecord]:
        """Episode questions whose asking turn ran in this chat, as a runner's do."""
        with self.connection() as connection:
            rows = connection.execute(
                """SELECT questions.* FROM questions JOIN graph_runs
                     ON graph_runs.operation_id=json_extract(questions.origin_json,'$.operation_id')
                    WHERE questions.project_id=? AND questions.owner_kind='episode'
                      AND json_extract(graph_runs.request_json,'$.chat_id')=?
                    ORDER BY questions.created_at, questions.question_id""",
                (project_id, chat_id),
            ).fetchall()
        return [record for row in rows if not (record := _question_record(row)).parent_held]

    def questions_needing_chat_reconciliation(
        self, *, project_id: str | None = None
    ) -> list[QuestionRecord]:
        """Pending projections plus unreceived chat answers needing admission/dispatch."""
        with self.connection() as connection:
            rows = connection.execute(
                """SELECT * FROM questions WHERE state='answered'
                AND (? IS NULL OR project_id=?)
                AND (answer_projected_revision < answer_revision OR (
                    owner_kind='chat' AND client_receipt_revision IS NULL
                    AND (followup_operation_id IS NULL OR EXISTS (
                        SELECT 1 FROM graph_runs WHERE operation_id=followup_operation_id
                        AND status='queued'
                    ))
                )) ORDER BY created_at,question_id""",
                (project_id, project_id),
            ).fetchall()
        return [_question_record(row) for row in rows]

    def questions_needing_experiment_reconciliation(
        self, *, project_id: str | None = None
    ) -> list[QuestionRecord]:
        """Unreceived episode answers that may still need receipt, admission, or dispatch."""
        with self.connection() as connection:
            rows = connection.execute(
                """SELECT * FROM questions WHERE owner_kind='episode' AND state='answered'
                AND (? IS NULL OR project_id=?) AND client_receipt_revision IS NULL
                AND (followup_operation_id IS NULL OR EXISTS (
                    SELECT 1 FROM graph_runs WHERE operation_id=followup_operation_id
                    AND status IN ('queued','succeeded')
                )) ORDER BY created_at,question_id""",
                (project_id, project_id),
            ).fetchall()
        # A succeeded follow-up stays until its receipt is replayed, in case the process
        # stopped between its settlement and the receipt.
        return [_question_record(row) for row in rows]

    def mark_question_answer_projected(self, question_id: str, answer_revision: int) -> None:
        """Advance after canonical publication or discovery of its stable message id."""
        with self.connection() as connection:
            connection.execute(
                """UPDATE questions SET answer_projected_revision=?
                WHERE question_id=? AND answer_revision=? AND answer_projected_revision<?""",
                (answer_revision, question_id, answer_revision, answer_revision),
            )

    def answer_question(
        self,
        question_id: str,
        *,
        answer: str,
        choices: list[str] | None = None,
        resolved_by: AuthorizedHuman,
        via: Literal["human", "parent"] = "human",
    ) -> QuestionRecord:
        """Resolve once; an exact duplicate resolution is safe to retry."""
        if not isinstance(answer, str) or len(answer) > ASK_ANSWER_MAX_LENGTH:
            raise ValueError("invalid question answer length")
        return self._resolve_question(
            question_id, "answered", resolved_by, answer, choices or [], via
        )

    def dismiss_question(self, question_id: str, *, resolved_by: AuthorizedHuman) -> QuestionRecord:
        return self._resolve_question(question_id, "dismissed", resolved_by, None, [])

    def _resolve_question(
        self,
        question_id: str,
        state: str,
        resolved_by: AuthorizedHuman,
        answer: str | None,
        choices: list[str],
        via: Literal["human", "parent"] = "human",
    ) -> QuestionRecord:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM questions WHERE question_id=?", (question_id,)
            ).fetchone()
            if row is None:
                raise KeyError(question_id)
            record = _question_record(row)
            if record.withdrawn_readonly:
                raise QuestionStateConflict("question_withdrawn")
            if len(set(choices)) != len(choices) or set(choices) - set(record.choices):
                raise ValueError("answer choices must be distinct offered choices")
            if not record.multiple and len(choices) > 1:
                raise ValueError("question accepts at most one choice")
            if state == "answered" and not (answer and answer.strip()) and not choices:
                raise ValueError("answer requires text or a selected choice")
            if record.state != "pending":
                if (
                    record.state == state
                    and record.answer == answer
                    and record.chosen_choices == choices
                    and record.resolved_by == resolved_by
                    and record.held_by == via
                ):
                    return record
                raise QuestionStateConflict("question_already_resolved")
            if record.held_by != via:
                raise QuestionStateConflict(
                    "question_with_human" if via == "parent" else "question_with_agent"
                )
            connection.execute(
                """UPDATE questions SET state=?,answer=?,chosen_choices_json=?,resolved_by_json=?,
                resolved_at=?,resolved_via=?,answer_revision=answer_revision+1 WHERE question_id=?
                AND state='pending' AND withdrawn_readonly=0 AND held_by=?""",
                (
                    state,
                    answer,
                    json.dumps(choices),
                    resolved_by.model_dump_json(),
                    self.now(),
                    "parent" if via == "parent" else None,
                    question_id,
                    via,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM questions WHERE question_id=?", (question_id,)
            ).fetchone()
            append_question_attention(connection, updated, self.now())
            answered = _question_record(updated)
            if state == "answered" and via == "human" and answered.origin.owner_kind == "episode":
                _notify_parent_of_member_answer(connection, answered, self.now())
            return answered

    def _question_holder_changed(
        self, connection: sqlite3.Connection, row: sqlite3.Row
    ) -> QuestionRecord:
        append_question_attention(connection, row, row["held_at"])
        connection.execute(
            "DELETE FROM notification_question_events WHERE question_id=?", (row["question_id"],)
        )
        return _question_record(row)

    def escalate_question(
        self,
        question_id: str,
        *,
        shown_question: str | None = None,
        shown_details: str | None = None,
    ) -> QuestionRecord:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM questions WHERE question_id=?", (question_id,)
            ).fetchone()
            if row is None:
                raise KeyError(question_id)
            if row["sent_back"]:
                raise QuestionStateConflict("question_sent_back")
            if row["held_by"] != "parent":
                raise QuestionStateConflict("question_with_human")
            updated = connection.execute(
                """UPDATE questions SET held_by='human',held_at=?,handed_by='parent',
                shown_question=?,shown_details=? WHERE question_id=? AND state='pending'
                AND withdrawn_readonly=0 AND held_by='parent' AND sent_back=0 RETURNING *""",
                (self.now(), shown_question, shown_details, question_id),
            ).fetchone()
            if updated is None:
                raise QuestionStateConflict("question_not_pending")
            return self._question_holder_changed(connection, updated)

    def send_back_question(self, question_id: str) -> QuestionRecord:
        from rcp.storage.episodes import EpisodeStoreMixin, append_episode_parent_mail

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM questions WHERE question_id=?", (question_id,)
            ).fetchone()
            if row is None:
                raise KeyError(question_id)
            if row["owner_kind"] != "episode" or not EpisodeStoreMixin._episode_started_from_chats(
                connection, [row["owner_id"]]
            ):
                raise QuestionStateConflict("question_not_child")
            if (record := _question_record(row)).parent_held and record.sent_back:
                return record
            now = self.now()
            updated = connection.execute(
                """UPDATE questions SET held_by='parent',held_at=?,sent_back=1
                WHERE question_id=? AND state='pending' AND withdrawn_readonly=0
                AND held_by='human' RETURNING *""",
                (now, question_id),
            ).fetchone()
            if updated is None:
                raise QuestionStateConflict("question_with_agent")
            append_episode_parent_mail(
                connection,
                row["owner_id"],
                "question",
                question_id,
                record.display_question,
                now,
                record.origin.operation_id,
                message_suffix=now,
            )
            queue_wake_input(connection, row["project_id"], "parent_question_holds", question_id)
            return self._question_holder_changed(connection, updated)

    def hand_over_expired(self, now: str) -> list[QuestionRecord]:
        """A turn that read a held question keeps it until that turn settles.

        An unread hold ends at the bound as not reviewed; a read one returns as
        soon as its reading turn settles without answering.
        """
        cutoff = (
            datetime.fromisoformat(now) - timedelta(seconds=PARENT_QUESTION_HOLD_SECONDS)
        ).isoformat()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                f"""UPDATE questions SET held_by='human',held_at=:now,
                handed_by=CASE WHEN {_HOLD_READ_DONE}
                THEN 'parent' ELSE 'rcp' END
                WHERE state='pending' AND withdrawn_readonly=0 AND held_by='parent'
                AND NOT {_HOLD_READING}
                AND (held_at<=:cutoff OR {_HOLD_READ_DONE})
                RETURNING *""",
                {"now": now, "cutoff": cutoff},
            ).fetchall()
            return [self._question_holder_changed(connection, row) for row in rows]

    def next_parent_question_deadline(self) -> str | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT MIN(held_at) FROM questions WHERE state='pending' "
                "AND withdrawn_readonly=0 AND held_by='parent' "
                f"AND NOT {_HOLD_READING}"
            ).fetchone()
        return (
            (
                datetime.fromisoformat(row[0]) + timedelta(seconds=PARENT_QUESTION_HOLD_SECONDS)
            ).isoformat()
            if row[0]
            else None
        )

    def reopen_unclaimed_answer(self, question_id: str, answer_revision: int) -> bool:
        """Return an answer to pending when the continuation it started failed.

        Only that exact revision, and only while no follow-up or mail carries it,
        so the card keeps its answer field and can try again.
        """
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """UPDATE questions SET state='pending', answer=NULL, chosen_choices_json='[]',
                resolved_by_json=NULL, resolved_at=NULL
                WHERE question_id=? AND state='answered' AND answer_revision=?
                AND followup_operation_id IS NULL AND NOT EXISTS (
                    SELECT 1 FROM auto_research_messages WHERE message_id=?
                ) RETURNING *""",
                (question_id, answer_revision, f"question:{question_id}:answer:{answer_revision}"),
            ).fetchone()
            if row is not None:
                append_question_attention(connection, row, self.now())
            return row is not None

    def record_question_receipt(
        self,
        question_id: str,
        *,
        answer_revision: int,
        operation_id: str,
        request_id: str,
    ) -> bool:
        """Record explicit receipt by the original turn, never merely a sent response.

        Missing or ambiguous receipt deliberately leaves follow-up delivery eligible.
        """
        if not request_id:
            raise ValueError("client receipt requires a transport request id")
        with self.connection() as connection:
            return (
                connection.execute(
                    """UPDATE questions SET client_receipt_revision=?,client_receipt_operation_id=?,
                client_receipt_request_id=?,client_receipt_at=?
                WHERE question_id=? AND state='answered' AND answer_revision=?
                AND json_extract(origin_json,'$.operation_id')=?
                AND client_receipt_revision IS NULL AND followup_operation_id IS NULL""",
                    (
                        answer_revision,
                        operation_id,
                        request_id,
                        self.now(),
                        question_id,
                        answer_revision,
                        operation_id,
                    ),
                ).rowcount
                == 1
            )

    def question_receipt_candidate_operations(self, question_id: str) -> list[str]:
        """Find successful receiver evidence after a crash before settlement callbacks."""
        with self.connection() as connection:
            rows = connection.execute(
                """SELECT DISTINCT receipt.operation_id FROM graph_run_receipts AS receipt
                JOIN graph_runs AS task ON task.operation_id=receipt.operation_id
                WHERE receipt.category='question_answer_acknowledged' AND task.status='succeeded'
                AND json_extract(receipt.payload_json,'$.question_id')=?""",
                (question_id,),
            ).fetchall()
        return [row["operation_id"] for row in rows]

    def record_question_continuation_receipt(
        self,
        question_id: str,
        *,
        answer_revision: int,
        operation_id: str,
        request_id: str,
    ) -> bool:
        """Receipt an inherited answer only with a successful, identically bound receiver.

        The client's acknowledgement proves which response this settled turn
        consumed. Question provenance stays immutable; delivery names the actual receiver.
        """
        if not request_id:
            raise ValueError("client receipt requires a transport request id")
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM questions WHERE question_id=?", (question_id,)
            ).fetchone()
            task_row = connection.execute(
                "SELECT * FROM graph_runs WHERE operation_id=?", (operation_id,)
            ).fetchone()
            if row is None or task_row is None:
                return False
            question = _question_record(row)
            task = self._agent_task_record(task_row)
            origin = question.origin
            if (
                question.state != "answered"
                or question.answer_revision != answer_revision
                or question.client_receipt_revision is not None
                or question.followup_operation_id is not None
                or task.status != "succeeded"
                or not question_receiver_binds(origin, task)
            ):
                return False
            if origin.owner_kind != "chat":
                episode_id = task.episode_id
                seen: set[str] = set()
                while episode_id and episode_id not in seen:
                    seen.add(episode_id)
                    episode = connection.execute(
                        "SELECT mode,project_id,continues_episode_id FROM episodes WHERE episode_id=?",
                        (episode_id,),
                    ).fetchone()
                    if (
                        episode is None
                        or episode["mode"] != "experiment_loop"
                        or episode["project_id"] != origin.project_id
                    ):
                        return False
                    if episode_id == origin.owner_id:
                        break
                    episode_id = episode["continues_episode_id"]
                if episode_id != origin.owner_id:
                    return False
            acknowledged = connection.execute(
                """SELECT 1 FROM graph_run_receipts
                WHERE operation_id=? AND category='question_answer_acknowledged'
                AND json_extract(payload_json,'$.question_id')=?
                AND json_extract(payload_json,'$.answer_revision')=?
                AND json_extract(payload_json,'$.request_id')=? LIMIT 1""",
                (operation_id, question_id, answer_revision, request_id),
            ).fetchone()
            if acknowledged is None:
                return False
            return (
                connection.execute(
                    """UPDATE questions SET client_receipt_revision=?,client_receipt_operation_id=?,
                client_receipt_request_id=?,client_receipt_at=? WHERE question_id=?
                AND client_receipt_revision IS NULL AND followup_operation_id IS NULL""",
                    (answer_revision, operation_id, request_id, self.now(), question_id),
                ).rowcount
                == 1
            )

    def claim_question_followup(
        self,
        connection: sqlite3.Connection,
        question_id: str,
        *,
        answer_revision: int,
        operation_id: str,
    ) -> bool:
        """Claim inside the caller's task-insert transaction; never commit here.

        The caller owns settlement, liveness, scope and budget admission. A failed
        task insert must roll back this claim in that same transaction.
        """
        if not connection.in_transaction:
            raise ValueError("question follow-up requires an active task-insert transaction")
        if not operation_id:
            raise ValueError("question follow-up requires an operation id")
        return (
            connection.execute(
                """UPDATE questions SET followup_operation_id=?,followup_claimed_at=?
            WHERE question_id=? AND state='answered' AND answer_revision=?
            AND client_receipt_revision IS NULL AND followup_operation_id IS NULL
            AND withdrawn_readonly=0""",
                (operation_id, self.now(), question_id, answer_revision),
            ).rowcount
            == 1
        )

    def mark_question_dismissal_delivered(self, question_id: str) -> bool:
        with self.connection() as connection:
            return (
                connection.execute(
                    """UPDATE questions SET dismissal_delivered_at=?
                WHERE question_id=? AND state='dismissed' AND dismissal_delivered_at IS NULL""",
                    (self.now(), question_id),
                ).rowcount
                == 1
            )

    def set_episode_questions_withdrawn(
        self, project_id: str, episode_id: str, *, withdrawn: bool
    ) -> int:
        """Withdraw ended-episode cards, or reopen its cards on continuation.

        A continuation queries its predecessor's owner id; the origin binding
        never moves to a new episode and resolved cards never become pending.
        """
        with self.connection() as connection:
            rows = connection.execute(
                """UPDATE questions SET withdrawn_readonly=?
                WHERE project_id=? AND owner_kind='episode' AND owner_id=? RETURNING *""",
                (withdrawn, project_id, episode_id),
            ).fetchall()
            for row in rows:
                append_question_attention(connection, row, self.now())
            return len(rows)

    def episode_questions(self, project_id: str, episode_id: str) -> list[QuestionRecord]:
        """Read this continuation's questions without moving their original bindings."""
        with self.connection() as connection:
            rows = connection.execute(
                _EPISODE_ANCESTORS
                + """SELECT questions.* FROM questions JOIN ancestors
                     ON questions.owner_id=ancestors.episode_id
                    AND questions.project_id=ancestors.project_id
                    WHERE questions.project_id=? AND questions.owner_kind='episode'
                    ORDER BY questions.created_at, questions.question_id""",
                (episode_id, project_id),
            ).fetchall()
        return [_question_record(row) for row in rows]

    def set_episode_chain_questions_withdrawn_in_connection(
        self, connection: sqlite3.Connection, episode_id: str, *, withdrawn: bool
    ) -> None:
        """Change answerability atomically with an ending or continuation creation."""
        if not connection.in_transaction:
            raise ValueError("episode question lifecycle requires an active transaction")
        rows = connection.execute(
            _EPISODE_ANCESTORS
            + """UPDATE questions SET withdrawn_readonly=?
                WHERE owner_kind='episode' AND EXISTS (
                    SELECT 1 FROM ancestors WHERE ancestors.episode_id=questions.owner_id
                    AND ancestors.project_id=questions.project_id
                ) RETURNING *""",
            (episode_id, withdrawn),
        ).fetchall()
        for row in rows:
            append_question_attention(connection, row, self.now())
            if not withdrawn and row["held_by"] == "parent" and row["state"] == "pending":
                queue_wake_input(
                    connection, row["project_id"], "parent_question_holds", row["question_id"]
                )

    def withdraw_episode_question_if_stopped(self, question_id: str) -> bool:
        """Close a question whose creation raced its episode's Stop.

        Serialized with Stop: either this check sees it, or the later Stop sees
        the newly inserted question. Other endings keep the card answerable.
        """
        with self.connection() as connection:
            rows = connection.execute(
                """UPDATE questions SET withdrawn_readonly=1
                WHERE question_id=? AND owner_kind='episode' AND EXISTS (
                    SELECT 1 FROM episodes WHERE episodes.episode_id=questions.owner_id
                    AND episodes.project_id=questions.project_id
                    AND (stop_requested_at IS NOT NULL OR ending='stopped')
                ) RETURNING *""",
                (question_id,),
            ).fetchall()
            for row in rows:
                append_question_attention(connection, row, self.now())
            return bool(rows)
