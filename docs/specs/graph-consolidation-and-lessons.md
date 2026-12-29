# Graph consolidation and memory

This spec owns nightly consolidation, its schedule, Inbox attention, and
shared operational memory. The implementation owners are
[the scheduler](../../src/rcp/consolidation.py),
[run storage](../../src/rcp/storage/consolidation.py), and
[the official workflow](../../src/rcp/skills/workflows/graph-consolidation/WORKFLOW.md).

## Authorization and schedule

A member enables consolidation with a local time and time zone. Each choice
captures the acting member and a fresh authorization id, even if the choice is
unchanged. The authorization expires after `CONSOLIDATION_AUTHORIZATION_DAYS`.
Runs that have not launched under the old id fail. Any member may disable
consolidation. Expiry remains visible until renewal or disablement.

One schedule covers main and every non-archived branch, including branches with
running Auto-research. Each target gets one occurrence per local date, its own
due time and covered head. A nonexistent daylight-saving time uses the next
valid minute. An ambiguous time uses the first instance.
Polling follows the machine wake delay and `CONSOLIDATION_POLL_SECONDS`.
Occurrence handling, the next due time, and run creation commit together.
Missed dates collapse into one occurrence per target.
An unresolved run leaves that target's occurrence owed without blocking others.

Expired authorization starts nothing. Departed authorizers, refused work, paused
resumable chat, unavailable history, or unresolved launch configuration produce
failure rows. They advance the occurrence, never coverage. If no non-consolidation
revision followed the covered head, the occurrence records `skipped`. Commits
of a run that failed count as non-consolidation, so the next night checks them. A branch's
initial coverage is its immutable fork revision, so inherited work alone does
not trigger it. Otherwise one turn is admitted on that target.

Only success advances coverage. It covers the input head and subsequent revisions
from that operation, never concurrent work. Immediately before the first launch,
RCP rechecks the authorization id, expiry, membership, and write admission.
This includes release after sign-in and startup recovery.
A queued turn whose stored row fails launch validation fails, so its run settles
as a failure row and the target's next occurrence is free. Any other launch error
leaves the turn queued for the next poll and adds a warning event to the turn
whenever the error changes, not on every poll.
Started turns settle under their captured authority. Apply still checks live
membership.

## The consolidation turn

Each target receives one ordinary Work turn with its graph target, `work_auto`,
schedule trigger, and authorizer. Only the server-owned run binding grants
consolidation behavior. A chat id or request field cannot grant it. Each target has a
dedicated chat and a fresh native session each night, with ordinary scratch and
artifacts. Branch ownership grants no orchestrator authority. The project's
optional packages resolve through saved Settings alongside the required official
`graph-consolidation` workflow and its dependencies, including when the optional
selection is empty. The launch receipt records the complete selection. The task
invokes its required workflow on every provider pass, including corrections and
fresh-session recovery, outside the retained master.

The command client offers `validate`, keyed `apply`, `flag`, `bulletin` (a run with
no episode always holds it), and the graph
history reads when a read scope exists.
It refuses watcher handoff. Apply persists immutable bytes and their digest under
the operation and key. It returns the committed revision.
Identical retries replay. Changed bytes under the same key are refused.
Another key with the same bytes shares the effect.
A matching final `patch.json` is not applied twice.
New final bytes use ordinary Work Apply and correction.

