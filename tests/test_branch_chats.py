from __future__ import annotations

import json
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

from rcp.agents import AgentEvent
from rcp.api.episode_branches import ensure_episode_graph_target
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.runs.auto_research import AutoResearchStartRequest
from rcp.runs.auto_research_admission import reserve_auto_research
from rcp.runs.episodes.isolation import ensure_episode_isolation
from rcp.service import RunRequest
from tests.helpers import signed_in_client

from .helpers import (
    agent_patch_json,
    append_fixture_patch,
    authorized_human,
    create_named_app,
    discuss_turn,
    fake_launch_admitted,
    seed_patch,
    shape_invalid_patch,
    wait_for_task,
    write_turn_outcome,
)
from .test_api import ScriptedLauncher, _experiment_fixture_patch
from .test_branch_history import _branch_patch
from .test_branch_target_storage import _merge_task


def _app_branch(manifest, tmp_path, *, include_experiment=False, owner_mode="auto_research"):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    service = app.state.catalog.open(app.state.default_project_id)
    append_fixture_patch(service, seed_patch())
    if include_experiment or owner_mode == "experiment_loop":
        append_fixture_patch(service, _experiment_fixture_patch())
    if owner_mode == "experiment_loop":
        with patch.object(
            app.state.background_tasks, "_spawn_record", side_effect=lambda record, *a, **kw: record
        ):
            response = signed_in_client(app).post(
                f"/api/projects/{app.state.default_project_id}/experiments/exp%2Fbounded-loop/run",
                json={"chat_id": str(uuid.uuid4()), "graph_isolation": True},
            )
        assert response.status_code == 202, response.json()
        root = app.state.catalog.store.agent_task(response.json()["operation_id"])
        episode = app.state.catalog.store.episode(root.episode_id)
        ensure_episode_isolation(
            service,
            app.state.catalog.store,
            episode.episode_id,
            RunRequest.model_validate(root.request),
        )
        return app, service, episode, root
    episode, root, request = reserve_auto_research(
        app.state.background_tasks,
        app.state.default_project_id,
        AutoResearchStartRequest(
            code_worktree=False,
            invocation_ceiling=3,
            provider="codex",
            model="",
            reasoning="medium",
            run_on=BACKEND_MACHINE_ID,
            run_truth_scope=["repo-a"],
        ),
        authorized_by=authorized_human(app),
        graph_base_head=service.history.head_ref(),
    )
    ensure_episode_graph_target(episode, catalog=app.state.catalog)
    ensure_episode_isolation(service, app.state.catalog.store, episode.episode_id, request)
    app.state.catalog.store.activate_auto_research_reservation(
        episode.episode_id, root.operation_id
    )
    return app, service, episode, root


