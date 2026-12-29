from __future__ import annotations

import shlex
import subprocess
import uuid
from pathlib import Path

import pytest

from rcp import chat_code, repository_git
from tests.helpers import create_named_app, signed_in_client

REAL_RUN = subprocess.run


def _git(root: Path, *arguments: str) -> str:
    return REAL_RUN(
        ["git", "-C", str(root), "-c", "user.name=Ada", "-c", "user.email=ada@x", *arguments],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def panel(manifest, tmp_path, monkeypatch):
    """A checkout one commit in, a bare remote, and a colleague's clone of it."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    root = Path(manifest.repository_map["repo-a"].path)
    root.mkdir(parents=True, exist_ok=True)
    remote, other = tmp_path / "remote.git", tmp_path / "other"
    REAL_RUN(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    _git(root, "init", "-q", "-b", "main")
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "train.py").write_text("a = 1\nb = 2\n")
    (root / "gone.py").write_text("old\n")
    _git(root, "add", "src", "gone.py")
    _git(root, "commit", "-qm", "Start")
    _git(root, "remote", "add", "origin", str(remote))
    _git(root, "push", "-qu", "origin", "main")
    REAL_RUN(["git", "clone", "-q", str(remote), str(other)], check=True)
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    base = f"/api/projects/{app.state.default_project_id}/chats/{uuid.uuid4()}/code/repo-a"
    return signed_in_client(app), base, root, remote, other


def _paths(changes: dict, side: str) -> dict[str, str]:
    return {item["path"]: item["change"] for item in changes[side] if item["path"][0] != "."}


def _stage(client, base, *paths: str) -> dict:
    answer = client.post(f"{base}/stage", json={"paths": list(paths)})
    assert answer.status_code == 200, answer.text
    return answer.json()


def _commit(client, base, changes: dict, message="Change"):
    return client.post(f"{base}/commit", json={"message": message, "index": changes["index"]})


def _colleague_pushes(other: Path, path: str, text: str) -> None:
    (other / path).parent.mkdir(parents=True, exist_ok=True)
    (other / path).write_text(text)
    _git(other, "add", "-f", path)
    _git(other, "commit", "-qm", "Theirs")
    _git(other, "push", "-q")


def test_changes_split_into_staged_and_not_and_move_between_them(panel):
    client, base, root, _, _ = panel
    (root / "src" / "train.py").write_text("a = 1\nb = 3\n")
    (root / "gone.py").unlink()
    (root / "a [new]*.py").write_text("x\n")
    changes = client.get(f"{base}/changes").json()
    assert (changes["branch"], changes["upstream"]) == ("main", "origin/main")
    assert _paths(changes, "staged") == {}
    everything = {"src/train.py": "M", "gone.py": "D", "a [new]*.py": "U"}
    assert _paths(changes, "unstaged") == everything
    staged = _stage(client, base, *everything)
    assert _paths(staged, "staged") == {**everything, "a [new]*.py": "A"}
    assert _paths(staged, "unstaged") == {}
    (root / "src" / "train.py").write_text("a = 1\nb = 4\n")
    both = client.get(f"{base}/changes").json()
    assert _paths(both, "unstaged") == {"src/train.py": "M"}

    def diff(staged: bool) -> list[str]:
        params = {"path": "src/train.py", "staged": staged}
        return client.get(f"{base}/diff", params=params).json()["lines"]

    assert diff(True) == ["@@ -1,2 +1,2 @@", " a = 1", "-b = 2", "+b = 3"]
    assert diff(False) == ["@@ -1,2 +1,2 @@", " a = 1", "-b = 3", "+b = 4"]
    back = client.post(f"{base}/unstage", json={"paths": ["gone.py", "a [new]*.py"]}).json()
    assert _paths(back, "staged") == {"src/train.py": "M"}
    assert not (root / "gone.py").exists() and (root / "a [new]*.py").exists()


def test_a_new_or_binary_file_has_a_diff(panel):
    client, base, root, _, _ = panel
    (root / "new.py").write_text("one\ntwo\n")
    (root / "blob").write_bytes(b"\0\1")

    def diff(path: str) -> dict:
        return client.get(f"{base}/diff", params={"path": path}).json()

    assert diff("new.py")["lines"] == ["@@ -0,0 +1,2 @@", "+one", "+two"]
    assert diff("blob") == {"binary": True, "lines": [], "more": 0}
    (root / "gone.py").write_bytes(b"\0\1")
    assert diff("gone.py")["binary"] is True


def test_a_commit_carries_the_member_and_only_what_they_saw_staged(panel):
    client, base, root, _, _ = panel
    (root / "src" / "train.py").write_text("a = 2\nb = 2\n")
    (root / "new.py").write_text("agent's\n")
    seen = _stage(client, base, "src/train.py")
    _git(root, "add", "new.py")
    refused = _commit(client, base, seen)
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["code"] == "code_index_changed"
    assert _paths(detail["changes"], "staged") == {"src/train.py": "M", "new.py": "A"}
    assert _git(root, "log", "--format=%s") == "Start"

    _git(root, "reset", "-q", "new.py")
    done = _commit(client, base, seen, "# Raise a\n\nWhy not")
    assert done.status_code == 200, done.text
    assert done.json()["ahead"] == 1 and _paths(done.json(), "staged") == {}
    assert _git(root, "log", "-1", "--format=%B") == "# Raise a\n\nWhy not"
    assert _git(root, "log", "-1", "--format=%ae").endswith("@members.rcp.invalid")
    assert _git(root, "show", "--format=", "--name-only") == "src/train.py"
    assert _commit(client, base, seen).status_code == 409


def test_staged_content_that_changed_is_not_committed(panel):
    client, base, root, _, _ = panel
    (root / "src" / "train.py").write_text("mine\n")
    seen = _stage(client, base, "src/train.py")
    (root / "src" / "train.py").write_text("agent's\n")
    assert client.get(f"{base}/changes").json()["index"] == seen["index"]
    _git(root, "add", "src/train.py")
    assert _commit(client, base, seen).status_code == 409


def test_a_hook_that_refuses_the_commit_says_why(panel):
    client, base, root, _, _ = panel
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho 'lint failed' >&2\nexit 1\n")
    hook.chmod(0o755)
    (root / "src" / "train.py").write_text("bad\n")
    refused = _commit(client, base, _stage(client, base, "src/train.py"))
    assert refused.status_code == 422
    assert "lint failed" in refused.json()["detail"]["message"]


def test_pull_fast_forwards_and_never_replaces_an_uncommitted_edit(panel):
    client, base, root, _, other = panel
    _colleague_pushes(other, "src/train.py", "theirs\n")
    assert client.post(f"{base}/remote/fetch", json={}).json()["behind"] == 1
    (root / "src" / "train.py").write_text("mine\n")
    refused = client.post(f"{base}/remote/pull", json={})
    assert refused.status_code == 422 and "src/train.py" in refused.json()["detail"]["message"]
    assert (root / "src" / "train.py").read_text() == "mine\n"
    _git(root, "checkout", "-q", "src/train.py")
    assert client.post(f"{base}/remote/pull", json={}).json()["behind"] == 0
    assert (root / "src" / "train.py").read_text() == "theirs\n"


def test_two_sided_history_stops_pull_and_push_without_forcing(panel):
    client, base, root, remote, other = panel
    _colleague_pushes(other, "theirs.py", "x\n")
    (root / "src" / "train.py").write_text("mine\n")
    assert _commit(client, base, _stage(client, base, "src/train.py")).status_code == 200
    tip, theirs = _git(root, "rev-parse", "HEAD"), _git(remote, "rev-parse", "main")
    for action in ("push", "pull"):
        refused = client.post(f"{base}/remote/{action}", json={})
        assert refused.status_code == 422
        assert refused.json()["detail"]["code"] == "code_git_diverged"
    changes = client.get(f"{base}/changes").json()
    assert (changes["ahead"], changes["behind"]) == (1, 1)
    assert _git(root, "rev-parse", "HEAD") == tip
    assert _git(remote, "rev-parse", "main") == theirs


def test_a_branch_cut_from_main_pushes_to_its_own_name(panel):
    client, base, root, remote, _ = panel
    before = _git(remote, "rev-parse", "main")
    _git(root, "switch", "-qc", "feature", "--track", "origin/main")
    (root / "src" / "train.py").write_text("mine\n")
    _commit(client, base, _stage(client, base, "src/train.py"))
    pushed = client.post(f"{base}/remote/push", json={}).json()
    assert (pushed["upstream"], pushed["ahead"]) == ("origin/feature", 0)
    assert _git(remote, "rev-parse", "feature") == _git(root, "rev-parse", "HEAD")
    assert _git(remote, "rev-parse", "main") == before


def test_the_research_folder_is_neither_staged_nor_pulled_over(panel):
    client, base, root, _, other = panel
    (root / ".research").mkdir(exist_ok=True)
    (root / ".research" / "note.md").write_text("x")
    changes = client.get(f"{base}/changes").json()
    assert not any(".research" in item["path"] for item in changes["unstaged"])
    assert client.post(f"{base}/stage", json={"paths": [".research/note.md"]}).status_code == 422
    assert client.post(f"{base}/stage", json={"paths": ["../x"]}).status_code == 422
    _colleague_pushes(other, ".research/other.md", "theirs")
    refused = client.post(f"{base}/remote/pull", json={})
    assert refused.json()["detail"]["code"] == "code_path_protected"
    assert not (root / ".research" / "other.md").exists()


def test_a_pull_that_moves_a_file_out_of_the_research_folder_stops(panel):
    client, base, root, _, other = panel
    _colleague_pushes(other, ".research/note.md", "a note worth keeping")
    _git(root, "pull", "-q", "--ff-only")
    _git(other, "mv", ".research/note.md", "moved.md")
    _git(other, "commit", "-qm", "Move")
    _git(other, "push", "-q")
    refused = client.post(f"{base}/remote/pull", json={})
    assert refused.json()["detail"]["code"] == "code_path_protected"
    assert (root / ".research" / "note.md").exists()


def test_a_merge_conflict_shows_as_one_until_it_is_staged(panel):
    client, base, root, _, _ = panel
    _git(root, "switch", "-qc", "side")
    (root / "src" / "train.py").write_text("side\n")
    _git(root, "commit", "-qam", "Side")
    _git(root, "switch", "-q", "main")
    (root / "src" / "train.py").write_text("main\n")
    _git(root, "commit", "-qam", "Main")
    with pytest.raises(subprocess.CalledProcessError):
        _git(root, "merge", "-q", "side")
    changes = client.get(f"{base}/changes").json()
    assert _paths(changes, "unstaged") == {"src/train.py": "!"}
    diff = client.get(f"{base}/diff", params={"path": "src/train.py"}).json()
    assert "+<<<<<<< HEAD" in diff["lines"]
    (root / "src" / "train.py").write_text("both\n")
    resolved = _stage(client, base, "src/train.py")
    assert _commit(client, base, resolved, "Merge side").status_code == 200
    assert len(_git(root, "log", "-1", "--format=%P").split()) == 2


def test_the_projects_own_code_route_changes_nothing(panel):
    client, base, _, _, _ = panel
    project = base.split("/chats/")[0]
    shared = f"{project}/repositories/code/repo-a"
    assert client.get(f"{shared}/changes").status_code == 404
    assert client.post(f"{shared}/remote/push", json={}).status_code in {404, 405}


def test_a_folder_without_git_says_so(tmp_path):
    request = {"operation": "changes", "root": str(tmp_path), "timeout": 5, "max_changes": 1}
    assert repository_git.dispatch(request)["refused"] == "code_git_missing"


def test_a_git_that_hangs_is_stopped_and_leaves_no_lock(tmp_path, monkeypatch):
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Ada")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "ada@x")
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "a").write_text("a")
    _git(root, "add", "a")
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nsleep 60\n")
    hook.chmod(0o755)
    request = {"root": str(root), "timeout": 1, "max_changes": 10}
    seen = repository_git.dispatch({**request, "operation": "changes"})
    commit = {**request, "operation": "commit", "message": "x", "index": seen["index"]}
    assert repository_git.dispatch(commit)["refused"] == "code_git_timeout"
    assert not (root / ".git" / "index.lock").exists()


def test_a_remote_checkout_runs_the_same_git_source_over_ssh(panel, monkeypatch, tmp_path):
    client, base, root, _, _ = panel
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    def run(arguments, **kwargs):
        if arguments[0] != "ssh":
            return REAL_RUN(arguments, **kwargs)
        return REAL_RUN(shlex.split(arguments[-1]), **kwargs)

    monkeypatch.setattr(chat_code, "host_of", lambda _store, _machine: "gpu.example")
    monkeypatch.setattr(chat_code, "ssh_arguments", lambda host, command: ["ssh", host, command])
    monkeypatch.setattr(chat_code.subprocess, "run", run)
    (root / "src" / "train.py").write_text("remote\n")
    done = _commit(client, base, _stage(client, base, "src/train.py"))
    assert done.status_code == 200, done.text
    assert client.post(f"{base}/remote/push", json={}).json()["ahead"] == 0
    assert _git(root, "log", "-1", "--format=%ae").endswith("@members.rcp.invalid")
