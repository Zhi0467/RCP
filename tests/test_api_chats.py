from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

from rcp.api.dependencies import get_graph_service
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.runs.chat import _append_chat_exchange
from rcp.service import (
    ChatSummary,
    RunRequest,
    canonical_chat_backup_sources,
    iter_canonical_chat_backup_prefix,
)
from rcp.transport import StateUnavailable
from tests.helpers import signed_in_client

from .helpers import create_named_app, fake_launch_admitted


def test_chat_append_and_projection_preserve_unicode_line_separators(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    service = app.state.service
    text = "before\x85middle\u2028more\u2029after"
    request = RunRequest(chat_id=str(uuid.uuid4()), chat_scope="project", message=text)
    _append_chat_exchange(service, request, text, None, None)
    _append_chat_exchange(service, request, text, None, None)

    transcript = service.chat_transcript(request.chat_id)
    assert transcript is not None
    assert [(item.role, item.text) for item in transcript.messages] == [
        ("user", text),
        ("assistant", text),
        ("user", text),
        ("assistant", text),
    ]


def test_a_parent_answered_question_keeps_its_chat_readable_and_backed_up(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    service = app.state.service
    request = RunRequest(chat_id=str(uuid.uuid4()), chat_scope="project", message="Which split?")
    _append_chat_exchange(service, request, "Which split?", None, None)
    root = service.history.workspace.root
    path = next((root / "chat").glob(f"*{request.chat_id}.jsonl"))
    first = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    answer = {
        **first,
        "uuid": str(uuid.uuid4()),
        "trigger": "agent",
        "text": "Use the held-out split.",
        "questionId": str(uuid.uuid4()),
        "answerRevision": 1,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(answer) + "\n")

    transcript = service.chat_transcript(request.chat_id)
    assert transcript is not None
    assert transcript.messages[-1].trigger == "agent"
    source = next(item for item in canonical_chat_backup_sources(root) if item.path == path)
    captured = b"".join(
        iter_canonical_chat_backup_prefix(source, project_id="project", operation_projects={})
    )
    assert b"Use the held-out split." in captured


def test_chat_summary_carries_the_newest_turns_setup(manifest, tmp_path):
    """Cards read an agent's setup from its summary, since most agents' turns are not loaded.
    History alone still names the agent for chats without task records, and an origin-bound artifact
    edit writes history on the artifact's older agent.
    """
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    service = app.state.service
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    chat_id = str(uuid.uuid4())
    request = RunRequest(
        chat_id=chat_id,
        chat_scope="project",
        message="go",
        provider="codex",
        model="gpt-6-astra",
        reasoning="high",
        run_on="laptop",
    )
    _append_chat_exchange(service, request, "done", None, None)
    summary = next(item for item in service.chat_summaries().items if item.chat_id == chat_id)
    assert summary.agent_setup is not None
    assert (summary.agent_setup.provider, summary.agent_setup.model) == ("codex", "gpt-6-astra")

    from rcp.storage import AgentTaskRecord
    from tests.test_auto_research_children_storage import _identity

    now = store.now()
    store.create_agent_task(
        AgentTaskRecord(
            operation_id=str(uuid.uuid4()),
            project_id=project_id,
            kind="project_chat",
            status="running",
            request={**request.model_dump(mode="json"), "provider": "claude", "model": None},
            created_at=now,
            updated_at=now,
            status_message="",
            authorized_by=_identity(store),
        )
    )
    _append_chat_exchange(service, request, "edited", None, None)
    row = next(
        item
        for item in client.get(f"/api/projects/{project_id}/chats").json()["items"]
        if item["chat_id"] == chat_id
    )
    assert row["agent_setup"] == {
        "provider": "claude",
        "model": None,
        "reasoning": "high",
        "fast": False,
        "run_on": "laptop",
        "selected_at": now,
    }
    chat = client.get(f"/api/projects/{project_id}/chats/{chat_id}").json()
    assert chat["agent_setup"] == row["agent_setup"]


def test_a_finished_paper_chat_summary_keeps_its_focus(manifest, tmp_path):
    from rcp.storage import AgentTaskRecord
    from tests.test_auto_research_children_storage import _identity

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    service = app.state.service
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    chat_id = str(uuid.uuid4())
    request = RunRequest(chat_id=chat_id, chat_scope="project", message="edit", focus="paper")
    store.admit_chat_focus(project_id, chat_id, "paper")
    now = store.now()
    store.create_agent_task(
        AgentTaskRecord(
            operation_id=str(uuid.uuid4()),
            project_id=project_id,
            kind="project_chat",
            status="succeeded",
            request=request.model_dump(mode="json"),
            created_at=now,
            updated_at=now,
            status_message="",
            authorized_by=_identity(store),
        )
    )
    _append_chat_exchange(service, request, "done", None, None)
    for query in ("", "?inventory=true"):
        rows = client.get(f"/api/projects/{project_id}/chats{query}").json()["items"]
        assert next(row for row in rows if row["chat_id"] == chat_id)["focus"] == "paper"


def test_batch_chat_reader_validates_and_reads_a_split_chat_as_one(manifest, tmp_path, monkeypatch):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    service = app.state.service
    good, split, missing = (str(uuid.uuid4()) for _ in range(3))
    for chat_id, scope, node_id, message in [
        (good, "project", None, "Read this chat."),
        (split, "node", "rq/split", "First, on the node."),
        (split, "project", None, "Then, mislabelled."),
    ]:
        _append_chat_exchange(
            service,
            RunRequest(chat_id=chat_id, chat_scope=scope, node_id=node_id, message=message),
            "A retained answer.",
            None,
            None,
        )
    scans = []
    original = service._canonical_chat_files

    def counted(root):
        scans.append(True)
        return original(root)

    monkeypatch.setattr(service, "_canonical_chat_files", counted)
    transcripts = service.chat_transcripts([good, split, missing, good])
    assert set(transcripts) == {good, split}
    assert transcripts[good].messages[-1].text == "A retained answer."
    assert len(scans) == 1
    merged = transcripts[split]
    assert (merged.kind, merged.node_id) == ("node_chat", "rq/split")
    assert [message.text for message in merged.messages if message.role == "user"] == [
        "First, on the node.",
        "Then, mislabelled.",
    ]
    listed = [row for row in service._canonical_chat_summaries() if row.chat_id == split]
    assert [(row.kind, row.message_count) for row in listed] == [
        ("node_chat", len(merged.messages))
    ]
    assert service.chat_transcripts([]) == {}
    for invalid in ["not-a-uuid", good.upper()]:
        with pytest.raises(ValueError, match="chat_id must be"):
            service.chat_transcripts([good, invalid])


def test_chat_history_is_paginated_from_full_canonical_transcripts(
    manifest, tmp_path, monkeypatch
) -> None:
    """Neither malformed files nor a valid transcript reached through a symlink can enter the
    canonical list. Task metadata from another target cannot hide the stored canonical name.
    """
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    project_id = app.state.default_project_id
    chat_dir = manifest.research_dir / "chat"
    chat_dir.mkdir(exist_ok=True)
    chat_ids: list[str] = []
    long_answer = "full-answer-" + ("x" * 20_000)

    store = app.state.background_tasks.store
    for index in range(23):
        chat_id = str(uuid.uuid4())
        chat_ids.append(chat_id)
        timestamp = f"2026-07-31T{index:02d}:00:00+00:00"
        answer = long_answer if index == 0 else f"answer {index}"
        common = {
            "sessionId": chat_id,
            "nativeSessionId": str(uuid.uuid4()),
            "nodeId": None,
            "chatScope": "project",
            "provider": "codex",
            "model": "provider-default",
            "reasoning": "medium",
            "executionMachine": "laptop",
            "timestamp": timestamp,
        }
        records = [
            {
                **common,
                "uuid": str(uuid.uuid4()),
                "type": "user",
                "role": "user",
                "text": f"question {index}",
            },
            {
                **common,
                "uuid": str(uuid.uuid4()),
                "type": "assistant",
                "role": "assistant",
                "text": answer,
                "appliedRevision": None,
            },
        ]
        (chat_dir / f"project-{chat_id}.jsonl").write_text(
            "".join(json.dumps(record) + "\n" for record in records),
            encoding="utf-8",
        )

    (chat_dir / "malformed.jsonl").write_text("not json\n", encoding="utf-8")
    outside = tmp_path / "outside.jsonl"
    outside.write_text(
        (chat_dir / f"project-{chat_ids[0]}.jsonl").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (chat_dir / "outside-link.jsonl").symlink_to(outside)

    service = app.state.service
    original_read = service._read_chat_transcript
    parsed_paths: list[Path] = []

    def counted_read(path: Path, root: Path):
        parsed_paths.append(path)
        return original_read(path, root)

    monkeypatch.setattr(service, "_read_chat_transcript", counted_read)

    first = client.get(f"/api/projects/{project_id}/chats?offset=0&limit=7")
    assert first.status_code == 200
    assert first.json()["total"] == 23
    assert first.json()["offset"] == 0
    assert first.json()["limit"] == 7
    assert len(first.json()["items"]) == 7
    assert first.json()["items"][0]["title"] == "question 22"
    parsed_after_first_page = len(parsed_paths)
    assert parsed_after_first_page > len(first.json()["items"])

    discovered: list[str] = []
    for offset in range(0, 28, 7):
        page = client.get(f"/api/projects/{project_id}/chats?offset={offset}&limit=7").json()
        discovered.extend(item["chat_id"] for item in page["items"])
    assert set(discovered) == set(chat_ids)
    assert len(discovered) == 23
    assert len(parsed_paths) == parsed_after_first_page

    parsed_paths.clear()
    transcript = client.get(f"/api/projects/{project_id}/chats/{chat_ids[0]}")
    assert transcript.status_code == 200
    assert [message["role"] for message in transcript.json()["messages"]] == [
        "user",
        "assistant",
    ]
    assert transcript.json()["messages"][-1]["text"] == long_answer
    assert len(transcript.json()["messages"][-1]["text"]) > 16_000
    assert parsed_paths == [chat_dir / f"project-{chat_ids[0]}.jsonl"]

    store.set_chat_title(project_id, chat_ids[0], store.local_owner.user_id, "Stored name")
    assert (
        client.get(f"/api/projects/{project_id}/chats/{chat_ids[0]}").json()["title"]
        == "Stored name"
    )
    assert (
        next(
            row
            for row in client.get(f"/api/projects/{project_id}/chats?inventory=true").json()[
                "items"
            ]
            if row["chat_id"] == chat_ids[0]
        )["title"]
        == "Stored name"
    )

    from rcp.core.transition_models import GraphTargetRef

    canonical = next(
        row for row in service.chat_summaries(inventory=True).items if row.chat_id == chat_ids[0]
    )
    other_target = canonical.model_copy(
        update={
            "graph_target": GraphTargetRef(kind="branch", branch_id=str(uuid.uuid4())),
            "title": "Stale task title",
        }
    )
    merged = service.chat_summaries(inventory=True, task_summaries=[other_target])
    assert next(row.title for row in merged.items if row.chat_id == chat_ids[0]) == "Stored name"

    assert client.get(f"/api/projects/{project_id}/chats/not-a-uuid").status_code == 422
    assert client.get(f"/api/projects/{project_id}/chats/{uuid.uuid4()}").status_code == 404


def test_chat_history_reports_cold_generation_without_refresh(manifest, tmp_path, monkeypatch):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    service = app.state.service
    project_id = app.state.default_project_id
    service.history.workspace.remote = True

    @contextmanager
    def cold_snapshot():
        raise StateUnavailable("remote transcript is loading")
        yield

    def forbidden_refresh():
        raise AssertionError("a display request must not refresh")

    monkeypatch.setattr(service.history.workspace, "read_snapshot", cold_snapshot)
    monkeypatch.setattr(service.history.workspace, "refresh", forbidden_refresh)
    response = signed_in_client(app).get(f"/api/projects/{project_id}/chats")
    assert response.status_code == 503


def test_non_main_project_route_does_not_build_project_snapshot(
    manifest, tmp_path, monkeypatch
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    monkeypatch.setattr(
        app.state.service,
        "project_snapshot",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("chat history must not serialize the whole project")
        ),
    )

    response = signed_in_client(app).get(f"/api/projects/{project_id}/chats")

    assert response.status_code == 200
    assert response.json()["items"] == []


def test_chat_archive_and_title_are_project_display_choices(manifest, tmp_path) -> None:
    """Validation follows storage normalization, not raw request length."""
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    url = f"/api/projects/{app.state.default_project_id}"
    first, second = str(uuid.uuid4()), str(uuid.uuid4())

    def archive(chat_id, archived):
        return client.post(f"{url}/chats/{chat_id}/archive", json={"archived": archived})

    def rename(chat_id, title):
        return client.post(f"{url}/chats/{chat_id}/title", json={"title": title})

    def pin(chat_id, pinned):
        return client.post(f"{url}/chats/{chat_id}/pin", json={"pinned": pinned})

    assert archive(first, True).json() == {"archived": [first], "titles": {}, "pinned": []}
    assert archive(first, True).json()["archived"] == [first]
    assert archive(second, True).status_code == 200
    assert set(client.get(f"{url}/chat-display").json()["archived"]) == {first, second}
    assert archive(first, False).json()["archived"] == [second]
    assert archive("not-a-uuid", True).status_code == 422
    assert rename(second, "  Loss   sweep ").json() == {
        "archived": [second],
        "titles": {second: "Loss sweep"},
        "pinned": [],
    }
    assert archive(second, False).json() == {
        "archived": [],
        "titles": {second: "Loss sweep"},
        "pinned": [],
    }
    assert rename(second, "x" * 121).status_code == 422
    assert rename(second, " ").status_code == 422
    assert rename(second, None).status_code == 422
    assert client.post(f"{url}/chats/{second}/title", json={}).status_code == 422
    assert rename(second, " " * 121 + "Loss sweep").status_code == 200
    assert pin(first, True).json()["pinned"] == [first]
    assert pin(second, True).json()["pinned"] == [second, first]
    assert pin(first, False).json()["pinned"] == [second]
    assert pin(second, False).json() == {
        "archived": [],
        "titles": {second: "Loss sweep"},
        "pinned": [],
    }
    assert client.get(f"{url}/chat-display").json() == {
        "archived": [],
        "titles": {second: "Loss sweep"},
        "pinned": [],
    }


def test_chat_read_marker_only_moves_forward(manifest, tmp_path) -> None:
    """09:00-02:00 is 11:00 UTC and 13:00+01:00 is 12:00 UTC, so neither moves the marker."""
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    url = f"/api/projects/{app.state.default_project_id}"
    chat_id = str(uuid.uuid4())

    def mark(read_through):
        return client.post(f"{url}/chats/{chat_id}/read", json={"read_through": read_through})

    initial = client.get(f"{url}/chat-reads").json()
    assert initial["reads"] == {} and initial["latest_finished"] == {} and initial["baseline"]
    client.post(f"{url}/chats/{chat_id}/archive", json={"archived": True})
    assert client.get(f"{url}/chat-reads").json()["archived"] == [chat_id]
    later = "2026-09-27T12:00:00.000000+00:00"
    assert mark(later).json()["reads"] == {chat_id: later}
    assert mark("2026-09-27T09:00:00-02:00").json()["reads"] == {chat_id: later}
    assert mark("2026-09-27T13:00:00+01:00").json()["reads"] == {chat_id: later}
    assert mark("2026-09-27T12:30:00Z").json()["reads"] == {
        chat_id: "2026-09-27T12:30:00.000000+00:00"
    }
    assert mark("2026-09-27T12:30:00").status_code == 422
    assert (
        client.post(f"{url}/chats/not-a-uuid/read", json={"read_through": later}).status_code == 422
    )
    assert client.get(f"{url}/chat-reads").json()["baseline"] == initial["baseline"]


def test_browser_preference_is_local_and_snapshotted_at_admission(manifest, tmp_path):
    from rcp.runs.chat_admission import admit_fresh_chat_turn

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    store = app.state.catalog.store
    project_id = app.state.default_project_id
    chat_id = str(uuid.uuid4())
    url = f"/api/projects/{project_id}/chats/{chat_id}/browser"
    request = RunRequest(
        chat_id=chat_id, chat_scope="project", message="hello", browser_requested=False
    )
    _append_chat_exchange(app.state.service, request, "answer", None, None)
    before = app.state.service.chat_transcript(chat_id)
    assert client.get(url).json() == {"browser_requested": True}
    with admit_fresh_chat_turn(app.state.service, store, project_id, request) as admitted:
        assert admitted.browser_requested
    assert client.put(url, json={"browser_requested": False}).status_code == 200
    with admit_fresh_chat_turn(app.state.service, store, project_id, request) as admitted:
        assert not admitted.browser_requested
        assert client.put(url, json={"browser_requested": True}).status_code == 200
        assert not admitted.browser_requested
    assert app.state.service.chat_transcript(chat_id) == before
    assert client.get(url).json() == {"browser_requested": True}
    assert client.put(url, json={"browser_requested": True, "env": {}}).status_code == 422


def test_turning_the_browser_off_deletes_the_chat_profile_without_a_turn(
    manifest, tmp_path, monkeypatch
):
    from rcp.providers.browser_grant import BrowserOwnerKey
    from rcp.runs import browser_runtime_seam

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    store = app.state.catalog.store
    project_id = app.state.default_project_id
    chat_id = str(uuid.uuid4())
    owner = BrowserOwnerKey(
        space_id=store.space_id, project_id=project_id, stage_name="stage", host_key="local"
    )
    store.record_browser_owner(
        owner,
        machine_id=BACKEND_MACHINE_ID,
        workspace_dir="/stage/workspace",
        stage_root="/stage",
        chat_id=chat_id,
    )
    closed = []
    monkeypatch.setattr("rcp.runs.browser_lifecycle.browser_host_key", lambda host: "local")
    monkeypatch.setattr(
        browser_runtime_seam, "close_browser_owner", lambda owner, **kw: closed.append(kw)
    )
    url = f"/api/projects/{project_id}/chats/{chat_id}/browser"
    assert client.put(url, json={"browser_requested": True}).status_code == 200
    assert closed == []
    assert client.put(url, json={"browser_requested": False}).status_code == 200
    assert closed == [
        {
            "execution": None,
            "delete_profile": True,
            "data_dir": tmp_path / "data",
            "retained_lease_ids": [],
        }
    ]
    assert store.browser_owners(project_id) == []


@pytest.mark.parametrize("archived", [False, True])
def test_reenabling_browser_cancels_deferred_delete_unless_archived(
    manifest, tmp_path, monkeypatch, archived
):
    """Archive waits for the chat's live turn, and project deletion cleanup survives even a stale
    preference write.
    """
    from rcp.providers.browser_grant import BrowserOwnerKey
    from rcp.runs import browser_runtime_seam
    from rcp.runs.browser_lifecycle import retry_browser_cleanup

    from .test_api import _chat_task_execution

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    store = app.state.catalog.store
    project_id = app.state.default_project_id
    chat_id = str(uuid.uuid4())
    execution = _chat_task_execution(
        app, RunRequest(chat_id=chat_id, chat_scope="project", message="hello"), "browser-toggle"
    )
    stage = tmp_path / "data" / "run-stage" / "stage"
    execution.checkpoint_stage(BACKEND_MACHINE_ID, str(stage))
    owner = BrowserOwnerKey(
        space_id=store.space_id, project_id=project_id, stage_name="stage", host_key="local"
    )
    store.record_browser_owner(
        owner,
        machine_id=BACKEND_MACHINE_ID,
        workspace_dir=str(stage / "workspace"),
        stage_root=str(stage),
        chat_id=chat_id,
    )
    closed = []
    monkeypatch.setattr("rcp.runs.browser_lifecycle.browser_host_key", lambda host: "local")
    monkeypatch.setattr(
        browser_runtime_seam, "close_browser_owner", lambda owner, **kw: closed.append(kw)
    )
    url = f"/api/projects/{project_id}/chats/{chat_id}"
    assert client.put(f"{url}/browser", json={"browser_requested": True}).status_code == 200
    assert client.put(f"{url}/browser", json={"browser_requested": False}).status_code == 200
    assert store.browser_owners(project_id)[0]["delete_profile"] == 1
    if archived:
        store.complete_agent_task(execution.operation_id, applied_revision=None, result={})
        assert client.post(f"{url}/archive", json={"archived": True}).status_code == 200
    assert client.put(f"{url}/browser", json={"browser_requested": True}).status_code == 200
    assert len(closed) == int(archived)
    retry_browser_cleanup(store, finished_operation_id=execution.operation_id)
    assert len(closed) == int(archived)
    if not archived:
        retained = store.browser_owners(project_id)[0]
        assert (retained["close_requested"], retained["delete_profile"]) == (0, 0)
        store.complete_agent_task(execution.operation_id, applied_revision=None, result={})

        def unreachable(*args, **kwargs):
            raise OSError("host unreachable")

        monkeypatch.setattr(browser_runtime_seam, "close_browser_owner", unreachable)
        assert client.delete(f"/api/projects/{project_id}").status_code == 200
        store.set_chat_browser_requested(project_id, chat_id, browser_requested=True)
        pending = store.browser_owners(project_id)[0]
        assert (pending["close_requested"], pending["delete_profile"]) == (1, 1)
        assert pending["project_deletion_requested"] == 1
        registered = app.state.catalog.register(str(manifest.path))
        assert registered.project_id == project_id
        assert client.put(f"{url}/browser", json={"browser_requested": True}).status_code == 200
        pending = store.browser_owners(project_id)[0]
        assert (pending["close_requested"], pending["delete_profile"]) == (1, 1)


def test_inventory_pages_use_retained_cache_and_include_task_only_targets(
    manifest, tmp_path, monkeypatch
):
    """The inventory is one complete snapshot that paging parameters do not slice. The paged
    per-target list keeps only conversations its transcript route opens.
    """
    from rcp.core.transition_models import GraphTargetRef
    from rcp.storage import AgentTaskRecord
    from tests.test_auto_research_children_storage import _identity

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    service, store = app.state.service, app.state.catalog.store
    project_id = app.state.default_project_id
    branch = GraphTargetRef(kind="branch", branch_id=str(uuid.uuid4()))
    main_chat, branch_chat, task_chat = (str(uuid.uuid4()) for _ in range(3))
    for chat_id in [main_chat, branch_chat]:
        _append_chat_exchange(
            service,
            RunRequest(chat_id=chat_id, chat_scope="project", message="question"),
            "answer",
            None,
            None,
        )
    path = manifest.research_dir / "chat" / f"project-{branch_chat}.jsonl"
    records = [json.loads(line) for line in path.read_text().splitlines()]
    path.write_text(
        "".join(json.dumps({**row, "graphTarget": branch.model_dump()}) + "\n" for row in records)
    )
    now = store.now()
    store.create_agent_task(
        AgentTaskRecord(
            operation_id=str(uuid.uuid4()),
            project_id=project_id,
            kind="project_chat",
            status="succeeded",
            request={"chat_id": task_chat},
            created_at=now,
            updated_at=now,
            status_message="",
            authorized_by=_identity(store),
        )
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET graph_target_json = ? WHERE project_id = ?",
            (branch.model_dump_json(), project_id),
        )
    parsed = []
    original = service._read_chat_transcript

    def counted(path, root):
        parsed.append(path)
        return original(path, root)

    monkeypatch.setattr(service, "_read_chat_transcript", counted)
    url = f"/api/projects/{project_id}/chats"
    for _ in range(2):
        page = client.get(
            f"{url}?inventory=true&branch_id={branch.branch_id}&limit=1&offset=2"
        ).json()
        assert page["total"] == len(page["items"]) == 3
    rows = {row["chat_id"]: row for row in page["items"]}
    assert set(rows) == {main_chat, branch_chat, task_chat}
    assert len(parsed) == 2
    assert rows[task_chat]["message_count"] == 0
    assert (
        rows[task_chat]["graph_target"] == rows[branch_chat]["graph_target"] == branch.model_dump()
    )
    assert rows[branch_chat]["conversation_kind"] == "chat"
    assert [row["chat_id"] for row in client.get(url).json()["items"]] == [main_chat]
    on_main = [
        ChatSummary.model_validate({**row, "graph_target": {"kind": "main"}})
        for row in store.chat_inventory(project_id)
    ]
    assert task_chat not in {
        row.chat_id for row in service.chat_summaries(task_summaries=on_main).items
    }


def test_an_auto_research_chain_is_one_orchestrator_conversation_on_its_branch(
    manifest, tmp_path, monkeypatch
):
    """Messaging the ended orchestrator continues the chain, and its opening turn delivers the mail.
    A turn's live status reaches the transcript even outside the bounded task list.
    """
    from tests.test_episode_api import create_terminal_auto_episode

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    project_id = app.state.default_project_id
    tasks = app.state.background_tasks
    store = tasks.store
    root, root_task, _ = create_terminal_auto_episode(
        store,
        app.state.catalog.open(project_id).history,
        project_id,
        episode_id="orchestrator-card",
        report_error="Report unavailable.",
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET result_json = ?, agent_status_json = ? WHERE operation_id = ?",
            (
                json.dumps({"messages": ["First findings."]}),
                json.dumps({"context_tokens": 120, "messages": [{"text": "Checking.", "at": "t"}]}),
                root_task.operation_id,
            ),
        )
    fake_launch_admitted(monkeypatch, tasks)
    sent = client.post(
        f"/api/projects/{project_id}/episodes/{root.episode_id}/messages",
        json={"body": "Check the control.", "invocation_ceiling": 1, "request_id": "r1"},
    )
    assert sent.status_code == 201, sent.text
    continuation = store.episode(sent.json()["episode_id"])
    assert continuation is not None and continuation.episode_id != root.episode_id

    edit = root_task.model_copy(
        update={
            "operation_id": "orchestrator-edit",
            "kind": "artifact_edit",
            "episode_id": None,
            "dispatch_authority": None,
            "request": {
                "provider": root_task.request["provider"],
                "message": "Relabel the axis.",
                "artifact_edit": {
                    "reply_episode_id": root.episode_id,
                    "episode_id": root.episode_id,
                    "operation_id": "orchestrator-edit",
                },
            },
            "created_at": store.now(),
        }
    )
    store.create_artifact_edit_task(edit)
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET result_json = ? WHERE operation_id = ?",
            (json.dumps({"messages": ["Relabeled."]}), edit.operation_id),
        )
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET status = 'completed' WHERE episode_id = ?",
            (continuation.episode_id,),
        )
    chat_turn = root_task.model_copy(
        update={
            "operation_id": "orchestrator-chat-turn",
            "kind": "project_chat",
            "episode_id": None,
            "dispatch_authority": None,
            "request": {
                "provider": root_task.request["provider"],
                "model": "human-pick",
                "chat_id": root.episode_id,
                "message": "Follow up.",
            },
            "created_at": store.now(),
        }
    )
    store.create_agent_task(chat_turn)
    _append_chat_exchange(
        get_graph_service(app.state.catalog, project_id, root.episode_id, initialize=False),
        RunRequest(chat_id=root.episode_id, chat_scope="project", message="Follow up."),
        "Followed up.",
        None,
        None,
    )

    url = f"/api/projects/{project_id}/chats"
    inventory = client.get(f"{url}?inventory=true").json()["items"]
    cards = [row for row in inventory if row["chat_id"] == root.episode_id]
    assert len(cards) == 1
    assert cards[0]["conversation_kind"] == "auto_research"
    assert cards[0]["human_turn_refusal"] is None
    assert cards[0]["graph_target"] == root.graph_target.model_dump()
    assert cards[0]["message_count"] == 7
    assert cards[0]["agent_setup"]["model"] == "human-pick"

    branch = client.get(f"{url}/{root.episode_id}?branch_id={root.episode_id}")
    assert branch.status_code == 200, branch.text
    assert [
        (message["role"], message["operation_id"], message["text"])
        for message in branch.json()["messages"]
    ] == [
        ("user", root_task.operation_id, "Trace the strongest evidence."),
        ("assistant", root_task.operation_id, "First findings."),
        ("user", continuation.root_operation_id, "Check the control."),
        ("user", edit.operation_id, "Relabel the axis."),
        ("assistant", edit.operation_id, "Relabeled."),
        ("user", None, "Follow up."),
        ("assistant", None, "Followed up."),
    ]
    assert branch.json()["conversation_kind"] == "auto_research"
    joined = [message["agent_status"] for message in branch.json()["messages"]][1]
    assert (joined["context_tokens"], joined["messages"]) == (120, [])
    assert client.get(f"{url}/{root.episode_id}").status_code == 404


def test_private_branch_thread_can_be_archived(manifest, tmp_path):
    from tests.helpers import as_branch_thread

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    project_id = app.state.default_project_id
    store = app.state.background_tasks.store
    rows = store.ensure_agent_threads(
        store.local_owner.user_id, [project_id], default_names=("Pip",)
    )
    thread = next(row for row in rows if row.kind == "project")
    as_branch_thread(store, thread.thread_id)
    response = client.post(
        f"/api/projects/{project_id}/chats/{thread.thread_id}/archive", json={"archived": True}
    )
    assert response.status_code == 200, response.text
    assert store.chat_archived(project_id, thread.thread_id)


@pytest.mark.parametrize("status", ["queued", "paused"])
def test_archive_waits_for_the_chats_live_turn(manifest, tmp_path, status):
    from rcp.storage import AgentTaskRecord
    from tests.test_auto_research_children_storage import _identity

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    project_id = app.state.default_project_id
    store = app.state.background_tasks.store
    chat_id = str(uuid.uuid4())
    store.create_agent_task(
        AgentTaskRecord(
            operation_id="turn",
            project_id=project_id,
            kind="project_chat",
            status=status,
            request=RunRequest(chat_id=chat_id, chat_scope="project").model_dump(mode="json"),
            created_at=store.now(),
            updated_at=store.now(),
            status_message="",
            native_session_id="session" if status == "paused" else None,
            authorized_by=_identity(store),
        )
    )
    url = f"/api/projects/{project_id}/chats/{chat_id}/archive"
    response = client.post(url, json={"archived": True})
    assert (response.status_code, response.json()["detail"]) == (409, "chat_has_live_work")
    assert not store.chat_archived(project_id, chat_id)
    with store.connection() as connection:
        connection.execute("UPDATE graph_runs SET status='succeeded' WHERE operation_id='turn'")
    assert client.post(url, json={"archived": True}).status_code == 200
    assert store.chat_archived(project_id, chat_id)


def test_a_mailbox_wakes_prompt_is_not_a_members_message(manifest, tmp_path):
    """The wake is read from the turn's task, so transcripts written earlier are named too."""
    from rcp.background import AgentProcessControl, AgentTaskExecution
    from rcp.storage import AgentTaskRecord
    from tests.test_auto_research_children_storage import _identity

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    chat_id = str(uuid.uuid4())
    member = RunRequest(chat_id=chat_id, chat_scope="project", message="go", mode="work")
    woken = member.model_copy(
        update={"chat_wake": {"kind": "episode_mail", "item_ids": ["mail"], "chains": []}}
    )
    for operation_id, request in (("typed", member), ("woken", woken)):
        now = store.now()
        store.create_agent_task(
            AgentTaskRecord(
                operation_id=operation_id,
                project_id=project_id,
                kind="project_chat",
                status="succeeded",
                request=request.model_dump(mode="json"),
                created_at=now,
                updated_at=now,
                status_message="",
                authorized_by=_identity(store),
            )
        )
        execution = AgentTaskExecution(operation_id, store, AgentProcessControl())
        _append_chat_exchange(app.state.service, request, "done", None, None, execution=execution)
    messages = client.get(f"/api/projects/{project_id}/chats/{chat_id}").json()["messages"]
    assert [(item["role"], item.get("mailbox_wake")) for item in messages] == [
        ("user", None),
        ("assistant", None),
        ("user", "episode_mail"),
        ("assistant", None),
    ]


def test_transcript_messages_show_when_their_turn_happened(manifest, tmp_path, monkeypatch):
    """A member message shows its turn's first attempt; a reply shows when it finished; a steer
    keeps its own send time. The transcript's tasks load in one batch, not one read per message.
    """
    from rcp.background import AgentProcessControl, AgentTaskExecution
    from rcp.runs.steering import _receipt, _record_steer, _steering_transaction
    from rcp.storage import AgentTaskRecord
    from tests.test_auto_research_children_storage import _identity

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    client = signed_in_client(app)
    service = app.state.service
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    chat_id = str(uuid.uuid4())
    request = RunRequest(chat_id=chat_id, chat_scope="project", message="go")
    stamps = {
        "first": "2026-11-01T08:00:00+00:00",
        "retry": "2026-11-01T08:05:00+00:00",
        "last": "2026-11-01T08:10:00+00:00",
        "other_first": "2026-11-01T09:00:00+00:00",
        "other_last": "2026-11-01T09:05:00+00:00",
    }
    for name, created_at in stamps.items():
        store.create_agent_task(
            AgentTaskRecord(
                operation_id=name,
                project_id=project_id,
                kind="project_chat",
                status="succeeded",
                request=request.model_dump(mode="json"),
                created_at=created_at,
                updated_at=created_at,
                status_message="",
                authorized_by=_identity(store),
            )
        )
    with store.connection() as connection:
        for child, parent in (
            ("retry", "first"),
            ("last", "retry"),
            ("other_last", "other_first"),
        ):
            connection.execute(
                "UPDATE graph_runs SET parent_operation_id = ? WHERE operation_id = ?",
                (parent, child),
            )
        for operation_id, finished_at in (
            ("last", "2026-11-01T08:12:00+00:00"),
            ("other_last", "2026-11-01T09:07:00+00:00"),
        ):
            connection.execute(
                "UPDATE graph_runs SET finished_at = ? WHERE operation_id = ?",
                (finished_at, operation_id),
            )
    for operation_id in ("last", "other_last"):
        execution = AgentTaskExecution(operation_id, store, AgentProcessControl())
        _append_chat_exchange(service, request, "done", None, None, execution=execution)
    last = store.agent_task("last")
    assert last is not None
    with _steering_transaction(service):
        _record_steer(
            service,
            request,
            last,
            message_id=str(uuid.uuid4()),
            text="also this",
            receipt=_receipt(1, "turn", "refused", "not running"),
        )

    single_reads = []
    batches = []
    original_batch = store.agent_tasks_by_ids
    monkeypatch.setattr(store, "agent_task", lambda operation_id: single_reads.append(operation_id))

    def counted(ids):
        batches.append(list(ids))
        return original_batch(batches[-1])

    monkeypatch.setattr(store, "agent_tasks_by_ids", counted)
    messages = client.get(f"/api/projects/{project_id}/chats/{chat_id}").json()["messages"]
    assert [(message["role"], message.get("shown_at")) for message in messages] == [
        ("user", stamps["first"]),
        ("assistant", "2026-11-01T08:12:00+00:00"),
        ("user", stamps["other_first"]),
        ("assistant", "2026-11-01T09:07:00+00:00"),
        ("user", None),
    ]
    assert messages[4]["steering"] is not None
    assert single_reads == []
    assert [set(batch) for batch in batches] == [
        {"last", "other_last"},
        {"retry", "other_first"},
        {"first"},
    ]