@pytest.mark.parametrize("kind", ["project_chat", "node_chat"])
@pytest.mark.parametrize("owner_mode", ["auto_research", "experiment_loop"])
def test_branch_discuss_and_work_share_normal_session_during_and_after_episode(
    manifest, tmp_path, monkeypatch, kind, owner_mode
):
    """Old canonical records had no graphTarget; the task ledger still identifies this branch chat
    after restart, and no transcript content becomes task input.
    """
    app, main, episode, root = _app_branch(manifest, tmp_path, owner_mode=owner_mode)
    client = signed_in_client(app)
    store = app.state.catalog.store
    project_id = app.state.default_project_id
    branch_id = episode.graph_target.branch_id
    branch = main.for_graph_target(episode.graph_target)
    launcher = ScriptedLauncher(
        [{}, {"patch.json": agent_patch_json(_branch_patch("ev/human-review"))}, {}],
        message="The evidence answers the selected research question.",
    )
    monkeypatch.setattr(app.state.launcher, "stream", launcher.stream)
    chat_id = str(uuid.uuid4())
    payload = {
        "chat_id": chat_id,
        "node_id": "rq/learning-after-shift" if kind == "node_chat" else None,
        "message": "Explain this research context.",
        "mode": "discuss",
        "run_truth_scope": ["repo-a"],
    }
    url = f"/api/projects/{project_id}/tasks/{kind}?branch_id={branch_id}"
    first = discuss_turn(client, url, payload)
    assert first.status_code == 202, first.json()
    first_task = wait_for_task(store, first.json()["operation_id"])
    assert first_task.status == "succeeded", first_task.error
    assert first_task.episode_id is None
    assert first_task.graph_target == episode.graph_target
    assert first_task.dispatch_authority.scope.episode_id is None
    assert launcher.launch_kwargs[0]["capability"] == "discuss"

    store.complete_agent_task(root.operation_id, applied_revision=None, result={})
    store.mark_episode_stop_skipped(episode.episode_id)
    second = client.post(
        url,
        json={**payload, "mode": "work", "session_id": first_task.native_session_id},
    )
    assert second.status_code == 202, second.json()
    second_task = wait_for_task(store, second.json()["operation_id"])
    assert second_task.status == "succeeded", second_task.error
    assert second_task.result["graph_update"]["status"] == "applied", second_task.result
    assert second_task.episode_id is None
    assert second_task.graph_target == episode.graph_target
    assert "ev/human-review" in branch.history.state().nodes
    assert "ev/human-review" not in main.history.state().nodes
    assert launcher.resumed_sessions == [None, first_task.native_session_id]
    assert launcher.workspaces[0] == launcher.workspaces[1]
    assert launcher.launch_kwargs[1]["capability"] == "work_auto"

    third = discuss_turn(client, url, {**payload, "session_id": second_task.native_session_id})
    assert third.status_code == 202, third.json()
    assert wait_for_task(store, third.json()["operation_id"]).status == "succeeded"
    transcript_url = f"/api/projects/{project_id}/chats/{chat_id}"
    transcript = client.get(transcript_url, params={"branch_id": branch_id})
    assert transcript.status_code == 200, transcript.json()
    assert transcript.json()["graph_target"] == episode.graph_target.model_dump(mode="json")
    assert [message["mode"] for message in transcript.json()["messages"]] == [
        "discuss",
        "discuss",
        "work",
        "work",
        "discuss",
        "discuss",
    ]
    assert client.get(transcript_url).status_code == 404
    assert client.get(f"/api/projects/{project_id}/chats").json()["items"] == []
    branch_items = client.get(
        f"/api/projects/{project_id}/chats", params={"branch_id": branch_id}
    ).json()["items"]
    assert chat_id in {item["chat_id"] for item in branch_items}
    assert all(
        item["graph_target"] == episode.graph_target.model_dump(mode="json")
        for item in branch_items
    )
    branch_tasks = client.get(
        f"/api/projects/{project_id}/tasks", params={"branch_id": branch_id}
    ).json()
    assert all(
        item["graph_target"] == episode.graph_target.model_dump(mode="json")
        for item in branch_tasks
    )
    rejected = client.post(
        f"/api/projects/{project_id}/tasks/{kind}", json={**payload, "mode": "work"}
    )
    assert rejected.status_code == 422
    assert "another graph target" in rejected.json()["detail"]

    path = branch.chat_path(
        chat_id, chat_scope="node" if kind == "node_chat" else "project", node_id=payload["node_id"]
    )
    records = [json.loads(line) for line in path.read_text().splitlines()]
    assert all(
        record.pop("graphTarget") == episode.graph_target.model_dump(mode="json")
        for record in records
    )
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    assert client.get(transcript_url).status_code == 404
    assert client.get(transcript_url, params={"branch_id": branch_id}).json()[
        "graph_target"
    ] == episode.graph_target.model_dump(mode="json")


