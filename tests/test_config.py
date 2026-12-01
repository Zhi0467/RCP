from __future__ import annotations

import os
from pathlib import Path
from typing import get_args

import pytest
import tomlkit

import rcp.config as config_module
from rcp.config import (
    AgentExecutionProfile,
    AgentSurface,
    LegacyManifestError,
    Manifest,
    load_manifest,
    permissions_for,
    write_added_machine,
    write_agent_settings,
    write_project_scope,
    write_removed_machine,
)
from rcp.providers import AgentCapability

BASE = "a" * 32
GPU = "b" * 32


@pytest.fixture
def manifest(tmp_path: Path) -> Manifest:
    """A two-repository project on one card, with no agent profiles written."""

    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    research = repo_a / ".research"
    research.mkdir(parents=True)
    repo_b.mkdir()
    path = research / "manifest.toml"
    path.write_text(
        f"""name = "test-paper"
machines = ["{BASE}"]

[[repositories]]
alias = "repo-a"
machine = "{BASE}"
path = "{repo_a}"

[[repositories]]
alias = "repo-b"
machine = "{BASE}"
path = "{repo_b}"

[project]
truth_scope = ["repo-a", "repo-b"]

[state]
repository = "repo-a"

[agent]
default_run_truth_scope = ["repo-a"]
""",
        encoding="utf-8",
    )
    return load_manifest(path)


def test_capability_permissions_are_fixed_and_narrow() -> None:
    discuss = permissions_for("discuss")
    work = permissions_for("work_auto")
    paper = permissions_for("paper_coach")

    assert discuss.write_graph_patch is False
    assert discuss.write_project_files is False
    assert work.write_graph_patch is True
    assert work.write_project_files is True
    assert paper == work


def test_orchestrate_is_a_distinct_capability_with_work_permissions() -> None:
    assert "orchestrate" in get_args(AgentCapability)
    assert "orchestrate" not in get_args(AgentSurface)
    assert any("orchestrator" in get_args(item) for item in get_args(AgentExecutionProfile))
    assert permissions_for("orchestrate") == permissions_for("work_auto")


def test_unknown_agent_capability_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown agent surface or capability"):
        permissions_for("unfamiliar")  # type: ignore[arg-type]


def test_surface_permissions_default_conversations_to_work(manifest) -> None:
    assert manifest.agent_profile("node_chat").permissions == permissions_for("work_auto")
    assert manifest.agent_profile("project_chat").permissions == permissions_for("work_auto")
    assert manifest.agent_profile("orchestrator").permissions == permissions_for("orchestrate")


def test_legacy_manifest_drops_seed_and_refresh_and_derives_the_orchestrator(manifest) -> None:
    legacy = manifest.path.read_text(encoding="utf-8") + (
        '\n[agent.seed]\nprovider = "claude"\nmodel = "seed-model"\n'
        '\n[agent.refresh]\nprovider = "claude"\nmodel = "refresh-model"\n'
        "\n[agent.refresh.permissions]\nread_graph = true\nread_research_md = true\n"
        'read_repositories = "run_scope"\nread_conversations = "run_scope"\n'
        "write_graph_patch = true\nwrite_project_files = false\n"
    )
    assert "[agent.orchestrator]" not in legacy
    manifest.path.write_text(legacy, encoding="utf-8")

    loaded = load_manifest(manifest.path)

    assert not hasattr(loaded.agent, "seed")
    assert not hasattr(loaded.agent, "refresh")
    orchestrator = loaded.agent_profile("orchestrator")
    assert (orchestrator.provider, orchestrator.model) == ("claude", "refresh-model")
    assert orchestrator.permissions == permissions_for("orchestrate")
    assert manifest.path.read_text(encoding="utf-8") == legacy


def test_legacy_manifest_defaults_auto_research_ceiling_without_writing(manifest) -> None:
    original = manifest.path.read_bytes()

    assert manifest.agent.default_auto_research_invocation_ceiling == 10
    assert manifest.path.read_bytes() == original
    assert b"default_campaign_invocation_ceiling" not in original


