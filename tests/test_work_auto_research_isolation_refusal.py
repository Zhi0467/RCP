from __future__ import annotations

import uuid

import pytest

from rcp.runs.episodes.isolation import EPISODE_ISOLATION_REFUSALS
from rcp.runs.work_episode_controls import EpisodeRefused

from .helpers import fabricated_authorizer
from .test_work_experiment_kickoff import (
    WORK_TURN,
    _auto_plan_card,
    _auto_start_directly,
    _start_auto_card,
    _turn,
    plan,
)

__all__ = ["plan"]


def _refuse_start(monkeypatch, error: Exception) -> None:
    monkeypatch.setattr(
        "rcp.api.work_episodes.require_auto_research_provider_ready", lambda *_a, **_kw: None
    )

    def refuse(*_args, **_kwargs):
        raise error

    monkeypatch.setattr("rcp.api.work_episodes.start_auto_research_episode", refuse)


@pytest.mark.parametrize("code", sorted(EPISODE_ISOLATION_REFUSALS))
def test_a_worktree_admission_refusal_keeps_its_code(plan, monkeypatch, code):
    _turn(plan, WORK_TURN, chat_id="shared-chat", authorized_by=fabricated_authorizer("Raiser"))
    _refuse_start(monkeypatch, ValueError(code))
    with pytest.raises(EpisodeRefused) as refused:
        _auto_start_directly(plan, WORK_TURN, str(uuid.uuid4()))
    assert refused.value.code == code
    assert str(refused.value) == EPISODE_ISOLATION_REFUSALS[code]


def test_a_git_too_old_refusal_keeps_its_versions(plan, monkeypatch):
    from rcp.transport.conversation_worktree import WorktreeValidationError

    _turn(plan, WORK_TURN, chat_id="shared-chat", authorized_by=fabricated_authorizer("Raiser"))
    error = WorktreeValidationError("episode_isolation_git_version", "found 2.25.1, needs 2.34.0")
    _refuse_start(monkeypatch, error)
    with pytest.raises(EpisodeRefused) as refused:
        _auto_start_directly(plan, WORK_TURN, str(uuid.uuid4()))
    assert refused.value.code == "episode_isolation_git_version"
    assert "2.25.1" in str(refused.value) and "2.34.0" in str(refused.value)


def test_an_unknown_start_error_is_not_relabelled(plan, monkeypatch):
    _turn(plan, WORK_TURN, chat_id="shared-chat", authorized_by=fabricated_authorizer("Raiser"))
    _refuse_start(monkeypatch, ValueError("unexpected"))
    with pytest.raises(ValueError) as error:
        _auto_start_directly(plan, WORK_TURN, str(uuid.uuid4()))
    assert not isinstance(error.value, EpisodeRefused)


def test_a_card_start_refused_by_isolation_carries_its_reason(plan, monkeypatch):
    card = _auto_plan_card(plan)
    _refuse_start(monkeypatch, ValueError("episode_isolation_grant_overlap"))
    response = _start_auto_card(plan, card)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "outcome": "failed",
        "reason": EPISODE_ISOLATION_REFUSALS["episode_isolation_grant_overlap"],
    }