@pytest.mark.parametrize("kind", ["project_chat", "node_chat"])
def test_branch_merge_refuses_a_chat_turn_on_its_source(manifest, tmp_path, monkeypatch, kind):
    app, main, episode, root = _app_branch(manifest, tmp_path)
    client = signed_in_client(app)
    store = app.state.catalog.store
    store.complete_agent_task(root.operation_id, applied_revision=None, result={})
    store.mark_episode_stop_skipped(episode.episode_id)
    merge = store.create_branch_merge_task(_merge_task(store, episode, "held-merge"))
    branch = main.for_graph_target(episode.graph_target)
    before = branch.history.head_ref()
    launcher = ScriptedLauncher(
        [{"patch.json": agent_patch_json(_branch_patch("ev/merge-source-chat"))}],
        message="This branch records the episode's research context.",
    )
    monkeypatch.setattr(app.state.launcher, "stream", launcher.stream)
    payload = {
        "chat_id": str(uuid.uuid4()),
        "node_id": "rq/learning-after-shift" if kind == "node_chat" else None,
        "message": "Explain the episode graph while it merges.",
        "run_truth_scope": ["repo-a"],
    }
    url = f"/api/projects/{episode.project_id}/tasks/{kind}?branch_id={episode.graph_target.branch_id}"

    refused = client.post(url, json=payload)
    assert refused.status_code == 409, refused.json()
    assert launcher.calls == 0
    assert branch.history.head_ref() == before
    assert store.agent_task(merge.operation_id).status == "queued"


def test_branch_chat_api_requires_existing_canonical_branch_and_explicit_route(manifest, tmp_path):
    app, _main, episode, _root = _app_branch(manifest, tmp_path)
    client = signed_in_client(app)
    base = f"/api/projects/{app.state.default_project_id}"
    payload = {"chat_id": str(uuid.uuid4()), "message": "Explain this graph."}
    assert (
        client.post(f"{base}/tasks/project_chat?branch_id=invalid", json=payload).status_code == 404
    )
    assert (
        client.post(f"{base}/tasks/project_chat?branch_id={uuid.uuid4()}", json=payload).status_code
        == 404
    )
    assert (
        client.post(
            f"{base}/tasks/project_chat",
            json={**payload, "graph_target": episode.graph_target.model_dump(mode="json")},
        ).status_code
        == 422
    )


def _end_orchestrator(app, root, stage: Path, *, seed="resumed"):
    """Settle the chain root's orchestrator turn on a saved session, then end the chain."""
    store = app.state.catalog.store
    stage.mkdir()
    store.checkpoint_agent_task(
        root.operation_id,
        native_session_id="orchestrator-session",
        stage_machine_id=BACKEND_MACHINE_ID,
        stage_root=str(stage),
    )
    store.complete_agent_task(root.operation_id, applied_revision=None, result={})
    with store.connection() as connection:
        if seed == "history_only":
            connection.execute(
                "UPDATE graph_runs SET history_only = 1 WHERE operation_id = ?",
                (root.operation_id,),
            )
        elif seed == "other_provider":
            connection.execute(
                "UPDATE graph_runs SET request_json = ? WHERE operation_id = ?",
                (json.dumps({**root.request, "provider": "claude"}), root.operation_id),
            )
        elif seed in {"stale", "stale_superseded"}:
            store._insert_agent_task_receipt(
                connection,
                root.operation_id,
                "provider_terminal_error",
                store._bounded_receipt_payload({"classification": "stale_session"}),
                tier="summary",
                created_at=store.now(),
            )
            if seed == "stale_superseded":
                store._insert_agent_task_receipt(
                    connection,
                    root.operation_id,
                    "provider_terminal_error",
                    store._bounded_receipt_payload(
                        {"classification": "provider_error", "source": "event"}
                    ),
                    tier="diagnostic",
                    created_at=store.now(),
                )
    store.mark_episode_stop_skipped(root.episode_id)


