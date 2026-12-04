from __future__ import annotations

import pytest

from rcp.core.transition_models import GraphTargetRef
from rcp.storage import AgentTaskRecord
from tests.helpers import create_named_app, signed_in_client
from tests.test_api_questions import _question


def test_other_members_private_thread_is_hidden_from_existing_routes(manifest, tmp_path):
    """Per-operation controls resolve the private owner through the task's chat."""
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    client = signed_in_client(app)
    thread = next(
        t
        for t in store.ensure_agent_threads("another-member", [project_id], default_names=("Pip",))
        if t.project_id == project_id
    )
    question = _question(store, project_id, owner_id=thread.thread_id)
    now = store.now()
    task = store.create_agent_task(
        AgentTaskRecord(
            operation_id="private-turn",
            project_id=project_id,
            kind="project_chat",
            status="failed",
            request={"chat_id": thread.thread_id, "message": "private"},
            created_at=now,
            updated_at=now,
            status_message="failed",
        )
    )
    base = f"/api/projects/{project_id}"
    for path in (
        f"chats/{thread.thread_id}",
        f"chats/{thread.thread_id}/questions",
        f"tasks/{task.operation_id}",
    ):
        assert client.get(f"{base}/{path}").status_code == 404
    for control in ("steer", "pause", "resume", "retry"):
        assert (
            client.post(f"{base}/tasks/{task.operation_id}/{control}", json={}).status_code == 404
        )
    for action in ("answer", "dismiss"):
        assert (
            client.post(f"{base}/questions/{question.question_id}/{action}", json={}).status_code
            == 404
        )
    assert not client.get(f"{base}/tasks").json()
    assert not client.get(f"{base}/chats?inventory=true").json()["items"]


