"""Human question resolutions are input, never authority changes."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from rcp.api.conditional_reads import conditional_json
from rcp.api.dependencies import (
    get_catalog,
    get_identity_access,
    get_store,
    project_write_admission,
    require_project_membership,
    require_registered_project,
)
from rcp.api.episode_routes import continue_ended_episode
from rcp.api.episodes import _episode_for_http
from rcp.api.identity import IdentityAccess
from rcp.background import BackgroundAgentTasks
from rcp.core.models import AuthorizedHuman
from rcp.projects import ProjectCatalog
from rcp.runs.approval_cards import PLAN_CARD_KINDS
from rcp.runs.auto_research_delivery import deliver_pending_auto_research_mail
from rcp.runs.auto_research_questions import record_auto_research_question_answer
from rcp.storage import AppStore
from rcp.storage.models import EpisodeRecord, EpisodeStartedFromChat
from rcp.storage.question_models import QuestionRecord, QuestionStateConflict

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(require_project_membership)])
StoreDependency = Annotated[AppStore, Depends(get_store)]
CatalogDependency = Annotated[ProjectCatalog, Depends(get_catalog)]
IdentityDependency = Annotated[IdentityAccess, Depends(get_identity_access)]


class AnswerQuestionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    answer: str = ""
    choices: list[str] = Field(default_factory=list)
    # Required when the answer continues its ended episode; the request id makes a
    # retry return the continuation it already created.
    invocation_ceiling: int | None = Field(default=None, ge=1)
    request_id: str | None = Field(default=None, min_length=1, max_length=120)


class DismissQuestionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class QuestionResponse(BaseModel):
    question_id: str
    owner_kind: Literal["chat", "episode"]
    owner_id: str
    operation_id: str
    capability: str
    question: str
    details: str | None
    asked_question: str | None
    asked_details: str | None
    held_by: Literal["human", "parent"]
    held_at: str | None
    handed_by: Literal["parent", "rcp"] | None
    answered_by: Literal["human", "parent"] | None
    can_send_back: bool
    choices: list[str]
    multiple: bool
    state: Literal["pending", "parked", "answered", "dismissed"]
    answer: str | None
    chosen_choices: list[str]
    resolved_by: AuthorizedHuman | None
    resolved_at: str | None
    withdrawn_readonly: bool
    can_answer: bool
    agent_waiting: bool
    # "turns": answering continues the ended episode and names its turns;
    # "ending": the episode is still settling, so its last card waits.
    answer_continues: Literal["turns", "ending"] | None
    created_at: str
    card: dict[str, Any] | None = None


_ENDED_EPISODE_STATUSES = frozenset({"completed", "failed", "needs_action", "stopped"})


def _newest_episode(store: AppStore, question: QuestionRecord) -> EpisodeRecord | None:
    if question.origin.owner_kind != "episode":
        return None
    episode = store.episode(question.origin.owner_id)
    return _newest_member(store, episode) if episode is not None else None


def _newest_member(store: AppStore, episode: EpisodeRecord) -> EpisodeRecord:
    """The newest member of the continuation chain ``episode`` belongs to."""
    while newer := store.episode_continuation(episode.episode_id):
        episode = newer
    return episode


def _answer_continues(
    store: AppStore, question: QuestionRecord, episode: EpisodeRecord | None
) -> Literal["turns", "ending"] | None:
    """Whether answering this card adds turns to its ended episode.

    Only Stop withdraws an episode's cards. After any other ending the chain's
    last open card carries the turns, so every answer to one ending turn
    reaches the continuation's first turn together.
    """

    if episode is None or question.withdrawn_readonly:
        return None
    if episode.status in _ENDED_EPISODE_STATUSES:
        state: Literal["turns", "ending"] = "turns"
    elif episode.ending is not None:
        state = "ending"
    else:
        return None
    others_open = any(
        other.question_id != question.question_id
        and other.state == "pending"
        and not other.withdrawn_readonly
        for other in store.episode_questions(question.origin.project_id, episode.episode_id)
    )
    return None if others_open else state


def _parent_chat(store: AppStore, question: QuestionRecord) -> EpisodeStartedFromChat | None:
    return (
        store.episode_started_from_chat(question.origin.owner_id)
        if question.origin.owner_kind == "episode"
        else None
    )


def _hides_parent_wording(store: AppStore, question: QuestionRecord, viewer_id: str) -> bool:
    """A private parent's rewording came from its owner's context; only that owner sees it."""
    if question.shown_question is None and question.shown_details is None:
        return False
    parent = _parent_chat(store, question)
    owner = store.private_chat_owner(parent.chat_id) if parent is not None else None
    return owner is not None and owner != viewer_id


def _send_back_refusal(
    store: AppStore,
    question: QuestionRecord,
    viewer_id: str,
    continues: Literal["turns", "ending"] | None | Literal[False] = False,
) -> str | None:
    """``continues`` is the caller's judgment of `_answer_continues`; False means unjudged."""
    parent = _parent_chat(store, question)
    if parent is None:
        return "question_not_child"
    if store.private_chat_owner(parent.chat_id) not in {None, viewer_id}:
        return "question_private"
    if not question.human_open:
        return "question_with_agent"
    if question.sent_back:
        return "question_sent_back"
    if refusal := store.chat_turn_refusal(question.origin.project_id, parent.chat_id):
        return refusal
    if continues is False:
        continues = _answer_continues(store, question, _newest_episode(store, question))
    if continues is not None:
        return "question_needs_continuation"
    return None