@pytest.mark.parametrize(
    "seed", ["resumed", "history_only", "other_provider", "stale", "stale_superseded"]
)
def test_orchestrator_chat_takes_human_turns_only_after_the_chain_ends(
    manifest, tmp_path, monkeypatch, seed
):
    app, _main, episode, root = _app_branch(manifest, tmp_path)
    store = app.state.catalog.store
    fake_launch_admitted(monkeypatch, app.state.background_tasks)
    client = signed_in_client(app)
    url = (
        f"/api/projects/{episode.project_id}/tasks/project_chat"
        f"?branch_id={episode.graph_target.branch_id}"
    )
    payload = {
        "chat_id": episode.episode_id,
        "message": "What did the chain conclude?",
        "mode": "work",
        "provider": "codex",
        "run_on": BACKEND_MACHINE_ID,
        "run_truth_scope": ["repo-a"],
    }
    refused = client.post(url, json=payload)
    assert refused.status_code == 422
    assert refused.json()["detail"] == "auto_research_orchestrator_running"
    assert (
        store.child_human_turn_refusal(episode.project_id, episode.episode_id)["code"]
        == "auto_research_orchestrator_running"
    )

    _end_orchestrator(app, root, tmp_path / "stage", seed=seed)
    assert store.child_human_turn_refusal(episode.project_id, episode.episode_id) is None
    off_branch = client.post(url.split("?")[0], json=payload)
    assert off_branch.status_code == 422
    admitted = client.post(url, json=payload)
    assert admitted.status_code == 202, admitted.json()
    task = store.agent_task(admitted.json()["operation_id"])
    assert task.request["chat_id"] == episode.episode_id
    assert task.episode_id is None
    (resolution,) = [
        receipt.payload
        for receipt in store.agent_task_receipts(task.operation_id)
        if receipt.category == "chat_session_resolution"
    ]
    if seed in {"resumed", "stale_superseded"}:
        assert task.native_session_id == "orchestrator-session"
        assert task.stage_root == str(tmp_path / "stage")
        assert resolution["outcome"] == "continued"
        assert resolution["source_operation_id"] == root.operation_id
    else:
        assert task.native_session_id is None
        assert resolution["outcome"] == "fresh"
        assert (
            resolution["reason_code"]
            == {
                "history_only": "orchestrator_session_unavailable",
                "other_provider": "provider_switch_tail",
                "stale": "session_stale",
            }[seed]
        )
        assert resolution["source_operation_id"] == (
            root.operation_id if seed == "other_provider" else None
        )


def test_orchestrator_chat_turn_blocks_chain_continuation(manifest, tmp_path, monkeypatch):
    app, _main, episode, root = _app_branch(manifest, tmp_path)
    store = app.state.catalog.store
    fake_launch_admitted(monkeypatch, app.state.background_tasks)
    _end_orchestrator(app, root, tmp_path / "stage")
    response = signed_in_client(app).post(
        f"/api/projects/{episode.project_id}/tasks/project_chat"
        f"?branch_id={episode.graph_target.branch_id}",
        json={"chat_id": episode.episode_id, "message": "Summarize."},
    )
    assert response.status_code == 202, response.json()
    source = store.episode(episode.episode_id)
    with store.connection() as connection, pytest.raises(ValueError) as error:
        store.require_auto_research_continuation_available(connection, source)
    assert str(error.value) == f"auto_research_child_turn_active:{episode.episode_id}"
    store.complete_agent_task(response.json()["operation_id"], applied_revision=None, result={})
    with store.connection() as connection:
        store.require_auto_research_continuation_available(connection, source)


@pytest.mark.parametrize("action", ["resume", "retry"])
def test_branch_chat_recovery_uses_original_graph_target(manifest, tmp_path, monkeypatch, action):
    app, main, episode, root = _app_branch(manifest, tmp_path)
    store = app.state.catalog.store
    client = signed_in_client(app)
    base = f"/api/projects/{episode.project_id}"
    launched_targets: list[dict] = []
    native_session = str(uuid.uuid4())

    async def launch(_provider, prompt, **kwargs):
        launched_targets.append(kwargs)
        yield AgentEvent(event="session", session_id=native_session)
        if len(launched_targets) == 1:
            yield AgentEvent(event="paused", text="Paused at native checkpoint.")
            return
        (Path(kwargs["cwd"]) / "patch.json").write_text(
            agent_patch_json(_branch_patch("ev/recovered-branch-work"))
        )
        write_turn_outcome(Path(kwargs["cwd"]))
        yield AgentEvent(event="answer", text="The branch work is complete.")
        yield AgentEvent(event="done")

    monkeypatch.setattr(app.state.launcher, "stream", launch)
    started = client.post(
        f"{base}/tasks/project_chat?branch_id={episode.graph_target.branch_id}",
        json={"chat_id": str(uuid.uuid4()), "message": "Record the result.", "mode": "work"},
    )
    assert started.status_code == 202, started.json()
    previous = wait_for_task(store, started.json()["operation_id"])
    assert previous.status == "paused", previous.error
    store.complete_agent_task(root.operation_id, applied_revision=None, result={})
    store.mark_episode_stop_skipped(episode.episode_id)
    recovered = client.post(f"{base}/tasks/{previous.operation_id}/{action}", json={})
    assert recovered.status_code == 202, recovered.json()
    task = wait_for_task(store, recovered.json()["operation_id"])
    assert task.status == "succeeded", task.error
    assert task.graph_target == previous.graph_target == episode.graph_target
    assert task.episode_id is None
    assert task.request["mode"] == "work"
    assert (
        "ev/recovered-branch-work"
        in main.for_graph_target(episode.graph_target).history.state().nodes
    )
    assert "ev/recovered-branch-work" not in main.history.state().nodes
    assert store.unsettled_graph_target_tasks(episode.project_id, episode.graph_target) == []