def test_legacy_chat_without_thread_row_stays_public(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    client = signed_in_client(app)
    question = _question(store, project_id)
    base = f"/api/projects/{project_id}"
    assert client.get(f"{base}/chats/chat/questions").status_code == 200
    assert (
        client.post(f"{base}/questions/{question.question_id}/dismiss", json={}).status_code == 200
    )


def test_thread_attribution_is_projection_only_and_follows_parent(tmp_path):
    from rcp.storage import AppStore

    store = AppStore(tmp_path / "app.sqlite3")
    thread = store.ensure_agent_threads("member", ["project"], default_names=("Pip",))[1]
    now = store.now()
    parent = store.create_agent_task(
        AgentTaskRecord(
            operation_id="origin",
            project_id="project",
            kind="project_chat",
            status="failed",
            request={"chat_id": thread.thread_id},
            created_at=now,
            updated_at=now,
            status_message="failed",
        )
    )
    child = store.create_agent_task(
        parent.model_copy(
            update={
                "operation_id": "child",
                "parent_operation_id": parent.operation_id,
                "request": {},
            }
        )
    )
    expected = {"thread_id": thread.thread_id, "name": "Pip 2"}
    assert store.via_agent(parent.operation_id) == expected
    assert store.via_agent(child.operation_id) == expected
    started = store.create_agent_task(
        parent.model_copy(
            update={
                "operation_id": "experiment-root",
                "parent_operation_id": None,
                "request": {"started_from_operation_id": parent.operation_id},
            }
        )
    )
    assert store.via_agent(started.operation_id) == expected
    assert store.via_agent("old-public-operation") is None
    assert store.agent_task(parent.operation_id) == parent


def test_private_thread_fork_preserves_owner_and_visibility(manifest, tmp_path):
    from uuid import uuid4

    from rcp.service import RunRequest
    from tests.test_api import _chat_task_execution

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    client = signed_in_client(app)
    owner = store.local_owner.user_id
    thread = next(
        t
        for t in store.ensure_agent_threads(owner, [project_id], default_names=("Pip",))
        if t.project_id
    )
    request = RunRequest(
        chat_id=thread.thread_id,
        chat_scope="project",
        mode="work",
        provider="claude",
        run_on="backend",
        message="Private work",
    )
    source = _chat_task_execution(app, request, "source-turn")
    source.checkpoint_stage("backend", str(tmp_path / "source-stage"))
    store.checkpoint_agent_task(source.operation_id, native_session_id="source-session")
    store.complete_agent_task(source.operation_id, applied_revision=None, result={})
    base = f"/api/projects/{project_id}/chats"
    assert client.get(f"{base}/{thread.thread_id}/branch").status_code == 404
    body = {"operation_id": source.operation_id, "request_id": str(uuid4())}
    response = client.post(f"{base}/{thread.thread_id}/branch", json=body)
    assert response.status_code == 200, response.text
    fork_id = response.json()["chat_id"]
    fork = store.agent_thread(fork_id)
    assert fork is not None and fork.user_id == owner and not fork.is_default
    assert fork.project_id == project_id
    assert store.agent(fork_id).visibility == "private"
    assert store.private_chat_owner(fork_id) == owner
    assert fork_id in store.private_chat_ids_except("another-member")
    assert fork_id not in store.private_chat_ids_except(owner)
    replay = client.post(f"{base}/{thread.thread_id}/branch", json=body)
    assert replay.status_code == 200 and replay.json()["chat_id"] == fork_id
    assert store.pending_chat_fork_profile(project_id, fork_id)["provider"] == "claude"
    picked = client.post(f"/api/agent-threads/{fork_id}/agent", json={"provider": "codex"})
    assert picked.status_code == 409
    assert store.pending_chat_fork_profile(project_id, fork_id)["provider"] == "claude"
    assert store.agent_thread(fork_id).agent_provider != "codex"
    assert store.agent_task(source.operation_id).native_session_id == "source-session"


def test_private_project_archive_survives_thread_listing(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    client = signed_in_client(app)
    thread = next(
        t
        for t in store.ensure_agent_threads(
            store.local_owner.user_id, [project_id], default_names=("Pip",)
        )
        if t.project_id
    )
    url = f"/api/projects/{project_id}/chats/{thread.thread_id}/archive"
    for route in (url, f"/api/agent-threads/{thread.thread_id}/archive"):
        archived = client.post(route, json={"archived": True})
        assert archived.status_code == 409, archived.text
        assert archived.json()["detail"] == "default_thread_cannot_be_archived"
    assert not store.chat_archived(project_id, thread.thread_id)
    rows = client.get("/api/agent-threads").json()["threads"]
    assert next(row for row in rows if row["thread_id"] == thread.thread_id)["is_default"]


def test_task_ownership_filter_precedes_recent_limit(tmp_path):
    from rcp.storage import AppStore

    store = AppStore(tmp_path / "app.sqlite3")
    private = next(
        t
        for t in store.ensure_agent_threads("other", ["project"], default_names=("Pip",))
        if t.project_id
    )
    for operation, chat, date in (
        ("public", "public-chat", "2026-01-01"),
        ("private", private.thread_id, "2026-01-02"),
    ):
        store.create_agent_task(
            AgentTaskRecord(
                operation_id=operation,
                project_id="project",
                kind="project_chat",
                status="failed",
                request={"chat_id": chat},
                created_at=date + "T00:00:00+00:00",
                updated_at=date + "T00:00:00+00:00",
                status_message="failed",
            )
        )
    assert [
        task.operation_id for task in store.agent_tasks("project", limit=1, user_id="viewer")
    ] == ["public"]


def test_saved_private_artifacts_are_owner_only(manifest, tmp_path):
    """A private artifact cannot be pulled into another member's turn as a reference."""
    import uuid

    from rcp.artifacts import descriptor_for
    from rcp.storage import Artifact

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    client = signed_in_client(app)
    own = store.local_owner.user_id
    artifacts_by_owner = {}
    for owner in (own, "another-member", None):
        chat_id = (
            next(
                t.thread_id
                for t in store.ensure_agent_threads(owner, [project_id], default_names=("Pip",))
                if t.project_id
            )
            if owner
            else "public-chat"
        )
        operation_id = str(uuid.uuid4())
        now = store.now()
        kept = descriptor_for(operation_id, "legacy.html", media_type="text/html").model_copy(
            update={
                "kept_filename": "legacy.html",
                "kept_at": now,
            }
        )
        store.create_agent_task(
            AgentTaskRecord(
                operation_id=operation_id,
                project_id=project_id,
                kind="project_chat",
                status="succeeded",
                request={"chat_id": chat_id},
                created_at=now,
                updated_at=now,
                finished_at=now,
                status_message="Done",
                result={"artifacts": [kept.model_dump(mode="json")]},
            )
        )
        artifact = Artifact(
            artifact_id=uuid.uuid4().hex,
            project_id=project_id,
            supplier="turn",
            supplier_id=operation_id,
            origin_operation_id=operation_id,
            source_name="saved.html",
            media_type="text/html",
            created_at=now,
            kept_at=now,
        )
        store.create_artifact(artifact, data=b"<p>saved</p>")
        artifacts_by_owner[owner] = {artifact.artifact_id, kept.artifact_id}
        response = client.get(
            f"/api/projects/{project_id}/artifacts/{artifact.artifact_id}/content"
        )
        assert response.status_code == (404 if owner == "another-member" else 200)
    listed = client.get(f"/api/projects/{project_id}/artifacts")
    assert listed.status_code == 200
    assert {row["artifact_id"] for row in listed.json()} == (
        artifacts_by_owner[own] | artifacts_by_owner[None]
    )
    from rcp.project_references import resolve_project_artifact

    for owner, ids in artifacts_by_owner.items():
        stored = next(i for i in ids if store.artifact(i) is not None)
        if owner == "another-member":
            with pytest.raises(ValueError):
                resolve_project_artifact(store, project_id, stored, viewer_id=own)
        else:
            assert resolve_project_artifact(store, project_id, stored, viewer_id=own).content


def test_space_references_resolve_only_the_members_projects(manifest, tmp_path):
    """Paths outside every member project, and another member's private output, read as missing."""
    import uuid

    from rcp.storage import Artifact

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    client = signed_in_client(app)
    own = store.local_owner.user_id
    threads = store.ensure_agent_threads(own, [project_id], default_names=("Pip", "Moss"))
    space = next(t.thread_id for t in threads if t.kind == "space")
    other_thread = next(
        t.thread_id
        for t in store.ensure_agent_threads("another-member", [project_id], default_names=("Pip",))
        if t.project_id
    )

    def saved(project: str, chat_id: str | None) -> str:
        now = store.now()
        artifact = Artifact(
            artifact_id=uuid.uuid4().hex,
            project_id=project,
            supplier="turn",
            supplier_id=uuid.uuid4().hex,
            chat_id=chat_id,
            source_name="saved.html",
            media_type="text/html",
            created_at=now,
            kept_at=now,
        )
        store.create_artifact(artifact, data=b"<p>saved</p>")
        return artifact.artifact_id

    url = f"/api/agent-threads/{space}/references"
    repository = manifest.repositories[0].path
    assert client.get(url, params={"path": f"{repository}/train.py"}).json() == {
        "project_id": project_id
    }
    assert client.get(url, params={"artifact_id": saved(project_id, None)}).json() == {
        "project_id": project_id
    }
    for params in (
        {"path": str(tmp_path / "elsewhere" / "file.py")},
        {"artifact_id": saved("not-a-member-project", None)},
        {"artifact_id": saved(project_id, other_thread)},
        {"artifact_id": "unknown"},
    ):
        assert client.get(url, params=params).status_code == 404, params


def test_rejoin_reopens_access_lost_branches_even_when_default_is_open(tmp_path):
    from rcp.storage import AppStore

    store = AppStore(tmp_path / "app.sqlite3")
    threads = store.ensure_agent_threads("member", ["project"], default_names=("Pip",))
    project = next(thread for thread in threads if thread.project_id)
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO agent_threads(thread_id,user_id,kind,project_id,created_at,is_default,closed_at,closed_reason) "
            "VALUES('branch','member','project','project',?,0,?,'access_lost')",
            (project.created_at, store.now()),
        )
    store.set_chat_archived("project", "branch", "member", archived=True)
    reopened = store.ensure_agent_threads("member", ["project"], default_names=("Pip",))
    assert next(thread for thread in reopened if thread.thread_id == "branch").closed_at is None
    assert store.chat_archived("project", "branch")
    from tests.test_agent_threads_storage import _insert_watcher

    _insert_watcher(store, "branch-watcher", project_id="project", chat_id="branch")
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO agent_schedules(schedule_id,thread_id,created_operation_id,idempotency_key,cron,timezone,note,state,created_at) "
            "VALUES('branch-schedule','branch','op','key','0 9 * * *','UTC','note','active',?)",
            (store.now(),),
        )
    store.close_agent_thread("branch", reason="access_lost")
    store.close_agent_thread(project.thread_id, reason="access_lost")
    reopened = store.ensure_agent_threads("member", ["project"], default_names=("Pip",))
    assert all(thread.closed_at is None for thread in reopened)
    assert store.chat_archived("project", "branch")
    with store.connection() as connection:
        assert connection.execute(
            "SELECT cancelled_at FROM watchers WHERE watcher_id='branch-watcher'"
        ).fetchone()[0]
        assert (
            connection.execute(
                "SELECT state FROM agent_schedules WHERE schedule_id='branch-schedule'"
            ).fetchone()[0]
            == "disabled"
        )