def _serialize(
    store: AppStore,
    question: QuestionRecord,
    *,
    viewer_id: str,
    continues: Literal["turns", "ending"] | None = None,
) -> QuestionResponse:
    return _serialize_all(
        store,
        [question],
        viewer_id=viewer_id,
        continues_id=question.question_id,
        continues=continues,
    )[0]


def _serialize_all(
    store: AppStore,
    questions: list[QuestionRecord],
    *,
    viewer_id: str,
    continues_id: str | None = None,
    continues: Literal["turns", "ending"] | None = None,
) -> list[QuestionResponse]:
    """One card read for the whole list; only a pending question loads its turn."""
    cards = store.approval_cards([question.question_id for question in questions])
    return [
        _response(
            store,
            question,
            viewer_id,
            cards.get(question.question_id),
            continues if question.question_id == continues_id else False,
        )
        for question in questions
    ]


_SHOWN_RESULT_FIELDS = ("outcome", "rejected", "reason")


def _card_response(store: AppStore, card: dict[str, Any]) -> dict[str, Any]:
    """The card without its receipt; a settled one keeps the outcome the member sees.

    A plan card names the episode its Start created and that chain's newest
    member, so the card finds its run without the receipt.
    """
    result = card["result"]
    shown = {
        **{key: value for key, value in card.items() if key != "result"},
        "result": (
            {key: result[key] for key in _SHOWN_RESULT_FIELDS if key in result} if result else None
        ),
    }
    if card["kind"] in PLAN_CARD_KINDS:
        receipt = result.get("result") if result else None
        started = receipt.get("episode_id") if isinstance(receipt, dict) else None
        episode = store.episode(started) if isinstance(started, str) else None
        shown["started_episode_id"] = episode.episode_id if episode is not None else None
        shown["current_episode_id"] = (
            _newest_member(store, episode).episode_id if episode is not None else None
        )
    return shown


def _response(
    store: AppStore,
    question: QuestionRecord,
    viewer_id: str,
    card: dict[str, Any] | None,
    continues: Literal["turns", "ending"] | None | Literal[False],
) -> QuestionResponse:
    if card is not None and card["state"] == "expired" and question.state == "pending":
        # Reading the cards just expired this one and answered its question.
        question = store.get_question(question.question_id) or question
    state = question.state
    if state == "pending" and (
        question.origin.capability == "orchestrate"
        or (task := store.agent_task(question.origin.operation_id)) is None
        or task.settled
    ):
        state = "parked"
    shown = (
        question.model_copy(update={"shown_question": None, "shown_details": None})
        if _hides_parent_wording(store, question, viewer_id)
        else question
    )
    return QuestionResponse(
        **question.model_dump(
            include=set(QuestionResponse.model_fields) - {"state", "question", "details"}
        ),
        question=shown.display_question,
        details=shown.display_details,
        asked_question=question.question if shown.shown_question is not None else None,
        asked_details=question.details if shown.shown_details is not None else None,
        answered_by=(question.resolved_via or "human") if question.state == "answered" else None,
        can_send_back=_send_back_refusal(store, question, viewer_id, continues) is None,
        owner_kind=question.origin.owner_kind,
        owner_id=question.origin.owner_id,
        operation_id=question.origin.operation_id,
        capability=question.origin.capability,
        state=state,
        card=_card_response(store, card) if card else None,
        can_answer=question.human_open,
        agent_waiting=(
            question.human_open and store.question_activity.is_waiting(question.question_id)
        ),
        answer_continues=continues or None,
    )


