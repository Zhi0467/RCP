from __future__ import annotations

import io
import json
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

import pytest

import rcp.attachments as attachments_module
import rcp.storage.rows as rows_module
from rcp.agents import AgentEvent, PromptFactory
from rcp.attachments import ChatAttachmentStore, ProjectReferenceSource
from rcp.limits import RUN_STAGE_RETENTION_DAYS
from rcp.project_references import ResolvedProjectReference
from rcp.runs.tasks.discuss import stream_discuss_run
from rcp.runs.tasks.work import stream_work_run
from rcp.service import RunRequest
from tests.helpers import signed_in_client

from .helpers import append_fixture_patch, seed_patch, wait_for_task_response
from .helpers import create_named_app as create_app
from .test_api import _chat_task_execution, _event_frame


def _ids() -> tuple[str, str, str, str]:
    return "project", str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())


def test_attachment_batch_is_claimed_staged_immutable_and_supplied_by_path(
    tmp_path: Path,
) -> None:
    project_id, chat_id, client_id, operation_id = _ids()
    store = ChatAttachmentStore(tmp_path / "attachments")
    uploaded = store.add(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        filename="notes.md",
        media_type="text/markdown",
        source=io.BytesIO(b"# exact bytes\n"),
    )

    claimed = store.claim(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        attachment_set_id=uploaded.attachment_set_id,
        operation_id=operation_id,
    )
    stage = tmp_path / "stage"
    stage.mkdir()
    pointers = store.stage(
        claimed.attachment_batch_id,
        claimed.attachments,
        local_stage=stage,
        remote_stage=None,
    )

    assert Path(str(pointers[0]["path"])).read_bytes() == b"# exact bytes\n"
    assert pointers == [
        {
            "path": str(Path(str(pointers[0]["path"]))),
            "name": "notes.md",
            "media_type": "text/markdown",
            "size": 14,
        }
    ]
    assert Path(str(pointers[0]["path"])).stat().st_mode & 0o222 == 0
    prompt = PromptFactory.discuss_turn_prompt(
        artifact_path="/tmp/artifacts",
        scratch_path="/stage/scratch",
        human_message="Use the note.",
        attachments=pointers,
    )
    assert str(pointers[0]["path"]) in prompt


def test_attachment_set_scope_claim_and_release_are_enforced(tmp_path: Path) -> None:
    project_id, chat_id, client_id, operation_id = _ids()
    store = ChatAttachmentStore(tmp_path / "attachments")
    uploaded = store.add(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        filename="data.json",
        media_type="application/json",
        source=io.BytesIO(json.dumps({"ok": True}).encode()),
    )
    with pytest.raises(ValueError, match="does not belong"):
        store.claim(
            project_id=project_id,
            chat_id=chat_id,
            client_id=str(uuid.uuid4()),
            attachment_set_id=uploaded.attachment_set_id,
            operation_id=operation_id,
        )
    store.claim(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        attachment_set_id=uploaded.attachment_set_id,
        operation_id=operation_id,
    )
    with pytest.raises(ValueError, match="already been sent"):
        store.claim(
            project_id=project_id,
            chat_id=chat_id,
            client_id=client_id,
            attachment_set_id=uploaded.attachment_set_id,
            operation_id=str(uuid.uuid4()),
        )
    store.release(uploaded.attachment_set_id, operation_id)
    store.remove(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        attachment_set_id=uploaded.attachment_set_id,
        attachment_id=uploaded.attachment.attachment_id,
    )


def test_attachment_project_identity_migration_preserves_chat_and_client_scope(
    tmp_path: Path,
) -> None:
    old_project_id = "legacy-project"
    canonical_project_id = str(uuid.uuid4())
    _project_id, chat_id, client_id, operation_id = _ids()
    store = ChatAttachmentStore(tmp_path / "attachments")
    uploaded = store.add(
        project_id=old_project_id,
        chat_id=chat_id,
        client_id=client_id,
        filename="notes.txt",
        media_type="text/plain",
        source=io.BytesIO(b"notes"),
    )

    migration = store.prepare_project_identity_migration(
        old_project_id,
        canonical_project_id,
    )
    store.apply_project_identity_migration(migration)
    store.apply_project_identity_migration(migration)

    with pytest.raises(ValueError, match="does not belong"):
        store.claim(
            project_id=canonical_project_id,
            chat_id=str(uuid.uuid4()),
            client_id=client_id,
            attachment_set_id=uploaded.attachment_set_id,
            operation_id=operation_id,
        )
    claimed = store.claim(
        project_id=canonical_project_id,
        chat_id=chat_id,
        client_id=client_id,
        attachment_set_id=uploaded.attachment_set_id,
        operation_id=operation_id,
    )
    assert [item.attachment_id for item in claimed.attachments] == [
        uploaded.attachment.attachment_id
    ]


