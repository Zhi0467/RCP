# Server upgrade fixtures

Each child directory is an immutable, sanitized copy of one real server-era
persistence boundary. The external registry in `tests/server_upgrade_harness.py`
pins the exact directory set, source commit, and whole-bundle digest; each bundle
also inventories its payload files. SQLite is stored as deterministic gzip only
to keep immutable historical bytes under the repository's per-file size limit;
the candidate expands a copy before opening it through current migrations. It
then starts the complete backend with the acceptance agent and checks health,
canonical replay and Patch immutability, startup recovery, credentials/session
rows, membership, SQLite integrity, and public project/task projections.

Do not regenerate an existing boundary with newer RCP code. A persistence change
adds a new sibling created while the old shape is still current. Removing a
boundary requires a separately approved migration retirement; fixture age alone
is never a reason. Never open a fixture database in place: copy the whole
boundary first, because SQLite may create WAL/SHM sidecars even for inspection.

The first bundle is created by the first team-server code. Each later bundle is
a copy of its predecessor opened and settled by that boundary's exact source,
so the sequence retains tables and migration effects a fresh database would
miss. During the episode-vocabulary era the legacy Experiment task is completed;
the next and subsequent pre-repair starts then produce the known contradictory
legacy wrap-up. Its metadata names that expected repair, and the candidate test
proves the row exists before current migration removes it.

The registry starts with `team-server-v1-78be62b`, the merge that first made the
team backend runnable, and retains the later episode-vocabulary,
orchestrated-child, graph-target, provider-runtime, and modern Experiment-repair
boundaries. `source-server-install-v7-638c19e` is the first boundary at which the
root-coordinated source installer, managed checkout/release layout, stable
wrapper, and systemd service are installable.
`project-provisioning-v8-227f964` adds one in-progress team-project preparation
and its idempotent step receipt while proving that the proposed project has no
catalog or canonical authority. Raw bootstrap, member, session, provider, and
Git credentials are absent; only nonsecret hashes/identifiers needed to prove
credential survival remain. Project and manifest paths are relative to the
fixture root; the provisioning row additionally carries the product's fixed
server central root. The test always operates on a temporary copy.
`central-checkout-v9-a499be3` retains that migrated pre-configuration request and
adds one in-progress request with P4's complete project configuration and
nullable schema boundary. It proves a later candidate can still read the old
row while retaining the new manifest inputs needed for final creation.
`update-cutover-v10-db3173b` records the last database shape before terminal
tasks gain a durable history-only fence. It includes the source-update cutover,
backup, and rollback-era migrations that the next candidate must preserve while
adding that marker.
`pre-member-removal-v11-27c9682` records the resulting last database shape before
team members gain durable removal fences and tombstones, and before team and
project invitations gain explicit revocation state.
`pre-storage-migration-ledger-v12-c3191bf` records the last shape before the
first expensive semantic migrations gained durable completion markers.
`storage-ledger-v13-371b807` records that first ledger era before startup schema
completion and validation moved under one ordered migration plan.
`pre-compute-jobs-v14-7d6546f` records the v0.3.5 release shape: the last before
compute jobs, external watcher actions, child Work watcher routes, and compute
job labels added their tables and columns. It is the boundary an installed
v0.3.5 server upgrades from.

`pre-artifacts-v15-ff090e1` retains the final inline report and legacy result-view
storage shape before artifact bytes move into the data directory. It is built
by the exact boundary source from the preceding immutable fixture.

`pre-consolidation-v16-61f6fc1` retains the last shape before operational
lessons and nightly graph consolidation added their tables (storage migrations
36 and 37). It also carries the question, chat projection, and artifact policy
migrations that followed the previous boundary. It is built by the exact
boundary source from the preceding immutable fixture.

`pre-provider-autocompact-v17-dfb553b` retains the last shape before machine
cards gained a per-provider auto-compact map (storage migration 42). It also
carries the owner sign-in, browser grant, and machine hidden-folder migrations
that followed the previous boundary. It is built by the exact boundary source
from the preceding immutable fixture.

`pre-per-target-loops-v18-3640725` retains the last shape before Experiment
loops gained per-graph-target live identity (storage migration 44). It also
carries the per-provider auto-compact and shell-timeout migrations, ending at
migration 43. It is built by the exact boundary source from the preceding
immutable fixture.

`pre-client-requests-v19-92c9de7` retains the last shape before voice writes
gained durable client request ids (storage migration 45). It also carries the
per-graph-target Experiment loop migration, ending at migration 44. It is built
by the exact boundary source from the preceding immutable fixture.

`pre-repository-contracts-v20-d352cee` retains the last shape before repository provisioning
contracts (storage migration 46), ending at migration 45. It is built by the
exact boundary source from the preceding immutable fixture.