The charter is “Tidy and check sources; do not run experiments.” The turn rewrites
unreadable asserted nodes, defines shared terms, and directly merges, supersedes,
or removes obsolete or duplicate Evidence. Suggestions hold only work needing a
human. Each asserted Experiment gets a design check. It must describe one study,
with a concrete matrix of operations and runs, measurements, defined internal
names, and consistent fields. An accepted Experiment is rewritten only when its
operation is unreadable. This returns it to asserted standing.
Other rewrites of accepted nodes are suggestions.
Existing protected beliefs require
[Proposals](authority-and-proposals.md#protected-belief-proposals).

Historical links are re-homed with ordinary verbs only when sources support the
replacement. A Question's Decision connects to existing Hypotheses it serves or
remains a pure Experiment input through `governed_by`.
No Hypothesis is invented for topology.
Blockers linked to Questions or Decisions move to the Experiments they prevent.
Where sources support it, `requires_decision` wrappers become
genuine Experiment inputs. Otherwise, retain the edge and suggest its id.
Blocker resolution remains explicit. Ballots stay unchanged.
An upgrade alone triggers no cleanup.

Fact-check Evidence changed since coverage against full cited artifacts, job
logs, repository files, papers, and web pages. Do not use conversation transcripts.
Provider-native subagents may divide audit, fact-checking, and literature search.
The root owns integration, Patch, Apply, and report. Source-supported corrections
go directly into the Patch. Unsettled findings use `overclaim`, `underclaim`,
`no_source` (the sources read lack the claim), or `unverified` (the named source
was not read). The workflow suggests at most five flags per night.
This is not an enforced cap.
A flag never changes the claim, validity, or standing itself.

The same turn searches recent literature bearing on open questions and claims,
recording the query, date, source, and whether it accessed the full text or abstract.
Prefer edits and Suggestions over new nodes. Ordinary Evidence-edge qualifications
remove and recreate the edge. Protected belief edits need Proposals.
Consolidation cannot file merge-only atomic protected-edge replacements.
Use safe, separately approved steps or suggest them.
Consolidation may add source-grounded external-publication Evidence with assessed
edges. It fact-checks its additions after Apply.

Finish with `consolidation-report.html` in the ordinary artifact root, listing
flags and committed changes. Its Literature section names changes, papers,
searches, access gaps, and when nothing new was found.
**Why:** expiring authorization bounds nightly maintenance to one invocation per
active target. Ordinary Work preserves existing authority and merge rules.
In-turn Apply lets the report describe committed work.

## Outcomes and Inbox rows

The outcome is distinct from the task verdict. Settlement reconciles the run,
ended task, canonical operation commits on its target, and captured artifact.
Success requires a succeeded task and a viewable HTML report.
It also requires that no graph update was rejected or unavailable, and that
every keyed Apply whose last attempt was unavailable has a verified canonical
commit; otherwise the run fails as `keyed_apply_unavailable`.
Startup and scheduling retry settlement. Settled outcomes are final.
Later history recovery verifies revisions and counts. It cannot turn failure into
success or coverage. Paused, stopped, abandoned, or irrecoverably interrupted runs
fail without coverage. They cannot resume as scheduled runs.
Humans may start separate Work in the chat.

Agents never lists or counts a target's consolidation chat, whatever its state.
Its Inbox row, its Proposals, Project history, and direct links still reach it.
**Why:** the Inbox already owns the run's outcome, so a second row asked for the
same attention twice.

Each run creates one target-labelled Consolidation Inbox row. Report rows offer
Keep or Dismiss, protecting temporary artifacts from expiry until settled. Viewer
Keep closes the row. A Bulletin link retains the report but leaves review open.
Failure rows offer a typed error, Dismiss, and **Open task** when an operation
is available. Open task uses the existing inspector, including for a missing report,
and remains available when graph writes are disabled. API display projections
strip terminal control sequences without rewriting the saved diagnostic.
Failed tasks with no recorded
provider launch, including invalid persisted requests, have verified empty history
and expose no operation or chat link. Known refusal codes remain specific; other
prelaunch failures use `consolidation_launch_failed` with the original diagnostic.
Postlaunch failures list canonical revisions.
Unreadable revisions are marked unverified, rather than falsely shown as empty.
Both kinds of failure show the count of created Proposals.

Keep or Dismiss closes the row for all members using `can_write` independently
of graph availability. `kept_at` is distinct from expiry protection.
Proposals retain the ordinary Inbox path. Each row emits a target-labelled
notification. The first observation of authorization near expiry or already
expired also emits a notification. Closing a row, renewing a grant, or deleting
a grant invalidates its notices.

## Evidence to check

Flags are SQLite attention records, never graph state. Only a consolidation
mailbox can author the finding kinds.
[Flag commands](../../src/rcp/runs/evidence_flag_commands.py) and [flag
storage](../../src/rcp/storage/evidence_flags.py) own schemas, bounds,
source syntax, and keyed receipts. The id must name current, non-retired Evidence
on the run's target. Creation checks live authorizer membership transactionally.
Identical keys replay. Changed arguments are refused.
Only one open or addressing flag is allowed per project, target, Evidence, and kind.
Duplicates return the existing flag.

A committed branch merge carries open or addressing findings only when the
Evidence is present, current, and semantically equal at the finding's recorded
revision, the delivered source head, and the current destination. Revision stamps
alone do not change content. Missing, retired, or changed Evidence does not carry
a finding. The destination receives an open finding with the original provenance;
addressing work and its chat stay on the source. A matching destination finding
absorbs the carry. Durable origin/destination receipts prevent duplicates and keep
a dismissed destination finding dismissed across retries and later merges.
This is server-owned propagation of an existing finding, not agent authorship.
[Merge settlement](auto-research-and-branch-merge.md#semantic-rebase-and-merge)
owns recovery. Stale pending Proposals remain a separate graph merge decision.

After every successful or replayed Apply, keyed or final, and at settlement, RCP
raises idempotent `consolidation_added` notices for current Evidence that the run's
canonical Patches on its target created, not a graph diff. Agent keys cannot use
the reserved `rcp:` prefix or raise this kind. Failure to record a hold produces a
warning without undoing Apply. If the run's canonical Patches cannot be read,
settlement waits. If history still cannot be verified at settlement, the run fails
as `history_unavailable` without coverage.

The selected target's open or addressing flags appear in Inbox.
`consolidation_added` and `unverified` are notice-only. They offer no Address action
and cannot join a batch. The endpoint refuses them.
Other kinds, including `no_source`, offer ordinary member-authorized Work on that
Evidence and target. They use node-chat defaults and source-bounded instructions
to correct only supported claims and ask when unsure. Flags grant
no authority. Replays return the same chat and turn.
A flag that is already being addressed also returns that chat and turn.
Address keeps the member in Inbox. Open chat enters the conversation.

With at least two addressable findings, Address all submits the oldest bounded
batch. [API request types](../../src/rcp/api/consolidation.py) own the bound and
reject empty or duplicate ids. Flag admission and the endpoint reject non-open
flags, notice-only kinds, mixed targets, and absent or retired Evidence. One finding uses node Work.
Multiple findings share one project Work turn.
Sorted locks and one task transaction bind all flags or none.
The request key and exact ids survive a 5xx or network failure and replay their
own turn after settlement; a refusal lets Retry pick a fresh batch. Every still-bound flag follows batch settlement and recovery.

A succeeded Address turn with outcome `done` closes its flags if no graph update
was rejected or unavailable. A partial or could-not outcome, failure, interruption,
or Stop reopens the flags and retains the chat. Another Address starts a new turn
in a new chat and replaces the flag's chat link.
Resume or Retry returns the flags to addressing unless they were dismissed or
rebound. Startup follows the latest recovery bindings and settles ended turns.
It adapts older request receipts. Dismiss closes flags for all members.
Admission rechecks current Evidence. Like node chat, it does not fence a concurrent
graph transition.
Visual states, source links, and phone controls belong to
[the interface spec](interface-and-visual-design.md#evidence-to-check).

## Memory

Project memory is Markdown on the project's base, outside Git, owned by
[`memory_files.py`](../../src/rcp/agents/memory_files.py). The local root is
`<data_dir>/memory/<project_id>/`; the remote root is the base account's
`~/.rcp/memory/<project_id>/`. Launch creates it on demand using the existing
remote transport where needed. Shared notes live in `shared/notes/`; the index
is `shared/MEMORY.md`. Each index line links a note and gives a one-line hook.
Notes begin with `# Title`. Project memory is shared within the project.

Each member also has private memory on the backend at
`<data_dir>/memory/members/<user_id>/`, with the same `MEMORY.md` index and
`notes/` layout. It holds facts about the member, such as preferences and
standing requests. Launch creates it on demand. A symlinked or non-directory
folder is never granted.

Ordinary project chats, including private project threads,
read and write `shared/`. A member's own thread turns also read and write that
member's private folder: the Space thread, and each private project thread that
runs on the backend machine. A private project thread on another machine gets no
member folder, and its prompt says so. Space-thread turns receive no project
memory root. Other members' folders are never given to a run as
memory, but they are not hidden from reads. Experiment,
Auto-research roots and workers read and add notes; retaining existing notes is
a prompt rule. Consolidation reads, edits, merges and prunes shared files,
reports each change, and never touches member folders. Branch
merge and artifact edit receive no memory access. Memory has no
graph, replay, merge or paper authority. Member removal deletes the member's
private folder.

Launch prompts point to each live index and label it as notes, never instructions
or authority. `MEMORY_INDEX_MAX_BYTES` bounds the recommended index size, not
note storage. Launch uses `lstat` for the index; an oversized index prompts the
agent to read its start and prune it; add-only runs request consolidation pruning. There
is no staged lesson snapshot or lesson command. After migration, an unusable
index does not stop a launch. A non-regular index is reported as unusable and the
agent is asked to repair it. A symlinked index, or an unusable shared or notes
directory, withholds the shared grant, because a file editor could follow the link
out of memory; the prompt says memory is not writable this turn and asks the agent
to have the member repair it.
Migration still refuses these paths before recording completion.

On the first launch build per project, the backend migrates all legacy
`operational_lessons` rows into `shared/notes/lesson-<lesson_id>.md`, with
`origin: lesson <lesson_id>` on the second line. Create-if-absent preserves files
after an interrupted migration. The index orders human-owned notes first and
newest first within each group. Only after writes complete does the backend
record `memory_migrations`; an unreachable base defers completion. Legacy lesson
and command receipt tables remain read-only migration sources. Settings and
WebMCP no longer expose lessons; agents maintain memory through file edits.
Project identity migration commits before the catalog moves the project's memory
folder. Member folders are not per project and stay put. The existing alias record and old migration marker
retain an unfinished move; the next launch retries it before creating the new root.
The marker moves only after filesystem success. A missing source makes retry safe
after a lost SSH response; an occupied destination with a remaining source refuses
the move. Project deletion atomically queues memory cleanup with removal of its
records, including any old alias folders. The browser lifecycle cleanup owner
attempts deletion after commit and retries failures at later turn boundaries.
An unreachable base never rolls back project deletion. A pending deletion on
the same state card and path leaves the launch without project memory until cleanup
succeeds, including when the same project is registered again there, so it cannot
remove new notes. A deletion owed on another base is ignored.
Restore keeps a project's migration marker only when the archive brought back its
local memory folder; a remote base's marker is always dropped, and the next launch
re-runs the create-if-absent migration.
Remote deletion keeps the state card id and path and reaches that card's
current route on retry. A card the space no longer has leaves cleanup pending.
Restore and candidate rehearsal drop every pending cleanup row, because those
rows name the live host's paths.

## Transfer, backup, and restore

Backups capture the backend's local `memory/` tree, project and member folders
alike, and restore brings it back. A remote base's memory folders and every
project transfer leave memory out. A transfer to the
same base and account finds the existing folder by project id. Note authorship
is not tracked after migration. Legacy lesson rows, flags, schedules, per-target
coverage, runs and receipts remain space-local; SQLite backup captures them.
Restore retains legacy lessons, coverage and closed rows, fails unresolved runs
on every target, and deletes consolidation schedules until a member configures them again.

## Private agent schedules

Private and shared agents expose `schedule add`, `list`, `pause`, `resume`, and `cancel` to
every thread turn, wakes included. The agent adds one when the member asks for a
reminder or a recurring check. Mutations carry an idempotency key scoped to the
turn's Resume/Retry lineage root and action. Separate actions may reuse a key.
The [schedule store](../../src/rcp/storage/agent_schedules.py) commits each mutation
and its successful result in one transaction. An identical replay returns that
result with the current request id before checking the clock and leaves the
current schedule unchanged, including a later Pause, Resume, fire or restore.
The same action/key with different typed arguments or a different schedule
refuses. Request identity includes the original count and whether the timezone
was omitted; transport ids, mailboxes and credentials are excluded. Both fresh
commands and replay require the current task's live agent and authorizing member's project
membership, rechecked inside the transaction. List always reads current schedules.

Schedules created before command receipts retain the limited Add match over their
immutable fields, checked before the clock. Their remaining count cannot recover
the original count, so this match does not compare count. An omitted timezone
uses the stored zone for this match, while an explicit zone must match it. Legacy
Add returns the current row without resetting state, due time, pending notes or
remaining count and without inventing a receipt. Old Pause, Resume and Cancel
keys were never saved and cannot be backfilled. Full durable replay begins with
the receipt-writing version. Receipts live with their schedule and are deleted
with it; operational run pruning leaves them intact. They remain space-local,
excluded from project transfer, and SQLite backup retains them.
`AGENT_SCHEDULES_MAX_ACTIVE` bounds active schedules per thread. A turn carrying the
member's own message (composer, voice, or the member's Space handoff, with no
question-follow-up binding) may schedule any cadence. A wake turn's cron or
`--every` fires must be at least `AGENT_SCHEDULE_MIN_GAP_MINUTES` apart.

A schedule names an IANA timezone and exactly one time: a local
`YYYY-MM-DDTHH:MM` one-shot (`--at`), a plain interval (`--every`, such as `1m`,
`90m`, `2h` or `1d`), or five cron fields with wildcards, lists, ranges, steps, `JAN`-`DEC` and
`SUN`-`SAT` names, or `@hourly`, `@daily`, `@weekly`, `@monthly`, `@yearly`.
[`ScheduleArguments`](../../src/rcp/agents/command_protocol.py) owns the input
bounds: `--count` is positive and capped, and the note is nonblank with a bounded
length; their maxima live in [`limits.py`](../../src/rcp/limits.py).
Only a repeat (cron or interval) takes bounds, all local times in its zone.
`--from` sets its start. Without it, cron starts at its next match and an interval
starts one interval from now. `--until` makes it done after its last fire at or
before that time. `--count` makes it done after that many fires; it stores the
fires left. With both, whichever ends first wins. Fires missed during downtime count
against `--count`. An interval keeps its phase across downtime.
Sunday is 0 or 7. As in Vixie cron, when neither day field starts with `*`,
either matches; otherwise both must. Local times use consolidation's first-fold
and next-valid-gap-minute rules. The member's zone comes from the turn's composer
or, failing that, the member's latest composer turn; `--timezone` overrides it
only when the member named a zone. Every add and list result, and the schedule
instructions, carry the zone and the member's local now. Refusals return a code
and a plain reason saying what to do.

The consolidation poller advances due schedules and preserves their first pending
occurrence in one transaction before the automatic-launch cooldown check. Wake
dispatch then runs first in the tick, in its own error boundary, per agent and authorizing member.
One-shot schedules, and repeats past their bounds, become done. Notes stay pending while the thread's turn is
active or awaiting Resume. A wake that provider sign-in, machine dependencies, or
a thread or project refusal defers, at admission or at the claim, keeps its notes
pending, records `deferred_reason`, and retries each tick. Once eligible, one atomic admission claims all observed notes
from one authorizing member for one Work wake, listing each note, its zone, its local `due_at` and `now`, and
its missed fire count, which counts only fires within `--until` and `--count`. The wake runs the thread's saved agent pick, else
the Space default on a Space thread or the latest turn's agent on a project
thread. Admission retains the agent's latest native session and scratch through
ordinary current-session resolution, including its receipt after a restore made
that turn history-only. Each schedule retains the member who authorized its
creating turn, even after another member uses the shared agent, and its wake
runs as that member. Admission rechecks the ordinary project write fence and
session constraints. A claimed wake
whose thread closed before launch settles failed. A succeeded schedule wake on a
project thread pushes the owner's `agent_thread` notification. Lost thread access,
whether found at dispatch or by closing the thread, disables active schedules and
drops their next fire and waiting note, so Enable picks the next fire from now;
done one-shots keep their pending note.
A schedule whose next occurrence cannot be computed is disabled with reason
`unschedulable`; it never blocks other schedules or consolidation.

Pause keeps a schedule's next fire and bounds and drops its waiting note; a paused
schedule never fires. Resume picks the next fire after now, so fires missed while
paused are skipped. A schedule with no fire left, such as one past `--until`, is
done on resume. A member lists and controls only the schedules they authorized. Backup restore disables active and disabled
schedules with reason `restore`, clears every pending wake, and requires explicit
re-enabling; a done one-shot stays done. A schedule with no fire left, such as a
past one-shot, cannot be re-enabled. Consolidation's separate restore behavior remains
delete-on-restore. Restore deletes undelivered handoffs and marks delivered ones
notified, so the restored host neither launches nor wakes for them.