def test_legacy_manifest_decodes_campaign_ceiling_without_writing(manifest) -> None:
    original = manifest.path.read_text(encoding="utf-8")
    legacy = original.replace(
        "[agent]",
        "[agent]\ndefault_campaign_invocation_ceiling = 7",
    )
    manifest.path.write_text(legacy, encoding="utf-8")

    migrated = load_manifest(manifest.path)

    assert migrated.agent.default_auto_research_invocation_ceiling == 7
    assert manifest.path.read_text(encoding="utf-8") == legacy


def test_legacy_manifest_decodes_campaign_report_skill_without_writing(manifest) -> None:
    original = manifest.path.read_text(encoding="utf-8")
    legacy = original.replace(
        'default_run_truth_scope = ["repo-a"]\n',
        'default_run_truth_scope = ["repo-a"]\n\n[agent.skill_defaults]\n'
        'workflow_ids = []\nskill_ids = ["campaign-report", "graph-audit"]\n',
    )
    manifest.path.write_text(legacy, encoding="utf-8")

    migrated = load_manifest(manifest.path)

    assert migrated.agent.skill_defaults.skill_ids == ["episode-report", "graph-audit"]
    assert manifest.path.read_text(encoding="utf-8") == legacy


def test_manifest_rejects_conflicting_auto_research_ceiling_keys(manifest) -> None:
    payload = manifest.model_dump(mode="python")
    payload["agent"]["default_campaign_invocation_ceiling"] = 8

    with pytest.raises(ValueError, match="conflicts"):
        Manifest.model_validate(payload)


def test_manifest_without_orchestrator_still_normalizes(manifest) -> None:
    payload = manifest.model_dump(mode="python")
    payload["agent"].pop("orchestrator")

    migrated = Manifest.model_validate(payload)

    assert migrated.agent_profile("orchestrator").permissions == permissions_for("orchestrate")


def test_orchestrator_profile_permissions_are_fixed(manifest) -> None:
    wrong_permissions = manifest.model_dump(mode="python")
    wrong_permissions["agent"]["orchestrator"]["permissions"] = permissions_for(
        "discuss"
    ).model_dump(mode="python")
    with pytest.raises(ValueError, match="orchestrator safety contract"):
        Manifest.model_validate(wrong_permissions)


def test_every_agent_runs_on_the_state_repositorys_card(manifest) -> None:
    payload = manifest.model_dump(mode="python")
    payload["machines"].append(GPU)
    payload["repositories"][1]["machine"] = GPU

    loaded = Manifest.model_validate(payload)

    assert loaded.base_machine == BASE
    assert all(
        "run_on" not in loaded.agent_profile(surface).model_dump()
        for surface in (
            "node_chat",
            "project_chat",
            "paper_coach",
            "orchestrator",
        )
    )


def test_a_repository_may_be_unassigned_but_not_on_an_unlisted_card(manifest) -> None:
    payload = manifest.model_dump(mode="python")
    payload["repositories"][1]["machine"] = ""
    assert Manifest.model_validate(payload).repository_map["repo-b"].machine == ""

    payload["repositories"][1]["machine"] = GPU
    with pytest.raises(ValueError, match="unknown machines"):
        Manifest.model_validate(payload)


def test_a_manifest_naming_machines_by_alias_is_refused(manifest) -> None:
    manifest.path.write_text(
        manifest.path.read_text(encoding="utf-8").replace(
            f'machines = ["{BASE}"]\n', '\n[[machines]]\nalias = "laptop"\nhost = ""\n'
        ),
        encoding="utf-8",
    )

    with pytest.raises(LegacyManifestError):
        load_manifest(manifest.path)


def test_adding_and_removing_a_card_writes_only_the_machine_list(manifest) -> None:
    added = write_added_machine(manifest, GPU)
    assert added.machines == [BASE, GPU]
    with pytest.raises(ValueError):
        write_added_machine(added, GPU)

    with pytest.raises(ValueError):
        write_removed_machine(added, BASE)
    removed = write_removed_machine(added, GPU)

    assert removed.machines == [BASE]
    assert removed.repository_map["repo-b"].machine == BASE