`pre-branch-names-v21-32d8c2d` retains the last shape before graph branches
gained durable names and name reservations (storage migration 47), ending at
migration 46. It is built by the exact boundary source from the preceding
immutable fixture.

`pre-graph-seen-heads-v22-3a77a32` retains the last shape before agent runs gained durable
graph seen heads (storage migration 48), ending at migration 47. It is built by
the exact boundary source from the preceding immutable fixture.

`pre-resource-versions-v22-940a99c` retains the last shape before transactional
resource watermarks (storage migration 49), ending at migration 48. It is built
by the exact boundary source from the preceding immutable fixture.

`pre-research-view-pins-v23-0b85be8` retains the last shape before personal
Research view pins (storage migration 50), ending at migration 49. It is built
by the exact boundary source from the preceding immutable fixture.

`pre-evidence-flags-v24-b063a21` retains the last shape before nightly
consolidation gained Evidence flags (storage migration 51), ending at migration
50. It is built by the exact boundary source from the preceding immutable fixture.

`pre-per-branch-auto-research-v25-475744b` retains the last shape before live
Auto-research identity narrowed from the project to its graph branch (storage
migration 52), ending at migration 51. It is built by the exact boundary source
from the preceding immutable fixture.

`pre-report-deletion-v26-cea7952` retains the last shape before episode reports
gained a deleted marker and report triggers refreshed every mode's graph
(storage migration 53), ending at migration 52. It is built by the exact
boundary source from the preceding immutable fixture.

`pre-agent-live-status-v27-62398c2` retains the last shape before agent tasks
gained a display-only live status column and their progress triggers began
comparing it (storage migration 54), ending at migration 53. It is built by the
exact boundary source from the preceding immutable fixture.

`pre-project-groups-v28-ae89ee3` retains the last shape before space-local
project groups and provisioning group assignments (storage migration 55),
ending at migration 54. It is built by the exact boundary source from the
preceding immutable fixture.

`pre-graph-branches-v28-ae89ee3` retains migration 54 before independent branch
records (migration 56), including a same-id legacy branch, its Evidence patch,
renamed and retired names, and its archive state. The exact boundary source
upgrades the preceding fixture and creates that branch through its public APIs.

`pre-graph-branches-v29-daad53e` retains that branch-bearing shape at migration 55,
after project groups and before independent branch records (migration 56). It is
built by the exact boundary source from `pre-graph-branches-v28-ae89ee3`.

`pre-conversation-names-v30-51f290d` retains the last shape before chats gained
durable names and the self-named marker (storage migration 59), ending at
migration 58 after Bulletin channels and project worker seats. It is built by
the exact boundary source from `pre-graph-branches-v29-daad53e`.

`pre-chat-forks-v31-cfaebcc` retains the last shape before chats gained fork
records (storage migration 60), ending at migration 59 after conversation
names. It is built by the exact boundary source from
`pre-conversation-names-v30-51f290d`.

`pre-machine-settings-v32-0a934a6` retains the last shape before machine cards
gained compute, access-hint, provider-path, and legacy-import columns (storage
migration 61), ending at migration 60 after chat forks. It is built by the exact
boundary source from `pre-chat-forks-v31-cfaebcc`.

`pre-question-versions-v33-070729d` retains the last shape before an episode's
status and ending began refreshing its question cards (storage migration 62),
ending at migration 61 after machine cards. It is built by the exact boundary
source from `pre-machine-settings-v32-0a934a6`.

`pre-paper-live-v34-22089be` retains the last shape before shared live Paper
added its tables (storage migration 63), ending at migration 62 after question
versions. It is built by the exact boundary source from
`pre-question-versions-v33-070729d`.

`pre-consolidation-targets-v35-ceaa0d7` retains the last shape before nightly
consolidation gained per-graph-target coverage and runs (storage migration 64),
ending at migration 63 with the live Paper tables. It is built by the exact
boundary source from `pre-paper-live-v34-22089be`.

`pre-member-provider-logins-v36-f78a922` retains the last shape before per-member
provider logins (storage migration 65), ending at migration 64 after per-target
consolidation. It is built by the exact boundary source from
`pre-consolidation-targets-v35-ceaa0d7`.

`pre-merge-effects-v37-607f2cc` retains the last shape before carried Evidence
warning provenance and durable episode merge requests (storage migrations 66
and 67), ending at migration 65 after per-member provider logins. It is built
by the exact boundary source from `pre-member-provider-logins-v36-f78a922`.

`pre-memory-files-v38-603edb0` retains the migration-67 shape before file-backed
memory (storage migration 68). It upgrades through migrations 68-73. It is built
by the exact base source `603edb06` from `pre-merge-effects-v37-607f2cc`.