@router.get(
    "/api/projects/{project_id}/chats/{chat_id}/questions",
    response_model=list[QuestionResponse],
)
def chat_questions(
    project_id: str,
    chat_id: str,
    request: Request,
    *,
    store: StoreDependency,
    catalog: CatalogDependency,
    identity_access: IdentityDependency,
) -> Response:
    project_id = catalog.resolve_project_id(project_id)
    require_registered_project(catalog, project_id)
    user_id = identity_access.acting_user(request).user_id
    _require_question_owner(store, chat_id, user_id)
    questions = [
        *_serialize_all(
            store,
            store.list_questions(project_id=project_id, owner_kind="chat", owner_id=chat_id),
            viewer_id=user_id,
        ),
        *(
            _serialize(
                store,
                question,
                viewer_id=user_id,
                continues=_answer_continues(store, question, _newest_episode(store, question))
                if question.human_open
                else None,
            )
            for question in store.episode_questions_asked_in_chat(project_id, chat_id)
        ),
    ]
    return conditional_json(request, questions)


@router.get("/api/projects/{project_id}/episodes/{episode_id}/questions")
def episode_questions(
    project_id: str,
    episode_id: str,
    request: Request,
    *,
    store: StoreDependency,
    catalog: CatalogDependency,
    identity_access: IdentityDependency,
) -> list[QuestionResponse]:
    project_id = catalog.resolve_project_id(project_id)
    _episode_for_http(store, catalog, project_id, episode_id)
    questions = [
        question
        for question in store.episode_questions(project_id, episode_id)
        if not question.parent_held
    ]
    # Only a lone open card can carry the turns; judge it once per list.
    open_cards = [item for item in questions if item.human_open]
    lone = open_cards[0] if len(open_cards) == 1 else None
    continues = _answer_continues(store, lone, _newest_episode(store, lone)) if lone else None
    return _serialize_all(
        store,
        questions,
        viewer_id=identity_access.acting_user(request).user_id,
        continues_id=lone.question_id if lone else None,
        continues=continues,
    )


def _require_question_owner(store: AppStore, chat_id: str, user_id: str) -> None:
    owner = store.private_chat_owner(chat_id)
    if owner is not None and owner != user_id:
        raise HTTPException(status_code=404, detail="Question not found")


def _refuse_private_or_card(store: AppStore, question: QuestionRecord, user_id: str) -> None:
    if question.origin.owner_kind == "chat":
        _require_question_owner(store, question.origin.owner_id, user_id)
    if store.approval_card(question.question_id) is not None:
        raise HTTPException(status_code=409, detail={"code": "approval_card"})


def _question_for_http(
    store: AppStore, project_id: str, question_id: str, user_id: str
) -> QuestionRecord:
    question = store.get_question(question_id)
    if question is None or question.origin.project_id != project_id:
        raise HTTPException(status_code=404, detail="Question not found")
    if question.origin.owner_kind == "chat":
        _require_question_owner(store, question.origin.owner_id, user_id)
    if question.withdrawn_readonly:
        raise HTTPException(status_code=409, detail="Question is withdrawn and read-only")
    return question


def deliver_question_answer(
    current: QuestionRecord,
    body: AnswerQuestionBody,
    *,
    human: AuthorizedHuman,
    store: AppStore,
    catalog: ProjectCatalog,
    background_tasks: BackgroundAgentTasks,
    parent: bool = False,
) -> tuple[QuestionRecord, bool]:
    """Arbitrate an answer once, then retry its independently idempotent delivery."""

    question_id = current.question_id
    project_id = current.origin.project_id
    if store.approval_card(question_id) is not None:
        raise HTTPException(
            status_code=409,
            detail={"code": "question_needs_human", "message": "Only a human answers this card."},
        )
    # A stored answer would later wake the quiet conversation.
    if current.origin.owner_kind == "chat" and (
        refusal := store.chat_turn_refusal(project_id, current.origin.owner_id)
    ):
        raise HTTPException(status_code=409, detail=refusal)
    if current.human_open if parent else current.parent_held:
        raise HTTPException(
            status_code=409,
            detail={"code": "question_with_human" if parent else "question_with_agent"},
        )
    newest = _newest_episode(store, current)
    continues = _answer_continues(store, current, newest)
    if current.resolved_at is not None and not (
        # A resolved card replays its answer. It adds turns only when the
        # retry names them and no continuation has begun since it was
        # answered, which is a continuation that failed to start.
        continues == "turns"
        and body.invocation_ceiling is not None
        and body.request_id is not None
        and newest is not None
        and datetime.fromisoformat(newest.created_at) <= datetime.fromisoformat(current.resolved_at)
    ):
        continues = None
    if parent and continues is not None and current.state == "pending":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "question_needs_continuation",
                "message": "The episode has ended. The human answers with Add turns.",
            },
        )
    if continues == "ending":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "episode_still_ending",
                "message": "The episode is still ending. Answer once it settles.",
            },
        )
    if continues == "turns" and (body.invocation_ceiling is None or body.request_id is None):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "question_continuation_required",
                "message": "This episode has ended. Choose how many turns the answer adds.",
            },
        )
    try:
        question = store.answer_question(
            question_id,
            answer=body.answer,
            choices=body.choices,
            resolved_by=human,
            via="parent" if parent else "human",
        )
    except QuestionStateConflict as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "question_already_answered"
                if exc.code == "question_already_resolved"
                else exc.code,
                "message": exc.code,
            },
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if continues == "turns":
        assert newest is not None
        assert body.invocation_ceiling is not None and body.request_id is not None
        # The continuation's first turn claims every held answer of the
        # chain; any later Add turns does the same if this one fails.
        try:
            continue_ended_episode(
                newest,
                invocation_ceiling=body.invocation_ceiling,
                request_id=body.request_id,
                authorized_by=human,
                catalog=catalog,
                store=store,
                background_tasks=background_tasks,
            )
        except HTTPException:
            # The card stays open with its turns and the reason, so the
            # human can fix the cause and answer again.
            store.reopen_unclaimed_answer(question_id, question.answer_revision)
            raise
    # Retry delivery even when the answer was already committed: an earlier
    # owner call may have failed. Owner delivery is independently idempotent.
    reconcile = False
    try:
        episode = (
            store.episode(question.origin.owner_id)
            if question.origin.owner_kind == "episode"
            else None
        )
        if episode is not None and episode.mode == "auto_research":
            # A continuation already claimed this answer for its first turn.
            mail = (
                None
                if continues == "turns"
                else record_auto_research_question_answer(store, question_id)
            )
            if mail is not None and mail.recipient_task_id is not None:
                deliver_pending_auto_research_mail(
                    background_tasks,
                    episode_id=mail.episode_id,
                    recipient_task_id=mail.recipient_task_id,
                )
        else:
            reconcile = True
    except Exception:
        logger.exception("Question %s committed; immediate delivery failed", question_id)
    return store.get_question(question_id) or question, reconcile