def test_branch_chat_patch_repair_does_not_apply_to_main(manifest, tmp_path, monkeypatch):
    app, main, episode, _root = _app_branch(manifest, tmp_path)
    store = app.state.catalog.store
    client = signed_in_client(app)
    base = f"/api/projects/{episode.project_id}"
    invalid = agent_patch_json(shape_invalid_patch().model_copy(update={"kind": "work"}))
    launcher = ScriptedLauncher(
        [{"patch.json": invalid}] * 3
        + [{"patch.json": agent_patch_json(_branch_patch("ev/repaired-branch-work"))}],
        message="The work completed; the graph needs repair.",
    )
    monkeypatch.setattr(app.state.launcher, "stream", launcher.stream)
    started = client.post(
        f"{base}/tasks/project_chat?branch_id={episode.graph_target.branch_id}",
        json={"chat_id": str(uuid.uuid4()), "message": "Record the result.", "mode": "work"},
    )
    assert started.status_code == 202, started.json()
    previous = wait_for_task(store, started.json()["operation_id"])
    assert previous.result["graph_update"]["repairable"], previous.result
    repaired = client.post(f"{base}/tasks/{previous.operation_id}/repair-graph-update", json={})
    assert repaired.status_code == 202, repaired.json()
    task = wait_for_task(store, repaired.json()["operation_id"])
    assert task.status == "succeeded", task.error
    assert task.graph_target == previous.graph_target == episode.graph_target
    assert task.episode_id is None
    assert task.result["graph_update"]["status"] == "applied", task.result
    assert (
        "ev/repaired-branch-work"
        in main.for_graph_target(episode.graph_target).history.state().nodes
    )
    assert "ev/repaired-branch-work" not in main.history.state().nodes