def _branch_source(store, scope, thread, operation):
    now = store.now()
    return store.create_agent_task(
        AgentTaskRecord(
            operation_id=operation,
            project_id=scope,
            kind="space_chat" if thread.kind == "space" else "project_chat",
            status="succeeded",
            request={"chat_id": thread.thread_id, "provider": "claude", "run_on": "backend"},
            native_session_id=operation + "-session",
            stage_root="/stage",
            created_at=now,
            updated_at=now,
            finished_at=now,
            status_message="Done",
        )
    )


def test_space_branch_origin_privacy_and_archive(manifest, tmp_path):
    from uuid import uuid4

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    client = signed_in_client(app)
    owner = store.local_owner.user_id
    space = next(
        t
        for t in store.ensure_agent_threads(owner, [], default_names=("Pip",))
        if t.kind == "space"
    )
    source = _branch_source(store, store.space_id, space, "space-source")
    url = f"/api/agent-threads/{space.thread_id}/branch"
    body = {"operation_id": source.operation_id, "request_id": str(uuid4())}
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    branch = response.json()["chat_id"]
    assert response.json()["origin"]["source_operation_id"] == source.operation_id
    assert (
        client.get(f"/api/agent-threads/{branch}/transcript").json()["origin"]
        == response.json()["origin"]
    )
    assert store.agent_thread(branch).is_default is False
    assert store.agent_thread(branch).agent_provider == "claude"
    for archived in (True, False):
        result = client.post(f"/api/agent-threads/{branch}/archive", json={"archived": archived})
        assert result.status_code == 200, result.text
        assert store.chat_archived(store.space_id, branch) is archived
    assert (
        client.post(
            f"/api/agent-threads/{space.thread_id}/archive", json={"archived": True}
        ).status_code
        == 409
    )
    assert store.private_chat_owner(branch) == owner
    project = next(
        t
        for t in store.ensure_agent_threads(
            owner, [app.state.default_project_id], default_names=("Pip",)
        )
        if t.project_id
    )
    handoff = dict(
        source_thread_id=branch,
        source_operation_id="fork-turn",
        idempotency_key="handoff",
        message="Check",
    )
    assert (
        store.create_agent_handoff(**handoff, target_thread_id=project.thread_id).source_thread_id
        == branch
    )
    with pytest.raises(ValueError):
        store.create_agent_handoff(**handoff, target_thread_id=branch)