def test_an_agent_proposed_repository_is_written_on_the_named_card(manifest, tmp_path) -> None:
    updated = write_project_scope(
        manifest,
        ["repo-a", "repo-b", "repo-c"],
        {"alias": "repo-c", "machine": BASE, "path": str(tmp_path / "repo-c")},
    )

    assert updated.repository_map["repo-c"].machine == BASE
    with pytest.raises(ValueError, match="unknown machine"):
        write_project_scope(
            updated,
            ["repo-a"],
            {"alias": "repo-d", "machine": GPU, "path": str(tmp_path / "repo-d")},
        )


def _place_repo_b(manifest, machine: str, path: str) -> None:
    text = manifest.path.read_text(encoding="utf-8")
    text = text.replace(f'path = "{manifest.repository_map["repo-b"].path}"', f'path = "{path}"')
    text = text.replace(f'machines = ["{BASE}"]', f'machines = ["{BASE}", "{machine}"]')
    head, _, tail = text.partition('alias = "repo-b"')
    tail = tail.replace(f'machine = "{BASE}"', f'machine = "{machine}"', 1)
    manifest.path.write_text(head + 'alias = "repo-b"' + tail, encoding="utf-8")


def test_a_relative_repository_path_resolves_beside_the_project(manifest) -> None:
    _place_repo_b(manifest, "backend", "../repo-b")

    loaded = load_manifest(manifest.path)

    assert loaded.repository_map["repo-b"].path == manifest.repository_map["repo-b"].path


def test_a_relative_path_on_a_remote_card_stays_as_written(manifest) -> None:
    _place_repo_b(manifest, GPU, "work/repo-b")

    loaded = load_manifest(manifest.path)

    assert loaded.repository_map["repo-b"].machine == GPU
    assert loaded.repository_map["repo-b"].path == "work/repo-b"


def test_write_agent_settings_persists_every_execution_profile(manifest) -> None:
    names = (
        "node_chat",
        "project_chat",
        "paper_coach",
        "orchestrator",
    )
    profiles = {name: manifest.agent_profile(name).model_copy(deep=True) for name in names}
    profiles["orchestrator"].model = "orchestrator-model"
    manifest.path.write_text(
        manifest.path.read_text(encoding="utf-8").replace(
            "[agent]",
            "[agent]\ndefault_campaign_invocation_ceiling = 10",
        ),
        encoding="utf-8",
    )

    updated = write_agent_settings(
        manifest,
        list(manifest.agent.default_run_truth_scope),
        profiles,
        default_auto_research_invocation_ceiling=14,
    )

    assert updated.agent_profile("orchestrator").model == "orchestrator-model"
    assert updated.agent.default_auto_research_invocation_ceiling == 14
    assert "[agent.orchestrator]" in manifest.path.read_text(encoding="utf-8")
    content = manifest.path.read_text(encoding="utf-8")
    assert "default_auto_research_invocation_ceiling = 14" in content
    assert "default_campaign_invocation_ceiling" not in content
    assert "run_on" not in tomlkit.parse(content)["agent"]["orchestrator"]


def test_legacy_compute_connections_load_and_the_next_write_drops_them(manifest) -> None:
    legacy = manifest.path.read_text(encoding="utf-8") + (
        '\n[[compute_connections]]\nid = "gpu"\nname = "GPU VM"\nkind = "ssh"\n'
        'ssh_target = "alice@gpu.example"\naccess_hint = "Use /scratch"\n'
    )
    manifest.path.write_text(legacy, encoding="utf-8")

    loaded = load_manifest(manifest.path)

    assert manifest.path.read_text(encoding="utf-8") == legacy
    assert loaded.machines == [BASE]
    profiles = {surface: loaded.agent_profile(surface) for surface in ("paper_coach", "node_chat")}
    updated = write_agent_settings(loaded, list(loaded.agent.default_run_truth_scope), profiles)

    assert "compute_connections" not in updated.path.read_text(encoding="utf-8")
    assert updated.agent_profile("node_chat") == loaded.agent_profile("node_chat")