@pytest.mark.parametrize("owner_mode", ["auto_research", "experiment_loop"])
def test_human_branch_experiment_has_own_episode_and_target_bound_recovery(
    manifest, tmp_path, monkeypatch, owner_mode
):
    """Models the active orchestrator, not a queued reservation that provider settlement could
    dispatch into this test's launcher.
    """
    app, main, branch_episode, root = _app_branch(
        manifest, tmp_path, include_experiment=True, owner_mode=owner_mode
    )
    store = app.state.catalog.store
    client = signed_in_client(app)
    base = f"/api/projects/{branch_episode.project_id}"
    sessions: list[str | None] = []
    native_session = str(uuid.uuid4())

    async def launch(_provider, _prompt, **kwargs):
        sessions.append(kwargs.get("session_id"))
        yield AgentEvent(event="session", session_id=native_session)
        if len(sessions) == 1:
            yield AgentEvent(event="paused", text="Paused at native checkpoint.")
            return
        repository = manifest.repository_map["repo-a"].path
        (Path(kwargs["cwd"]) / "watchers").mkdir(exist_ok=True)
        (Path(kwargs["cwd"]) / "watchers" / "job.json").write_text(
            json.dumps(
                {
                    "purpose": "job finishes",
                    "checks": [
                        {
                            "check_command": "false",
                            "log_path": str(Path(repository) / "check.log"),
                            "cwd": repository,
                        }
                    ],
                }
            )
        )
        (Path(kwargs["cwd"]) / "patch.json").write_text(
            agent_patch_json(_branch_patch("ev/experiment-review"))
        )
        yield AgentEvent(event="answer", text="The bounded check is complete.")
        yield AgentEvent(event="done")

    if owner_mode == "experiment_loop":
        store.complete_agent_task(root.operation_id, applied_revision=None, result={})
        store.mark_episode_stop_skipped(branch_episode.episode_id)
    else:
        assert store.mark_agent_task_running(root.operation_id)
    monkeypatch.setattr(app.state.launcher, "stream", launch)
    started = client.post(
        f"{base}/experiments/exp%2Fbounded-loop/run?branch_id={branch_episode.graph_target.branch_id}",
        json={"chat_id": str(uuid.uuid4())},
    )
    assert started.status_code == 202, started.json()
    previous = wait_for_task(store, started.json()["operation_id"])
    assert previous.status == "paused", previous.error
    assert previous.graph_target == branch_episode.graph_target
    assert previous.episode_id not in {None, branch_episode.episode_id}
    experiment = store.episode(previous.episode_id)
    assert experiment.graph_base_head == branch_episode.graph_base_head
    assert experiment.isolation_owner_episode_id == branch_episode.episode_id
    assert store.auto_research_child_experiments(branch_episode.episode_id) == []
    store.complete_agent_task(root.operation_id, applied_revision=None, result={})
    store.mark_episode_stop_skipped(branch_episode.episode_id)
    recovered = client.post(f"{base}/tasks/{previous.operation_id}/resume", json={})
    assert recovered.status_code == 202, recovered.json()
    task = wait_for_task(store, recovered.json()["operation_id"])
    assert task.status == "succeeded", task.error
    assert task.graph_target == branch_episode.graph_target
    assert task.episode_id == previous.episode_id
    assert sessions == [None, native_session]
    assert (
        "ev/experiment-review"
        in main.for_graph_target(branch_episode.graph_target).history.state().nodes
    )
    assert "ev/experiment-review" not in main.history.state().nodes


