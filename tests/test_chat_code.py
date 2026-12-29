from __future__ import annotations

import hashlib
import shlex
import subprocess
import uuid
from pathlib import Path

import pytest

from rcp import chat_code, repository_files
from rcp.core.models import ConversationWorktreeBinding
from tests.helpers import create_named_app, fake_launch_admitted, signed_in_client

REAL_RUN = subprocess.run


def _git(root: Path, *arguments: str) -> str:
    return REAL_RUN(
        ["git", "-C", str(root), *arguments], check=True, capture_output=True, text=True
    ).stdout.strip()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _checkout(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-b", "main")
    (root / ".gitignore").write_text("*.bin\n")
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "train.py").write_text("rate = 1\nwarmup = 2\n")
    (root / "new.py").write_text("print('Warmup')\n")
    (root / "ignored.bin").write_text("warmup")
    (root / ".research").mkdir(exist_ok=True)
    (root / ".research" / "secret.md").write_text("warmup")
    return root


@pytest.fixture
def code(manifest, tmp_path, monkeypatch):
    root = Path(manifest.repository_map["repo-a"].path)
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    fake_launch_admitted(monkeypatch, app.state.background_tasks)
    _checkout(root)
    chat = str(uuid.uuid4())
    project = app.state.default_project_id
    base = f"/api/projects/{project}/chats/{chat}/code"
    return app.state.background_tasks.store, signed_in_client(app), project, chat, base, root


def test_the_tree_and_search_leave_out_ignored_and_protected_files(code):
    _, client, _, _, base, root = code
    (root / "link.py").symlink_to(root / "new.py")
    tree = client.get(f"{base}/repo-a/files").json()
    assert tree["branch"] == "main"
    assert {"new.py", "src/train.py", ".gitignore"} <= set(tree["files"])
    assert not {"ignored.bin", "link.py"} & set(tree["files"])
    assert not any(".research" in path for path in tree["files"])
    found = client.get(f"{base}/repo-a/search", params={"query": "WARMUP"}).json()
    assert {(item["path"], item["line"], item["text"]) for item in found["matches"]} == {
        ("new.py", 1, "print('Warmup')"),
        ("src/train.py", 2, "warmup = 2"),
    }
    assert (
        client.get(f"{base}/repo-a/search", params={"query": "-e absent"}).json()["matches"] == []
    )