`pre-schedule-pending-fires-v39-a83fbf5` retains the last shape before agent
schedules gained pending fires (storage migration 74), ending at migration 73
after file-backed memory, agent threads, handoffs, schedules, and approval
cards. It is built by the exact base source `a83fbf50` from
`pre-memory-files-v38-603edb0`.

`pre-thread-queue-v40-351ef3f` retains the last shape before project threads
gained queued member messages (storage migration 75), ending at migration 74
after schedule pending fires. It is built by the exact base source `351ef3ff`
from `pre-schedule-pending-fires-v39-a83fbf5`.

`pre-coach-steers-v41-911af57` retains the last shape before the Paper coach
stored its steered messages (storage migration 76), ending at migration 75
after the thread queue. It is built by the exact base source `911af577` from
`pre-thread-queue-v40-351ef3f`.

`pre-machine-identity-v42-811b6e7` retains the last shape before machines were
named by card id (storage migration 77), ending at migration 76 after the coach
steers. It is built by the exact base source `811b6e71` from
`pre-coach-steers-v41-911af57`.

`pre-local-question-origin-v43-1226e25` is built from
`pre-machine-identity-v42-811b6e7` by exact source
`1226e2578e215bd284a3e31bf68ba891c0f1dd79`, using the builder's
`--source-fixture` and `--local-question-origin` options. It freezes migration 77
with a pending episode question whose local machine is null, a settled asking
task explicitly on the backend, and its running, non-ended Experiment parent
with one of two authorized invocations spent. The metadata identifies all three
records. Candidate checks repair only the origin machine and preserve every
other question field; the exact-base workflow answers a separate temporary copy
with the historical storage API before candidate upgrade, then proves one
continuation on the original session and stage with one claim and debit. The
gate fetches the recorded writer commit when it is absent from a shallow
checkout.

`pre-schedule-command-replay-v44-bbb9380` freezes migration 78 before private
schedule commands gain durable replay receipts (migration 79). Exact source
`bbb93804fa24c5cba5c22b101d4d20ae375d012a` upgrades a copy of
`pre-local-question-origin-v43-1226e25` through the existing fixture builder.
It retains the previous histories and records, including the repaired local
question origin. Older fixture directories remain unchanged.

`pre-space-chat-machines-v45-07622f7` freezes migration 79 before space-chat
session contexts move to the backend machine id (migration 80) and watchers
gain a purpose (migration 81). Exact source
`07622f747488eb2f1aa9411323882720ebcc735f` upgrades a copy of
`pre-schedule-command-replay-v44-bbb9380` through the existing fixture builder.

`pre-paper-git-links-v46-42ce9f4` freezes migration 81 before a paper gains its
Git link record (migration 82). Exact source
`42ce9f418c9491f8db9b9b723f5bd56eb6e54d04` upgrades a copy of
`pre-space-chat-machines-v45-07622f7` through the existing fixture builder.

`pre-comments-v47-c2b0f07` freezes migration 82 before shared comment threads,
posts, and mentions (migration 83). Exact source `c2b0f07d7cd8b8b41eff7eeb13e1bc9f32e8e761`
upgrades a copy of `pre-paper-git-links-v46-42ce9f4` through the existing fixture
builder. Earlier boundaries remain unchanged.

`pre-provider-session-sweeps-v48-05dfcdb` freezes migration 83 before provider
session sweep marks (migration 86) and hidden-read fingerprints on task rows
(migration 87). Exact source `05dfcdb879419991c205d540ea686342f5bb296b` upgrades
a copy of `pre-comments-v47-c2b0f07` through the existing fixture builder.

`pre-share-links-v49-e282ed4` freezes migration 87 before project-scoped share
links (migration 88). Exact source `e282ed45d15d3b9bd106d97e06db740506146973`
upgrades a copy of `pre-provider-session-sweeps-v48-05dfcdb` through the existing
fixture builder.

`pre-plan-cards-v50-1358a21` freezes migration 88 before shared-chat plan cards
bump their chat's question version (migration 89). Exact source
`1358a21dea77572ad2e2a7d5e4377a9024d25ecc` upgrades a copy of
`pre-share-links-v49-e282ed4` through the existing fixture builder.

`pre-agents-v51-0389869` freezes migration 92 before agents and their session
pointers gain their own tables (migration 93). Exact source
`0389869e50478e0a84ba84f7ce8e705b05d70835` upgrades a copy of
`pre-plan-cards-v50-1358a21` through the existing fixture builder.

`pre-queue-picks-v52-1a806a8` freezes migration 93 before queued thread messages
keep the member's skill and agent picks (migration 94). Exact source
`1a806a8126d0e94a9106d1957e0f0e31999cb479` upgrades a copy of
`pre-agents-v51-0389869` through the existing fixture builder.