@router.post("/api/projects/{project_id}/questions/{question_id}/answer")
def answer_question(
    project_id: str,
    question_id: str,
    body: AnswerQuestionBody,
    request: Request,
    *,
    store: StoreDependency,
    catalog: CatalogDependency,
    identity_access: IdentityDependency,
) -> QuestionResponse:
    project_id = catalog.resolve_project_id(project_id)
    human = identity_access.require_patch_capable_identity(request)
    with project_write_admission(project_id, request):
        current = _question_for_http(store, project_id, question_id, human.user_id)
        _refuse_private_or_card(store, current, human.user_id)
        question, reconcile = deliver_question_answer(
            current,
            body,
            human=human,
            store=store,
            catalog=catalog,
            background_tasks=request.app.state.background_tasks,
        )
    if reconcile:
        # Outside the admission fence: a steered answer waits for the provider's
        # acknowledgment, as the steer route does.
        try:
            request.app.state.reconcile_question_answers(project_id)
        except Exception:
            logger.exception("Question %s committed; immediate delivery failed", question_id)
    return _serialize(store, store.get_question(question_id) or question, viewer_id=human.user_id)


@router.post("/api/projects/{project_id}/questions/{question_id}/dismiss")
def dismiss_question(
    project_id: str,
    question_id: str,
    body: DismissQuestionBody,
    request: Request,
    *,
    store: StoreDependency,
    catalog: CatalogDependency,
    identity_access: IdentityDependency,
) -> QuestionResponse:
    project_id = catalog.resolve_project_id(project_id)
    human = identity_access.require_patch_capable_identity(request)
    with project_write_admission(project_id, request):
        current = _question_for_http(store, project_id, question_id, human.user_id)
        _refuse_private_or_card(store, current, human.user_id)
        if current.parent_held:
            raise HTTPException(status_code=409, detail={"code": "question_with_agent"})
        try:
            question = store.dismiss_question(question_id, resolved_by=human)
        except QuestionStateConflict as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": exc.code},
            ) from exc
    return _serialize(store, question, viewer_id=human.user_id)


@router.post("/api/projects/{project_id}/questions/{question_id}/send-back")
def send_back_question(
    project_id: str,
    question_id: str,
    request: Request,
    *,
    store: StoreDependency,
    catalog: CatalogDependency,
    identity_access: IdentityDependency,
) -> QuestionResponse:
    project_id = catalog.resolve_project_id(project_id)
    human = identity_access.require_patch_capable_identity(request)
    with project_write_admission(project_id, request):
        current = _question_for_http(store, project_id, question_id, human.user_id)
        _refuse_private_or_card(store, current, human.user_id)
        if not (current.parent_held and current.sent_back) and (
            refusal := _send_back_refusal(store, current, human.user_id)
        ):
            raise HTTPException(status_code=409, detail={"code": refusal})
        try:
            question = store.send_back_question(question_id)
        except QuestionStateConflict as exc:
            raise HTTPException(status_code=409, detail={"code": exc.code}) from exc
    return _serialize(store, question, viewer_id=human.user_id)
