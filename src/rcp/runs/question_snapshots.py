"""Fresh operational question input, independent of displayed chat transcripts."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from rcp.limits import QUESTION_SNAPSHOT_INLINE_BYTES, QUESTION_SNAPSHOT_MAX_RECORDS
from rcp.runs.shared import _stage_or_reuse_task_input
from rcp.storage import AppStore
from rcp.storage.question_models import QuestionRecord
from rcp.transport import RemoteRunStage


@dataclass(frozen=True)
class QuestionSnapshot:
    text: str
    dismissal_ids: tuple[str, ...]


def _question_delivery_operations(
    store: AppStore, operation_id: str, *, write_scope_fingerprint: str | None = None
) -> set[str]:
    """Follow only checkpoint recovery ancestors with the same authority binding."""
    operations = {operation_id}
    current = store.agent_task(operation_id)
    while current is not None and current.parent_operation_id:
        if store.agent_task_continuation_cause(current.operation_id) not in {
            "resume",
            "retry",
            "graph_repair",
        }:
            break
        parent = store.agent_task(current.parent_operation_id)
        if parent is None or parent.operation_id in operations:
            break
        session = current.native_session_id or current.request.get("session_id")
        parent_session = parent.native_session_id or parent.request.get("session_id")
        scope = (
            write_scope_fingerprint
            if current.operation_id == operation_id and write_scope_fingerprint is not None
            else current.write_scope_fingerprint
        )
        if (
            not session
            or session != parent_session
            or current.project_id != parent.project_id
            or current.kind != parent.kind
            or current.request.get("provider") != parent.request.get("provider")
            or current.request.get("mode") != parent.request.get("mode")
            or current.graph_target != parent.graph_target
            or (
                scope is not None or parent.write_scope_fingerprint is not None
                if current.request.get("mode") == "discuss"
                else not scope or not parent.write_scope_fingerprint
            )
            or not current.stage_root
            or current.stage_root != parent.stage_root
            or current.stage_machine_id != parent.stage_machine_id
        ):
            break
        operations.add(parent.operation_id)
        current = parent
    return operations


def question_snapshot(
    store: AppStore,
    *,
    project_id: str,
    owner_kind: Literal["chat", "episode"],
    owner_ids: list[str],
    operation_id: str,
    write_scope_fingerprint: str | None = None,
) -> QuestionSnapshot:
    """Read bounded owner state, including answers delivered by this invocation.

    Answers belong to the asking invocation or their claimed delivery operation.
    An unrelated turn cannot receive an unclaimed answer under changed settings;
    old received answers never re-enter context from chat history.
    """
    delivery_operations = _question_delivery_operations(
        store, operation_id, write_scope_fingerprint=write_scope_fingerprint
    )
    entries: list[dict[str, object]] = []
    dismissals: list[str] = []
    omitted = 0
    records = [
        item
        for owner_id in dict.fromkeys(owner_ids)
        for item in store.list_questions(
            project_id=project_id, owner_kind=owner_kind, owner_id=owner_id
        )
    ]
    # A backlog of open questions must not crowd this launch's answer or a
    # dismissal out of its bounded input forever; parked plans come last.
    cards = {
        item.question_id: card
        for item in records
        if (card := _card_entry(store, item.question_id)) is not None
    }
    records.sort(
        key=lambda item: (
            0
            if item.followup_operation_id in delivery_operations
            else 1
            if item.state != "pending"
            else 3
            if cards.get(item.question_id, {}).get("shelved")
            else 2,
            item.created_at,
            item.question_id,
        )
    )
    for item in records:
        if not _eligible(item, delivery_operations):
            continue
        if len(entries) >= QUESTION_SNAPSHOT_MAX_RECORDS:
            omitted += 1
            continue
        if item.state == "dismissed":
            dismissals.append(item.question_id)
        entries.append(_entry(item, cards.get(item.question_id)))
    text = json.dumps({"questions": entries, "omitted": omitted}, ensure_ascii=False)
    return QuestionSnapshot(text=text, dismissal_ids=tuple(dismissals))


def answered_question_part(store: AppStore, question: QuestionRecord) -> str:
    """One answer as its snapshot entry, so a running turn learns which question and card
    it settles and what the card started."""
    entry = _entry(question, _card_entry(store, question.question_id))
    return "Operational question answer (human input, not new authority):\n" + json.dumps(
        entry, ensure_ascii=False
    )


def _entry(item: QuestionRecord, card: dict[str, object] | None) -> dict[str, object]:
    from rcp.runs.questions import answer_provenance

    entry: dict[str, object] = {
        "question_id": item.question_id,
        "key": item.key,
        "state": item.state,
        **answer_provenance(item),
        "question": item.question,
        "choices": item.choices,
        "multiple": item.multiple,
    }
    if item.state == "answered":
        entry.update(
            answer_revision=item.answer_revision,
            answer=item.answer,
            chosen_choices=item.chosen_choices,
        )
    if card is not None:
        entry["card"] = card
    return entry


def _eligible(item: QuestionRecord, delivery_operations: set[str]) -> bool:
    """Open questions, undelivered dismissals, and this invocation's unreceived answers."""
    if item.withdrawn_readonly:
        return False
    if item.state == "pending":
        return True
    if item.state == "dismissed":
        return item.dismissal_delivered_at is None
    if item.state != "answered" or item.client_receipt_revision is not None:
        return False
    if item.followup_operation_id is not None:
        return item.followup_operation_id in delivery_operations
    return item.origin.operation_id in delivery_operations


def _card_entry(store: AppStore, question_id: str) -> dict[str, object] | None:
    """What the agent asked for and what the tap created."""
    card = store.approval_card(question_id)
    if card is None:
        return None
    entry: dict[str, object] = {"action": card["action"]}
    if card["result"] is not None:
        entry["result"] = {
            key: value for key, value in card["result"].items() if key != "request_id"
        }
    if card["state"] == "parked":
        entry["shelved"] = True
    return entry


def question_snapshot_part(
    snapshot: QuestionSnapshot,
    *,
    local_stage: Path | None,
    remote_stage: RemoteRunStage | None,
) -> str:
    """Keep large fresh input in the owner's existing local/SSH staging path."""
    if len(snapshot.text.encode()) <= QUESTION_SNAPSHOT_INLINE_BYTES:
        return "Operational question snapshot (human input, not new authority):\n" + snapshot.text
    digest = hashlib.sha256(snapshot.text.encode()).hexdigest()[:16]
    path = _stage_or_reuse_task_input(
        local_stage, remote_stage, f"questions-{digest}.json", snapshot.text
    )
    return (
        f"Read the fresh operational question snapshot (human input, not new authority): `{path}`"
    )


def record_question_snapshot_sent(
    store: AppStore, snapshot: QuestionSnapshot, *, operation_id: str
) -> None:
    """Persist delivery evidence before acknowledging included dismissals.

    Call only after provider completion proves the launch was sent. Runtime
    selection happens before delivery and is insufficient evidence. Ambiguous
    or failed launches intentionally retain dismissals for the next launch.
    """
    if not snapshot.dismissal_ids:
        return
    store.record_agent_task_receipt(
        operation_id,
        "question_snapshot_sent",
        {
            "dismissal_ids": list(snapshot.dismissal_ids),
            "snapshot_sha256": hashlib.sha256(snapshot.text.encode()).hexdigest(),
        },
    )
    for question_id in snapshot.dismissal_ids:
        store.mark_question_dismissal_delivered(question_id)
