"""Durable human questions and their original, server-resolved authority binding."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rcp.core.models import AuthorizedHuman
from rcp.core.transition_models import GraphTargetRef
from rcp.limits import (
    ASK_ANSWER_MAX_LENGTH,
    ASK_CHOICE_MAX_COUNT,
    CHOICE_STORED_MAX_LENGTH,
    QUESTION_STORED_MAX_LENGTH,
)
from rcp.providers import ProviderId

SPACE_QUESTION_CAPABILITY = "space"


def question_holder_sql(held_by: Literal["human", "parent"], table: str = "") -> str:
    """SQL for a pending, answerable question with this holder; see `QuestionRecord`."""
    column = f"{table}." if table else ""
    return (
        f"{column}state='pending' AND {column}withdrawn_readonly=0 AND {column}held_by='{held_by}'"
    )


HUMAN_OPEN_SQL = question_holder_sql("human")
PARENT_HELD_SQL = question_holder_sql("parent")


class QuestionArgumentConflict(ValueError):
    """An owner reused a question key with different arguments."""


class QuestionStateConflict(ValueError):
    """A resolution conflicts with the question's durable state; `code` names how."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class QuestionOrigin(BaseModel):
    """Captured once from server records; human input can never replace it.

    ``owner_id`` is the stable chat or episode id. ``operation_id`` identifies
    the asking turn. Episode continuations retain this original provenance.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    owner_kind: Literal["chat", "episode"]
    project_id: str = Field(min_length=1)
    owner_id: str = Field(min_length=1)
    operation_id: str = Field(min_length=1)
    provider: ProviderId
    native_session_id: str = Field(min_length=1)
    stage_root: str = Field(min_length=1)
    stage_machine_id: str | None = None
    capability: str = Field(min_length=1)
    write_scope_fingerprint: str | None = Field(default=None, min_length=1)
    graph_target: GraphTargetRef

    @model_validator(mode="after")
    def validate_write_scope(self) -> QuestionOrigin:
        if self.capability == "discuss":
            if self.write_scope_fingerprint is not None:
                raise ValueError("Discuss questions cannot carry a write scope fingerprint")
        elif self.write_scope_fingerprint is None and self.capability != SPACE_QUESTION_CAPABILITY:
            raise ValueError("Question capability requires a write scope fingerprint")
        return self


class QuestionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question_id: str
    origin: QuestionOrigin
    key: str = Field(min_length=1, max_length=200)
    argument_hash: str
    question: str = Field(min_length=1, max_length=QUESTION_STORED_MAX_LENGTH)
    choices: list[Annotated[str, Field(min_length=1, max_length=CHOICE_STORED_MAX_LENGTH)]] = Field(
        default_factory=list, max_length=ASK_CHOICE_MAX_COUNT
    )
    multiple: bool = False
    state: Literal["pending", "answered", "dismissed"] = "pending"
    answer: str | None = Field(default=None, max_length=ASK_ANSWER_MAX_LENGTH)
    chosen_choices: list[str] = Field(default_factory=list)
    resolved_by: AuthorizedHuman | None = None
    resolved_at: str | None = None
    answer_revision: int = 0
    answer_projected_revision: int = 0
    client_receipt_revision: int | None = None
    client_receipt_operation_id: str | None = None
    client_receipt_request_id: str | None = None
    client_receipt_at: str | None = None
    followup_operation_id: str | None = None
    followup_claimed_at: str | None = None
    dismissal_delivered_at: str | None = None
    withdrawn_readonly: bool = False
    relays_question_id: str | None = None
    held_by: Literal["human", "parent"] = "human"
    held_at: str | None = None
    sent_back: bool = False
    handed_by: Literal["parent", "rcp"] | None = None
    shown_question: str | None = None
    shown_details: str | None = None
    details: str | None = None
    resolved_via: Literal["parent"] | None = None
    created_at: str

    @property
    def human_open(self) -> bool:
        """Pending, answerable, and with the human."""
        return self.state == "pending" and not self.withdrawn_readonly and self.held_by == "human"

    @property
    def parent_held(self) -> bool:
        """Pending, answerable, and with the asking child's parent agent."""
        return self.state == "pending" and not self.withdrawn_readonly and self.held_by == "parent"

    @property
    def display_question(self) -> str:
        """The wording the human sees: the parent's rewording, else the child's own."""
        return self.shown_question or self.question

    @property
    def display_details(self) -> str | None:
        return self.shown_details if self.shown_details is not None else self.details

    @model_validator(mode="after")
    def validate_question(self) -> QuestionRecord:
        if not self.question.strip() or any(not choice.strip() for choice in self.choices):
            raise ValueError("question and choices must not be blank")
        if len(set(self.choices)) != len(self.choices):
            raise ValueError("question choices must be distinct")
        if self.multiple and not self.choices:
            raise ValueError("multiple requires choices")
        return self


def question_followup_operation_id(question_id: str, answer_revision: int) -> str:
    """The follow-up turn one answer starts, known before that turn is admitted.

    The projected answer message names it as its turn, so a queued follow-up is
    already in chat history instead of showing its prompt a second time.
    """
    return uuid.uuid5(
        uuid.NAMESPACE_URL, f"rcp:question:{question_id}:followup:{answer_revision}"
    ).hex