def test_a_save_lands_only_on_the_version_it_was_edited_from(code):
    _, client, _, _, base, root = code
    target = root / "src" / "train.py"
    target.chmod(0o755)
    params = {"path": "src/train.py"}
    opened = client.get(f"{base}/repo-a/file", params=params).json()
    assert opened["text"] == target.read_text()
    known = client.get(f"{base}/repo-a/file", params={**params, "known_sha": opened["sha"]})
    assert known.json() == {"sha": opened["sha"], "text": None}

    saved = client.put(
        f"{base}/repo-a/file",
        json={"path": "src/train.py", "text": "rate = 3\n", "expect_sha": opened["sha"]},
    )
    assert saved.json() == {"sha": _sha("rate = 3\n")}
    assert target.read_text() == "rate = 3\n"
    assert target.stat().st_mode & 0o777 == 0o755

    stale = client.put(
        f"{base}/repo-a/file",
        json={"path": "src/train.py", "text": "rate = 4\n", "expect_sha": opened["sha"]},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["text"] == "rate = 3\n"
    assert target.read_text() == "rate = 3\n"


def test_a_write_that_races_the_save_is_put_back(tmp_path, monkeypatch):
    root = _checkout(tmp_path / "repo")
    swap = repository_files.write

    def raced(folder, path, data, expect_sha):
        if data == b"mine":
            (folder / path).write_text("agent")
        return swap(folder, path, data, expect_sha)

    monkeypatch.setattr(repository_files, "write", raced)
    result = repository_files.dispatch(
        {
            "operation": "save",
            "root": str(root),
            "path": "new.py",
            "data": "bWluZQ==",
            "expect_sha": _sha("print('Warmup')\n"),
            "max_bytes": 1000,
        }
    )
    assert result["conflict"] and result["sha"] == _sha("agent")
    assert (root / "new.py").read_text() == "agent"


def test_a_deleted_file_reads_as_missing_and_can_be_saved_back(code):
    _, client, _, _, base, root = code
    (root / "new.py").unlink()
    assert client.get(f"{base}/repo-a/file", params={"path": "new.py"}).json() == {
        "sha": None,
        "text": None,
    }
    body = {"path": "new.py", "text": "back\n", "expect_sha": None}
    assert client.put(f"{base}/repo-a/file", json=body).status_code == 200
    assert (root / "new.py").read_text() == "back\n"
    assert client.put(f"{base}/repo-a/file", json=body).status_code == 409


@pytest.mark.parametrize(
    "path",
    [
        ".git/config",
        ".research/secret.md",
        "src/.Research/x.md",
        "../outside.py",
        "/etc/hosts",
        "link.py",
        "linked/outside.py",
        "binary.dat",
        "big.txt",
    ],
)
def test_files_outside_the_code_never_open_or_change(code, path, tmp_path, monkeypatch):
    _, client, _, _, base, root = code
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "outside.py").write_text("private")
    (root / "link.py").symlink_to(outside / "outside.py")
    (root / "linked").symlink_to(outside)
    (root / "binary.dat").write_bytes(b"\0\1")
    monkeypatch.setattr(chat_code.limits, "CODE_FILE_MAX_BYTES", 1000)
    (root / "big.txt").write_text("x" * 1001)
    assert client.get(f"{base}/repo-a/file", params={"path": path}).status_code == 422
    if path != "binary.dat":
        body = {"path": path, "text": "changed", "expect_sha": _sha("private")}
        assert client.put(f"{base}/repo-a/file", json=body).status_code == 422
    assert (outside / "outside.py").read_text() == "private"


def test_a_chat_reads_its_own_worktree_and_others_read_the_shared_checkout(code, tmp_path):
    store, client, project, chat, base, root = code
    worktree = _checkout(tmp_path / "worktree")
    (worktree / "new.py").write_text("in the worktree\n")
    machine = store.project(project).state_machine_id
    store.create_conversation_worktree(
        ConversationWorktreeBinding(
            project_id=project,
            chat_id=chat,
            chat_scope="project",
            repository_alias="repo-a",
            machine_id=machine,
            shared_path=str(root),
            worktree_path=str(worktree),
            git_common_dir=str(root / ".git"),
            branch="rcp/chat-1",
            starting_branch="main",
            starting_commit="0" * 40,
        )
    )
    assert client.get(base).json()["repositories"][0]["root"] == str(root)
    store.set_conversation_worktree_status(
        project, chat, expected_status="creating", status="ready"
    )
    assert client.get(base).json()["repositories"][0] == {
        "alias": "repo-a",
        "root": str(worktree),
        "worktree": True,
    }
    params = {"path": "new.py"}
    assert client.get(f"{base}/repo-a/file", params=params).json()["text"] == "in the worktree\n"
    other = base.replace(chat, str(uuid.uuid4()))
    assert client.get(f"{other}/repo-a/file", params=params).json()["text"] == "print('Warmup')\n"
    assert client.get(f"{base}/absent/files").status_code == 404
    shared = f"/api/projects/{project}/repositories/code"
    assert client.get(shared).json()["repositories"][0]["root"] == str(root)
    opened = client.get(f"{shared}/repo-a/file", params=params).json()
    assert opened["text"] == "print('Warmup')\n"
    assert "new.py" in client.get(f"{shared}/repo-a/files").json()["files"]
    assert client.get(f"{shared}/repo-a/search", params={"query": "warmup"}).json()["matches"]


def test_the_projects_own_code_route_never_saves_or_opens_protected_files(code):
    _, client, project, _, _, root = code
    shared = f"/api/projects/{project}/repositories/code/repo-a/file"
    body = {"path": "new.py", "text": "changed", "expect_sha": _sha("print('Warmup')\n")}
    assert client.put(shared, json=body).status_code == 405
    assert (root / "new.py").read_text() == "print('Warmup')\n"
    assert client.get(shared, params={"path": ".research/secret.md"}).status_code == 422