def test_branch_cards_are_isolated(manifest, tmp_path):
    from uuid import uuid4

    from rcp.storage.question_models import QuestionOrigin

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    client = signed_in_client(app)
    owner = store.local_owner.user_id
    project_id = app.state.default_project_id
    defaults = store.ensure_agent_threads(owner, [project_id], default_names=("Pip",))
    cards = {}
    for thread in defaults:
        scope = thread.project_id or store.space_id
        source = _branch_source(store, scope, thread, thread.thread_id + "-source")
        for index in range(2):
            fork = store.create_chat_fork(
                scope, thread.thread_id, source.operation_id, str(uuid4())
            )
            question = store.create_or_get_question(
                origin=QuestionOrigin(
                    project_id=scope,
                    owner_kind="chat",
                    owner_id=fork.chat_id,
                    operation_id=source.operation_id,
                    provider="claude",
                    native_session_id="session",
                    stage_root="/stage",
                    capability="work_auto",
                    write_scope_fingerprint="scope",
                    graph_target=GraphTargetRef(),
                ),
                key=str(index),
                question="Allow?",
                choices=["Approve", "Decline"],
                card={
                    "action": {
                        "kind": "truth_scope",
                        "project_id": project_id,
                        "alias": "repo-a",
                        "writable": True,
                    },
                    "pinned": {},
                },
            )
            cards[fork.chat_id] = question.question_id
    for thread_id, question_id in cards.items():
        result = client.get("/api/agent-threads/cards", params={"thread_id": thread_id})
        assert result.status_code == 200, result.text
        assert [card["question_id"] for card in result.json()["asked_cards"]] == [question_id]
    member = client.get("/api/agent-threads/cards").json()
    space_cards = {
        question for thread, question in cards.items() if store.agent_thread(thread).kind == "space"
    }
    assert not space_cards.intersection(card["question_id"] for card in member["asked_cards"])


