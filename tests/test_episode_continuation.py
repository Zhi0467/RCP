"""Adding turns to an ended episode continues it on its branch and in its session."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import HTTPException

from rcp.agents import AgentEvent
from rcp.api.episodes import episode_on_branch
from rcp.background import AgentTaskExecution
from rcp.providers.browser_grant import BrowserTurnStatus
from rcp.runs.auto_research import AutoResearchRunRequest
from rcp.runs.experiment_admission import CONTINUATION_BLOCKED
from rcp.service import RunRequest
from rcp.transport import StateUnavailable
from tests.helpers import signed_in_client

from .helpers import append_fixture_patch, create_named_app, wait_for_task
from .lifecycles.episode import BLOCKER_ID, NODE_PATH, open_gate_patch
from .test_episode_api import _sse, create_terminal_auto_episode
from .test_experiment_stop import EXPERIMENT_ID, _Loop

_OLD_INVOCATIONS = {
    "invoked_workflow_ids": ["research-graph-audit"],
    "invoked_skill_ids": ["graph-audit"],
    "invoked_provider_skill_names": ["native-review"],
    "resolved_provider_skills": [
        {
            "provider": "codex",
            "machine": "backend",
            "provider_version": "old",
            "inventory_hash": "old",
            "name": "native-review",
            "label": "Native review",
            "description": "Earlier turn only",
        }
    ],
}


def _session_resuming_stream(
    *, kind: str, session_id: str, stage_root: str, seen: list[tuple[str | None, str | None]]
):
    async def stream(
        _project_id: str,
        task_kind: str,
        request: object,
        execution: AgentTaskExecution,
    ) -> AsyncIterator[str]:
        assert task_kind == kind
        request_session = getattr(request, "session_id", None)
        seen.append((request_session, execution.stage_root))
        assert request_session == session_id
        assert execution.stage_root == stage_root
        for field in _OLD_INVOCATIONS:
            assert getattr(request, field) == []
        yield _sse(AgentEvent(event="session", session_id=session_id))
        yield _sse(AgentEvent(event="done"))

    return stream


def test_continue_resumes_an_ended_auto_research_episode_in_its_session(
    manifest, tmp_path, monkeypatch
) -> None:
    """The whole chain is published with each member's report, and the branch keeps the root's
    identity. Child routes moved to the continuation still belong to the branch.
    """
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    tasks = app.state.background_tasks
    store = tasks.store
    original, original_root, _ = create_terminal_auto_episode(
        store,
        app.state.catalog.open(project_id).history,
        project_id,
        episode_id="exhausted-episode",
        invocation_ceiling=2,
        starting_instruction="Resolve the disputed interpretation.",
        report_error="The report output was invalid.",
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET browser_requested = 1, bulletin_enabled = 0 WHERE episode_id = ?",
            (original.episode_id,),
        )
    store.set_browser_turn_status(
        original_root.operation_id,
        BrowserTurnStatus(status="lost", reason_code="session_lost"),
    )
    assert original.status == "needs_action"
    assert original_root.native_session_id and original_root.stage_root
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=? WHERE operation_id=?",
            (json.dumps({**original_root.request, **_OLD_INVOCATIONS}), original_root.operation_id),
        )
    original_admit = tasks.admit_provider_task
    admitted_episode_ids = []

    def admit(project, request, **kwargs):
        for field in _OLD_INVOCATIONS:
            assert getattr(request, field) == []
        if not admitted_episode_ids:
            assert request.episode_id == original.episode_id
        admitted_episode_ids.append(request.episode_id)
        assert request.session_id == original_root.native_session_id
        return original_admit(project, request, **kwargs)

    monkeypatch.setattr(tasks, "admit_provider_task", admit)
    seen: list[tuple[str | None, str | None]] = []
    tasks.stream = _session_resuming_stream(
        kind="auto_research",
        session_id=original_root.native_session_id,
        stage_root=original_root.stage_root,
        seen=seen,
    )
    request_id = str(uuid.uuid4())

    with signed_in_client(app) as client:
        before = client.get(f"/api/projects/{project_id}/episodes").json()[0]
        assert before["episode_id"] == original.episode_id
        root_turn = next(
            item for item in before["tasks"] if item["operation_id"] == original_root.operation_id
        )
        assert root_turn["browser_status"]["status"] == "lost"
        assert root_turn["browser_status"]["reason_code"] == "session_lost"
        assert before["can_continue"] is True
        assert before["continues_episode_id"] is None
        assert before["continued_by_episode_id"] is None
        assert "can_reauthorize" not in before

        base = f"/api/projects/{project_id}/episodes/{original.episode_id}"
        assert client.post(f"{base}/continue", json={"invocation_ceiling": 4}).status_code == 422
        assert client.post(f"{base}/reauthorize", json={"invocation_ceiling": 4}).status_code in {
            404,
            405,
        }

        response = client.post(
            f"{base}/continue", json={"invocation_ceiling": 4, "request_id": request_id}
        )
        assert response.status_code == 202, response.text
        payload = response.json()
        continuation_id = payload["episode_id"]
        assert payload["browser_requested"] is True
        assert payload["bulletin_enabled"] is False
        continuation_root_id = payload["root_operation_id"]
        assert continuation_id != original.episode_id
        assert continuation_root_id != original_root.operation_id
        assert payload["mode"] == "auto_research"
        assert payload["continues_episode_id"] == original.episode_id
        assert payload["isolation_owner_episode_id"] == original.episode_id
        assert (payload["code_worktree"], payload["graph_isolation"]) == (False, True)
        assert payload["continued_by_episode_id"] is None
        assert payload["can_continue"] is False
        assert [
            (member["episode_id"], member["invocation_ceiling"]) for member in payload["chain"]
        ] == [
            (original.episode_id, 2),
            (continuation_id, 4),
        ]
        assert payload["chain"][0]["ending"] == "exhausted"
        assert payload["chain"][0]["invocations_used"] == 1
        assert payload["graph_target"] == {"kind": "branch", "branch_id": original.episode_id}
        assert payload["graph_branch"]["branch_id"] == original.episode_id
        assert payload["graph_branch"]["episode_id"] == original.episode_id
        assert payload["graph_branch"]["current_episode_id"] == continuation_id
        assert payload["tasks"][0]["graph_target"] == payload["graph_target"]
        assert payload["starting_instruction"] == "Resolve the disputed interpretation."
        assert payload["budget"]["invocation_ceiling"] == 4
        assert payload["budget"]["invocations_used"] == 1
        assert payload["ending"] is None
        assert payload["wrapup_state"] == "not_started"

        replay = client.post(
            f"{base}/continue", json={"invocation_ceiling": 4, "request_id": request_id}
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["episode_id"] == continuation_id
        other = client.post(
            f"{base}/continue", json={"invocation_ceiling": 4, "request_id": str(uuid.uuid4())}
        )
        assert other.status_code == 409, other.text
        assert "already been continued" in other.json()["detail"]

        continuation_root = wait_for_task(store, continuation_root_id, expect="succeeded")
        assert seen == [(original_root.native_session_id, original_root.stage_root)]

        def unavailable(state=None):
            """A lost response is replayed even while the project cannot take a write; only the
            explicit admission check is refused.
            """
            if state is None:
                raise StateUnavailable("the canonical state is read-only right now")
            return state

        monkeypatch.setattr(
            app.state.catalog.open(project_id).history, "require_writable", unavailable
        )
        replay_read_only = client.post(
            f"{base}/continue", json={"invocation_ceiling": 4, "request_id": request_id}
        )
        assert replay_read_only.status_code == 200, replay_read_only.text
        assert replay_read_only.json()["episode_id"] == continuation_id
        monkeypatch.undo()

        old_after = next(
            item
            for item in client.get(f"/api/projects/{project_id}/episodes").json()
            if item["episode_id"] == original.episode_id
        )
        assert old_after["status"] == "needs_action"
        assert old_after["ending"] == "exhausted"
        assert old_after["wrapup_state"] == "failed"
        assert old_after["wrapup_error"] == "The report output was invalid."
        assert old_after["budget"]["invocations_used"] == 1
        assert old_after["continued_by_episode_id"] == continuation_id
        assert old_after["can_continue"] is False
        assert [member["episode_id"] for member in old_after["chain"]] == [
            original.episode_id,
            continuation_id,
        ]
        assert old_after["graph_branch"]["current_episode_id"] == continuation_id

        timeline = client.get(f"/api/projects/{project_id}/episodes/{continuation_id}/timeline")
        assert timeline.status_code == 200
        data = timeline.json()
        assert [member["episode_id"] for member in data["members"]] == [
            original.episode_id,
            continuation_id,
        ]
        spans = {span["span_id"]: span for span in data["spans"]}
        assert f"span:{original_root.operation_id}" in spans
        assert f"span:{continuation_root_id}" in spans
        assert (
            spans[f"span:{original_root.operation_id}"]["actor_id"]
            == spans[f"span:{continuation_root_id}"]["actor_id"]
        )

    request = AutoResearchRunRequest.model_validate(continuation_root.request)
    assert continuation_root.episode_id == continuation_id
    assert continuation_root.parent_operation_id is None
    assert continuation_root.native_session_id == original_root.native_session_id
    assert continuation_root.stage_root == original_root.stage_root
    assert request.episode_id == continuation_id
    assert request.actor_operation_id == continuation_root_id
    assert request.session_id == original_root.native_session_id
    assert request.wake_cause == "lifecycle"
    assert request.instruction is None
    assert store.agent_task_continuation_cause(continuation_root_id) == "lifecycle_wake"
    notices = store.auto_research_lifecycle_notices(continuation_id, newest=10)
    assert [(notice.source_event, notice.source_id) for notice in notices] == [
        ("reauthorized", original.episode_id)
    ]
    assert notices[0].payload["ceiling"] == 4
    assert notices[0].payload["continues_episode_id"] == original.episode_id
    chain = store.episode_chain(original.episode_id)
    assert [member.episode_id for member in chain] == [original.episode_id, continuation_id]
    assert episode_on_branch(store, continuation_id, original.episode_id)
    assert episode_on_branch(store, original.episode_id, original.episode_id)
    assert not episode_on_branch(store, original.episode_id, continuation_id)
    assert not episode_on_branch(store, None, original.episode_id)

    with store.connection() as connection:
        for index in range(401):
            connection.execute(
                "INSERT INTO auto_research_lifecycle_notices (notice_id, episode_id, source_kind,"
                " source_id, source_event, state, payload_json, created_at)"
                " VALUES (?, ?, 'watcher', ?, 'completed', 'pending', '{}', ?)",
                (f"extra-{index:04}", continuation_id, f"extra-{index}", store.now()),
            )
    with signed_in_client(app) as client:
        response = client.get(f"/api/projects/{project_id}/episodes/{continuation_id}/timeline")
    assert response.status_code == 200
    assert response.json()["truncated"] is True
    assert not any(
        span["owner_episode_id"] == original.episode_id for span in response.json()["spans"]
    )


@pytest.mark.parametrize("refusal", ["choices", "closed"])
def test_continuation_invocation_reset_preserves_source_isolation_preflight(
    manifest, tmp_path, monkeypatch, refusal
):
    from rcp.core.models import EpisodeIsolation
    from rcp.runs.auto_research_admission import continue_auto_research

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    tasks = app.state.background_tasks
    store = tasks.store
    original, root, _ = create_terminal_auto_episode(
        store,
        app.state.service.history,
        project_id,
        episode_id="source-isolation",
        report_error="Report unavailable",
    )
    if refusal == "choices":
        with store.connection() as connection:
            connection.execute(
                "UPDATE episodes SET isolation_owner_episode_id=episode_id WHERE episode_id=?",
                (original.episode_id,),
            )
            connection.execute(
                "UPDATE graph_runs SET request_json=? WHERE operation_id=?",
                (json.dumps({**root.request, "code_worktree": True}), root.operation_id),
            )
        diagnostic = "episode_isolation_choices_changed"
    else:
        store.create_episode_isolation(
            project_id, EpisodeIsolation(owner_episode_id=original.episode_id)
        )
        for before, after in (("creating", "ready"), ("ready", "removing")):
            store.set_episode_isolation_status(
                project_id, original.episode_id, expected_status=before, status=after
            )
        diagnostic = "episode_isolation_unavailable"
    episodes_before = [item.model_dump(mode="json") for item in store.episodes(project_id)]
    tasks_before = [item.model_dump(mode="json") for item in store.agent_tasks(project_id)]
    monkeypatch.setattr(
        "rcp.runs.auto_research_admission.resolved_dispatch_authority",
        lambda *_args, **_kwargs: pytest.fail("Source isolation must refuse before allocation"),
    )
    with pytest.raises(ValueError, match=diagnostic):
        continue_auto_research(
            tasks,
            original,
            invocation_ceiling=2,
            request_id=str(uuid.uuid4()),
            authorized_by=original.authorized_by,
        )
    assert [item.model_dump(mode="json") for item in store.episodes(project_id)] == episodes_before
    assert [item.model_dump(mode="json") for item in store.agent_tasks(project_id)] == tasks_before


def test_continuation_preflight_failure_leaves_the_source_unchanged(
    manifest,
    tmp_path,
    monkeypatch,
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    store = app.state.background_tasks.store
    service = app.state.catalog.open(project_id)
    original, _root, _ = create_terminal_auto_episode(
        store,
        service.history,
        project_id,
        episode_id="exhausted-episode",
        report_error="The report output was invalid.",
    )
    episodes_before = [item.model_dump(mode="json") for item in store.episodes(project_id)]
    tasks_before = [item.model_dump(mode="json") for item in store.agent_tasks(project_id)]

    def reject_authority(*_args, **_kwargs):
        raise ValueError("the pinned orchestrator profile is unavailable")

    monkeypatch.setattr(
        "rcp.runs.auto_research_admission.resolved_dispatch_authority", reject_authority
    )

    with signed_in_client(app) as client:
        response = client.post(
            f"/api/projects/{project_id}/episodes/{original.episode_id}/continue",
            json={"invocation_ceiling": 4, "request_id": str(uuid.uuid4())},
        )

    assert response.status_code == 409
    assert response.json() == {"detail": "the pinned orchestrator profile is unavailable"}
    assert [item.model_dump(mode="json") for item in store.episodes(project_id)] == episodes_before
    assert [item.model_dump(mode="json") for item in store.agent_tasks(project_id)] == tasks_before


def test_continuation_refuses_a_stage_frozen_on_another_machine(manifest, tmp_path) -> None:
    """A repointed execution alias cannot resume the saved session; nothing is chained."""

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    store = app.state.background_tasks.store
    original, root, _ = create_terminal_auto_episode(
        store,
        app.state.catalog.open(project_id).history,
        project_id,
        episode_id="exhausted-episode",
        report_error="The report output was invalid.",
    )
    store.checkpoint_agent_task(
        root.operation_id, stage_machine_id="other-host", stage_root=root.stage_root
    )
    episodes_before = [item.model_dump(mode="json") for item in store.episodes(project_id)]
    tasks_before = [item.model_dump(mode="json") for item in store.agent_tasks(project_id)]

    with signed_in_client(app) as client:
        response = client.post(
            f"/api/projects/{project_id}/episodes/{original.episode_id}/continue",
            json={"invocation_ceiling": 4, "request_id": str(uuid.uuid4())},
        )

    assert response.status_code == 409
    assert [item.model_dump(mode="json") for item in store.episodes(project_id)] == episodes_before
    assert [item.model_dump(mode="json") for item in store.agent_tasks(project_id)] == tasks_before


def test_continue_refuses_a_live_or_unbound_episode(manifest, tmp_path) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    store = app.state.background_tasks.store
    loop = _Loop(app)
    loop.start_episode(status="running")
    with signed_in_client(app) as client:
        base = f"/api/projects/{project_id}/episodes/{loop.episode_id}"
        live = client.post(
            f"{base}/continue", json={"invocation_ceiling": 2, "request_id": str(uuid.uuid4())}
        )
        assert live.status_code == 409, live.text
        assert "ended episode" in live.json()["detail"]
        store.complete_agent_task("loop-root", applied_revision=None, result={})
        loop.settle_exhausted_ending()
        listed = client.get(f"/api/projects/{project_id}/episodes?mode=experiment_loop").json()
        assert listed[0]["can_continue"] is False
        unbound = client.post(
            f"{base}/continue", json={"invocation_ceiling": 2, "request_id": str(uuid.uuid4())}
        )
        assert unbound.status_code == 409, unbound.text
    assert store.episode_continuation(loop.episode_id) is None


def test_experiment_continuation_refuses_a_stage_frozen_on_another_machine(
    manifest, tmp_path: Path
) -> None:
    """A session staged on another machine cannot resume; nothing is chained."""

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    loop = _Loop(app)
    loop.start_episode()
    stage = tmp_path / "loop-stage"
    stage.mkdir()
    loop.store.commit_experiment_episode_turn(
        episode_id=loop.episode_id,
        project_id=loop.project_id,
        control_node_id=EXPERIMENT_ID,
        provider="codex",
        machine_id="backend",
        native_session_id="native-session-abc",
        stage_machine_id="other-machine",
        stage_root=str(stage),
        chat_id=loop.chat_id,
        operation_id="loop-root",
        invocation=1,
        graph_result="applied",
        watcher_ids=[],
        context_baseline={},
    )
    loop.settle_exhausted_ending()
    store = app.state.background_tasks.store
    episodes_before = [item.model_dump(mode="json") for item in store.episodes(loop.project_id)]

    with signed_in_client(app) as client:
        response = client.post(
            f"/api/projects/{loop.project_id}/episodes/{loop.episode_id}/continue",
            json={"invocation_ceiling": 3, "request_id": str(uuid.uuid4())},
        )

    assert response.status_code == 409, response.text
    assert store.episode_continuation(loop.episode_id) is None
    assert [
        item.model_dump(mode="json") for item in store.episodes(loop.project_id)
    ] == episodes_before


def test_continue_resumes_an_ended_experiment_episode_in_its_session(
    manifest, tmp_path: Path
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    loop = _Loop(app)
    loop.start_episode()
    stage = tmp_path / "loop-stage"
    loop.bind_session(stage, native_session_id="native-session-abc")
    loop.settle_exhausted_ending()
    with app.state.background_tasks.store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET browser_requested = 1 WHERE episode_id = ?",
            (loop.episode_id,),
        )
    tasks = app.state.background_tasks
    store = tasks.store
    last_turn = store.agent_task(store.experiment_episode(loop.episode_id).last_turn_operation_id)
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json=? WHERE operation_id=?",
            (
                json.dumps({**last_turn.request, **_OLD_INVOCATIONS, "charge_turn": False}),
                last_turn.operation_id,
            ),
        )
    seen: list[tuple[str | None, str | None]] = []
    tasks.stream = _session_resuming_stream(
        kind="node_chat", session_id="native-session-abc", stage_root=str(stage), seen=seen
    )
    request_id = str(uuid.uuid4())

    with signed_in_client(app) as client:
        base = f"/api/projects/{loop.project_id}/episodes/{loop.episode_id}"
        source = client.get(f"/api/projects/{loop.project_id}/episodes?mode=experiment_loop").json()
        assert source[0]["episode_id"] == loop.episode_id
        assert source[0]["can_continue"] is True

        response = client.post(
            f"{base}/continue", json={"invocation_ceiling": 3, "request_id": request_id}
        )
        assert response.status_code == 202, response.text
        payload = response.json()
        continuation_id = payload["episode_id"]
        assert payload["browser_requested"] is True
        assert continuation_id != loop.episode_id
        assert payload["mode"] == "experiment_loop"
        assert payload["control_node_id"] == EXPERIMENT_ID
        assert payload["continues_episode_id"] == loop.episode_id
        assert payload["graph_target"] == {"kind": "main", "branch_id": None}
        assert payload["budget"]["invocation_ceiling"] == 3
        assert payload["budget"]["invocations_used"] == 1
        assert payload["can_continue"] is False
        root_id = payload["root_operation_id"]

        replay = client.post(
            f"{base}/continue", json={"invocation_ceiling": 3, "request_id": request_id}
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["episode_id"] == continuation_id
        refused = client.post(
            f"{base}/continue", json={"invocation_ceiling": 3, "request_id": str(uuid.uuid4())}
        )
        assert refused.status_code == 409, refused.text

        root = wait_for_task(store, root_id, expect="succeeded")
        assert seen == [("native-session-abc", str(stage))]
        listed = client.get(f"/api/projects/{loop.project_id}/episodes?mode=experiment_loop").json()
        by_id = {item["episode_id"]: item for item in listed}
        assert by_id[loop.episode_id]["continued_by_episode_id"] == continuation_id
        assert by_id[loop.episode_id]["can_continue"] is False
        assert by_id[loop.episode_id]["ending"] == "exhausted"

    request = RunRequest.model_validate(root.request)
    assert root.parent_operation_id is None
    assert root.episode_id == continuation_id
    assert root.native_session_id == "native-session-abc"
    assert root.stage_root == str(stage)
    assert request.trigger == "experiment_run"
    assert request.charge_turn is True
    assert request.control_invocation == 1
    assert request.control_invocation_ceiling == 3
    assert request.control_episode_id == continuation_id
    assert request.control_node_id == EXPERIMENT_ID
    assert request.session_id == "native-session-abc"
    assert request.chat_id == loop.chat_id
    assert request.watcher_ids == []
    stored = store.episode(continuation_id)
    assert stored is not None
    assert stored.continuation_request_id == request_id
    assert stored.authorized_by is not None


def test_a_continuation_that_never_committed_resumes_its_source_session(
    manifest, tmp_path: Path
) -> None:
    """A continuation whose first turn failed before its handoff still resumes the chain."""

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    loop = _Loop(app)
    loop.start_episode()
    stage = tmp_path / "loop-stage"
    loop.bind_session(stage, native_session_id="native-session-abc")
    loop.settle_exhausted_ending()
    tasks = app.state.background_tasks
    store = tasks.store

    async def fail_before_handoff(*_args) -> AsyncIterator[str]:
        yield _sse(AgentEvent(event="session", session_id="native-session-abc"))
        yield _sse(AgentEvent(event="error", text="The turn failed before its handoff."))

    tasks.stream = fail_before_handoff
    projects = f"/api/projects/{loop.project_id}"
    with signed_in_client(app) as client:
        first = client.post(
            f"{projects}/episodes/{loop.episode_id}/continue",
            json={"invocation_ceiling": 3, "request_id": str(uuid.uuid4())},
        )
        assert first.status_code == 202, first.text
        uncommitted_id = first.json()["episode_id"]
        wait_for_task(store, first.json()["root_operation_id"], expect="failed")
        stopped = client.post(f"{projects}/experiments/{NODE_PATH}/stop", json={})
        assert stopped.status_code == 200, stopped.text
        uncommitted = store.experiment_episode(uncommitted_id)
        assert uncommitted is not None and not uncommitted.session_bound
        resumable = store.experiment_resumable_binding(uncommitted_id)
        assert resumable is not None and resumable.episode_id == loop.episode_id
        assert store.episode(uncommitted_id).status == "stopped"

        seen: list[tuple[str | None, str | None]] = []
        tasks.stream = _session_resuming_stream(
            kind="node_chat", session_id="native-session-abc", stage_root=str(stage), seen=seen
        )
        listed = client.get(f"{projects}/episodes?mode=experiment_loop").json()
        assert {item["episode_id"]: item for item in listed}[uncommitted_id]["can_continue"]
        second = client.post(
            f"{projects}/episodes/{uncommitted_id}/continue",
            json={"invocation_ceiling": 3, "request_id": str(uuid.uuid4())},
        )
        assert second.status_code == 202, second.text
        root = wait_for_task(store, second.json()["root_operation_id"], expect="succeeded")

    assert seen == [("native-session-abc", str(stage))]
    request = RunRequest.model_validate(root.request)
    assert request.session_id == "native-session-abc"
    assert request.chat_id == loop.chat_id


def _continue_offer(control: dict) -> list[tuple[str, str]]:
    [action] = [item for item in control["presentation"]["actions"] if item["kind"] == "continue"]
    return [
        (blocker["node_id"], blocker["title"]) for blocker in action.get("override_blockers", [])
    ]


def test_no_override_is_offered_when_the_saved_stage_is_out_of_reach(manifest, tmp_path) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    loop = _Loop(app, invocation_ceiling=3)
    append_fixture_patch(loop.service, open_gate_patch(blocker=True))
    loop.start_episode()
    loop.bind_session(tmp_path / "loop-stage", native_session_id="native-session-abc")
    loop.settle_exhausted_ending(ending="human_pause")
    with app.state.background_tasks.store.connection() as connection:
        connection.execute(
            "UPDATE experiment_episode_state SET machine_id='elsewhere' WHERE episode_id=?",
            (loop.episode_id,),
        )
        connection.execute(
            "UPDATE graph_runs SET request_json=json_set(request_json,'$.run_on','elsewhere') "
            "WHERE operation_id='loop-root'"
        )

    paused = loop.control()
    assert (paused["ready_with_override"], _continue_offer(paused)) == (False, [])
    url = f"/api/projects/{loop.project_id}/episodes/{loop.episode_id}/continue"
    refused = loop.client.post(url, json={"invocation_ceiling": 2, "request_id": str(uuid.uuid4())})
    assert refused.status_code == 409, refused.text
    assert not isinstance(refused.json()["detail"], dict)


def test_resume_refuses_an_open_blocker_unless_the_member_overrides_it(
    manifest, tmp_path: Path
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    loop = _Loop(app, invocation_ceiling=3)
    append_fixture_patch(loop.service, open_gate_patch(blocker=True))
    loop.start_episode()
    stage = tmp_path / "loop-stage"
    loop.bind_session(stage, native_session_id="native-session-abc")
    loop.settle_exhausted_ending(ending="human_pause")
    tasks = app.state.background_tasks
    tasks.stream = _session_resuming_stream(
        kind="node_chat", session_id="native-session-abc", stage_root=str(stage), seen=[]
    )
    paused = loop.control()
    assert (paused["ready"], paused["ready_with_override"]) == (False, True)
    assert paused["recommendation"] == "resolve_requirements"
    assert _continue_offer(paused) == [(BLOCKER_ID, "Loader crashes")]
    url = f"/api/projects/{loop.project_id}/episodes/{loop.episode_id}/continue"
    body = {"invocation_ceiling": 3, "request_id": str(uuid.uuid4())}

    refused = loop.client.post(url, json=body)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == CONTINUATION_BLOCKED
    assert refused.json()["detail"]["blocker_ids"] == [BLOCKER_ID]
    assert tasks.store.episode_continuation(loop.episode_id) is None

    other = loop.client.post(url, json={**body, "override_blocker_ids": ["blk/other"]})
    assert other.status_code == 409, other.text
    assert other.json()["detail"]["blocker_ids"] == [BLOCKER_ID]
    response = loop.client.post(url, json={**body, "override_blocker_ids": [BLOCKER_ID]})
    assert response.status_code == 202, response.text
    root = wait_for_task(tasks.store, response.json()["root_operation_id"], expect="succeeded")
    assert RunRequest.model_validate(root.request).control_overridden_blocker_ids == [BLOCKER_ID]

    loop.episode_id = response.json()["episode_id"]
    loop.bind_session(stage, operation_id=root.operation_id)
    for wake in ("first-wake", "second-wake"):
        before = loop.loop_task_ids()
        loop.arm_watcher(wake, status="completed", origin_operation_id=root.operation_id)
        loop.deliver(wake)
        [woken] = loop.loop_task_ids() - before
        task = wait_for_task(tasks.store, woken, expect="succeeded")
        assert RunRequest.model_validate(task.request).control_overridden_blocker_ids == [
            BLOCKER_ID
        ]


def test_adding_turns_while_jobs_run_hands_their_watcher_to_the_continuation(
    manifest, tmp_path: Path
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    loop = _Loop(app, invocation_ceiling=1)
    loop.start_episode()
    stage = tmp_path / "loop-stage"
    loop.bind_session(stage, native_session_id="native-session-abc")
    loop.arm_watcher("queued-jobs")
    loop.settle_exhausted_ending()
    tasks = app.state.background_tasks
    tasks.stream = _session_resuming_stream(
        kind="node_chat", session_id="native-session-abc", stage_root=str(stage), seen=[]
    )
    url = f"/api/projects/{loop.project_id}/episodes/{loop.episode_id}/continue"

    response = loop.client.post(
        url, json={"invocation_ceiling": 3, "request_id": str(uuid.uuid4())}
    )

    assert response.status_code == 202, response.text
    continuation_id = response.json()["episode_id"]
    root = wait_for_task(tasks.store, response.json()["root_operation_id"], expect="succeeded")
    loop.episode_id = continuation_id
    loop.bind_session(stage, operation_id=root.operation_id)
    tasks.store.record_watcher_check("queued-jobs", status="completed", exit_code=0, error=None)
    before = loop.loop_task_ids()
    loop.deliver("queued-jobs")
    [woken] = loop.loop_task_ids() - before
    wake = RunRequest.model_validate(wait_for_task(tasks.store, woken, expect="succeeded").request)
    assert (wake.control_episode_id, wake.watcher_ids) == (continuation_id, ["queued-jobs"])


def test_a_note_on_continuing_an_ended_experiment_reaches_its_first_turn(
    manifest, tmp_path: Path
) -> None:
    from rcp.api.episode_routes import continue_episode_once
    from rcp.api.episodes import ContinueEpisodeBody

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    loop = _Loop(app)
    loop.start_episode()
    stage = tmp_path / "loop-stage"
    loop.bind_session(stage, native_session_id="native-session-abc")
    loop.settle_exhausted_ending()
    tasks = app.state.background_tasks
    store = tasks.store
    tasks.stream = _session_resuming_stream(
        kind="node_chat", session_id="native-session-abc", stage_root=str(stage), seen=[]
    )
    source = store.episode(loop.episode_id)
    assert source is not None and source.authorized_by is not None

    body = ContinueEpisodeBody(
        invocation_ceiling=2,
        request_id=str(uuid.uuid4()),
        note="The design changed: run three seeds, not one.",
    )
    continuation, replayed = continue_episode_once(
        source,
        body,
        authorized_by=source.authorized_by,
        catalog=app.state.catalog,
        background_tasks=tasks,
    )

    assert replayed is False
    assert continuation.root_operation_id is not None
    root = wait_for_task(store, continuation.root_operation_id, expect="succeeded")
    assert "run three seeds, not one." in RunRequest.model_validate(root.request).message
    again, replayed = continue_episode_once(
        source,
        body,
        authorized_by=source.authorized_by,
        catalog=app.state.catalog,
        background_tasks=tasks,
    )
    assert (again.episode_id, replayed) == (continuation.episode_id, True)
    for changed_note in ("Run five seeds instead.", None):
        with pytest.raises(HTTPException) as changed:
            continue_episode_once(
                source,
                body.model_copy(update={"note": changed_note}),
                authorized_by=source.authorized_by,
                catalog=app.state.catalog,
                background_tasks=tasks,
            )
        assert changed.value.status_code == 409