def test_files_render_through_the_artifact_viewer_and_change_their_etag(code):
    _, client, project, _, base, root = code
    shared = f"/api/projects/{project}/repositories/code"
    files = {
        "notes & plan.md": (b"# Plan\n", "text/html", "RcpArtifactRenderer"),
        "report.html": (b"<h1>Report</h1><script>1</script>", "text/html", "Report"),
        "plot.png": (b"\x89PNG\r\n\x1a\n", "image/png", None),
        "paper.pdf": (b"%PDF-1.4", "application/pdf", None),
    }
    for name, (data, media_type, shown) in files.items():
        (root / name).write_bytes(data)
        for prefix in (base, shared):
            content = client.get(f"{prefix}/repo-a/content", params={"path": name})
            assert content.status_code == 200, name
            assert content.headers["content-type"].startswith(media_type)
            opaque = content.text if name == "report.html" else str(content.headers)
            assert "sandbox" in opaque and "allow-same-origin" not in opaque, name
            assert shown in content.text if shown else content.content == data
        shell = client.get(f"{base}/repo-a/view", params={"path": name})
        assert shell.status_code == (404 if name == "paper.pdf" else 200)
    shell = client.get(f"{base}/repo-a/view", params={"path": "notes & plan.md"}).text
    assert f"{base}/repo-a/content?path=notes+%26+plan.md" in shell
    assert 'sandbox="allow-scripts"' in shell

    params = {"path": "plot.png"}
    before = client.head(f"{base}/repo-a/content", params=params)
    assert before.content == b""
    assert (
        client.head(f"{base}/repo-a/content", params=params).headers["etag"]
        == (before.headers["etag"])
    )
    (root / "plot.png").write_bytes(b"\x89PNG\r\n\x1a\nnew")
    assert (
        client.head(f"{base}/repo-a/content", params=params).headers["etag"]
        != (before.headers["etag"])
    )


def test_a_file_that_cannot_render_is_refused(code, monkeypatch):
    _, client, _, _, base, root = code
    (root / "fake.png").write_text("not a picture")
    (root / "link.md").symlink_to(root / ".research" / "secret.md")
    monkeypatch.setattr(chat_code.limits, "CODE_VIEW_MAX_BYTES", 1000)
    (root / "big.html").write_text("x" * 1001)
    for path, status in {
        "fake.png": 422,
        "link.md": 422,
        "big.html": 422,
        ".research/secret.md": 422,
        "../outside.md": 422,
        "absent.md": 404,
    }.items():
        response = client.get(f"{base}/repo-a/content", params={"path": path})
        assert response.status_code == status, path
    for path in ("new.py", "data.csv"):
        assert client.get(f"{base}/repo-a/view", params={"path": path}).status_code == 404


def test_another_members_private_chat_has_no_code_or_code_comments(code):
    store, client, project, _, base, _ = code
    private = next(
        thread
        for thread in store.ensure_agent_threads("other", [project], default_names=("Pip",))
        if thread.project_id == project
    )
    assert client.get(base.rsplit("/", 2)[0] + f"/{private.thread_id}/code").status_code == 404
    for route in ("view", "content"):
        address = base.rsplit("/", 2)[0] + f"/{private.thread_id}/code/repo-a/{route}"
        assert client.get(address, params={"path": "notes.md"}).status_code == 404
    listed = client.get(
        f"/api/projects/{project}/comment-threads",
        params={"target_kind": "code", "target_id": f"{private.thread_id}:repo-a:new.py"},
    )
    assert listed.status_code == 404