def test_attachment_project_identity_migration_rejects_invalid_metadata(
    tmp_path: Path,
) -> None:
    set_path = tmp_path / "attachments" / str(uuid.uuid4())
    set_path.mkdir(parents=True)
    (set_path / "metadata.json").write_text("not-json", encoding="utf-8")
    store = ChatAttachmentStore(tmp_path / "attachments")

    with pytest.raises(ValueError, match="metadata is invalid"):
        store.prepare_project_identity_migration("legacy-project", str(uuid.uuid4()))


def test_attachment_access_sweeps_expired_bytes(tmp_path: Path) -> None:
    project_id, chat_id, client_id, operation_id = _ids()
    store = ChatAttachmentStore(tmp_path / "attachments")
    uploaded = store.add(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        filename="old.txt",
        media_type="text/plain",
        source=io.BytesIO(b"old"),
    )
    claimed = store.claim(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        attachment_set_id=uploaded.attachment_set_id,
        operation_id=operation_id,
    )
    metadata_path = tmp_path / "attachments" / uploaded.attachment_set_id / "metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["expires_at"] = "2000-01-01T00:00:00+00:00"
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    stage = tmp_path / "stage"
    stage.mkdir()
    with pytest.raises(ValueError, match="not found or expired"):
        store.stage(
            claimed.attachment_batch_id,
            claimed.attachments,
            local_stage=stage,
            remote_stage=None,
        )
    assert not metadata_path.parent.exists()