@pytest.mark.parametrize("legacy", ["scratch_patch", "discuss"])
@pytest.mark.parametrize("surface", ["node_chat", "project_chat"])
def test_exact_legacy_chat_permissions_load_as_work(manifest, legacy, surface) -> None:
    payload = manifest.model_dump(mode="python")
    retired = (
        config_module._RETIRED_SCRATCH_PATCH_PERMISSIONS
        if legacy == "scratch_patch"
        else permissions_for(legacy)
    )
    payload["agent"][surface]["permissions"] = retired.model_dump(mode="python")

    migrated = Manifest.model_validate(payload)

    assert migrated.agent_profile(surface).permissions == permissions_for("work_auto")


def test_retired_coach_permissions_load_as_the_paper_chat_table(manifest) -> None:
    payload = manifest.model_dump(mode="python")
    payload["agent"]["paper_coach"]["permissions"] = {
        "read_graph": True,
        "read_research_md": True,
        "read_introduction": True,
        "read_repositories": "project_scope",
        "read_conversations": "none",
        "write_graph_patch": False,
        "write_project_files": False,
        "write_paper": False,
    }

    migrated = Manifest.model_validate(payload)

    assert migrated.agent_profile("paper_coach").permissions == permissions_for("paper_coach")


def test_other_chat_permissions_are_still_refused(manifest) -> None:
    payload = manifest.model_dump(mode="python")
    payload["agent"]["node_chat"]["permissions"] = (
        permissions_for("work_auto")
        .model_copy(update={"read_repositories": "project_scope"})
        .model_dump(mode="python")
    )

    with pytest.raises(ValueError, match="safety contract"):
        Manifest.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "message"),
    [("machines", "machine ids"), ("repositories", "repository aliases")],
)
def test_manifest_rejects_duplicate_authority_aliases(manifest, field: str, message: str) -> None:
    payload = manifest.model_dump(mode="python")
    first = payload[field][0]
    payload[field].append(dict(first) if isinstance(first, dict) else first)

    with pytest.raises(ValueError, match=rf"{message} must be unique"):
        Manifest.model_validate(payload)


def test_interrupted_manifest_write_leaves_the_manifest_intact(manifest, monkeypatch) -> None:
    """A crash before the rename is invisible to the next reader.

    The manifest is published whole or not at all: the bytes land in a
    same-directory temporary file and reach the manifest path only through
    one rename, so a reader never sees a truncated or half-written file.
    """
    before = manifest.path.read_bytes()
    synced: list[int] = []
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real_fsync(fd)))

    def interrupted_replace(source, destination):
        raise OSError("power lost before the rename")

    monkeypatch.setattr(os, "replace", interrupted_replace)
    with pytest.raises(OSError):
        config_module._atomic_write(manifest.path, "name = 'half-written'\n")

    assert manifest.path.read_bytes() == before
    assert synced, "the temporary file is fsynced before it can replace the manifest"
    leftovers = [
        path for path in manifest.path.parent.iterdir() if path.name.startswith(".manifest")
    ]
    assert leftovers, "the interrupted bytes stay in the temporary file, never in the manifest"


def test_manifest_write_fsyncs_the_file_and_its_directory(manifest, monkeypatch) -> None:
    synced: list[int] = []
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real_fsync(fd)))

    config_module._atomic_write(manifest.path, manifest.path.read_text())

    assert len(synced) == 2, "one fsync for the temporary file, one for the directory rename"


def test_fast_profile_defaults_off_and_survives_manifest_write(manifest) -> None:
    assert manifest.agent_profile("node_chat").fast is False
    profile = manifest.agent_profile("node_chat").model_copy(update={"fast": True})
    updated = write_agent_settings(
        manifest, list(manifest.agent.default_run_truth_scope), {"node_chat": profile}
    )
    assert updated.agent_profile("node_chat").fast is True
    assert load_manifest(manifest.path).agent_profile("node_chat").fast is True