def test_a_code_comment_goes_to_its_chat_with_the_first_message(code):
    store, client, project, chat, _, _ = code
    created = client.post(
        f"/api/projects/{project}/comment-threads",
        json={
            "target": {"kind": "code", "id": f"{chat}:repo-a:src/train.py"},
            "anchor": {
                "kind": "text",
                "text": "warmup = 2",
                "surrounding_text": "rate = 1\nwarmup = 2\n",
                "where": "src/train.py:2",
            },
            "text": "Make this configurable",
        },
    )
    assert created.status_code == 200, created.text
    thread = created.json()["thread"]
    assert thread["can_send"] and thread["chat_id"] == chat

    def send(chat_id: str):
        return client.post(
            f"/api/projects/{project}/tasks/project_chat",
            headers={"Idempotency-Key": str(uuid.uuid4())},
            json={"chat_id": chat_id, "comment_thread_ids": [thread["thread_id"]]},
        )

    assert send(str(uuid.uuid4())).status_code == 409
    sent = send(chat)
    assert sent.status_code == 202, sent.text
    message = store.agent_task(sent.json()["operation_id"]).request["message"]
    assert "Location: src/train.py:2" in message
    assert "Quote: warmup = 2" in message
    assert "Make this configurable" in message
    assert store.get_comment_thread(project, thread["thread_id"])["state"] == "resolved"


def test_a_remote_checkout_runs_the_same_source_over_ssh(code, monkeypatch):
    store, client, _, _, base, _ = code
    commands = []

    def run(arguments, **kwargs):
        if arguments[0] != "ssh":
            return REAL_RUN(arguments, **kwargs)
        commands.append(arguments[1])
        return REAL_RUN(shlex.split(arguments[-1]), **kwargs)

    monkeypatch.setattr(chat_code, "host_of", lambda _store, _machine: "gpu.example")
    monkeypatch.setattr(chat_code, "ssh_arguments", lambda host, command: ["ssh", host, command])
    monkeypatch.setattr(chat_code.subprocess, "run", run)
    assert "new.py" in client.get(f"{base}/repo-a/files").json()["files"]
    opened = client.get(f"{base}/repo-a/file", params={"path": "new.py"}).json()
    body = {"path": "new.py", "text": "remote\n", "expect_sha": opened["sha"]}
    assert client.put(f"{base}/repo-a/file", json=body).status_code == 200
    assert client.put(f"{base}/repo-a/file", json=body).status_code == 409
    assert client.get(f"{base}/repo-a/file", params={"path": ".git/config"}).status_code == 422
    assert commands and set(commands) == {"gpu.example"}

    failed = subprocess.CompletedProcess([], 255, b"", b"no route")
    monkeypatch.setattr(chat_code.subprocess, "run", lambda *_args, **_kwargs: failed)
    assert client.get(f"{base}/repo-a/files").status_code == 503


def test_old_comment_threads_survive_the_code_target_migration(manifest, tmp_path):
    from rcp.storage.comments import migrate_code_comments

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project = app.state.default_project_id
    created = store.create_comment_thread(
        project,
        target_kind="code",
        target_id=f"{uuid.uuid4()}:repo-a:a.py",
        anchor={"kind": "text", "text": "a"},
        text="kept",
        user_id=store.local_owner.user_id,
    )
    with store.connection() as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("PRAGMA legacy_alter_table = ON")
        old = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='comment_threads'"
        ).fetchone()[0]
        connection.execute("UPDATE comment_threads SET target_kind='reply'")
        connection.execute("CREATE TABLE held AS SELECT * FROM comment_threads")
        connection.execute("DROP TABLE comment_threads")
        connection.execute(old.replace(",'code')", ")"))
        connection.execute("INSERT INTO comment_threads SELECT * FROM held")
        connection.execute("DROP TABLE held")
        migrate_code_comments(connection)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        connection.execute("UPDATE comment_threads SET target_kind='code'")
    assert store.get_comment_thread(project, created["thread_id"])["posts"][0]["text"] == "kept"


def test_a_worktree_terminal_needs_a_chat_the_member_sees_with_a_worktree(code):
    store, client, project, chat, _, _ = code
    path = f"/api/projects/{project}/terminals"
    body = {"repository_id": "repo-a", "worktree_chat": chat}
    assert client.post(path, json=body).status_code == 409
    private = next(
        thread
        for thread in store.ensure_agent_threads("other", [project], default_names=("Pip",))
        if thread.project_id == project
    )
    hidden = client.post(path, json={**body, "worktree_chat": private.thread_id})
    assert hidden.status_code == 404