def test_attachment_count_file_and_total_limits_are_independent(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(attachments_module, "CHAT_ATTACHMENT_MAX_COUNT", 2)
    monkeypatch.setattr(attachments_module, "CHAT_ATTACHMENT_MAX_FILE_BYTES", 5)
    monkeypatch.setattr(attachments_module, "CHAT_ATTACHMENT_MAX_TOTAL_BYTES", 8)
    project_id, chat_id, client_id, _operation_id = _ids()
    store = ChatAttachmentStore(tmp_path / "attachments")

    first = store.add(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        filename="first.txt",
        media_type="text/plain",
        source=io.BytesIO(b"1234"),
    )
    store.add(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        attachment_set_id=first.attachment_set_id,
        filename="second.txt",
        media_type="text/plain",
        source=io.BytesIO(b"5678"),
    )
    with pytest.raises(ValueError, match="at most 2 files"):
        store.add(
            project_id=project_id,
            chat_id=chat_id,
            client_id=client_id,
            attachment_set_id=first.attachment_set_id,
            filename="third.txt",
            media_type="text/plain",
            source=io.BytesIO(b"x"),
        )

    with pytest.raises(ValueError, match="Each attachment must be at most"):
        store.add(
            project_id=project_id,
            chat_id=str(uuid.uuid4()),
            client_id=client_id,
            filename="large.txt",
            media_type="text/plain",
            source=io.BytesIO(b"123456"),
        )

    total_chat_id = str(uuid.uuid4())
    total = store.add(
        project_id=project_id,
        chat_id=total_chat_id,
        client_id=client_id,
        filename="five.txt",
        media_type="text/plain",
        source=io.BytesIO(b"12345"),
    )
    with pytest.raises(ValueError, match="total at most"):
        store.add(
            project_id=project_id,
            chat_id=total_chat_id,
            client_id=client_id,
            attachment_set_id=total.attachment_set_id,
            filename="four.txt",
            media_type="text/plain",
            source=io.BytesIO(b"6789"),
        )


def test_remote_attachment_stage_queues_one_reusable_immutable_directory(tmp_path: Path) -> None:
    project_id, chat_id, client_id, operation_id = _ids()
    store = ChatAttachmentStore(tmp_path / "attachments")
    uploaded = store.add(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        filename="notes.txt",
        media_type="text/plain",
        source=io.BytesIO(b"remote bytes"),
    )
    claimed = store.claim(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        attachment_set_id=uploaded.attachment_set_id,
        operation_id=operation_id,
    )

    class RemoteStage:
        root = PurePosixPath("/tmp/rcp-run.test")
        queued: list[tuple[Path, str, bool]] = []

        def put_directory(self, source: Path, label: str, *, reuse: bool = False) -> str:
            self.queued.append((source, label, reuse))
            return str(self.root / "inputs" / label)

        def write_workspace_text(self, name: str, content: str) -> None:
            self.last_workspace_write = (name, content)

    remote = RemoteStage()
    pointers = store.stage(
        claimed.attachment_batch_id,
        claimed.attachments,
        local_stage=None,
        remote_stage=remote,  # type: ignore[arg-type]
    )

    assert len(remote.queued) == 1
    source, label, reuse = remote.queued[0]
    assert reuse is True
    assert source.name == "files"
    assert label == f"chat-attachments-v1-{claimed.attachment_batch_id}"
    staged_name = next(source.iterdir()).name
    assert pointers[0]["path"] == f"/tmp/rcp-run.test/inputs/{label}/{staged_name}"


@pytest.mark.parametrize(
    ("filename", "content", "message"),
    [
        ("archive.zip", b"PK\x03\x04", "not supported"),
        ("bad.txt", b"\xff", "valid UTF-8"),
        ("bad.json", b"{", "valid JSON"),
        ("bad.svg", b"<html/>", "svg root"),
        ("not-really.pdf", b"hello", "do not match"),
    ],
)
def test_attachment_ingress_rejects_unknown_or_mismatched_bytes(
    tmp_path: Path,
    filename: str,
    content: bytes,
    message: str,
) -> None:
    project_id, chat_id, client_id, _operation_id = _ids()
    store = ChatAttachmentStore(tmp_path / "attachments")
    with pytest.raises(ValueError, match=message):
        store.add(
            project_id=project_id,
            chat_id=chat_id,
            client_id=client_id,
            filename=filename,
            media_type="application/octet-stream",
            source=io.BytesIO(content),
        )


def test_attachment_api_claims_set_into_server_owned_task_metadata(
    manifest, tmp_path: Path
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    append_fixture_patch(app.state.service, seed_patch())
    project_id = app.state.default_project_id
    chat_id = str(uuid.uuid4())
    client_id = str(uuid.uuid4())
    with signed_in_client(app) as client:
        upload = client.post(
            f"/api/projects/{project_id}/chats/{chat_id}/attachments",
            data={"client_id": client_id},
            files={"file": ("notes.txt", b"temporary input", "text/plain")},
        )
        assert upload.status_code == 200
        uploaded = upload.json()
        started = client.post(
            f"/api/projects/{project_id}/tasks/project_chat",
            json={
                "chat_id": chat_id,
                "message": "Read the note.",
                "attachment_set_id": uploaded["attachment_set_id"],
                "attachment_client_id": client_id,
                "run_truth_scope": ["repo-a"],
            },
        )
        assert started.status_code == 202
        request = started.json()["request"]
        assert request["attachment_set_id"] is None
        assert request["attachment_client_id"] is None
        assert request["attachment_batch_id"] == uploaded["attachment_set_id"]
        assert request["attachments"] == [
            uploaded["attachment"] | {"expires_at": request["attachments"][0]["expires_at"]}
        ]

        removed = client.delete(
            f"/api/projects/{project_id}/chats/{chat_id}/attachments/"
            f"{uploaded['attachment']['attachment_id']}",
            params={
                "client_id": client_id,
                "attachment_set_id": uploaded["attachment_set_id"],
            },
        )
        assert removed.status_code == 422


def test_retry_is_withdrawn_and_refused_once_the_claimed_batch_expires(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    append_fixture_patch(app.state.service, seed_patch())
    project_id = app.state.default_project_id
    chat_id = str(uuid.uuid4())
    client_id = str(uuid.uuid4())

    async def failed_stream(_project_id, _kind, _request, _execution):
        yield _event_frame(AgentEvent(event="error", text="provider connection dropped"))

    app.state.background_tasks.stream = failed_stream
    with signed_in_client(app) as client:
        uploaded = client.post(
            f"/api/projects/{project_id}/chats/{chat_id}/attachments",
            data={"client_id": client_id},
            files={"file": ("notes.txt", b"temporary input", "text/plain")},
        ).json()
        started = client.post(
            f"/api/projects/{project_id}/tasks/project_chat",
            json={
                "chat_id": chat_id,
                "message": "Read the note.",
                "attachment_set_id": uploaded["attachment_set_id"],
                "attachment_client_id": client_id,
                "run_truth_scope": ["repo-a"],
            },
        )
        operation_id = started.json()["operation_id"]
        assert wait_for_task_response(client, project_id, operation_id, expect="failed")[
            "can_retry"
        ]

        class _AfterRetention(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(days=RUN_STAGE_RETENTION_DAYS + 1)

        monkeypatch.setattr(rows_module, "datetime", _AfterRetention)
        failed = client.get(f"/api/projects/{project_id}/tasks/{operation_id}").json()
        assert failed["can_retry"] is False
        retried = client.post(f"/api/projects/{project_id}/tasks/{operation_id}/retry", json={})
        assert retried.status_code == 409
        tasks = client.get(f"/api/projects/{project_id}/tasks").json()
        assert [task["operation_id"] for task in tasks] == [operation_id]


def test_attachment_claim_rolls_back_when_task_creation_fails(
    manifest, tmp_path: Path, monkeypatch
) -> None:
    app = create_app(str(manifest.path), data_dir=tmp_path / "data")
    append_fixture_patch(app.state.service, seed_patch())
    project_id = app.state.default_project_id
    chat_id = str(uuid.uuid4())
    client_id = str(uuid.uuid4())
    monkeypatch.setattr(
        app.state.background_tasks,
        "start",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("task creation failed")),
    )
    with signed_in_client(app) as client:
        upload = client.post(
            f"/api/projects/{project_id}/chats/{chat_id}/attachments",
            data={"client_id": client_id},
            files={"file": ("notes.txt", b"temporary input", "text/plain")},
        ).json()
        started = client.post(
            f"/api/projects/{project_id}/tasks/project_chat",
            json={
                "chat_id": chat_id,
                "message": "Read the note.",
                "attachment_set_id": upload["attachment_set_id"],
                "attachment_client_id": client_id,
                "run_truth_scope": ["repo-a"],
            },
        )
        assert started.status_code == 422
        removed = client.delete(
            f"/api/projects/{project_id}/chats/{chat_id}/attachments/"
            f"{upload['attachment']['attachment_id']}",
            params={
                "client_id": client_id,
                "attachment_set_id": upload["attachment_set_id"],
            },
        )
        assert removed.status_code == 200
        assert removed.json() == {"removed": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["discuss", "work"])
async def test_chat_stages_attachment_as_exact_read_dir_and_persists_metadata(
    manifest, tmp_path: Path, mode: str
) -> None:
    data_dir = tmp_path / "data"
    app = create_app(str(manifest.path), data_dir=data_dir)
    service = app.state.service
    append_fixture_patch(service, seed_patch())
    project_id, chat_id, client_id, operation_id = (
        app.state.default_project_id,
        str(uuid.uuid4()),
        str(uuid.uuid4()),
        str(uuid.uuid4()),
    )
    attachment_store = ChatAttachmentStore(data_dir / "chat-attachments")
    uploaded = attachment_store.add(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        filename="context.html",
        media_type="text/html",
        source=io.BytesIO(b"<p>source only</p>"),
    )
    claimed = attachment_store.claim(
        project_id=project_id,
        chat_id=chat_id,
        client_id=client_id,
        attachment_set_id=uploaded.attachment_set_id,
        operation_id=operation_id,
        reference_files=[
            ResolvedProjectReference(
                "report.txt",
                "Report",
                "text/plain",
                b"frozen report",
                ProjectReferenceSource(kind="paper", source_id="introduction", version="f" * 64),
            )
        ],
    )

    class Launcher:
        prompt = ""
        read_dirs: list[Path] = []

        async def stream(self, _provider, prompt, **kwargs):
            self.prompt = prompt
            self.read_dirs = [Path(item) for item in kwargs["read_dirs"]]
            yield AgentEvent(event="answer", text="Used the temporary context.")
            yield AgentEvent(event="done")

    launcher = Launcher()
    request = RunRequest(
        chat_scope="project",
        mode=mode,
        chat_id=chat_id,
        message="What does it say?",
        run_truth_scope=["repo-a"],
        attachment_batch_id=claimed.attachment_batch_id,
        attachments=claimed.attachments,
    )
    frames = [
        frame
        async for frame in (stream_work_run if mode == "work" else stream_discuss_run)(
            service,
            launcher,  # type: ignore[arg-type]
            request,
            data_dir,
            execution=_chat_task_execution(app, request, operation_id),
        )
    ]

    assert frames and all(
        json.loads(frame.removeprefix("data: "))["event"] != "error" for frame in frames
    )
    attachment_read_dirs = [
        item for item in launcher.read_dirs if item.name.startswith("chat-attachments-v1-")
    ]
    assert len(attachment_read_dirs) == 1, frames
    staged = [str(path) for path in attachment_read_dirs[0].iterdir()]
    assert len(staged) == 2 and all(path in launcher.prompt for path in staged)
    assert attachment_read_dirs[0].parent.name == "inputs"
    transcript = service.chat_transcript(chat_id)
    assert transcript is not None
    assert transcript.messages[0].attachments == claimed.attachments
    assert transcript.messages[1].attachments == []


def test_reference_prompt_lists_exact_staged_sources_separately_from_uploads() -> None:
    from rcp.agents.prompts import _attachment_items

    references = [
        {"kind": "artifact", "source_id": "a", "version": "v1"},
        {"kind": "node", "source_id": "n", "graph_head": {"revision": 3}},
        {"kind": "paper", "source_id": "introduction", "version": "f" * 64},
    ]
    items = [
        {"name": source["source_id"], "reference": source, "path": f"/inputs/ref-{index}"}
        for index, source in enumerate(references)
    ]
    items.append({"name": "upload", "media_type": "text/plain", "path": "/inputs/upload"})
    blocks = _attachment_items(items).split("\n\n")
    assert len(blocks) == 2
    listed = re.findall(r"^- `([^`]+)` \((.+)\): `([^`]+)`$", blocks[0], re.MULTILINE)
    assert [(name, json.loads(source), path) for name, source, path in listed] == [
        (item["name"], item["reference"], item["path"]) for item in items[:-1]
    ]
    assert "/inputs/upload" in blocks[1] and "/inputs/ref-" not in blocks[1]


@pytest.mark.parametrize("name", ["loss plot.svg", "accuracy#1.md", "图表.html"])
def test_an_editable_artifact_embed_decodes_to_its_tracked_path(name) -> None:
    """The reply parser keeps one destination only without spaces, and refuses `#` and `?`."""
    from urllib.parse import unquote

    from rcp.agents.prompts import _attachment_items

    path = f"/stage/workspace/turns/origin/artifacts/{name}"
    item = {"name": name, "media_type": "text/html", "path": path}
    rendered = _attachment_items([{**item, "source_artifact_id": "a", "editable": True}])
    [destination] = re.findall(r"!\[[^\]]*\]\(([^)]*)\)", rendered)
    assert not set(destination) & set(" #?()")
    assert unquote(destination) == path


def test_paper_attachment_preserves_relative_tree_and_rejects_symlinks(tmp_path):
    project, chat, client, operation = _ids()
    store = ChatAttachmentStore(tmp_path / "attachments")
    refs = [
        ResolvedProjectReference(
            name,
            name,
            "text/plain",
            content,
            ProjectReferenceSource(kind="paper", source_id=name, version="7", path=name),
        )
        for name, content in [("main.tex", b"include{parts/a}"), ("parts/a.tex", b"section")]
    ]
    batch = store.claim(
        project_id=project,
        chat_id=chat,
        client_id=client,
        operation_id=operation,
        reference_files=refs,
    )
    pointers = store.stage(
        batch.attachment_batch_id,
        batch.attachments,
        local_stage=tmp_path / "stage",
        remote_stage=None,
    )
    main = Path(pointers[0]["path"])
    assert main.parent.name == "paper"
    assert (main.parent / "parts/a.tex").read_bytes() == b"section"
    assert main.stat().st_mode & 0o222 == 0
    assert (
        store.stage(
            batch.attachment_batch_id,
            batch.attachments,
            local_stage=tmp_path / "stage",
            remote_stage=None,
        )
        == pointers
    )
    retained = tmp_path / "attachments" / batch.attachment_batch_id / "files/paper/parts"
    (retained / "a.tex").unlink()
    (retained / "a.tex").symlink_to(main)
    with pytest.raises(ValueError):
        store.stage(
            batch.attachment_batch_id,
            batch.attachments,
            local_stage=tmp_path / "another",
            remote_stage=None,
        )