`pre-plan-revisions-v53-76fe929` freezes migration 94 before plan cards gain
parking and in-place revision columns (migration 95). Exact source
`76fe9294917aa1a2bbf522acc6be8a7008ffea95` upgrades a copy of
`pre-queue-picks-v52-1a806a8` through the existing fixture builder.

`pre-signed-in-by-v54-e23cf4c` freezes migration 96 before provider logins record who signed
them in (migration 97). Exact source
`e23cf4cd79107f0f68dd881b501b983ab0eb5abb` upgrades a copy of
`pre-plan-revisions-v53-76fe929` through the existing fixture builder.

`pre-limits-resume-v55-2d5c7ee` freezes migration 97 before automatic limit-resume
preferences and provider limit resets (migration 98). Exact source
`2d5c7ee0a38e7a1358c9e2cd113e98bfc310e009` upgrades a copy of
`pre-signed-in-by-v54-e23cf4c` through the existing fixture builder.

`pre-agent-mail-v56-3317d4b` freezes migration 98 before agent mail bumps its
chat's version (migration 99). Exact source
`3317d4b9122445a7fe7e4fc2fe7976f7319b4819` upgrades a copy of
`pre-limits-resume-v55-2d5c7ee` through the existing fixture builder.

`pre-parent-first-v57-368950c` freezes migration 99 before chat forks gain cut
points (migration 100), questions gain parent holders (migration 101), and
threads gain fast mode (migration 102). Exact source
`368950cae32968dd12bc02fad040cd40dcd1d280` upgrades a copy of
`pre-agent-mail-v56-3317d4b` through the existing fixture builder.

`pre-chain-reports-v58-12c87cc` freezes migration 102 before an episode
continuation chain's report artifacts fold into one artifact with aliases
(migration 103). Exact source `12c87cc1647301808e78f37b1c4984957ebb9432`
upgrades a copy of `pre-parent-first-v57-368950c` through the existing fixture
builder.

`pre-branch-cards-v59-efda2b5` freezes migration 105 before Proposal parks
(migration 106) and refresh baselines (migration 107) gain a graph target and
watcher files gain per-agent names (migration 108). Exact source
`efda2b510633211e1c1f1ee0582f58fc09edb869` upgrades a copy of
`pre-chain-reports-v58-12c87cc` through the existing fixture builder.

`pre-parent-mail-senders-v60-b6de886` freezes migration 108 before sent-back question mail gains its
asking turn as sender (migration 109). Exact source
`b6de8864afb1e0394b2ebdab2b2b42f8160c9368` upgrades a copy of
`pre-branch-cards-v59-efda2b5` through the existing fixture builder.

`pre-saved-reports-v61-97d61b8` freezes migration 109 before episode reports that
ended outside an Auto-research chain are marked saved (migration 110). Exact source
`97d61b8d92ff47ff825682c1bbc09bda62193364` upgrades a copy of
`pre-parent-mail-senders-v60-b6de886` through the existing fixture builder.

`pre-limit-readings-v62-57396f7` freezes migration 110 before provider usage-limit
readings are stored per sign-in (migration 111). Exact source
`57396f7282d8a3d9f9b376ce27d2c6d02592a755` upgrades a copy of
`pre-saved-reports-v61-97d61b8` through the existing fixture builder.

`pre-watcher-check-ins-v63-cd8f90d` freezes migration 111 before watchers carry an
expected duration and mid-run check-in schedule (migration 112). Exact source
`cd8f90d7800548d72ce559b085842f3a659aee30` upgrades a copy of
`pre-limit-readings-v62-57396f7` through the existing fixture builder.

`pre-agent-thread-reads-v64-9d273f2` freezes migration 112 before chat read
markers move their own member counter instead of the agent-thread version
(migration 113). Exact source `9d273f263e08a1ec382c1f08c130654913962754`
upgrades a copy of `pre-watcher-check-ins-v63-cd8f90d` through the existing
fixture builder.

`pre-parent-chat-mail-v65-d70c7ad` freezes migration 113 before mail to a parent
chat moves that chat's and its owner's agent-thread versions (migration 114).
Exact source `d70c7ad14c0117bece9f6303671f1330df5d6efb` upgrades a copy of
`pre-agent-thread-reads-v64-9d273f2` through the existing fixture builder.

`pre-paper-git-folders-v66-aec47b9` freezes migration 114 before a Paper's GitHub
link gains a repository folder (migration 115). Exact source
`aec47b909306d6eaaf829254813f629a7901b3d1` upgrades a copy of
`pre-parent-chat-mail-v65-d70c7ad` through the existing fixture builder.

`pre-code-comments-v67-3188693` freezes migration 115 before shared comments can sit on
a code file (migration 116). Exact source
`3188693e90ea5f217b2b96f6018227715e28ea17` upgrades a copy of
`pre-paper-git-folders-v66-aec47b9` through the existing fixture builder.
