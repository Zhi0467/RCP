"""Build prior RCP source exactly and verify immutable upgrade fixture integrity.

EXPECTED_BOUNDARIES follows the real upgrade chain; each entry starts a stored-shape or
migration-interpretation era.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Collection, Hashable
from pathlib import Path, PurePosixPath

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = REPOSITORY_ROOT / "tests" / "fixtures" / "server_upgrade"
EXACT_BASE_ENV = "RCP_RUN_EXACT_BASE_UPGRADE"
UPGRADE_FORMAT_SOURCES = (
    ("src/rcp/storage/base.py", "_STORAGE_SCHEMA_MIGRATIONS"),
    ("src/rcp/transfer/records.py", "TRANSFER_RECORD_SCHEMA_VERSION"),
    ("src/rcp/server_ops/backup_models.py", "BACKUP_MANIFEST_SCHEMA_VERSION"),
    ("src/rcp/server_ops/config.py", "SERVER_CONFIG_SCHEMA_VERSION"),
    ("src/rcp/server_runtime.py", "SERVER_METADATA_SCHEMA_VERSION"),
)
JOURNEY_SPECIFIC_RELEASES = frozenset({"v0.4.36"})
PRODUCTION_CORPORA = {"terminal-transfer": "v0.4.40"}
EXPECTED_BOUNDARIES: dict[str, tuple[str, str]] = {
    "pre-artifacts-v15-ff090e1": (
        "ff090e1fa0374d30374449ecc85283733025e416",
        "a97c8058c371e65730b8eee460847e0f39bf1601207d1cd4eb255176f923f0da",
    ),
    "pre-consolidation-v16-61f6fc1": (
        "61f6fc1b67a0a3646536308f3c966de56274ad1f",
        "3a43d8f05d36b392ce648750265ff7c463a76cb7b31229b02f09df0cb7b94265",
    ),
    "pre-provider-autocompact-v17-dfb553b": (
        "dfb553b56f0a800ebffa42e5889af2a05d90c0f8",
        "dce75cf244104410f3c7d0491feb65aede5045fe160a3aeb27aa4c73385c9d8d",
    ),
    "pre-per-target-loops-v18-3640725": (
        "364072591356791cfbb6bb1dc430b5a5fc5e4048",
        "4b61cd65d65c4a6b0a9e44735bab074f3c872c91536d8c44c7e852f90d49c92c",
    ),
    "pre-client-requests-v19-92c9de7": (
        "92c9de77922530d12ba138ca94374f2281b0cc91",
        "fd997b321ef27b64b8f04a47de1641a50d6cf5bab6b4797a0ef75ff66ba08c08",
    ),
    "pre-repository-contracts-v20-d352cee": (
        "d352cee2246a488618836a5e7a856b26654690ae",
        "0452dd3aca42ba545cf312ef8853c4b0ee7af4da55193ff8857c3f5bc945ce0b",
    ),
    "pre-branch-names-v21-32d8c2d": (
        "32d8c2dede40d3a7a808ae4c9c740ae0d0902e26",
        "89e3071fc5b5d390851d46b467ecb4cdc4c626b9ee998327f504b795906f3c6a",
    ),
    "pre-graph-seen-heads-v22-3a77a32": (
        "3a77a3276b2103d49e198d3da0d9f4532098a88f",
        "31869c3a747a247e04c8ba268e044daecffb17555e27ae742cfc20840be52d2d",
    ),
    "pre-resource-versions-v22-940a99c": (
        "940a99c15c02441e1c037e466829efd1b498ef93",
        "41ded8450d26bfdfec170a5a6ec1eb0d0582e223a16242bf7d85f32cadf99605",
    ),
    "pre-research-view-pins-v23-0b85be8": (
        "0b85be836d763dc08b0c44ef917d1e004b7ccb68",
        "24a7903bb3ef73f59774f91194ff51b7060d72aaf90466a314bad5c69c577214",
    ),
    "pre-evidence-flags-v24-b063a21": (
        "b063a210fd05d5d0e2f625d1077f2f90ecdc0383",
        "6b83568597c4234625949b23fd9daa8edeba12ce336ca44bc7691a5897e7b0fd",
    ),
    "pre-per-branch-auto-research-v25-475744b": (
        "475744bb93ab74f00c82af22b2aad5abe605bc26",
        "f50a1a53bfbdbf5a61b4faf41b6f5b717f57d5c89aa45c5e3322910514a247d1",
    ),
    "pre-report-deletion-v26-cea7952": (
        "cea79525562f21be7e729e507eb0aa431ca20dca",
        "384b6d716d7faea3cf418083265d5807e06eed3acc49814e73adad999d8cae4e",
    ),
    "pre-agent-live-status-v27-62398c2": (
        "62398c2a165a9792f60bff2fcdc63733d896a13a",
        "f2bcbc176bfebfc78d342376bea5b028388682d360895ec728f0d25925326bbb",
    ),
    "pre-project-groups-v28-ae89ee3": (
        "ae89ee326aaa50ae198aba96ffafc0a79900c4ab",
        "e545028437e00837eff08790d89e9741ba44c6844094e6f51a348eee3e4d262a",
    ),
    "pre-graph-branches-v28-ae89ee3": (
        "ae89ee326aaa50ae198aba96ffafc0a79900c4ab",
        "9b7b18b18b101753cb2bcad5b29de393ced15b995870569bdb0106cda576cbe3",
    ),
    "pre-graph-branches-v29-daad53e": (
        "daad53e6d5a7ab763f69f0f1b631c354d8e8160a",
        "bd3da231c46b0b179b958ecbf696e43aa20eab5fe1e1e82dd6a88c5f3636de8d",
    ),
    "pre-conversation-names-v30-51f290d": (
        "51f290d37f3bf888b5674870c1cb7c6fe349c003",
        "0463a14b23043a9a0b3cd2752d9fbc90c9cfb65ae5024f0907fab3dc08916fa3",
    ),
    "pre-chat-forks-v31-cfaebcc": (
        "cfaebcceb3f7013236fca5654cc413cefc87cd91",
        "c5fb344c933a62e80482124e9805c032ef9d31773b3fcddf8391c8fc828eb831",
    ),
    "pre-machine-settings-v32-0a934a6": (
        "0a934a69dd35c0d2c58364bd144e9b51d76e1a75",
        "20e5a6dfac45794a849c94c0808d345095a7ebc7d0f886b69e4afaa67d41e759",
    ),
    "pre-question-versions-v33-070729d": (
        "070729dfaa8fbe3b0b0bec1bf9a51310b64b879a",
        "7449fd07a47aebe0fccaef43049ae7643cfec33766149dc0905e08864f69140b",
    ),
    "pre-paper-live-v34-22089be": (
        "22089bea30c2a880a651f4928ad451aada1606ae",
        "94a7f451033776563889a4cee77402c09a5c76623fc274019205cf4bae5ebcd4",
    ),
    "pre-consolidation-targets-v35-ceaa0d7": (
        "ceaa0d798f918e6067b8d9aef89ff7361a8269dd",
        "2f47ea8b2f7a52add733000cd1e20137d7232f868fee9ae93771682c0a55a753",
    ),
    "pre-member-provider-logins-v36-f78a922": (
        "f78a9224a5b232ca9e713270713ffb98b0ea4eb6",
        "77d6916281d6abde0d57688f88842c8c09043b9c33fbeff7584247a81047f1e0",
    ),
    "pre-merge-effects-v37-607f2cc": (
        "607f2cc62f5c26fdc8e518a157d8617887d537a1",
        "70dd1ff9a7c78bfc3b2a8b7a58ef906a4a1328ba4f47fe85318180988da773db",
    ),
    "pre-memory-files-v38-603edb0": (
        "603edb06d9c27877b590051726eaf206ffda9451",
        "ade956b6679b7a8b761ad4093f60f37e076154f7be270fab6dc49ac06dd94370",
    ),
    "pre-schedule-pending-fires-v39-a83fbf5": (
        "a83fbf50ce8858724101138044cf14207c636e6e",
        "172b17851606cf10728a8ef9b95d7fbf63d2edf26ccdab4ed44909db9ba56ff1",
    ),
    "pre-thread-queue-v40-351ef3f": (
        "351ef3ffe0b83ed572a128b7b4cc5e4a05ac0b37",
        "08e8c24de3c49836f723cf3672de1490f7dd1f889808109a1302cf1a8ce8d7cd",
    ),
    "pre-coach-steers-v41-911af57": (
        "911af57787c52ff37f29255df44b95dea912a690",
        "cc2a7176f6b84e92625bc357a9650006d512d94763fb337acdd630f0c45baf94",
    ),
    "pre-machine-identity-v42-811b6e7": (
        "811b6e71f0726a2af71805685bd5e6de193d346e",
        "fa8495f8da8cea9e06453611a10795a1407c8c696289de6a68c894d300374132",
    ),
    "pre-local-question-origin-v43-1226e25": (
        "1226e2578e215bd284a3e31bf68ba891c0f1dd79",
        "ef0b5ae0fb491ec6178359e416ddc16f62539f3fcf30948d540f000ecc8ce289",
    ),
    "pre-schedule-command-replay-v44-bbb9380": (
        "bbb93804fa24c5cba5c22b101d4d20ae375d012a",
        "8b053273c6d82660ee54e77e31d149fc85078a3deb87f67053b66c741216747a",
    ),
    "pre-space-chat-machines-v45-07622f7": (
        "07622f747488eb2f1aa9411323882720ebcc735f",
        "6fce9a55ff19a1ee9243af6600f15fffbcffed8998647eecfed11e77c4c09d12",
    ),
    "pre-paper-git-links-v46-42ce9f4": (
        "42ce9f418c9491f8db9b9b723f5bd56eb6e54d04",
        "c59c7f2c58a03af29aa928e7768f1be617eb0872525562cac014fb9f8c282952",
    ),
    "team-server-v1-78be62b": (
        "78be62b775fd62d7888c2e22d87569c103bffc83",
        "c6fc54845354bb000a9ae9dc26ac40446ba14f96f4f00b8ad8412338ec65da42",
    ),
    "episode-vocabulary-v2-885fa3a": (
        "885fa3abe2f514def4a5612601b58da1dc7292ee",
        "1bc33ba48978e18cad7d609c8afa6d91a035419fa432e4eab12acbc638f65527",
    ),
    "orchestrated-children-v3-bb2f5aa": (
        "bb2f5aa0684239c84b4a4a25b54502099bdc0eb0",
        "96a1205235716360258c7bb0ed367411cd07092b25868c21a421aa81517bb475",
    ),
    "graph-targets-v4-f6085b0": (
        "f6085b0d08f4779f9a38707342f6d2567b5ab53c",
        "c8d606e23d9a6c8744c6887c6542903818533915971c5e9640d3f9124efa9509",
    ),
    "provider-runtime-v5-65b2a08": (
        "65b2a080454ae3699b2da9dbb4a1c8e826b7f43b",
        "2b8245f182bbe44eab59095a5a0bbb2ee461435b5f3d5b9413bdb61e0edb603b",
    ),
    "pre-experiment-repair-v6-af52e03": (
        "af52e03f0466e49afd9dc00878a47ecc0caa57f7",
        "2da06d721ef30316f8a4bd8866c016515a583b263c2e9b7fd1e508ea4fd9a578",
    ),
    "source-server-install-v7-638c19e": (
        "638c19e17252e0e441a698e628b49449df088c81",
        "3f2c9a6cac26424882a7ec64f35d0c0410ea64d86597a3e7359c2ba5951c8a69",
    ),
    "project-provisioning-v8-227f964": (
        "227f9645e850d20cb19a49be7e944ded64309e43",
        "59c77fd91519935483a93ab6bb6e1c5c4b5dff7f3e21496443ce12a8fb2f029d",
    ),
    "central-checkout-v9-a499be3": (
        "a499be3f80618ffe495d7a1a565a33683998502b",
        "cb5afc65b24bd7693c3396816cf03114ce9d430aa06500a2dee6083ca47d53d8",
    ),
    "update-cutover-v10-db3173b": (
        "db3173b4ba31c89cd5370463bb180c007e013368",
        "c9cce4a77d79f30d79cf603215469a379735fa6ed13d1c49d7e9f2238d128ea7",
    ),
    "pre-member-removal-v11-27c9682": (
        "27c9682ed3679ff0063a96995b14ae184dbaff12",
        "5efeb8cde52d346dcbaa8af20f8cc35bd6b2ddabe0572c1c1c4c1c388bb30cb2",
    ),
    "pre-storage-migration-ledger-v12-c3191bf": (
        "c3191bf03c5e57d4e79a2976c3753ea82e8d777f",
        "a0c3b71f13301e274b5976f7b7a2b86bee73d90e387010673920244e91e31b8d",
    ),
    "storage-ledger-v13-371b807": (
        "371b8070e7d6261f967fba825f61abf1371024d8",
        "881d4dc046445f2ce2cf00f3a2ea3c7c64781f1c501619b795165a70385aa5da",
    ),
    "pre-compute-jobs-v14-7d6546f": (
        "7d6546f30d958451080cce3d28818eb5297b7f4b",
        "0f87cc6d05c043b4e0f9ffff3884bfd3d1bc66bce15ffff195d2bf857d0ae3c7",
    ),
    "pre-comments-v47-c2b0f07": (
        "c2b0f07d7cd8b8b41eff7eeb13e1bc9f32e8e761",
        "b80ea1fdd886b43b1d4f9faf6b688588c2a75b8a580f2f7fa8d28798a7027d54",
    ),
    "pre-provider-session-sweeps-v48-05dfcdb": (
        "05dfcdb879419991c205d540ea686342f5bb296b",
        "e17c1ea1cf2c2ef95bcc5a808ffe9536f63403528f417683fe4aa8102f91b300",
    ),
    "pre-share-links-v49-e282ed4": (
        "e282ed45d15d3b9bd106d97e06db740506146973",
        "ef332c3e5be4aca2c33c4799ea380a25d5ee7dde1ef54fad4dc72fc8d7c68727",
    ),
    "pre-plan-cards-v50-1358a21": (
        "1358a21dea77572ad2e2a7d5e4377a9024d25ecc",
        "b89d9ed5ea76502667a7e12671f46d6d0d7eb14d4b4db83a46f6013928566afd",
    ),
    "pre-agents-v51-0389869": (
        "0389869e50478e0a84ba84f7ce8e705b05d70835",
        "09c07881d57222b0a2fae4611e92c5a77888a74afb08163fa9048f890c4d08e7",
    ),
    "pre-queue-picks-v52-1a806a8": (
        "1a806a8126d0e94a9106d1957e0f0e31999cb479",
        "642d3c60cef3e6a7064609ddfe30e99d336deecb0217f1bd87356f3d6a603f84",
    ),
    "pre-plan-revisions-v53-76fe929": (
        "76fe9294917aa1a2bbf522acc6be8a7008ffea95",
        "ab0d0229cb4906c0ec41ccfa8f3fcd5f0c2fdf9b6b4ceadfd267af6e7cb4670a",
    ),
    "pre-signed-in-by-v54-e23cf4c": (
        "e23cf4cd79107f0f68dd881b501b983ab0eb5abb",
        "ae3a82960ee2b35caf382930e385e7d69832d993dfdd06b800982f8e88d2c769",
    ),
    "pre-limits-resume-v55-2d5c7ee": (
        "2d5c7ee0a38e7a1358c9e2cd113e98bfc310e009",
        "2b7d11468b643ace61ba4b353bf667339d045ec520d83b49d20e986609b513c6",
    ),
    "pre-agent-mail-v56-3317d4b": (
        "3317d4b9122445a7fe7e4fc2fe7976f7319b4819",
        "6420269241b01794e91537baddce2013ebcb77be705712fca7f392c60be1ea16",
    ),
    "pre-parent-first-v57-368950c": (
        "368950cae32968dd12bc02fad040cd40dcd1d280",
        "aef4ad84b74836af050c4fde2d98e68bc71f1ae28089f8ee436f37f9cf4b588f",
    ),
    "pre-chain-reports-v58-12c87cc": (
        "12c87cc1647301808e78f37b1c4984957ebb9432",
        "33c427002be1fc6b7afc280b811985697902a59fa450ec4250559a41d6d9353b",
    ),
    "pre-branch-cards-v59-efda2b5": (
        "efda2b510633211e1c1f1ee0582f58fc09edb869",
        "7abc6be6628610801e34a7572654c7a60501f8a2b085ca873c015736f3a4211f",
    ),
    "pre-parent-mail-senders-v60-b6de886": (
        "b6de8864afb1e0394b2ebdab2b2b42f8160c9368",
        "5dc3c62587ffc885263770a5ed6502f4e25fdd8e44a1d50c94c298b18daa2ff1",
    ),
    "pre-saved-reports-v61-97d61b8": (
        "97d61b8d92ff47ff825682c1bbc09bda62193364",
        "5e5bbc4114bf8bca2b500c9b7ff9a73db0989c11491f6e8368db9aadd3d21f99",
    ),
    "pre-limit-readings-v62-57396f7": (
        "57396f7282d8a3d9f9b376ce27d2c6d02592a755",
        "03eaf2045df36521eb0f6c2ed144f9d747f3e810760713db60397f57ab6d5191",
    ),
    "pre-watcher-check-ins-v63-cd8f90d": (
        "cd8f90d7800548d72ce559b085842f3a659aee30",
        "671159457491cb0490e78dc09088dd019a94c0096862d8c1e438a497ec83db53",
    ),
    "pre-agent-thread-reads-v64-9d273f2": (
        "9d273f263e08a1ec382c1f08c130654913962754",
        "9de765d0a88b31736a9036ad3193a439c4f41060989c1d98c8115e9ce1739b49",
    ),
    "pre-parent-chat-mail-v65-d70c7ad": (
        "d70c7ad14c0117bece9f6303671f1330df5d6efb",
        "9e944df18179527c7d8caa308186b11ebbdfcb6b347add03a028097fd11e3bf6",
    ),
    "pre-paper-git-folders-v66-aec47b9": (
        "aec47b909306d6eaaf829254813f629a7901b3d1",
        "9a1ca2e758aabab2b80d61c712cb4d09b6f0e028299b2e77288cb4ad991e648f",
    ),
    "pre-code-comments-v67-3188693": (
        "3188693e90ea5f217b2b96f6018227715e28ea17",
        "8efcbdb8a505a46a7365496a9dc1db8a3569890382ba43a455e14af123baa63e",
    ),
}


def immutable_fixture_directories() -> list[Path]:
    return [FIXTURE_ROOT / name for name in EXPECTED_BOUNDARIES]


def verify_fixture_registry() -> None:
    actual = {path.name for path in FIXTURE_ROOT.iterdir() if path.is_dir()}
    expected = set(EXPECTED_BOUNDARIES)
    if actual != expected:
        raise ValueError("server-upgrade fixture boundary registry changed")
    for name, (source_commit, root_digest) in EXPECTED_BOUNDARIES.items():
        root = FIXTURE_ROOT / name
        metadata = verify_fixture_integrity(root)
        if metadata.get("boundary") != name:
            raise ValueError(f"server-upgrade fixture boundary was relabeled: {name}")
        if metadata.get("created_with_commit") != source_commit:
            raise ValueError(f"server-upgrade fixture provenance changed: {name}")
        if fixture_bundle_digest(root) != root_digest:
            raise ValueError(f"server-upgrade fixture root digest changed: {name}")


def fixture_bundle_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix().encode()
        digest.update(relative)
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def verify_fixture_integrity(root: Path) -> dict[str, object]:
    metadata = json.loads((root / "fixture.json").read_text(encoding="utf-8"))
    if metadata.get("schema_version") != 1:
        raise ValueError("unsupported server-upgrade fixture schema")
    expected = metadata.get("files")
    if not isinstance(expected, dict) or not expected:
        raise ValueError("server-upgrade fixture has no immutable file inventory")
    actual_paths = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and path.name != "fixture.json"
    }
    if actual_paths != set(expected):
        raise ValueError("server-upgrade fixture file inventory changed")
    for relative, digest in expected.items():
        if not isinstance(relative, str) or not isinstance(digest, str):
            raise ValueError("server-upgrade fixture hash inventory is invalid")
        actual = hashlib.sha256((root / relative).read_bytes()).hexdigest()
        if actual != digest:
            raise ValueError(f"server-upgrade fixture changed: {relative}")
    return metadata


def exact_candidate_base() -> tuple[str, str]:
    dirty = bool(_capture(["git", "status", "--porcelain"], cwd=REPOSITORY_ROOT).strip())
    base_ref = "HEAD" if dirty else "HEAD^1"
    return base_ref, _capture(["git", "rev-parse", base_ref], cwd=REPOSITORY_ROOT).strip()


def build_exact_base_checkout(work_root: Path) -> tuple[Path, str]:
    base_ref, base_commit = exact_candidate_base()
    return _build_checkout(base_ref, work_root, web=True), base_commit


def update_source_floor() -> str:
    """Read the application's policy before CI has installed its dependencies."""
    source = REPOSITORY_ROOT / "src/rcp/server_ops/deployment.py"
    floor = _literal(source.read_text(encoding="utf-8"), "UPDATE_SOURCE_FLOOR")
    if isinstance(floor, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", floor):
        return floor
    raise ValueError("the application must declare a stable UPDATE_SOURCE_FLOOR")


def _literal(source: str, name: str) -> object:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        else:
            continue
        if any(isinstance(target, ast.Name) and target.id == name for target in targets):
            return ast.literal_eval(node.value)
    raise ValueError(f"no literal {name}")


def _version(tag: str) -> tuple[int, ...]:
    return tuple(map(int, tag[1:].split(".")))


def published_release_tags() -> list[str]:
    """Every promoted stable release at or above the application's update floor.

    gh release list needs a finite --limit, so the request grows until it is exhausted.
    """
    floor = update_source_floor()
    limit = 100
    while True:
        releases = json.loads(
            _capture(
                [
                    "gh",
                    "release",
                    "list",
                    "--limit",
                    str(limit),
                    "--json",
                    "tagName,isDraft,isPrerelease",
                ],
                cwd=REPOSITORY_ROOT,
            )
        )
        if len(releases) < limit:
            break
        limit *= 2
    tags = [
        release["tagName"]
        for release in releases
        if not release["isDraft"]
        and not release["isPrerelease"]
        and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", release["tagName"])
    ]
    if f"v{floor}" not in tags:
        raise ValueError(f"the upgrade gate requires published floor release v{floor}")
    return [tag for tag in tags if _version(tag) >= _version(f"v{floor}")]


def release_format_key(tag: str) -> tuple[object, ...]:
    """The persisted formats a published release writes, read from its tag."""
    return tuple(
        _literal(_capture(["git", "show", f"{tag}:{path}"], cwd=REPOSITORY_ROOT), name)
        for path, name in UPGRADE_FORMAT_SOURCES
    )


def select_upgrade_sources(
    format_keys: dict[str, Hashable], pinned: Collection[str]
) -> dict[str, str]:
    """Map each release to the release whose installed journey covers it.

    Releases that write the same persisted formats take the same upgrade path, so
    the newest of each group runs for all of them. The oldest and newest releases
    and the pinned ones always run.
    """
    ordered = sorted(format_keys, key=_version)
    newest = {format_keys[tag]: tag for tag in ordered}
    always = {ordered[0], ordered[-1], *pinned}
    return {tag: tag if tag in always else newest[format_keys[tag]] for tag in ordered}


def installed_upgrade_matrix() -> dict[str, list[dict[str, str]]]:
    tags = published_release_tags()
    covered_by = select_upgrade_sources(
        {tag: release_format_key(tag) for tag in tags}, JOURNEY_SPECIFIC_RELEASES
    )
    for tag, source in covered_by.items():
        print(f"{tag}: " + ("runs" if tag == source else f"covered by {source}"), file=sys.stderr)
    cases = [
        {"tag": tag, "corpus": "", "artifact": f"installed-upgrade-{tag}"}
        for tag, source in covered_by.items()
        if tag == source
    ]
    cases += [
        {"tag": tag, "corpus": corpus, "artifact": f"installed-upgrade-{tag}-{corpus}"}
        for corpus, tag in PRODUCTION_CORPORA.items()
    ]
    return {"include": cases}


def _release_helper(workspace: Path, *arguments: str) -> None:
    _run(
        [
            "uv",
            "run",
            "--no-project",
            "python",
            str(workspace / "packaging/release_build.py"),
            *arguments,
        ],
        cwd=workspace,
    )


def _bundle_receipt(output: Path, *, tag: str, full_commit: str, **extra: object) -> dict:
    if not re.fullmatch(r"[0-9a-f]{40}", full_commit):
        raise ValueError("Installed upgrade artifacts require a complete commit SHA.")
    (wheel,) = output.glob("rcp-*.whl")
    if f".g{full_commit[:7]}-" not in wheel.name:
        raise ValueError("Installed upgrade wheel does not match its source commit.")
    receipt = {
        "tag": tag,
        "full_commit": full_commit,
        "manifest_sha256": hashlib.sha256((output / "manifest.sha256").read_bytes()).hexdigest(),
        **extra,
    }
    output.with_name(output.name + ".receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt


def build_installed_candidate(
    output: Path, *, run_number: str, sha: str, workspace: Path = REPOSITORY_ROOT
) -> dict:
    """Build production assets from the actual working tree without stamping it.

    Exported to stdout so the lock header names no temporary path and stays
    reproducible.
    """
    if output.exists():
        raise ValueError("Installed candidate output must be a new directory.")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Installed candidate requires the complete checkout SHA.")
    if _capture(["git", "rev-parse", "HEAD"], cwd=workspace).strip() != sha:
        raise ValueError("Installed candidate SHA differs from the checkout.")
    if not (workspace / "web/dist/index.html").is_file():
        raise ValueError("Build the real web/dist before packaging the installed candidate.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="installed-candidate-", dir=output.parent) as temporary:
        source = Path(temporary)
        for filename in ("pyproject.toml", "uv.lock", "README.md"):
            shutil.copyfile(workspace / filename, source / filename)
        for relative in ("src", "web/dist", "packaging", "supervisor"):
            shutil.copytree(
                workspace / relative,
                source / relative,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".venv", "dist")
                if relative != "web/dist"
                else None,
            )
        output.mkdir()
        for project, name in (
            (source, "requirements.lock.txt"),
            (source / "supervisor", "supervisor-requirements.lock.txt"),
        ):
            (output / name).write_text(
                _capture(
                    [
                        "uv",
                        "export",
                        "--frozen",
                        "--no-dev",
                        "--no-emit-project",
                        "--format",
                        "requirements-txt",
                    ],
                    cwd=project,
                ),
                encoding="utf-8",
            )
        _release_helper(source, "stamp-version", "--run-number", run_number, "--sha", sha)
        for project in (source, source / "supervisor"):
            _run(
                ["uv", "build", "--wheel", "--project", str(project), "--out-dir", str(output)],
                cwd=source,
            )
        (output / ".gitignore").unlink(missing_ok=True)
        _release_helper(source, "check-assets", str(output), "--require-supervisor")
        _release_helper(source, "write-manifest", str(output), "--output", "manifest.sha256")
    return _bundle_receipt(
        output,
        tag="v" + next(output.glob("rcp-*.whl")).name.split("-")[1].split("+")[0],
        full_commit=sha,
        build_tag=f"build/{run_number}",
        synthetic_release_selection=True,
        source_tree_dirty=bool(_capture(["git", "status", "--porcelain"], cwd=workspace)),
    )


def download_installed_release(tag: str, output: Path) -> dict:
    """Use promoted wheel bytes and fail closed on absent or incomplete assets."""
    if tag not in published_release_tags():
        raise ValueError("Installed upgrade base must be a published stable release.")
    if output.exists():
        raise ValueError("Installed release output must be a new directory.")
    full_commit = _capture(
        ["gh", "api", f"repos/{{owner}}/{{repo}}/commits/{tag}", "--jq", ".sha"],
        cwd=REPOSITORY_ROOT,
    ).strip()
    output.mkdir(parents=True)
    _run(["gh", "release", "download", tag, "--dir", str(output)], cwd=REPOSITORY_ROOT)
    _release_helper(REPOSITORY_ROOT, "check-assets", str(output), "--require-supervisor")
    _release_helper(
        REPOSITORY_ROOT, "verify-manifest", str(output), "--manifest", "manifest.sha256"
    )
    (wheel,) = output.glob("rcp-*.whl")
    _release_helper(REPOSITORY_ROOT, "check-promotion", "--wheel", str(wheel), "--tag", tag)
    return _bundle_receipt(output, tag=tag, full_commit=full_commit)


def build_release_checkout(tag: str, work_root: Path) -> Path:
    """A release update never serves the web bundle, so a placeholder satisfies the
    wheel.
    """
    return _build_checkout(tag, work_root, web=False)


def _build_checkout(ref: str, work_root: Path, *, web: bool) -> Path:
    if (
        re.fullmatch(r"[0-9a-f]{40}", ref)
        and subprocess.run(
            ["git", "cat-file", "-e", ref + "^{commit}"],
            cwd=REPOSITORY_ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
    ):
        _run(["git", "fetch", "--no-tags", "--depth=1", "origin", ref], cwd=REPOSITORY_ROOT)
    work_root.mkdir(parents=True)
    archive = work_root / "base.tar"
    checkout = work_root / "base"
    checkout.mkdir()
    _run(
        ["git", "archive", "--format=tar", f"--output={archive}", ref],
        cwd=REPOSITORY_ROOT,
    )
    _extract_git_archive(archive, checkout)
    if web:
        _run(["npm", "ci"], cwd=checkout / "web")
        _run(["npm", "run", "build"], cwd=checkout / "web")
    else:
        (checkout / "web" / "dist").mkdir(parents=True)
        (checkout / "web" / "dist" / "index.html").write_text("<!doctype html>\n")
    _run(["uv", "sync", "--project", str(checkout), "--frozen"], cwd=REPOSITORY_ROOT)
    return checkout


def build_exact_base_fixture(checkout: Path, base_commit: str, work_root: Path) -> Path:
    fixture = work_root / "fixture"
    builder = REPOSITORY_ROOT / "tests" / "server_upgrade_fixture_builder.py"
    _run(
        [
            "uv",
            "run",
            "--project",
            str(checkout),
            "--frozen",
            "python",
            str(builder),
            str(fixture),
            "--boundary",
            "exact-candidate-base",
            "--commit",
            base_commit,
        ],
        cwd=work_root,
    )
    return fixture


def capture_release_update_with(
    checkout: Path, root: Path, *, stale_cache: bool
) -> dict[str, object]:
    """Create data and capture SQLite with the old release; candidate owns preparation.

    `-I` keeps an inherited PYTHONPATH from putting candidate code on the base side.
    """
    script = REPOSITORY_ROOT / "tests" / "release_update_base.py"
    output = _capture(
        [
            "uv",
            "run",
            "--project",
            str(checkout),
            "--frozen",
            "python",
            "-I",
            str(script),
            str(root),
            *(["--stale-cache"] if stale_cache else []),
        ],
        cwd=root.parent,
    )
    return json.loads(output.strip().splitlines()[-1])


def exact_base_gate_enabled() -> bool:
    return os.environ.get(EXACT_BASE_ENV) == "1"


def _extract_git_archive(archive: Path, destination: Path) -> None:
    with tarfile.open(archive) as bundle:
        for member in bundle.getmembers():
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("git archive contains an unsafe path")
        bundle.extractall(destination, filter="data")


def _capture(argv: list[str], *, cwd: Path) -> str:
    return subprocess.run(
        argv,
        cwd=cwd,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
    ).stdout


def _run(argv: list[str], *, cwd: Path) -> None:
    subprocess.run(argv, cwd=cwd, check=True)


__all__ = [
    "EXACT_BASE_ENV",
    "EXPECTED_BOUNDARIES",
    "build_exact_base_checkout",
    "build_exact_base_fixture",
    "build_release_checkout",
    "exact_base_gate_enabled",
    "exact_candidate_base",
    "fixture_bundle_digest",
    "immutable_fixture_directories",
    "published_release_tags",
    "capture_release_update_with",
    "verify_fixture_integrity",
    "verify_fixture_registry",
]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    candidate = commands.add_parser("build-candidate")
    candidate.add_argument("--output", type=Path, required=True)
    candidate.add_argument("--run-number", required=True)
    candidate.add_argument("--sha", required=True)
    commands.add_parser("installed-upgrade-matrix")
    release = commands.add_parser("download-release")
    release.add_argument("--output", type=Path, required=True)
    release.add_argument("--tag", required=True)
    args = parser.parse_args()
    if args.command == "installed-upgrade-matrix":
        print("releases=" + json.dumps(installed_upgrade_matrix()))
        return
    if args.command == "build-candidate":
        receipt = build_installed_candidate(
            args.output.resolve(), run_number=args.run_number, sha=args.sha
        )
    else:
        receipt = download_installed_release(args.tag, args.output.resolve())
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