def test_task_views_offer_branch_at_recorded_cut_and_session_tail(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    client = signed_in_client(app)
    project_id = app.state.default_project_id
    thread = next(
        t
        for t in store.ensure_agent_threads(
            store.local_owner.user_id, [project_id], default_names=("Pip",)
        )
        if t.project_id
    )
    first = _branch_source(store, project_id, thread, "first")
    second = store.create_agent_task(first.model_copy(update={"operation_id": "second"}))
    base = f"/api/projects/{project_id}/tasks"
    assert client.get(f"{base}/{first.operation_id}").json()["can_branch"] is False
    assert client.get(f"{base}/{second.operation_id}").json()["can_branch"] is True
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET native_cut_point='cut' WHERE operation_id=?",
            (first.operation_id,),
        )
    listed = {task["operation_id"]: task for task in client.get(base).json()}
    assert listed[first.operation_id]["can_branch"] is True
    assert listed[second.operation_id]["can_branch"] is True
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET history_only=1 WHERE operation_id=?", (second.operation_id,)
        )
    assert client.get(f"{base}/{second.operation_id}").json()["can_branch"] is False


def test_served_space_fork_from_first_turn_retry_and_restore(manifest, monkeypatch, caplog):
    import logging
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from uuid import uuid4

    from rcp.agents import AgentEvent
    from tests.helpers import store_test_claude_token, wait_until
    from tests.test_space_chat_runtime import _served_space_client

    with TemporaryDirectory(prefix="rcp-space-fork-", dir="/tmp") as directory:
        app = create_named_app(str(manifest.path), data_dir=Path(directory))
        store = app.state.background_tasks.store
        store_test_claude_token(store)
        monkeypatch.setattr(
            "rcp.runs.space_chat.install_space_hidden_read_scope", lambda scope: scope
        )
        observed = []
        fail_fork = True

        async def provider(_provider, _prompt, **kwargs):
            nonlocal fail_fork
            observed.append(kwargs)
            if kwargs.get("fork_session_id") and fail_fork:
                fail_fork = False
                yield AgentEvent(event="error", text="Fork preparation rejected")
                yield AgentEvent(event="done")
                return
            (kwargs["cwd"] / "outcome.json").write_text('{"status":"done"}')
            session = "child-session" if kwargs.get("fork_session_id") else "source-session"
            yield AgentEvent(event="session", session_id=session)
            yield AgentEvent(event="answer", text="Ready.", cut_point=f"cut-{len(observed)}")
            yield AgentEvent(event="done")

        monkeypatch.setattr(app.state.launcher, "stream", provider)
        with _served_space_client(app) as client:
            source = next(
                row
                for row in client.get("/api/agent-threads").json()["threads"]
                if row["kind"] == "space"
            )
            base = f"/api/agent-threads/{source['thread_id']}"
            client.put(base + "/browser", json={"browser_requested": False})
            operations = []

            def settled(thread_base, operation):
                wait_until(lambda: store.agent_task(operation).status in {"succeeded", "failed"})
                return client.get(thread_base + "/tasks/" + operation).json()

            for index in range(3):
                sent = client.post(
                    base + "/turns", json={"provider": "claude", "message": f"turn {index}"}
                )
                assert sent.status_code == 202, sent.text
                operation = sent.json()["operation_id"]
                assert settled(base, operation)["status"] == "succeeded"
                operations.append(operation)
            branch = client.post(
                base + "/branch", json={"operation_id": operations[0], "request_id": str(uuid4())}
            )
            assert branch.status_code == 200, branch.text
            fork_id = branch.json()["chat_id"]
            fork_base = f"/api/agent-threads/{fork_id}"
            transcript = client.get(fork_base + "/transcript").json()
            assert transcript["messages"] == []
            assert transcript["origin"]["source_operation_id"] == operations[0]
            client.put(fork_base + "/browser", json={"browser_requested": False})
            sent = client.post(
                fork_base + "/turns", json={"provider": "codex", "message": "branch turn"}
            )
            assert sent.status_code == 202, sent.text
            failed = sent.json()["operation_id"]
            assert settled(fork_base, failed)["status"] == "failed"
            retry = client.post(fork_base + f"/tasks/{failed}/retry", json={})
            assert retry.status_code == 202, retry.text
            assert settled(fork_base, retry.json()["operation_id"])["status"] == "succeeded"
            assert [call["fork_cut_point"] for call in observed[-2:]] == ["cut-1", "cut-1"]
            assert [call["fork_session_id"] for call in observed[-2:]] == [
                "source-session",
                "source-session",
            ]
            transcript = client.get(fork_base + "/transcript").json()
            assert transcript["origin"]["source_operation_id"] == operations[0]
            assert any(message["text"] == "Ready." for message in transcript["messages"])
            for archived in (True, False):
                response = client.post(fork_base + "/archive", json={"archived": archived})
                assert response.status_code == 200, response.text
                assert store.chat_archived(store.space_id, fork_id) is archived
            other = next(
                t
                for t in store.ensure_agent_threads("other-member", [], default_names=("Pip",))
                if t.kind == "space"
            )
            other_source = _branch_source(store, store.space_id, other, "other-source")
            other_fork = store.create_chat_fork(
                store.space_id, other.thread_id, other_source.operation_id, str(uuid4())
            )
            assert (
                client.get(f"/api/agent-threads/{other_fork.chat_id}/transcript").status_code == 404
            )
            assert (
                client.post(
                    f"/api/agent-threads/{other_fork.chat_id}/branch",
                    json={"operation_id": other_source.operation_id, "request_id": str(uuid4())},
                ).status_code
                == 404
            )
        assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


