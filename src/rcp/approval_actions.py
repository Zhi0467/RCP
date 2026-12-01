"""Strict, channel-neutral approval action contracts."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rcp.limits import EPISODE_TEXT_MAX_LENGTH, JSON_SAFE_INTEGER_MAX
from rcp.providers import ProviderId


class MergeEpisodeOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_branch: str | None = None
    history_mode: Literal["merge", "squash"] = "merge"
    remove_worktree: bool = True
    delete_code_branch: bool = True
    archive_graph_branch: bool = True
    keep_branch_open: bool = False
    confirm_unfinished_jobs: bool = False

    @model_validator(mode="after")
    def coherent_cleanup(self):
        if self.history_mode == "squash" and self.keep_branch_open:
            raise ValueError("squash_keep_branch_open")
        if self.delete_code_branch and not self.remove_worktree:
            raise ValueError("delete_branch_requires_remove_worktree")
        return self


class MergeEpisodeBody(MergeEpisodeOptions):
    request_id: UUID | None = None


class ProjectAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: str = Field(min_length=1)


class ProposalAction(ProjectAction):
    kind: Literal["proposal"]
    proposal_id: str = Field(min_length=1)
    decision: Literal["approved", "rejected"]
    reason: str | None = None
    branch_id: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )


class TruthScopeAction(ProjectAction):
    kind: Literal["truth_scope"]
    alias: str = Field(min_length=1)
    writable: bool


class AutoResearchAction(ProjectAction):
    kind: Literal["auto_research"]
    invocation_ceiling: int = Field(ge=1)
    starting_instruction: str | None = None
    code_worktree: bool | None = None
    worktree_repository: str | None = None
    branch_name: str | None = None
    provider: ProviderId | None = None
    model: str | None = None
    reasoning: str | None = None
    fast: bool = Field(default=False, exclude_if=lambda value: not value)


class MergeBranchAction(ProjectAction):
    kind: Literal["merge_branch"]
    branch_id: str = Field(min_length=1)


class MergeEpisodeAction(ProjectAction, MergeEpisodeOptions):
    kind: Literal["merge_episode"]
    episode_id: str = Field(min_length=1)


class ExperimentStartAction(ProjectAction):
    kind: Literal["experiment_start"]
    node_id: str = Field(min_length=1)
    branch_id: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )
    goal: str = Field(min_length=1)
    invocation_ceiling: int = Field(ge=1)
    provider: ProviderId | None = None
    model: str | None = None
    reasoning: str | None = None
    fast: bool = Field(default=False, exclude_if=lambda value: not value)
    run_truth_scope: list[str] | None = None


class ExperimentStartOverrides(BaseModel):
    """The human's own Start inputs on a plan card, outside the card's fingerprint."""

    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["experiment_start"]
    goal: str = Field(min_length=1)
    invocation_ceiling: int = Field(ge=1, le=JSON_SAFE_INTEGER_MAX)
    provider: ProviderId | None = None
    model: str | None = None
    reasoning: str | None = None
    fast: bool = Field(default=False, exclude_if=lambda value: not value)
    node_rev: int = Field(ge=0)


class AutoResearchStartOverrides(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["auto_research"]
    starting_instruction: str = Field(min_length=1, max_length=EPISODE_TEXT_MAX_LENGTH)
    invocation_ceiling: int = Field(ge=1, le=JSON_SAFE_INTEGER_MAX)
    branch_name: str | None = None
    code_worktree: bool | None = None
    worktree_repository: str | None = None
    provider: ProviderId | None = None
    model: str | None = None
    reasoning: str | None = None
    fast: bool = Field(default=False, exclude_if=lambda value: not value)


PlanStartOverrides = Annotated[
    ExperimentStartOverrides | AutoResearchStartOverrides, Field(discriminator="kind")
]


ApprovalAction = Annotated[
    ProposalAction
    | TruthScopeAction
    | AutoResearchAction
    | MergeBranchAction
    | MergeEpisodeAction
    | ExperimentStartAction,
    Field(discriminator="kind"),
]


#: A settled card's outcome; the agent-facing meaning lives with the usage text.
ApprovalOutcome = Literal["approved", "declined", "stale", "expired", "failed"]