def test_restart_creates_and_launches_a_reserved_experiment_branch(
    manifest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process stops after admission commits and before the branch exists."""
    from functools import partial

    from rcp.background import BackgroundAgentTasks
    from rcp.runs.experiment_admission import reconcile_reserved_experiment_branch_roots

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    service = app.state.catalog.open(app.state.default_project_id)
    append_fixture_patch(service, seed_patch())
    append_fixture_patch(service, _experiment_fixture_patch())
    tasks = app.state.background_tasks
    with (
        patch("rcp.api.experiments.ensure_episode_graph_target", lambda *a, **kw: None),
        patch.object(tasks, "_spawn_record", side_effect=lambda record, *a, **kw: record),
    ):
        response = signed_in_client(app).post(
            f"/api/projects/{app.state.default_project_id}/experiments/exp%2Fbounded-loop/run",
            json={"chat_id": str(uuid.uuid4()), "graph_isolation": True},
        )
    assert response.status_code == 202, response.json()
    root = tasks.store.agent_task(response.json()["operation_id"])
    assert root.status == "queued"
    branch_id = tasks.store.episode(root.episode_id).graph_target.branch_id
    with pytest.raises(KeyError):
        service.history.branch(branch_id)

    restarted = BackgroundAgentTasks(tasks.store, tasks.stream)
    spawned: list[str] = []
    monkeypatch.setattr(
        restarted, "_spawn_record", lambda record, *a, **kw: spawned.append(record.operation_id)
    )
    ensure = partial(ensure_episode_graph_target, catalog=app.state.catalog)
    assert reconcile_reserved_experiment_branch_roots(restarted, ensure) == [root.operation_id]
    assert spawned == [root.operation_id]
    assert service.history.branch(branch_id).head_ref().target.branch_id == branch_id


def test_branch_retry_does_not_initialize_branch(manifest, tmp_path, monkeypatch):
    from rcp.history.branches import BranchHistoryManager

    app, _main, episode, _root = _app_branch(manifest, tmp_path)
    store = app.state.catalog.store
    project_id = app.state.default_project_id

    async def fail(*_args):
        yield f"data: {AgentEvent(event='error', text='provider disconnected').model_dump_json()}\n\n"

    app.state.background_tasks.stream = fail
    with signed_in_client(app) as client:
        started = client.post(
            f"/api/projects/{project_id}/tasks/project_chat",
            params={"branch_id": episode.graph_target.branch_id},
            json={"chat_id": str(uuid.uuid4()), "message": "Explain."},
        )
        assert started.status_code == 202, started.text
        original = wait_for_task(store, started.json()["operation_id"], expect="failed")

        def refuse_initialization(*_args, **_kwargs):
            raise AssertionError("Retry must not initialize a branch")

        monkeypatch.setattr(BranchHistoryManager, "initialize", refuse_initialization)
        retried = client.post(
            f"/api/projects/{project_id}/tasks/{original.operation_id}/retry", json={}
        )
        assert retried.status_code == 202, retried.text
        wait_for_task(store, retried.json()["operation_id"], expect="failed")


def test_stop_persists_exact_target_before_display_failure(manifest, tmp_path, monkeypatch):
    """The accepted Stop is answered even when the display read after it fails."""
    from fastapi import HTTPException

    from rcp.api import experiments

    app, _main, episode, _root = _app_branch(manifest, tmp_path, owner_mode="experiment_loop")
    store = app.state.catalog.store
    project_id = app.state.default_project_id

    def unavailable(*_args, **_kwargs):
        raise HTTPException(status_code=503, detail="Display generation unavailable")

    monkeypatch.setattr(experiments, "get_project_writer", unavailable)
    experiments.stop_bound_experiment_episode(
        project_id, episode, store=store, catalog=app.state.catalog
    )
    runtime = store.experiment_loop_runtime(
        project_id, episode.control_node_id, graph_target=episode.graph_target
    )
    assert runtime.episode_id == episode.episode_id
    assert runtime.stop_requested


def test_old_private_fork_on_a_graph_branch_reads_and_sends_on_its_target(manifest, tmp_path):
    from rcp.storage import AgentTaskRecord

    app, _main, episode, _root = _app_branch(manifest, tmp_path)
    store = app.state.catalog.store
    project_id = app.state.default_project_id
    client = signed_in_client(app)
    thread = next(
        t
        for t in store.ensure_agent_threads(
            store.local_owner.user_id, [project_id], default_names=("Pip",)
        )
        if t.project_id == project_id
    )
    now = store.now()
    stage = tmp_path / "source-stage"
    stage.mkdir()
    store.create_agent_task(
        AgentTaskRecord(
            operation_id="private-source",
            project_id=project_id,
            kind="project_chat",
            status="running",
            graph_target=episode.graph_target,
            request=RunRequest(
                chat_id=thread.thread_id,
                chat_scope="project",
                mode="work",
                provider="codex",
                model="",
                reasoning="medium",
                run_on=BACKEND_MACHINE_ID,
                message="Branch work",
            ).model_dump(mode="json"),
            created_at=now,
            updated_at=now,
            status_message="running",
            authorized_by=authorized_human(app),
        )
    )
    store.checkpoint_agent_task(
        "private-source",
        native_session_id="source-session",
        stage_machine_id=BACKEND_MACHINE_ID,
        stage_root=str(stage),
    )
    store.complete_agent_task("private-source", applied_revision=None, result={})
    fork = store.create_chat_fork(project_id, thread.thread_id, "private-source", str(uuid.uuid4()))
    assert fork.graph_target == episode.graph_target

    transcript = client.get(f"/api/agent-threads/{fork.chat_id}/transcript")
    assert transcript.status_code == 200, transcript.text
    assert transcript.json()["graph_target"] == episode.graph_target.model_dump(mode="json")
    assert transcript.json()["origin"]["source_operation_id"] == "private-source"
    with patch.object(
        app.state.background_tasks, "_spawn_record", side_effect=lambda record, *a, **kw: record
    ):
        sent = client.post(
            f"/api/agent-threads/{fork.chat_id}/turns",
            json={
                "message": "Continue",
                "mode": "work",
                "provider": "codex",
                "model": "",
                "reasoning": "medium",
                "run_on": BACKEND_MACHINE_ID,
            },
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
    assert sent.status_code == 202, sent.text
    assert store.agent_task(sent.json()["operation_id"]).graph_target == episode.graph_target