@pytest.mark.parametrize("kind", ["project", "space"])
def test_branch_route_refusal_contract(manifest, tmp_path, kind):
    from uuid import uuid4

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    client = signed_in_client(app)
    project_id = app.state.default_project_id
    thread = next(
        t
        for t in store.ensure_agent_threads(
            store.local_owner.user_id, [project_id], default_names=("Pip",)
        )
        if t.kind == kind
    )
    scope = thread.project_id or store.space_id
    source = _branch_source(store, scope, thread, "source")
    url = (
        f"/api/agent-threads/{thread.thread_id}/branch"
        if kind == "space"
        else f"/api/projects/{project_id}/chats/{thread.thread_id}/branch"
    )
    request_id = str(uuid4())
    assert (
        client.post(
            url, json={"operation_id": source.operation_id, "request_id": request_id}
        ).status_code
        == 200
    )
    later = store.create_agent_task(source.model_copy(update={"operation_id": "later"}))
    reused = client.post(url, json={"operation_id": later.operation_id, "request_id": request_id})
    assert reused.status_code == 409, reused.text
    assert reused.json()["detail"]["code"] == "chat_branch_request_reused"
    store.create_agent_task(
        source.model_copy(
            update={
                "operation_id": "wrong-chat",
                "request": {**source.request, "chat_id": str(uuid4())},
            }
        )
    )
    store.create_agent_task(
        source.model_copy(
            update={
                "operation_id": "wrong-scope",
                "project_id": "other-scope",
            }
        )
    )
    for operation, code in (
        ("missing", "chat_turn_not_branchable"),
        ("wrong-chat", "chat_turn_not_branchable"),
        ("wrong-scope", "chat_turn_not_branchable"),
        (source.operation_id, "chat_fork_source_moved"),
    ):
        refused = client.post(url, json={"operation_id": operation, "request_id": str(uuid4())})
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"]["code"] == code
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET status='running' WHERE operation_id=?", (later.operation_id,)
        )
    refused = client.post(
        url, json={"operation_id": later.operation_id, "request_id": str(uuid4())}
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "chat_turn_not_branchable"


def test_agy_task_does_not_offer_branch(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    client = signed_in_client(app)
    project_id = app.state.default_project_id
    thread = next(
        t
        for t in store.ensure_agent_threads(
            store.local_owner.user_id, [project_id], default_names=("Pip",)
        )
        if t.project_id
    )
    source = _branch_source(store, project_id, thread, "agy-source")
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET runtime_id='agy.stream-json.v1', request_json=json_set(request_json, '$.provider', 'agy') WHERE operation_id=?",
            (source.operation_id,),
        )
    detail = client.get(f"/api/projects/{project_id}/tasks/{source.operation_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["can_branch"] is False


def test_private_parent_owns_send_back_and_its_wording(manifest, tmp_path):
    import json

    from tests.test_api_questions import _child_of_chat

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    client = signed_in_client(app)
    thread = next(
        t
        for t in store.ensure_agent_threads("another-member", [project_id], default_names=("Pip",))
        if t.project_id == project_id
    )
    _child_of_chat(store, project_id, thread.thread_id)
    question = _question(store, project_id, owner_kind="episode", owner_id="child")
    store.escalate_question(
        question.question_id, shown_question="Private rewording", shown_details="Private context"
    )
    base = f"/api/projects/{project_id}"
    [row] = client.get(f"{base}/episodes/child/questions").json()
    assert row["question"] == question.question
    assert row["details"] == question.details
    assert row["asked_question"] is None and row["asked_details"] is None
    assert not row["can_send_back"]
    response = client.post(f"{base}/questions/{question.question_id}/send-back", json={})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "question_private"
    with store.connection() as connection:
        titles = [
            json.loads(payload)["title"]
            for (payload,) in connection.execute(
                "SELECT payload_json FROM digest_events WHERE kind='question_attention'"
            )
        ]
    assert titles and "Private rewording" not in titles


def test_reading_my_private_project_thread_for_the_inventory_returns_read_markers(
    manifest, tmp_path
):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    with signed_in_client(app) as client:
        thread = next(
            row
            for row in client.get("/api/agent-threads").json()["threads"]
            if row["project_id"] == project_id
        )
        read = client.post(
            f"/api/agent-threads/{thread['thread_id']}/read?project_id={project_id}&inventory=true",
            json={"read_through": app.state.background_tasks.store.now()},
        )
    assert read.status_code == 200, read.text
    assert set(read.json()) == {"baseline", "reads", "latest_finished", "archived"}
    assert thread["thread_id"] in read.json()["reads"]
