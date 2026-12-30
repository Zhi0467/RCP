# Conversations, episodes, and watchers

This specification owns ordinary conversations, bounded Experiment control,
common episode lifecycle, watcher observation/delivery, and visual wrap-up.
Auto-research orchestration and episode graph branches are in
[Auto-research and branch merge](auto-research-and-branch-merge.md).

## Agent names

One agent has one canonical `chat_display.title`, keyed by its project (or Space
for a Space thread) and conversation id: the thread id, board chat id,
Auto-research chain's root episode id, or worker id. Readers resolve that row
at read time, including agent context, Bulletin authors, digest groups, run
labels, provenance, and the voice header. Stored author/source labels remain
fallbacks when the name row is absent. Post bodies, handoff text, Patch history,
fork `source_title` fallbacks, human display-name attestations, and voice
confirmation cards retain their deliberate history.

Creation uses the first Markdown heading
in the first message when present, otherwise the whole message, with whitespace
collapsed, cut after the last whole word within `AGENT_NAME_MAX_CHARS` (35); a
single longer word is cut at 35. An empty name becomes "Chat". An
empty node-chat message uses the node id, then "Chat". An Auto-research chain
starts with its branch name, cut the same way. Graph consolidation starts as
"Graph consolidation", explicitly seeded by its admission owner, and cannot
self-name. Later turns and branch renames do not regenerate names.
Existing conversations receive the same initial name during migration; human
renames are preserved, and every stored name longer than the cap, human renames
included, is cut at 35 characters with trailing spaces trimmed. Transcript-only legacy conversations are seeded through
the same storage owner when first read; cached summaries refresh their stored
name independently of task target matching.

A member rename overwrites that field and records the member in
`titled_user_id`. Empty or over-cap names are refused, and the rename input
stops at the cap; there is no reset to a derived name.
An agent may choose one short name for its own conversation, only before either
an agent or human has named it. Storage enforces this once-only choice and the
same cap. Archiving or unarchiving keeps the name.

**Why:** a researcher should find the same agent by the same name in every view,
and separate Experiment episodes must not create separate agent identities.

## Private agent threads

Each member has one default Space thread and one default project thread per
project membership. Both are private to the member and continue indefinitely.
Storage allows a member more private threads in the same place; exactly one is
the default, and the project list and `handoff` always name it. Listing
`/api/agent-threads`, and the `projects` and `handoff` verbs, create missing
threads atomically. `agent_threads` is the
privacy authority; filename prefixes are only read-hiding selectors. Existing
board chats remain public. Every thread turn, wake and schedule fire is a
captured Work turn authorized by the owning member. Private project agents may
work on main or a graph branch; continuations retain their admitted graph target.
A task counts as a thread's turn only when its chat, kind, scope and authorizing member all match
the thread (`bound_thread` in `storage/agent_threads.py`); member memory, the
`projects`, `schedule` and approval-card grants, Space controls and handoff
claims all use it. Loss of membership closes every thread of that project; after
rejoining, the next list or command reopens threads closed for `access_lost`. The
browser loads and polls the thread list only while the Space Agent view, a
project, or a voice session is active.
Private project and Space branches may be archived and restored under the ordinary
[conversation archive](#conversation-archive) rules. Listing threads preserves
archive state, including when membership returns. It takes the write lock only
when a default thread is missing or closed, or a member project has an
`access_lost` branch. Reopening preserves archives, cancelled watchers and disabled
schedules. Thread rows expose `is_default`.

**The Space thread owns no project lifecycle.** It reads across the member's
projects. It writes files and Patches only for projects whose state and base
are both on the backend's machine (`same_machine`). It may keep its own watch
files, with external `checks` only, observed on the backend's machine.
Experiments, compute `launch`, graph-condition watchers and plain questions
belong to the member's own project thread, reached through `handoff`. The verbs
each client receives enforce this; the
[Space scope](providers-and-containment.md#space-thread-scopes-and-commands)
owns them. **Why:** episodes, graph conditions and notifications are keyed by
project, so they always carry a real project id. The one exception is the
[approval card](authority-and-proposals.md#private-thread-approval-cards): the
Space thread asks one itself for any decision a project's Inbox, branch view or
Settings would take, so the member decides everything from one place. Its
action names the real project. Every open card from the member's open project
threads also shows in the Space thread's scroll, beside the Space thread's own,
and a tap there acts in its project. The Space prompt
raises a card when one fits, hands off a decision no card kind covers, and
never describes a card that `ask` did not return.

Project defaults read project-wide relays; project branches read their own cards
and child-episode cards. The default Space thread retains the member-wide relay
but includes only its own Space cards. A Space branch reads only cards it asked;
its cards are never relayed into the default. A Space branch may hand off to a
project default, and the report returns to the originating branch.

**The Space relay shows what runs and what asks the member.** It covers
Experiment and Auto-research episodes in the member's projects, whoever started
them, the member's own project threads, and questions from shared project chats.
Another member's private thread never shows. Two surfaces carry it, and neither
adds verbs:

- **The Running list**, beside Wakes in the Space thread's header, has one row
  per run or agent and no controls; a row only opens its run or thread.
  Episode rows are the Space Runs rows that are not completed or archived; the
  [Runs projection](#runs-projection) stays the only owner of their health
  text, and an Auto-research child has no row of its own. A thread row shows
  while its `live_state` is `needs_you`, `running`, `queued`, `paused` or
  `failed`, or while it owns an open watcher: watching, check failing, or fired and not
  yet delivered. Watching is a
  state of the row that owns the watcher, never a row. A thread whose latest
  turn failed, with no retry or resume of it started, is `failed`; failures and
  pauses are list states, not cards, and the member acts on them through
  the Space agent's verbs or by opening the row.
- **The scroll** also relays the plain questions the member may answer: pending
  questions with no card that `question_recipients`
  ([`storage/notifications.py`](../../src/rcp/storage/notifications.py)) gives
  the member. An answer goes through the ordinary project answer route, which
  checks membership, the private owner, write admission and continuation, so an
  ended episode's answer still offers Add turns.

Each Project Agent relays the same way, limited to that project's shared chats
and episodes, and also shows its own approval cards, plan cards, and its
direct child episodes: each episode its turns started, with the
episode's open questions, its Runs controls (Pause, Resume or Retry, Add turns,
Stop), and once ended its report. Every open child stays, with only the 20
newest ended ones (`CHAT_DOCK_ENDED_EPISODE_LIMIT`). Shared and node chats show
the same cards for their own plan cards and children; a node chat also lists the
runs of its node that no chat and no Auto-research parent started, such as a
start from the node page. A question a
child asks shows only under that child, so the Space thread leaves out the ones
a member's Project Agent lists. A card the chat owns shows once, as its own. The
same recipient, private owner and answer checks apply; another member's private
thread never relays.

**Every card sits in the transcript scroll.** An item a turn of this chat raised sits with that turn and stays
there once resolved, in its resolved form. A relayed item has no turn here: a
relayed question, approval or plan card, a child run that needs the member, or
a node run. It sits at the time it became the member's to act on: `held_at` for
a question handed to the member, else when it was asked, and for a run when it
ended, else when it started. It shows while open. Once resolved it leaves this
scroll, and its resolved form lives in its source chat; the relay reads stay
open-only. A card sent back and handed over again has a new `held_at`, so it
returns at the new time. **Why:** one place for cards, beside the turn that
raised them.

Both reads refresh on the member's `agent_cards` version, which never moves on
another member's private work
([fields](api-web-and-desktop-projections.md#agent-thread-api)).
A read's answer shows unless a read started later has already shown.
**Why:** the version moves with every running agent in the member's projects. A
read that kept only the newest request's answer dropped every answer slower than
those moves, so a new card waited for a quiet moment.

A Space turn is a `space_chat` task. Its bookkeeping project id is the space id
from `space_identity`, which never names a project. That id appears only in
task, usage, chat display, read, pin, browser, session-context, artifact,
client-request and watcher rows, and in the Space thread's own approval-card
questions, whose action names the project. Other questions, episodes and
notifications never carry it. `task_owner` in [`agent_threads.py`](../../src/rcp/runs/agent_threads.py)
resolves a task row to its project service or Space owner for recovery, Stop,
Pause, Resume, Retry, steering and sign-in settlement. A Space thread has no
graph branch and starts no episodes; its conversation can be branched. A Space turn records the member's message at
launch, once per turn: a Resume or Retry keeps its first attempt's record. A
reply with no outcome file is not stated, as in project Work.

`handoff` passes a Space request to the same member's default project thread,
with that member's authority. It is not mail. Its usage lists the project thread's
capabilities from `resolve_agent_profile(PRIVATE_PROJECT, None, OFFER).welcome()`
in [`agent_profile.py`](../../src/rcp/agents/agent_profile.py), so the Space agent knows
what a handoff can ask for. The verb records the request and returns at
once with `pending`, or `refused` and its reason. The request stays pending until the Space turn that made it succeeds, so
that turn's own Patch lands first. A Space turn that ends without succeeding
(Stopped, paused, failed, interrupted, or missing) cancels its pending handoffs
without a wake. Delivery appends a member message with
`source: "handoff"` and admits its turn when the target is idle; it runs after
each settlement, after a provider sign-in release, and at startup. Pending
handoffs deliver oldest first, one turn each, and the idempotency key prevents
duplicates. A transient admission refusal (a missing program, an offline machine,
an admission conflict) keeps the request pending and is noted once on the Space
turn. Once deliveries have been refused that way for
`AGENT_HANDOFF_DELIVERY_TIMEOUT_SECONDS`, the next pass refuses the handoff with
reason `delivery_timed_out` and the last refusal. Any other refusal is final. The
request message is copied to the project transcript once; the handoff records the
copy and later passes skip it.

A handoff settles when its delivered turn, or that turn's newest Resume or Retry,
succeeds, fails, is interrupted, or is paused by Stop. A failure RCP still retries
itself does not settle it: one whose worker has not yet recorded its transport or
Codex retry decision, a lost link before its retries are exhausted, or a provider
sign-in failure that a sign-in release would still retry. A sign-in failure its
thread has since moved past is final. A handoff refused because the target is archived,
closed, no longer the member's project, or holding a Stopped turn settles at once
with that stored reason; leaving a project closes its thread. A delivered turn still
queued when its thread closes or archives never starts: startup relaunches it
through admitted launch, which refuses it, and the next pass fails it so its
handoff reports. Each settled
handoff admits one Space wake with source `handoff_report`. Its message is
`render_handoff_report` of a `HandoffReport`: status, refusal reason, failure kind,
the provider and model the turn ran on, the provider's failure text, the project agent's stated turn outcome, and its
last message, each bounded to the handoff limit. The same report is stored on the
message as `handoff_report` for display. The Space thread shows only the agent and
status; the reply stays in the project thread that wrote it. Content is omitted
once the member has left the project.

A member can queue a message, with files and project references, on any agent
they can access instead of steering it. Each message retains its sending member
as its authorizer, including on shared agents. `agent_thread_queue` keeps it until the
agent is free, including single-entry agents. Queueing claims the files for the
queued turn's derived operation id, so they stay staged. The handoff drain then
starts each free thread's oldest queued message, after its handoff deliveries;
each kind is first in, first out. A paused turn makes queued messages wait,
while a pending handoff to it is refused with `target_paused`. The turn is
the member's own ordinary message, with `trigger: "human"` and no `source`,
authorized from their current Space user record. The insert transaction claims
the message (`claim_queued_turn`), so a replayed or racing drain reuses one task
and a removed message never starts. A missing, closed or archived thread, a lost
project membership, a removed member or a blank display name refuses it for
good, as does a `ValueError` or `KeyError` admission error. Any other failure
defers it like a transient refusal, and a message still deferred after
`AGENT_HANDOFF_DELIVERY_TIMEOUT_SECONDS` is refused. An
admission error while another turn now holds the thread is not a refusal: the
message waits, because that turn won a race the queue never meant to lose. A
busy thread clears a message's transient deferral, so the timeout counts only
time the thread was free. Leaving a project runs the drain, so the closed thread
refuses its messages rather than starting them on a later rejoin. Removing or
refusing a message releases its files. A started message leaves the queue.
The idempotency key binds the whole request by its SHA-256, so a replay with
other text, files or references is refused. A removed message keeps its row as
removed, so a late retry of its request finds it removed and queues nothing.
A queued message can also carry comment threads
([queued comment threads](#queued-comment-threads)).

#### Sent messages

The queue also carries messages that were sent, not queued (`sent`), whenever no turn
could take them on arrival: the turn was still opening, was wrapping up, or an earlier sent
message was waiting. Three rules hold in every phase of a turn:

- Sent messages reach the agent in the order they were sent.
- A sent message joins the running turn as soon as that turn takes one, or starts the
  next turn when none can. It never waits out a turn that could take it.
- Only the member's Queue button waits for a turn to end. Such a message never holds back
  a later sent one from the running turn.

`deliver_sent_messages` is the one owner. It steers waiting rows oldest first. The pass runs
after each send and each settlement, and again shortly while a turn is opening. The
transcript names a message before the row is claimed, and only a claimed message is written
to the provider, so an unclaimed one was never sent. It shows under the queued turn's
derived id whether it started that turn or steered another.

Every message handed to a turn, waiting or steered directly, first takes its place in the
chat's `chat_delivery` line and keeps it until the provider accepts it or it is back in the
queue. Only the first in line may be written. While the line is open no waiting message is
steered or starts a turn, and a direct steer behind another delivery or a waiting sent
message is refused into the queue. A refused message returns ahead of those sent after it.

The acknowledgment timeout bounds that hold. A provider that never answers, or a turn or
connection that dies, settles the message as unknown: it is never sent again, and the rest
go on. The line lives in memory, so after a restart the unclaimed messages go on and a
claimed one is not resent.

A steer carries text and comment threads only. A sent message with files or picked skills
therefore starts the next turn and holds the later ones behind it, as does any sent message
to an agent whose provider takes no input mid-turn. The queue route names that reason in
`waits_for`. An agent pick on a steered message is left for the next turn. Like
any other send, a waiting sent message starts the next turn after a paused one.

A thread wakes on a member message from the composer, voice, a queue or a handoff, and on
a [schedule fire](graph-consolidation-and-lessons.md#private-agent-schedules).
Each thread also wakes on its own watch file through conversation watchers. A
project thread also wakes on a resolved approval card through question answer
delivery. The Space
thread also wakes on a settled handoff. A project thread also wakes on its
[episode mailbox](#work-started-episodes) and on Bulletin mentions; only those
wakes have cooldowns and a chain cap. Mailbox and mention wakes are not member
messages.

The admission owner seeds names from `DEFAULT_AGENT_NAMES`, choosing the first
unused name and then numbered suffixes. These seeded names cannot be changed by
the agent; member renaming uses the ordinary name rules. Browser starts on.

Each thread stores its agent pick (provider, model, reasoning, fast mode, machine), set by
`POST /api/agent-threads/{thread_id}/agent`, by a member send that carries a
pick, or by `handoff --provider/--model/--effort`. A handoff pick must be
runnable on the project thread's machine now. The route keeps a project-thread
pick whose provider is not signed in yet and does not check a Space-thread pick;
the launch checks both. A send is checked by its own admission. Member sends,
Retry, schedule fires, handoff deliveries and handoff reports run the stored
pick. Generic watcher wakes instead follow the current native-session profile
under [native chat context](#native-chat-context). Retry of a thread turn
replaces the failed request's agent with the stored pick. Without a pick, a project thread
uses its project's Settings Work profile and the Space thread the backend
default; `thread_agent` resolves both. A thread's machine is a space card id:
a project thread's is its project's base machine, and the Space thread's is the
backend card. `run_on_machine` resolves a task's card; an unset machine is the
project's base machine, and a Space task always runs on the backend. A changed provider takes the provider switch path below.

Project transcripts use `private-<user_id>-<chat_id>.jsonl`, with `privateOwner`
on each record. The reader verifies the filename against the record. A chat id
found in both a node and a project transcript reads as one conversation: the
node file names it and the messages interleave by time. Source
indexing excludes `private-*.jsonl` before reading, using the hidden-read selector;
private transcripts never enter consolidation sources. Space
transcripts live under `<data_dir>/agent-threads/<user_id>/<chat_id>.jsonl` and
use `chatScope: "space"` without node or graph target fields. One reader,
`read_space_chat_records`, serves Space turns, steering, the transcript route
and voice, and accepts only that scope. A missing file is an empty thread; an
unreadable or mislabeled one refuses with `thread_transcript_unavailable`
(503) or `thread_transcript_invalid` (409), so a Space turn fails rather than
running without its history. Every record ends with a newline, so bytes after
the last one are a write a crash cut short: the reader ignores them and the
next append removes them. Optional message `source` distinguishes voice and
handoff input, RCP's `handoff_report`, received `mail` (and the reserved Slack
source); absent
source means the composer
and is omitted from serialization, preserving old records. Space turns, steering,
and voice entries share one transcript lock and one appender,
`append_space_records`, which deduplicates by record `uuid` under that lock. A
steer's later receipt reuses its message's `uuid`, so a changed receipt is
appended and the reader folds it over the earlier one.

Private chats, their tasks and their questions are visible and controllable only
by their owner. Project question pushes target that owner. A failed or
interrupted project thread turn that stays unread uses the owner-only
`agent_thread` notification, linking to the thread, as does a schedule wake's
reply; any other reply, including watcher and handoff wakes, only marks the thread unread. Space replies do not push. Public graph provenance may name the thread through `via_agent`, while
the linked conversation remains private.
An Experiment a thread starts is project work: its run conversation and goal are
visible to project members like any Experiment, while the thread stays private.

Thread stages live under `<data_dir>/agent-threads/<user_id>/stages/<name>`
locally and `~/.rcp/agent-threads/<user_id>/stages/rcp-run.<name>` remotely.
Work, recorded Discuss artifact edits and retained Work graph repair resolve that
same owner namespace before validating the exact saved stage; none moves the
native session or falls back to the public chat stage root.
An older explicitly fresh private Discuss artifact edit may retain a local public-root
checkpoint. Resume and Retry keep that exact checkpoint only when
`_legacy_private_edit_source` proves the same owner, thread, project, graph target,
provider, native session and backend machine throughout its recorded recovery lineage;
the ordinary stage validator still applies. A warning and receipt record this
compatibility path. New stages use the private namespace.
Local recovery inventories and local/remote retention sweeps include these exact
stages, retaining live stages and leaving transcripts alone. The owning thread
can access its stage but not its member folder's transcripts; every agent launch
hides other members' thread folders. A transcript pattern covers every member
folder, so a member who joins after launch still has hidden transcripts; their
stages are enumerated at launch.
Non-thread launches hide all thread folders. Exceeding the hidden-path budget
refuses launch rather than dropping the privacy policy.

Schedule creation checks the admitted task's member message, trigger, source and
question-follow-up binding; display transcripts never establish that authority.
Composer and voice messages count as member messages, and so do handoffs sent
by a Space turn that itself carried the member's message. Question follow-ups,
wakes, and handoffs sent from a wake do not.

Each thread keeps one native session, which the provider compacts. Before a
provider switch's first turn, every chat, private thread or not, asks the old provider to
summarize its captured native session in one read-only turn, which the task's status
line names while the new agent waits, using the existing
branched-chat fork path in a temporary working directory for local Claude and
Codex launches. Remote summaries resume the original session and append their
prompt and answer because this unsupervised launch cannot use the remote fork path. A completed, nonempty
summary within `AGENT_THREAD_COMPACT_MAX_BYTES` seeds the new session and records
`provider_switch_compacted`. The old account, session, runtime, and privacy policy
must remain usable. Failure, including timeout after
`AGENT_THREAD_COMPACT_TIMEOUT_SECONDS` (300 seconds), oversized output, or an
unsupported summary capability, keeps `provider_switch_tail` and the bounded
transcript tail. Each expected failure records one `provider_switch_summary_failed`
diagnostic receipt with cause `timeout`, `sign_in`, `oversized`, `session_missing`,
or `provider_error`; unexpected implementation errors propagate. Both resolution
reasons appear on the thread's fresh-start marker.

Seeds are labelled earlier conversation for context, not instructions or
authority. `staged_history_seed` stages each seed as a content-addressed file in
the thread's own private stage, which only its owner's turns read. The prompt
carries one pointer that says to read the file again after a compaction. The compacted seed is retained in the
task's immutable database contract so a same-task restart reuses it without
another summary call. Other fresh starts of a private thread, and of any chat whose
new session replaces an earlier one, retain their existing reasons and receive the tail, bounded by `AGENT_THREAD_TAIL_MAX_MESSAGES` and
`AGENT_THREAD_TAIL_MAX_BYTES`, newest kept. An older message that does not fit
ends the tail; a newest message that alone exceeds the budget is cut to fit and
marked `truncated`, so the tail is never empty. Summary calls use the fixed
[summary capability](providers-and-containment.md#session-summaries), preserve
the thread's hidden-read policy, and charge usage to the same task under the old
provider and model. Stop shares the turn's process fence and prevents the new
provider from starting; an unconfirmed remote exit fences further execution.

### Queued comment threads

A queued message may carry `comment_thread_ids`, at most
`ARTIFACT_CONTEXT_MAX_SELECTIONS`, so comments wait for a busy chat as text does.
A message then needs text, files, or threads. Queueing and drain share
[`admit_queued_comments`](../../src/rcp/runs/agent_thread_queue.py). It runs
`chat_turn_send` under the queue's key and the thread's chat, then the
artifact-comment admission on the artifact origin's graph target, or
`admit_space_artifact_comment` in a Space chat. Paper threads are sendable only
when the chat's latest turn had Paper focus. A wrong chat, an oversize send, or
a refused admission fails at queue time, not at drain.

The row keeps the ids in its picks JSON. In the same transaction the threads
resolve under the key and the queued turn's operation id. Until that turn
starts, the queued message holds its threads: another send of one gets 409,
both at the queue claim and after a reply reopened it. At drain the same key
renders each thread's frozen snapshot, whether or not it was reopened, so the
turn carries the text and anchored `artifact_context` the queue accepted. The
turn's message leads with the queued text, and the rendered threads follow it.
A queued message that is removed or refused before its turn starts reopens its
threads, but only those still resolved under its key and operation id.
The queue lists each row's `comment_thread_ids`, so Edit returns the text to
the composer and docks those threads there again.

Two sends hand comments to a busy chat as a [sent message](#sent-messages). A composer
send does so with its docked comments and text when it cannot steer them itself. The
artifact viewer's Send does when the artifact's chat
takes human turns and has an active turn, or when its key is already queued.
That queued send carries only the threads and drops `fresh_session`, which only
an origin-bound edit reads.

## Human notification observations

The sender reconciles main-target attention after startup and accepted main
transitions, never on API readiness. It takes each project's local episode
baseline before serving and observes episodes before remote graph reads. Slow
or unreachable graphs do not block other projects' episode observations.
Graph items awaiting reconciliation stay held; failures retry next pass.

Observation runs even with notifications disabled, so enabling a kind does not
replay old attention. Markers and per-device outbox rows advance atomically.
The first baseline sends nothing and represents the graph before serving;
accepted-transition signals prevent it swallowing new attention. A late signal
recovers only swallowed attention without moving markers backwards or replaying
delivered receipts. Delivered rows expire after their 24-hour window. Update
pauses finish the in-flight project read and leave unreached projects dirty.

Every 15 seconds the sender observes `(health, blocked_reason)` for unfinished
or not-yet-terminally-observed episodes, using the API's batched health logic.
`needs_action` and `wrapping_up` with `sign_in` use **Needs you**; `completed`,
`stopped` and `failed` use **Episodes finished**. Existing episodes baseline
silently; new episodes notify on their first eligible observation, even if they
ended between passes or during downtime.

Each hand-over to the human produces one durable **Needs you** event, linked to
its chat or episode. Parent-held questions produce none. Legacy questions keep
the creation occurrence; other occurrences use the holder-change time. Send back
invalidates the previous occurrence. `question_recipients` names who a question asks: a private
thread's owner, nobody for a shared chat's plan card, otherwise every live project member. The event reaches those
members' devices under their device and preference filters, and the Space relay
uses the same function. Delivery is independent of episode health; a health change
caused by the question adds no second push. Dismissal, wakes and reauthorization
do not recreate the event.

## Chat turns

Every new human chat turn is a Work turn. The node and project chat routes admit
only `mode: "work"`; an omitted mode becomes Work and `discuss` is refused with
422. The composer has no mode control. Changing its configuration affects only
the next ordinary turn; while the running attempt can take input, the composer's
message uses that attempt's runtime behavior instead, as described under
conversation scratch and human input below. Pause, Resume, Retry, and correction
keep a turn's recorded mode, except a human Retry of a historical Discuss turn.

**Work** authorizes operational execution within its exact project write scope
and one optional semantic `patch.json`. The agent reads from the message whether
the member wants an answer only.
**Why:** a second mode cost a second prompt contract, launch profile and
readiness path, and a toggle the member had to remember. The shell reach this
adds to a question is an
[accepted gap](providers-and-containment.md#claude).

Work pursues the requested outcome through the investigation, execution,
verification, and repair it needs. The agent inspects results and iterates while
useful authorized work remains, rather than stopping at the first attempt or
returning feasible next steps for the human to perform. It finishes when the
outcome is achieved, hands off ongoing work through the watcher contract, or
explains the concrete unavailable prerequisite or new authority needed for
further useful progress. This does not widen the requested objective or grant
another invocation.

Work and Space turns carry one fixed note naming where the member acts in the
app: Settings for sign-ins, machines and repositories, the Inbox, the Research
and Runs views, and the branch picker. The same note has the agent report a
failure outside the request, such as an offline machine or a signed-out
provider, as a temporary tooling problem, without looping on it.
**Why:** some steps exist only in the app, and an agent that cannot see them
otherwise guesses or retries.

Every turn settled by ordinary Work (human Work chat and nightly consolidation) writes
`outcome.json` in its exact task stage: `status` is `done`, `partial`, or
`could_not`; `reason` is optional for `done`, and required and non-blank otherwise.
The reason is one line of at most 240 characters. The answer is never parsed for
an outcome. Experiment loops, Auto-research, child Work, and historical Discuss
are outside this contract. New turns clear stale outcomes with the other handoffs.

A missing or invalid outcome gets one same-session correction through the watcher
handoff correction loop, without another invocation, budget, or repeated operational
work. If still invalid or absent, it records `not_stated` without failing the turn.
Recorded-result recovery cannot launch a correction and records `not_stated` when
no valid outcome is available. A Retry treats an `outcome.json` left unchanged from
its predecessor as missing. Only the Work owner sets the outcome; provider event
text never does. Task results and assistant transcript messages carry
`turn_outcome`; user messages and non-Work turns have no outcome. Project transfer
carries it in the transcript only; transfer task records omit it so the record
schema version stays unchanged. The outcome is independent of the graph receipt. Honest partial or couldn't-do-it results are good
results; done must be backed by what the turn ran or read. Unknowns are stated once,
plainly, rather than hedging every sentence.

A Work turn may finish without a Patch; no net graph change spends no revision.
The answer and graph outcome remain independently visible. A stray Patch left by
a Discuss run is retained as a receipt and discarded; a file cannot grant its
author a different mode.

Browser consent is an app-local per-chat preference, on until a member turns it off. The browser
preference API reads and sets it without rewriting transcripts. Admission of every
chat turn, including a watcher wake and a question answer, snapshots it into
`browser_requested`; changing the toggle affects the next turn.
Imported history does not import consent or browser profiles. Chat transcript messages
project the durable browser status of their turn, including unavailable and lost.
Archiving a chat closes its browser and retains its profile after active work ends.
Turning the toggle off deletes the chat's browser profile, with its logins and
cookies, right after the response; an active turn keeps its browser and the profile
is deleted when that turn ends. Turning Browser back on before cleanup cancels
that pending close and deletion; archive and project-deletion cleanup remain in
force. Pending project-deletion cleanup retains its origin even if the same
project is registered again. A session hears its browser state when it starts
with a browser and whenever the state changes, compared with its last committed turn.
Project removal requests deletion for every retained owner. Failed cleanup stays
pending and retries at later turn boundaries. The same cleanup owner drains durable
project-memory deletions after the project deletion commits and at turn boundaries
(see [memory lifecycle](graph-consolidation-and-lessons.md)). The owner key names the stable stage,
space, project, and the SSH-resolved hostname, user and port. Cleanup reaches
the owner's card by its current route and refuses when that route now resolves
elsewhere, so an edited card or repointed SSH alias cannot clean up the old
host through its new target.

### Paper chats

A chat has a `focus`: none, or `paper`. The chat's first turn fixes it through
`RunRequest.focus`, stored in `chat_display.focus`. A later turn that names
no focus keeps the chat's, so the Chats list continues a Paper chat; one that
names another focus is refused with 409. Requests and dispatch scopes from
before focus load with none, so recovery keeps it. A Paper chat is the
[Coach](paper-artifacts-and-result-views.md#coach). Its turns are always Work
and add the [Paper write root](providers-and-containment.md#paper-write-root).

[Paper turns](../../src/rcp/runs/paper_turns.py) run one at a time per project.
A Paper turn launches only while it is the project's oldest queued, running, or
pausing Paper turn. A later one stays queued with "Waiting for another Paper
turn", and the member can cancel it. When the holder settles, whether
completed, interrupted, failed, paused, or recovered, and whether or not it
ever had a worker, the oldest waiting turn launches.
A Paper turn ends only after its provider process tree exits or recovery
settles it.
**Why:** two agents editing the same files at once would each merge against
the other's half-written text.

### Historical Discuss turns

Older releases recorded Discuss turns, which reason and answer with no
repository mutation or active Patch. Stored requests with no mode still decode
as Discuss. A closed Discuss runner settles them and admits no new Discuss chat
turn, except the follow-up that answers a pending question whose origin is
Discuss (see the question rules below). It keeps recorded remote results and
live remote passes, automatic transport and provider-login retries owed across
restart, Pause and Resume, and the legacy private-edit stage proofs.

A human Retry of a settled Discuss chat turn is not a recovery.
`POST /tasks/{id}/retry` refuses it with 409. The web Retry, in the transcript or
the task inspector, puts the turn's message into that chat's composer instead;
attachments and references are not restored. Sending it carries
`supersedes: <old operation id>`. Admission accepts only a settled Discuss turn
of the same chat and records `transport_auto_retry_superseded` on it just
before the new turn is admitted, in its own transaction, so an owed transport or provider-login retry stands down. The old
turn keeps its record and its Discuss label.

## Conversation archive

Archived means quiet. Archive is refused while the conversation owns live work:
a queued, running, or resumable turn, a live Experiment or episode, or an armed
watcher. One store admission check refuses every new turn or wake into an
archived conversation or closed private thread, including watcher and schedule
wakes. Answering a question or approval card there is refused before the answer
is stored. Closing a private thread stops its watchers; reopening does not re-arm
them. Default private threads cannot be archived
(`default_thread_cannot_be_archived`), so each place keeps its original; migration
100 clears their old archive flags. A project's [nightly consolidation](graph-consolidation-and-lessons.md)
chat cannot be archived. The next nightly claim clears an archive flag an older release
left on it. Neither archive nor Restore changes the native session. The shared
[composer](interface-and-visual-design.md#conversation-composer) owns Restore.

## Native chat context

RCP chat history is display data, never an agent's source material or
task authority. Native provider continuation may retain its own context. An
agent the member runs in their authenticated page acts as that member under
[Authority and Proposals](authority-and-proposals.md); a Work message it sends
is new member input, not replayed transcript authority.

**Why:** Page agents use the member's existing session and fixed tool catalog.
A separate actor would duplicate identity without changing where authority comes
from. Protected judgment stays outside the catalog. Voice confirmation defaults
on for Work and episode authorization; terminal commands always require an exact
command/repository confirmation. WebMCP has no RCP confirmation guard. Disabling
voice confirmation accepts misheard speech or injected content starting paid
work. History attributes these actions to the member, not a separate agent.
The [API spec](api-web-and-desktop-projections.md) owns the tool surface.

Task insertion resolves the latest native-session binding of the exact chat in
the same transaction as overlap and stage admission. Client hints and transcript
text cannot select it; resolution never skips an unusable current binding.

Every conversation, worker and episode is an agent with one id, recorded once
in `agents` with its placement: private or shared, single-entry or project.
`agent_sessions` names each chat agent's current native session and the turn
that bound it. The newest session-holding turn owns it; an older turn never
takes it back. A turn that binds a different native session leaves an
`agent_session_replaced` receipt naming what it replaced and why. Each episode
records the agent it runs on: the agent of the episode it continues, else of its
first turn, else the episode itself. The migration backfill applies the same
rule. The session pointer is keyed by agent, project and task kind, so an
Experiment's turns and a member's turns in the same conversation each keep their
own session line. A chat's ordinary node and project turns are one line: the
current session, overlap and paused-turn closure read the newest of either kind,
and a turn resuming a session receives, as labelled history, the exchanges the
chat had in another native session since that session's last turn.

- Active turns block human turns. Active and paused-resumable turns defer wakes
  and queued messages. A human message after a paused turn starts the next turn
  in the same native session, and that later turn closes the paused one: it no
  longer offers Resume or Retry. Wakes additionally defer queued, pausing or
  interrupted current turns; a human may continue after interruption.
- Human model changes keep the session. Provider or machine changes start fresh
  with a recorded reason. The composer offers provider/model/reasoning/fast mode, defaulting
  to the last turn then Settings, but not machine selection.
- A wake continues the chat's current agent: it takes the provider, model,
  reasoning, fast mode and runtime of the chat's latest session, so a human's provider or
  model switch after arming does not strand it. A plain wake's other request
  fields come from the chat's newest non-Experiment turn: an Experiment loop turn
  in the same chat carries episode controls that skip the session binding. An Experiment loop's automatic
  turns follow the same rule: a member's later turn in the loop's own session and
  provider sets the model and effort they run with. Only a recorded machine that
  differs from that session's claims completion once and records a failed
  notification task without provider launch or Retry. Deferred wakes replace one
  visible reason until admitted.
  **Why:** the watcher belongs to the conversation, and the human chose its agent.
- A turn RCP starts from an earlier turn's request (a question answer, wake or
  scheduled turn) takes that chat's settings and none of `MESSAGE_INPUT_FIELDS`:
  the message, its comments, attachments, picks, source and compaction. Copied
  comments would show the member's earlier message in place of the new one.

Every resolution records `chat_session_resolution`. Fresh-session reasons are
`no_session_yet`, `session_history_only`, `session_recovery_abandoned`,
`session_stage_unavailable`, `session_stale`, `session_swept`,
`session_context_unavailable`,
`orchestrator_session_unavailable`, `machine_mismatch`, `login_switch`, or
`consolidation` (every nightly turn starts fresh). Provider switches use
`provider_switch_compacted` or `provider_switch_tail` as described under
[Private agent threads](#private-agent-threads).
Task views project the latest receipt's outcome and reason code for both project
and Space turns; absent receipts project as null. The
[Agent view](interface-and-visual-design.md#agent-view) shows unexpected fresh starts.
`session_limit` keeps the session. Viewer edits use an artifact's saved session
without making it current; composer comments use the current chat session.
**New session** creates a new chat id. Provider, execution machine, stage,
target and scope remain bound; neither another chat nor another graph target can
reuse them.

### Branch this chat

A member can branch an ordinary settled turn of a node chat, project chat, private
project thread or private Space thread, through
`POST /api/projects/{project_id}/chats/{chat_id}/branch` or
`POST /api/agent-threads/{thread_id}/branch` with `{operation_id, request_id}`;
both return the new conversation's transcript. Creation pins `operation_id`, keeps that
turn's graph target and launch profile (provider, model, reasoning, fast mode
and machine), and launches nothing. Until its first turn runs, the branch keeps
that profile: the picker is read-only and a thread pick is refused. A replay of the same
`request_id` returns the same conversation; reusing it for another turn returns
409 `chat_branch_request_reused`. Ineligible creation returns 422
`chat_turn_not_branchable`; an expired session returns 422 `chat_session_expired`;
a turn its session moved past without a cut returns 422 `chat_fork_source_moved`.
One store rule decides eligibility for creation, first-turn admission and the
task view's `can_branch` offer; a provider profile without session forks is
never eligible.
The new conversation is named from the pinned turn's human message, else the
source title, and shows only its origin link, not inherited messages. Private
branches keep their member and place and are never defaults. A thread transcript
or send that names no graph target uses the one the thread records, so a private
branch on a graph branch keeps reading and sending there. A missing source
node on the current target makes the new conversation project-scoped.

The pinned turn must have a usable native session and stage, must not be an
origin-bound artifact edit, imported history or recovery-abandoned, and its
provider must support session forks. A recorded cut point permits branching even after the source
continues. Without a cut, the pinned turn must remain the session's last turn,
including queued and running continuations, ordered by creation time and row id.
Artifact edits and rows naming the session only as a fork source do not advance
it. Session-drop receipts on the pinned row or the newest row naming that session,
and session sweeps, make it unavailable.

First-message admission, launch and the first child-session checkpoint all
recheck the pinned source. Without a cut, advancement refuses
`chat_fork_source_moved`; a lost carried source refuses
`chat_fork_source_unavailable`. Creation and first-message admission report an
expired source as `chat_session_expired`. A provider rejection fails the turn and
retains Retry at the same cut. No failure falls back to a fresh session. Once the
provider names its child session, later turns and retries resume the child.
A fork runs on the source's execution machine with its own stage.

Pre-change pending forks keep their recorded target, even when different from
the source. Already admitted old forks keep their admission-time source turn;
the fork note uses that turn's completion time. They have no cut and therefore
obey the session-last check. Existing forks and retired-field records remain readable. Offline restore detaches pending
fork intent while retaining the origin link; its next message starts fresh.

The first fork turn replaces the inherited master and sends `conversation_fork`
data: source title, pinned completion time, and both recorded targets. Its note
states whether the target is the same, requires reading its current state, and
assigns no source watchers, schedules, questions, plan cards, child episodes or
handoffs to the new conversation. Workspace, code worktree, artifacts, command
client, name and Bulletin identity belong to the new conversation. A Space fork
includes the note as a session-start turn part without graph-target lines. Browser
consent remains the new chat's preference and is restated on the fork turn.

A generic `watcher_wake` is a new logical turn, clears handoffs and uses the wake
prompt node. Experiment and child wakes keep their own policies. Shared master
restoration, deltas and replacement are owned by
[continuation prompts](providers-and-containment.md#continuation-prompts).
The chat master supplies graph target/head, focus, every project repository with
the turn's writable set, selected packages and non-secret compute metadata. It
keeps separate Discuss and Work contracts for historical turns and grants only
the mode named on each turn. Resumes include the unchanged human message,
logical turn id, artifact directory and changed values. Baselines commit only
after mechanical success and bind provider, execution machine, session,
project, target, conversation and focus. A legacy master without a durable
record is reusable only when its bytes match its filename digest.

Every turn carries all project machines as compute (see
[project machines](providers-and-containment.md#project-machines-are-every-agents-compute)).
Added/updated machines send bounded access metadata; removals send names. They
change no execution or graph scope. Branch composers work during and after an episode with independent human
authorization, sessions and budgets. Older chat records resolve their target from
durable task/session bindings. Branch chats and their recovery preserve that
target. A human may start a separate Experiment episode on the branch without an
Auto-research child route.

## Conversation worktrees

Before a conversation has a Work turn, its composer may select **Work in a
worktree**, choosing one writable repository on the execution machine when more
than one qualifies. The first ticked Work turn binds that repository; every later
turn of the chat writes only it, while still reading every project repository. RCP persists an immutable binding before creation:
project/chat/focus, repository alias, machine id, canonical shared
and worktree paths, Git common metadata directory, real worktree and starting
branch names, and starting commit.
The new branch starts at the shared checkout's captured commit; uncommitted
shared edits are excluded. Detached starting HEAD is refused. A deterministic
sibling path and branch derive from the chat id. Episodes use the same worktree
binding path with an episode owner. A path alone never establishes a binding.

Every later turn uses the bound repository pointer. A historical Discuss turn
still has no repository write authority. Native continuation, Pause, Resume,
Retry, and server restart retain this binding; missing or moved worktrees fail
before launch without falling back to the shared checkout. A partially created
binding can prove and finish its exact Git registration; an unregistered orphan
branch requires explicit human repair. Worktree selection cannot change after
any Work turn.

**Integrate** starts an ordinary Work turn with an RCP-authored instruction and
the execution account's own Git/GitHub credentials. The backend offers **Open a
pull request**, **Merge into <starting branch>**, and **Merge into <default
branch>**, hiding the duplicate branch. Default-branch identity comes from
`origin/HEAD`; an unavailable default is explicit, never guessed as `main`.
All integrations refuse dirty worktrees and show the tracked/untracked changes.
Local merges also preflight a clean shared checkout and an existing local target
branch. Pull requests keep worktree-only repository scope and do not require a
clean destination. A local filesystem origin is pushed without invoking GitHub.
The provider rechecks the preflight facts immediately before acting. If the
target is checked out in the shared checkout, merge there; otherwise the provider
may switch to the target inside the worktree and must restore the worktree
branch afterwards, including after aborting its own failed merge. A saved
integration Resume/Retry may find only that operation's exact admitted target
checked out in the worktree; it reruns the same clean-checkout and target-existence
preflight before admission and provider launch. Ordinary turns still require the
bound branch. Chat Integrate leaves Git writes to the provider. RCP never commits
shared-checkout changes, resets, stashes, or force-pushes. Episode Merge has the
bounded automatic path described below. Task completion is not an integration receipt.

**Remove worktree** is explicit, refuses an active/paused turn or dirty worktree,
and serializes with fresh, Resume, Retry, and graph-repair task admission for that
chat. It shows commits ahead of the current starting branch and an explicit `origin`
branch lookup (unknown with a reason if unavailable),
and removes only the checkout. The branch and unmerged commits remain. Binding
removal has a durable intent and terminal tombstone; later turns in that chat
fail clearly and require a new chat. Failed turns retain the worktree. Project
record removal likewise never deletes repository worktrees.

## Conversation scratch and human input

A conversation retains one scratch stage because native resume needs its cwd.
So a saved stage outside the current data directory, after the directory moved
or was copied, cannot resume: that turn fails and records
`continuation_context_unavailable`, and Retry or the next message starts a
fresh session with that recorded reason.
Each logical turn owns `turns/<turn-id>/artifacts`. Every file left there
is a deliverable card, so each turn's envelope names that directory beside the
workspace's `scratch` directory, where logs and intermediate files go. New turns clear a stale
`patch.json` fail-closed and restage `watchers/` from the agent's live watchers. Committed native context retains its
stage and master even while idle.

Human chat turns and human Experiment invocations may `ask`; the question
card receives answers while the composer remains steering. Viewer edits,
consolidation, workers and child Work/Experiments cannot ask.
[The command protocol](providers-and-containment.md#one-graph-output-channel)
owns idempotency, allowed verbs and acknowledgement. Answers never change authority.

Private-thread questions belong only to the thread's member. Their Needs you
push targets that member; list, answer and dismiss refuse other members. Creation
and settlement emit no project-wide digest event for a private-thread question. An
`ask` action creates a single-use approval card in its thread, project or
Space. A Proposal a project thread's own turn raised needs no ask: its card is
derived. The
[authority spec](authority-and-proposals.md#private-thread-approval-cards) owns
both kinds, the pinned action and tap admission. A derived Proposal card has no
answer to deliver; the agent reads the Proposal's status from graph state. Ordinary answer and dismiss refuse card questions; card settlement
uses the existing answer-delivery path below.

Each bounded ask call retains a random `call_id` across transport rounds.
Pending replies carry `attempt` and `max_attempts` (3); parked replies count no
attempt. Clients without an id omit the count. A thread-safe process-local
record retains the last 32 calls per question; restart resets this advice.
Repeat the exact call while blocked, or check later while doing independent
work. After three unanswered attempts, end the turn and leave the card open.
Once maintenance closes the process's work admission, a waiting ask replies
`parked` instead: maintenance locks the human out, so the turn ends and the
answer after reopening resumes the conversation.
Prefer one blocking shell wait; unfinished-command polling uses roughly
five-minute waits.

An answer is received only after client acknowledgement and successful settlement
on its original session and authority binding. Before creating a follow-up, RCP
may steer it into a compatible running chat turn when no ask call is waiting or
has just returned that answer. The steer carries the answer's question snapshot
entry, as a fresh launch would show it: the question id and answer, and for a
card its action and result, so the running turn learns which card settled and
which episode a Start created. Only an acknowledged steer becomes its transcript
projection, which shows the answer text. Acknowledgement precedes projection, so reconciliation repairs a
failed write without delivering again. Refused/unknown steering leaves ordinary
follow-up eligible and shows no false refusal for the answer.

Settlement and startup admit at most one unreceived-answer follow-up, atomically
claimed with task insertion. It keeps the asking turn's mode, native session,
provider, execution machine, stage and target. Both live launch and recorded
settlement verify the complete origin. Provider switches and clean handoffs
cannot receive it; occupied/paused bindings defer, unusable bindings stay visible.
A question whose origin is Discuss is answered by a Discuss follow-up, the one
new Discuss chat turn RCP admits; it has no Patch/write scope. Work runs with the
scope its launch builds.
The [machine identity compatibility repair](projects-spaces-and-operations.md#machine-identity-upgrade)
canonicalizes a saved local-null question origin only from its matching asking
task during storage upgrade. Session and stage admission keep their exact
comparison; missing or mismatched provenance never gains a runtime fallback.

Answers project once through StateWorkspace using question id and revision.
Chat follow-up ids derive from that pair; Experiment answers name only a claimed
follow-up. Chat projection first reserves the asking prompt at its creation time
so answers cannot precede it; Experiment transcripts contain no turn prompts.
Stable ids and a projected-revision marker repair partial publication without
republishing. Successful projection does not retire deferred admission. Routes
and settlement reconcile their project; startup sweeps all. Question/receipt
queries do not depend on the receipt display cap or displayed history.

The ordinary composer addresses the watched attempt while it can receive input.
The backend supplies capability, button label and disabled reason from its actual
runtime. No hint line or separate steering control is shown. Episode workers use
orchestrator mail instead. Steers persist as human messages with delivered,
refused, unknown or queued receipts. A human steer is never turned away: one the
live turn cannot take, because the process ended, its turn or attempt moved on, or an earlier
message still waits, becomes a waiting [sent message](#sent-messages) under the
steer's message id. That receipt is `queued` and names the queue row and the task it may
start as; the transcript omits the steer. A new-turn send that meets a running turn, such as
one a watcher just started, waits the same way under its request key. Every window shows a
waiting sent message where it was sent until the turn it starts or joins shows it. A
watcher turn's prompt keeps its watcher trigger and carries no
earlier comment send. Only a chat that cannot take a turn at all keeps the refusal. A steer's bubble appears at Enter in its final form
and place; a turn's reply always sorts after the steers sent into it, so no bubble
moves when the receipt or reply lands. Only a receipt with a reason (refused or
unknown) shows under the bubble. Reload never infers acknowledgement from reply text
or resends input. [Provider steering](providers-and-containment.md#live-human-steering)
owns transport races and placement.

[Dictation](api-web-and-desktop-projections.md#dictation) produces editable text,
never sends automatically. Send finishes dictation, then sends once with the
captured target/settings; a changed target or setting keeps the draft instead.
RCP stores no audio. SpeechAnalyzer is local; the older Apple recognizer or a
chosen network service may send audio externally. Audio attachments are refused.

One nonblank chat message atomically claims bounded
temporary attachments. They stage immutably on the execution host and recovery
reuses the exact batch;
partial transfer fails rather than dropping files. The claimed batch expires
`RUN_STAGE_RETENTION_DAYS` after send; from then on its task offers no Retry or
Resume and both endpoints refuse, since recovery without the exact batch would
change the turn. Chat retains display metadata and expiry, never
bytes/hashes/paths. Attachments are untrusted context, not sole durable Evidence
provenance.

Project references may name stored artifacts/reports, graph nodes on their source
target, or the Paper: the whole tree or one file, each file its own
attachment within the attachment count and size limits. Drag, pasted reference links and the
project picker create read-only copies through each source owner at admission.
Missing sources reject the turn; later edits/deletion cannot change staged bytes.
They share attachment caps and add no target authority. An attached saved
artifact is also the agent's to change: every attempt's turn start writes the
attached version to its tracked file, a write root for that turn, and refuses the
turn when it cannot. A changed file publishes as the artifact's next version at
turn end, so Undo restores it; when a newer version arrived meanwhile, the change
becomes a separate artifact instead. Only a change settles an outcome; an
untouched one stays as it was. Prompts list editable artifacts
separately from read-only references and uploads. Ordinary node/project
chat turns admit them; steering and other run kinds refuse them,
and question or watcher follow-ups clear them.

Answer-text selections offer a floating Comment action without disturbing Copy.
Overshoots clamp to answer text. The comment editor stays within the keyboard-adjusted
viewport at every width.

In project chats and agent threads, Space threads included, a comment on a
reply saves a [shared thread](paper-artifacts-and-result-views.md#shared-comments)
on that reply turn. A pin at its quote opens the thread as a popover, and a count
in the chat header lists the chat's open threads. Saved threads dock at the
composer, which sends them as message text after the typed text. Acceptance
clears the dock; refusal keeps it. A Space thread's comments are its owner's
alone.

## Common episode parent

Auto-research and Experiment-loop are modes of one persisted episode parent.
The parent owns identity, human authorizer, graph target, lifecycle, durable
ending, native-session binding, operational ceiling, Stop state, report state,
and restart reconciliation. Mode adapters own their distinct admission,
authority, watcher/child settlement, and compact wrap-up facts.

### Episode isolation

Run captures separate code and graph isolation choices. Auto-research locks graph
isolation on and defaults eligible code isolation on; Experiment defaults both
off. Explicit ineligible code isolation is refused. Choices become immutable
at first launch.

Graph-isolated Experiment Run creates a branch from an immutable main head and
starts fresh. Otherwise it keeps its target; an Experiment on an existing branch
keeps that branch's isolation owner. Pending main observations stay on main.
Branch Work gains no Decision exception.

The first isolating episode records `EpisodeIsolation` before launch: owner,
optional graph branch, and worktree repository alias, machine id, shared and
worktree paths, Git common directory, branch, starting branch/commit. Operation
state is separate. Children, Add N turns and human Experiments on its branch use
`isolation_owner_episode_id`, never a second binding, and must match its machine.
Truth membership is unchanged.

Code isolation requires one writable repository on the run machine, named by the
launch, and Git 2.34+ on the execution host. A grant covering the shared checkout makes it ineligible.
An explicit worktree choice that fails admission is refused with its
`episode_isolation_*` code and a readable reason; the Git one names the found
and needed versions. It never falls back to a run without the worktree. Every launch
rechecks grants and binding; Work/orchestration write the worktree, not the shared
checkout. Resume, Retry and restart retain it; missing/moved worktrees fail.

Human Merge reserves the isolation owner across all admissions until landing,
verification and cleanup finish. Live turns must settle. The
[compute gate](machines-and-compute.md#episode-merge-and-removal-gate) owns job checks and
confirmation. Scheduler work without helper rows is represented by active or
degraded external watchers, or stopped watchers without completion; graph
conditions do not block removal. Confirmed jobs reach the merge agent. Unfinished
jobs leave `worktree_kept` with worktree, code branch and graph branch intact for
a later Merge; confirmed standalone removal may remove the worktree.

Episode Merge may commit leftovers respecting Gitignore, but refuses interrupted
Git operations, unmerged entries and dirty submodules. With no code conflict
and nothing for the agent to answer, RCP lands code locally and commits one graph
transition without a provider turn; otherwise one merge agent lands code and
answers the graph plan before RCP builds and commits the graph change.
[Episode merge](auto-research-and-branch-merge.md#episode-code-merge-and-cleanup)
owns landing and cleanup.

Every episode turn uses the parent's recorded human authorizer. A requesting
member owns an idempotent recovery receipt but cannot replace that authorizer.
Missing authorization refuses recovery and requires fresh human Run.

The validated session binding pins provider, session, execution machine,
reusable stage, project, graph target and actor conversation. Human Run creates
all three fresh: episode, session and conversation; a chat id with turns is
refused. Wakes retain
the recorded conversation. Provider switch activates only after mechanical
success and is offered only where a clean-session path exists: not child Work
or stopping episodes. Orchestrator wakes may switch and retain their paid
delivery. Its children without an explicit pick still use Settings' node_chat
profile. Switch requires a changed binding, including machine when movable;
plain Retry remains separate.

Only operational turns spend the ceiling. Validation, same-invocation repair,
exact Resume/Retry and hidden reports spend no extra unit.

An Experiment separates turn order from spend. Every admitted turn, charged or
free, takes the next turn number (`control_invocation`) and a ledger row, so
continuity, recovery and parent fences keep one sequence. `invocations_used`
counts charged turns only, against the pinned ceiling. Admission records the
choice as the run request's server-owned `charge_turn`: a Run, orchestrator
start or watcher wake is charged; a mail, Bulletin mention or question-answer
wake is free. A missing value means charged, so older history reads unchanged,
and a recovery keeps its parent's value. A spent episode refuses free wakes too:
only a human adds turns.

### Episode archive

Project members may archive/unarchive any episode, including live or reporting
ones. The shared choice records actor/time separately from the authorizer and
changes presentation only. Work, watchers, reports, budgets and graph history
continue; lifecycle changes do not undo it. Children archive independently and
new episodes start unarchived. Restart, backup and transfer retain the choice.

`POST /api/projects/{project_id}/episodes/{episode_id}/archive` accepts exactly
`{"archived": true}` or `{"archived": false}`. Membership and write admission are
checked atomically with the mutation. Projections supply `archived` and
`can_archive`; lists expose **Show archived**.

An archived run never needs you. Its card still shows where it was, but it
leaves the Inbox, the open-cards count, and needs-action notifications. A card
that needs you offers Archive beside its controls, so a paused run can be
cleared without resuming it.

## Experiment readiness and budget

Experiment starts are per exact graph target; loops elsewhere are informational.
Admission requires decided `governed_by` Decisions with selected options and no
pending Proposals, no open `blocked_by` Blocker, a nonterminal Experiment, and no
live parent, unresolved automatic invocation or deliverable watcher on this
target. A parent that armed no watcher and took no exit still blocks Run;
**Stop** releases it even when the loop looks inactive.

Readiness separates graph and operational reasons and adds
`isolated_start_reasons` for a prospective branch. Run waits while other-target
loops load; failed/partial reads report unknown overlap but leave Run available.
Every Experiment-node chat/wake receives this target's loop status, authorizer,
Stop attribution, other-target loops and refreshed watcher-state file. Agents
able to ask should clarify interference with other branches; children pause
conflicting work and tell their orchestrator. Branch
turns also receive read-only main graph and shared-checkout/Git pointers.

A completed, abandoned or superseded Experiment cannot start fresh until an
admitted graph change reopens it. This does not revoke an existing episode turn.
The control says **Start episode**, then **Start new episode** once history exists.
Run defaults to the node's `invocation_ceiling`; a human override pins only the
episode without changing graph state. A terminal episode with no live turn may
**Add N turns**, creating a continuation on the same node, target and session via
`continues_episode_id`. Jobs the source left running do not block it: the
continuation keeps the chat that owns their watchers, so their finish wakes it. Only
a start in another chat waits for them. The session it resumes is the source's own committed
binding or, while the source never committed one, the binding the source was
created to resume, following `continues_episode_id` back
(`experiment_resumable_binding`). A continuation whose first turn failed before
its handoff ran in that session, so it stays continuable. A chain with no committed
member is refused instead of starting a fresh session. The inspector starts
against the node's limit; history keeps pinned usage while **Next episode limit** shows the current node value.
An episode that paused for its human (`human_pause`) instead offers
**Resume · N turns**, on its Runs card on any graph target and in the node's
drawer: the same continuation, with the turns it left unused.
The node's drawer reads the same run presentation as Runs: it badges the run's
state label and offers every control that presentation offers, such as Retry,
Switch provider, Resume, Add N turns and Stop, through the same handlers.

An open Blocker refuses a continuation like any other start, with the code
`continuation_blocked` and the open Blocker ids. A member may override it
explicitly: the card's **Resume anyway** or **Add N turns anyway**, shown on hover
with the open Blockers, or the Work chat's `--override-blockers`. The worker is
often the one that must fix what its own Blocker describes, and without an override
it could never run. The request names the Blocker ids the member saw
(`override_blocker_ids`); the backend overrides only those and refuses when any
other Blocker is open. A missing Blocker, a governing-Decision gate, an
operational gate or a saved stage out of reach is never overridden, and those
refusals come first: `continuation_blocked` means open Blockers are the only
refusal left. The same decision (`blocker_override_offer`) publishes the offer on
the run's `continue` action as `override_blockers` (id and title), and the
Experiment control's `ready_with_override`; every surface that offers a continue
names those Blockers as node links beside **Resume anyway** and sends their ids. Answering a question with turns continues
without an override, so an open Blocker refuses it. The continuation's root request records the overridden ids
(`control_overridden_blocker_ids`), and the episode's own watcher wakes skip
exactly those for its whole life. A newly linked or different open Blocker still
stops it. Other episodes and fresh starts are unaffected. Its first continued turn
names the overridden Blockers and asks it to fix them first. Readiness publishes
`blocker_ids` and `ready_with_override`, whether an override would make it
ready. `isolated_start_reasons` ignores the override: a fresh start honors every
Blocker.

Fresh human Run may pick provider/model/reasoning, defaulting to node_chat;
machine stays with that profile. Continuations keep the source binding. Children
use the orchestrator's explicit pick, otherwise Settings. Starts and
reauthorization do not gate on compute readiness;
[machines and compute](machines-and-compute.md#readiness-and-setup) owns probes and
cancellation.

Run creates no ExperimentAttempt: attempts are semantic bookkeeping, not budget
or admission. Nonblank initial goals remain exact; blank input gets a fallback.
Only the newest unresolved task in the newest same-target episode may Resume or
Retry operationally. Patch-only repair may reflect completed work, never repeat
effects or reopen an old episode.

### Work-started episodes

A member's ordinary Work chat, including its wakes, may raise episode plan cards,
message and extend the project's episodes, and stop the episodes it started or its
own Experiment, as the member's own Runs controls would. The turn's authorizer authorizes each act.
Experiment turns, Auto-research child Work, consolidation and artifact edits do
not get the `episode` verb, and an orchestrator that names a member-only action
is refused with `episode_action_not_granted`.

**Plan files.** A member's Work turn proposes and edits
[plan cards](authority-and-proposals.md#episode-plan-cards) as files in `plans/`
of its run workspace. At turn start RCP writes every open or parked plan card of
the chat there as `<card id>.json`, from the card as it stands, and keeps that
view as the turn's baseline. The file holds `kind`, `node`, `goal`,
`invocation_limit`, and optional `provider`, `model`, `reasoning`, and the
Auto-research `code_worktree`, `worktree_repository` and `branch_name`. Episodes never
run in Fast mode, so a plan carries no Fast choice and its picker shows none. `state`
(`waiting` or `parked`) and `version` (the card's hash) are RCP's. When the turn
ends, a new file asks for a new card and a changed file revises its card, only
while the card still carries the staged `version`; a member's edit during the
turn wins and the turn gets a warning event. Within one turn the last edit of a
card wins. A new file for a node, or for Auto-research, whose card is already
staged, and an edit that changes a card's kind or node, are corrections: the agent
edits the staged file instead. A chat holds at most `OPEN_PLAN_CARDS_MAX` (32) open
plan cards, half the folder's read bound; a new file past that is a correction.
Deleting a file changes nothing. An
invalid file, a node whose run is live, or a turn without the grants becomes a
correction the agent fixes in the same turn, like a watcher file. A chat's
`episode --kick-off-experiment` answers `plan_files_replace_kickoff`; there is no
Auto-research kickoff command. The Work
prompt asks the agent to raise a card once the discussion settles on a study and
to edit an open card's file when the talk changes its plan.

**Experiment start.** An `experiment` plan raises its card on the chat's own
graph target when the turn's Patch lands, so the agent writes and fixes the node
in the same turn. The goal is the handoff, the experiment agent's first message.
The limit defaults to the node's. Provider, model and effort are the agent's
pick from the ready profiles, otherwise Settings; the human may change all three
on the card. Readiness is checked at Start. The Experiment's ending reaches the
chat through the episode mailbox, so the agent arms no watcher for it.

**Choosing the route.** The Work prompt sends work that answers a research
question and needs more than one shot (iteration, debugging, hours of compute,
or results that could change project beliefs) to an Experiment. Infrastructure
and tooling of any size, and short one-shot checks, stay in the chat with a
launch and a watch. This is guidance; nothing caps a direct launch.

**Auto-research start.** An `auto_research` plan names no node and needs an
`invocation_limit`. The card appears after the Work turn succeeds; only the
human's Start creates the episode on its own branch from main. A plan from a
branch chat is a correction. The human may edit the starting
instruction, budget, branch name, code worktree and repository, and orchestrator
provider, model and effort. Readiness is checked at Start, with correction and
settlement rules owned by the [plan card spec](authority-and-proposals.md#episode-plan-cards).
Open-ended exploration and questions pursued across several dependent Experiments
route to Auto-research; a single designed study routes to Experiment.

Both plan kinds persist receipts on the turn. Resume or Retry recovers the same
card. The card request determines the episode id. The tapping member
authorizes the start, and the episode's root names the raising turn, so Runs
shows **Started from** that chat, for each continuation too.

**Controls.** Add turns and message reach any episode of the project, as the
member's Runs card would. Stop, pause, resume and retry reach only the chat's own
Experiment, whose conversation it is, and an episode the chat started; answers
reach only the latter. Started means its root names a turn of this chat as **Started from**,
directly or through the episode it continues. Any other episode, whether another
chat's, a human start's or an Auto-research child's, is refused there with
`episode_not_started_here`; the member uses Runs for those. Each control reaches the function behind the member's
button, under the same admission, and keeps that route's refusal codes. Stop,
pause, resume, retry, message and add turns act on the chain's current episode, because
the agent usually knows only the id it started; a replayed add turns returns the
continuation its request id already made.

**A chat restarts its own Experiment.** However it stopped, the agent gets it going
again in the same session with nothing for the member to press:

| The Experiment | Command |
| --- | --- |
| Ended with unused turns, `human_pause` included | `--resume` |
| Ended: out of turns, failed, stopped or completed | `--add-turns` |
| Closed node (completed, abandoned, superseded) | reopen it in this turn's Patch, with either of the above |
| Live with a failed turn | `--retry` |
| Live with a paused turn | `--resume` |
| Live and idle | `--message`; or `--stop`, then `--add-turns` |

The chat's running turn holds that session, so a restart launched at once would be
refused by its own caller, and so would one from every later wake. Each of these is
therefore recorded and starts when the turn has succeeded and its Patch has landed;
the command answers `scheduled`. Mail to the chat's own idle Experiment wakes it at
the same point. Continuing any Experiment follows this rule, whichever chat asks, so
a design change and the restart fit one turn.

- Admission is judged at once against the graph before the turn's Patch, except a
  closed status, which only that Patch can reopen: the answer names the node in
  `patch_must_reopen`, and the start judges it.
- The start goes through ordinary admission, so two tasks never share a session. If
  another task took the session first, the restart waits and tries again every
  `EPISODE_RESTART_RETRY_SECONDS`. Any other refusal is recorded on the turn.
- Several restarts of one episode in a turn count as the last one. A settled receipt
  per request keeps it from repeating, and startup finishes those left pending.
- An Experiment the member stopped restarts once they ask for more work on it. The
  prompt says so; nothing in code refuses it.
- An episode that never committed a session has none to continue, so it needs a new
  plan card and the member's Start.

- `episode --stop <id>` is the graceful **Stop**, recorded with initiator
  `agent:<operation-id>`. It acts at once rather than after the turn: it changes
  no graph, and a fence that waited for the turn's Patch would let the episode
  spend more turns meanwhile.
- `episode --pause <id>`, `episode --resume <id>` and `episode --retry <id>`
  pause, resume or retry the episode's current turn, only when its Runs card
  offers that control (`task_control`); otherwise they are refused with
  `episode_not_pausable`, `episode_not_resumable` or `episode_not_retryable`. A
  resumed turn continues in its saved session; a retried turn reruns its stored
  request, as the member's **Retry** does.
- `episode --resume <id>` on an ended Experiment continues it with its unused turns.
  One that waited for its human resumes when the member says what it waited for is
  done or asks to resume it. The command checks the continuation's admission at
  once, judging the graph as it stands before this turn's Patch, and exits non-zero
  with the reason when it would be refused: `continuation_blocked`, naming
  `--override-blockers`, when only open Blockers refuse it, and
  `episode_not_resumable` for any other admission refusal. An episode that is
  already continued or out of unused turns is refused before admission, without a
  code. A Decision or Blocker gate this turn resolves must land in an earlier turn,
  since this turn's Patch lands only at its end. `--override-blockers`
  is the member's explicit override, so only a turn carrying the member's own
  words may pass it (`member_turn`); a watcher, mail or Bulletin wake is refused
  with `override_needs_member_turn`, and its refusals never name the flag. The
  command's check captures the Blocker ids it covers, the receipt keeps them, and
  settlement refuses if any other Blocker is open by then. A later failure is
  recorded on the turn and **Resume** stays offered. A paused Experiment tells its human to reply in its
  chat once the pause is resolved, and an Experiment-node chat's loop status
  carries the episode's ending.
- `episode --add-turns <id> --invocation-limit <n> [--body-file <note>]
  [--override-blockers]` is **Add N turns** on an ended episode of either mode, its
  admission check and override under the same rules as resume. An Experiment starts
  when the turn ends; an orchestrator, whose session is its own, starts at once. The continuation keeps the
  branch, code worktree and session, so it is how the chat restarts an episode on
  the same branch. The optional note reaches the continued agent first: an
  Experiment reads it in its first continued turn, and an orchestrator receives it
  as the member's mail.
- `episode --message <id> --body-file <file> [--no-wake]` mails a running episode.
  An idle episode with turns left wakes once to read it, spending one turn (an
  Experiment's mail wake is free); a busy
  one reads it at its next turn; `--no-wake` always waits for the next turn. The
  result's `read_at` is `now` when it woke, `next_turn`, `after_resume` when the
  Experiment paused for its human (`ending="human_pause"`), `after_added_turns` when
  it cannot run another invocation, or `delivered` once the mail was claimed. The
  shared [experiment_mail_wait](../../src/rcp/runs/experiment_loop.py) decides the two
  waits, for Work, the orchestrator, and the queue strip alike. An older form that continued an ended
  orchestrator with `--invocation-limit` is still accepted but no longer offered.

Each direct child episode in the chat's read context carries the Runs
projection's `health` and `recommendation`, from the same `serialize_episode`
Runs shows, and its current `turn`: `running`, `paused` or `failed`, read from
the Runs control on offer. A field named after the control read as the
episode's state, so an agent tried to resume a running worker. The chat picks
the control from `turn`, not from `status`: a `running` episode whose turn failed
shows `turn` `failed` and is retried, not paused. It messages any episode, stops
one that has not ended, pauses a running turn, resumes a paused one, retries a
failed one, and adds turns to an ended one. A correction names
what changed and which node to re-read. A correction that cannot wait for the
next turn stops the episode and adds turns with a note. The Bulletin is broadcast,
not a steering channel. The receiving agent treats mail from the member or from
the agent that started it as direction with the weight of its handoff, the newest
winning, and re-reads its loop control, Experiment and neighbors on every resume,
continuation or mail.

**Parent/child mailbox.** A direct child sends its questions, pauses and endings
to the chat that started the chain. Continuations retain the first episode's
starting chat. Auto-research children report only to their orchestrator; the
orchestrator's own questions and ending reach its starting chat. Question and
ending records insert their mail in the same transaction as the source event.
A turn of a still-open child that fails for good, by the same rule a handoff
settles on, sends one `failure` item keyed by that turn: the episode status,
the turn id and its error. The run stays open for the parent to have it retried
or stopped; a later successful Retry or Resume sends nothing more. Finality is
decided once, when the turn settles. A sign-in failure that a sign-in release would
still retry sends no failure item.
The parent chat's transcript also shows each pause, ending and `failure` item,
delivered or not, as an `episode` line at its creation time that names the run by
its Runs title and links to it.
A pause or ending is RCP's run state, not a verdict on the science. On each one
the parent checks the child's Experiment: if its goal is not done and going on
needs no design decision, it resumes the child or adds turns; if it needs one, it
asks the human that decision first, then resumes.

**Why:** runs stop for operational reasons, such as an exhausted turn ceiling or
a question wait. A parent that read every stop as finished work left unfinished
runs waiting on the member.
A parent adds no restriction the human did not give when it answers or notes a
run: what the run's Experiment and budget cover is allowed.

**Why:** a parent's own caution, sent in the member's name, read to the run as the
member's ban, and the run filed a Blocker that stopped it.
The mailbox reuses the Auto-research mail table, addressed to an orchestrator
actor, a chat or an Experiment chain, so it keeps one id space and claim rule.
Project transfer refuses while any mail is undelivered and imports it delivered.

The parent decides by default and first looks the question up in the graph's
Decisions and beliefs, the approved plan, memory, the handoff and the chat; a
recorded answer is used and cited, not escalated. `escalation_reasons()` in
`runs/work_episode_controls.py` owns the shared Work and orchestrator rule:
escalate when the decision exceeds approved turns, compute or money; contradicts
an existing protected belief, a recorded Decision, or the approved goal,
hypothesis or success measure (choosing among options they allow is not); is
irreversible or leaves the project; or depends on a human preference absent from
the chat, handoff, memory and graph. Its answer is its own decision, never
presented as the human's. Protected changes still require a Proposal.

An idle parent receives one ordinary Work wake for a bounded mail batch. Storage
atomically selects the latest settled usable chat session and stage, inserts the
wake and claims the items. A parent whose turn is running gets its next mail batch
as live input into that turn, the way Experiment mail steers: RCP claims the batch
for the running turn, then sends it naming each item's kind, reference and
episode. A refused or unsupported steer returns the batch, and the chat claims it
during its next turn's staging. Wakes use a deterministic operation id, a cooldown
and a per-chain cap equal to the chain root's invocation ceiling, which a pending
parent-held question skips so it is reviewed before its hold ends. A pause, an
ending or a failure skips the cap too: a parent that never hears a run stopped
leaves it waiting on the member. An ordinary turn's mailbox line names each
stopped run. A batch holding a
question, a pause, an ending or a failure skips the cooldown. An item never wakes the chat
when its question is not pending with the parent, when a wake-caused turn
wrote it (except a pending parent-held question), or when any turn of the
recipient chat sent it, such as an ending whose sender is the parent turn that
sent `episode --stop`. Such items, and
items held back by the cap, wait for the chat's next ordinary turn; wake
selection reads pending items in keyset pages, so they never hide a newer
wake-eligible item.

Every committed mail item asks for its chat's reconciliation once its write
commits, so a child's question, pause or ending wakes the idle parent at once.
Task settlement reconciles only the settled turn's chat. Startup preserves
admitted wakes proven not started, launches them, and visits every chat with
pending mail, longest-waiting first. A cooldown refusal arms one later pass for
that chat when the cooldown ends, measured from its last wake, and a busy chat
that took no steer claims its mail at its next settlement. The chain cap
and any other refusal or launch failure stay on the held-back items as a
structured code, and the parent's child status lists it as `undelivered_mail`
(code and item count) while the items wait.

Mail to an Experiment belongs to its chain. A message accepted during an
episode's final invocation reaches the first invocation of its human-authorized
continuation; a Stop-fenced episode claims no new mail. Mail that waits on a busy
Experiment wakes it when that turn settles, and startup visits every live
Experiment holding mail, so waiting mail never depends on its one send attempt. A
member's own turn in a live Experiment's chat claims that Experiment's waiting
mail when the chat has none of its own.

A child started from a chat is told that `ask` reaches that chat first, and
that the chat answers or asks the human; the rule renders only when the
episode was started from a chat, and names `ask` only when the turn holds it.
The parent's usage says a child asks with its own `ask`. A refused verb names
the verbs the turn holds (`verb_not_granted`, `allowed_verbs`).
Mail remains in durable storage; a recovery attempt stages the items its lineage
claimed in `episode-mail.json`, and the prompt points to it with item and
question counts. The read context of every chat that started episodes lists
each child chain's state, ending and open questions.
A wake that fails or is interrupted gives its claimed mail back, at settlement and at
startup, so the next turn or wake delivers it; delivery is at least once.

A child question has one row and one holder. Creation that writes parent mail
sets `held_by=parent` while the parent chat can take a turn; every member surface
hides it. A closed or archived parent cannot answer, so its child's question and
all other questions begin with the human. Migration 101 leaves old rows human-held and retires pending legacy
relay copies as withdrawn history. The chain root's starting chat is the parent,
including when that chat is a branch thread. Parent read context includes the
choices, multiple selection, details, holder, Send back status and shown wording.

`episode --answer <question_id> --answer-file <file> [--choice <choice>]` resolves
only a parent-held question from a child started here. `episode --escalate
<question_id> [--question <text>] [--details-file <file>]` hands that row to the
human, optionally writing display wording once. Choices and original wording
never change. A late parent answer receives `question_with_human`; a human answer
while the parent holds it receives `question_with_agent`. Resolutions retain
first-answer arbitration and parent provenance. Approval and plan cards require
the human. Continuation checks count every unresolved question, regardless of
holder; the parent cannot allocate continuation turns.

**Send back** means the parent must decide. It requires a child question held by
the human, an open unarchived parent chat and no required continuation turns.
It hides the card, sends fresh question mail from the asking turn and permanently refuses further
parent escalation with `question_sent_back`. Display wording survives Send back.
A member uses Send back once per question. A turn that claimed the question's
mail holds it until that turn settles: a starting turn takes minutes, so a fixed
bound would return the card mid-thought. When that turn succeeds without answering,
the card returns to the human at once as handed over by the parent. A hold no turn
has claimed lasts at most `PARENT_QUESTION_HOLD_SECONDS` (60), then RCP hands it to
the human as not reviewed by the agent; a claiming turn that fails or stops gives
its mail back and falls under this bound. Closed or unavailable parents, and parents
whose provider takes no live input, still wait for this bound. Reconciliation runs after creation, Send back,
continuation and at startup, and arms the earliest durable deadline. Restored
expired holds hand over before continuation returns. Each holder transition is
a compare-and-set against pending, non-withdrawn state and the previous holder.

A member's answer to a child question also sends the parent chat one `answer`
item from that member, keyed by the answer revision, with the question, answer and
chosen choices. It never wakes the chat: a running turn receives it as live input,
otherwise the next turn claims it.

Every answer delivery reports `answered_by` and, when reworded,
`answered_question`. Parent answers send no member notification; their transcript
projection is attributed to the agent with trigger `agent`, a chat-record value
that no run request carries. Session, stage and target bindings remain
those of the original question.

`episode --message <id> --body-file <file>` also accepts a running Experiment
chain. An idle Experiment wakes once for new mail or a Bulletin mention through
the watcher wake path as a free turn, with phase `mail_wake` or `mention_wake`,
unless the sender passed `--no-wake`. Mail written by a turn that a mail or
mention woke never wakes it, and wakes share the chat wake cooldown; mention
wakes also keep the Bulletin cooldown. Those two rules, not the ceiling, bound
free wakes. The invocation claims the mail in
the episode's saved session and stage under the Stop fence. Mail that would wake
an episode whose invocation is running steers into that invocation instead, the
way a member steers a running chat turn: RCP claims the next mail batch for the
running attempt, so the chat shows it on that turn, then sends it as live input
naming each sender, and reports `read_at` `delivered`. A refused or unsupported
steer returns the batch to the next invocation. An unknown outcome keeps the
claim, because a steer is never resent. `--no-wake` mail neither wakes nor
steers, and Stop-fenced episodes take no steer. An ended or stopping Experiment refuses with `episode_not_running`
and points to adding turns with a note. An Experiment paused for its human
(`ending="human_pause"`, not yet continued) accepts human mail; its resumed turn
claims it.

**Experiment mail is visible.** The Experiment's chat (`episodes.agent_id`, inherited by
continuations) shows the human mail sent to its episodes. Question answers are excluded,
because they show on their cards.
- Undelivered mail is a `Message` row in the thread's queue strip, with the sender's
  name. The sender is the member who sent it, or "Member" when unknown.
- The row is marked "resume to deliver" when the chat's newest episode paused for
  its human, and "add turns to deliver" when it cannot run another invocation
  (`experiment_mail_wait`). The invocation check, `experiment_accepts_mail`, is shared
  with the mail wake path.
- Claimed mail leaves the strip and becomes a transcript line stamped `delivered_at`,
  just before the first line of the turn that claimed it (`delivery_operation_id`),
  or by delivery time when that turn shows no line.
- Mail rows never affect Steer, queueing or Stop and send.
- Mail insert and claim bump the chat's `chat:<id>` watermark and the thread owner's
  `agent_threads` watermark, so open views refresh during a running turn. Mail to a
  parent chat bumps that chat's and its owner's watermarks the same way. A shared
  agent has no owner, so its thread feed refreshes with its turns only. The strip reloads with the transcript.

Add-turns and message requests derive their request ids from the turn and key,
so a replay returns the same continuation or message. Pause, resume and retry record a
receipt, so a replay answers with the turn they already controlled. To change
an Experiment's design, the agent fixes it in its Patch and, in the same turn, adds
turns with a note to the ended one, or in a later turn messages the running one. A new
plan card is only for an Experiment with no continuable episode.

**Why:** the member's Work message is the authorization a Runs click would be.
An Experiment node's limit is the default for a new episode. The member's Start or
added-turn count sets the actual ceiling, which bounds the episode's spend, and an Auto-research budget is the member's stated turn count. An
Experiment turn starting another would chain episodes nobody authorized. A
member's own chat acts for that member, so it may control what it started and the
Experiment it runs, and only those. Merges stay approval cards.

## Experiment-loop graph authority

### Running an Experiment

An agent running an Experiment, in a loop episode or a chat's Run in this chat,
keeps it moving until its completion criteria are met. It runs and acts on the
design's own checks and gates, arms watchers for long jobs and continues when
they wake it. It never ends a turn handing a choice back in prose. When it needs
the human's input, a Decision's choice, or would end short of the criteria, such as
abandoning, it uses `ask`; an open question is the run's continuation, and an
answer directs the work without deciding the Decision. It stops without asking
only on a blocker it cannot resolve. In a loop, a Patch that queues a Decision
`ready` or `revisit`, creates a Hypothesis Proposal, or links a same-Patch Blocker
ends the episode as an authority pause, so the agent makes that exit only when
the work cannot continue without the human. A gate on a later step is written into
the Experiment, not filed as a Blocker, while work the agent can do now remains. A run keeps one report: a loop's
turns write none and RCP requests the episode's report at its end, and a chat run
revises its report in place. Why: an agent that stops to report at every gate
moves the run's attention onto the human.

Each invocation receives focused Experiment authority and a compact control file:
phase, episode, turn number, charged count and whether this turn is
charged, pinned Decisions, drift, completion criteria and delivered watchers. Watcher state is separate; no prior transcript is supplied.
[Continuation prompts](providers-and-containment.md#continuation-prompts) owns
wake/recovery deltas, master pointers and report revocation. Current inline
restrictions preserve the objective, attempt ledger and completed progress.

Between Experiment turns a human may send an ordinary chat turn on its session
from Agents. It spends no episode budget and changes no Stop state. When another
owner's master or a report/revoking edit displaced its contract, the next owner
reopens its own master: chat for human fresh/recovery turns, episode lineage for
Experiment turns and renderer-free repair. Revocation clears only after that
owner succeeds. A recorded chat-master Discuss edit revokes nothing.

Chats, invocations, wakes, recovery, reports and artifact edits reserve the exact
session/stage atomically. Busy artifact edit admission returns 409, with no
queueing, steering, budget spend or Stop change.

Experiment Patch may update its own attempt/status/guidance, create Evidence and
Blockers, assert legal epistemic/output edges and permitted Proposals inside its
pinned upstream/tested boundary. It cannot set standing, decide Decisions,
transition Hypotheses, change the pinned Decision bundle or remove nodes.
Experiment status does not control invocation. Validation, Apply and every child
context, correction, watcher, settlement and report retain the exact graph target.

## Graceful Stop and recovery

**Stop** persists intent before returning and before an unclaimed compatible
watcher can win a new claim. It means: finish the already-authorized turn, retain
its valid Patch and semantic result, stop existing and newly emitted compatible
watchers, and admit no automatic continuation. A later display-read failure
returns the accepted Stop with operational state and unavailable graph readiness;
it does not turn the durable Stop into a failed request.

The current loop's Stop cancels the unclaimed watchers its chat holds, including
those armed by earlier episodes it continues.
Reconciliation of a historical Stop never retires a replacement episode's
observations.

If no live task remains, Stop settles immediately. While the current turn is
queued, running, or pausing, Runs shows **Stopping gracefully** and recommends
waiting. A turn that is paused, failed, or interrupted has nothing in flight to
finish, and nobody resumes a turn they asked to stop: Stop durably abandons its
recovery, keeps its history, and settles. An Auto-research orchestrator's Stop
of a child that hit a provider limit therefore frees the Experiment at once.
A restart that interrupts the turn Stop was waiting on is different: startup
resumes that turn from its saved session and stage behind the fence, and Stop
abandons it only once that recovery is refused or cannot run. While the stage
host is unreachable, Stop keeps waiting for a later start.

Stop and pause do not cancel compute jobs. Stop does not cancel external work,
delete watcher history, edit Experiment status, create or close an attempt, or
discard a valid Patch.

Budget exhaustion starts no automatic wake. Pending completion remains visible
and unconsumed. Once the final operational turn settles, non-Stop endings enter
wrap-up; a later human **Add N turns** continues the same session with a new
ceiling. Its first turn claims no watcher; a retained completion then wakes the run
later. **Start new episode** remains the fresh start.

### Resume after provider usage limits

Recovery and login marking share the failed turn's recorded decision and reset;
[provider limit evidence](providers-and-containment.md#login-state-and-failure)
owns the evidence, reset and display rules.

The existing five-second watcher-poll completion pass resumes a failed member chat
turn when its `provider_terminal_error` decision is `session_limit` and its reset
is due. The decision, rather than the login mark, survives another turn's success
or re-sign-in. Old turns without this decision never resume automatically. Startup
reconciliation precedes the first poll. A committed automatic continuation with
durable proof that dispatch never started stays queued through startup and the
poll launches that same admitted
operation. Ambiguous dispatch attempts follow ordinary interruption handling.
Episode turns retain their existing recovery owner.

One candidate query excludes turns with a continuation, a later turn or an active
turn in the same chat, a stopped receipt, or a recent deferred receipt. The member's
`space_users.auto_resume_after_limits` switch defaults on, including the personal
space's local owner. `GET` and `PUT /api/providers/limit-resume` read and set that
member's switch. Only the authorizing member may decline a turn through the
project task or agent-thread task `limit-resume/decline` route. Decline records
`limit_auto_resume_stopped` with reason `declined`; manual Resume remains available.
Under the operation lock, an existing continuation makes Decline return 409
without recording a stop.
Task rows and candidates share one eligibility predicate: a limited turn that can
never resume automatically, such as an artifact edit, shows `stopped` with reason
`not_resumable`, and Decline on it records nothing.

Automatic resume uses current member identity and request-free write admission,
with the same operation lock, project membership and new-work checks and
single-entry exemption. Space chats require current space membership. Missing
membership or display name stops recovery. `resume_task` revalidates the saved
request and skills and takes chat worktree recovery admission; the HTTP wrapper
owns status-code mapping. A continuation is created with `limit_auto_resume`
atomically. An already-created continuation completes allocation; a proven-unstarted
queued continuation still needs dispatch through ordinary admitted-launch validation.

Limited logins, admission conflicts, active-task conflicts, operating-system
errors and unavailable state defer with `limit_auto_resume_deferred`. Another
attempt waits `LIMIT_RESUME_RETRY_SECONDS`. At `LIMIT_RESUME_DEFER_MAX` deferrals,
recovery stops; receipts never exceed that cap. Decision, continuation, deferral and
stopped receipts are protected from ordinary receipt-count pruning. Other errors, including sign-out,
missing dependencies, lost membership, invalid requests and missing native
sessions, stop with their reason. Three consecutive automatically resumed turns
(the turn and its two nearest parents) stop another automatic continuation under
`LIMIT_AUTO_RESUME_MAX`. A crash before continuation leaves the next poll free to
retry; one turn's error never ends the poll.

Task rows expose the reset, its estimated flag, and `waiting` or `stopped` state.
An explicit stopped receipt supplies its reason; otherwise a disabled member
switch supplies `switch_off`.

The member's switch sits in the chat ⋯ menu below Browser use and reads the same in
every chat. A limited turn shows one line with its action at the end: waiting offers
Don't resume; stopped offers Resume and Retry, and its reason on hover.

## Watcher resources

Project Work, Space thread and Experiment invocations receive their current
definitions in `watchers/<name>.json`. Space files may hold only external
checks.
Each file has a short `purpose` and either a list of external `checks` or one
`graph` condition. At turn end RCP applies file additions, edits, and removals
together. Removing a definition cancels its wake and leaves its job running.
Edits retain observations for matching checks. Changing a graph condition
replaces the watcher. A correction starts with the current live definitions.

A watcher belongs to its arming agent and contains one or more checks.
RCP retains observations for each check, including checks that were later
removed. Readiness and the displayed state derive from these observations.

Ready watchers are delivered together to their agent. Delivery routes by the
arming turn: a watcher a member's ordinary turn armed takes an ordinary wake
even in a chat that has run an Experiment, using the current conversation
settings and the arming turn's human authority. A watcher an episode's turn
armed belongs to the agent's live Experiment episode or its Auto-research
episode, which owns its admission, budget and Stop fence. Its watcher claim and
wake task commit together. A child Work wake returns to the child route that
armed it. Bulletin mention wakes use the same live-episode resolver: a live
Experiment episode takes the mention, otherwise it is an ordinary chat wake.

An episode-armed watcher's run is the episode delivery would wake: the chat's
newest Experiment episode, else its Auto-research episode. A child Experiment's
run also needs its running Auto-research parent. The run is **live** while it is
queued or running with no ending and no Stop request, **ended** once it is
completed or stopped, and **paused** otherwise, for example spent, waiting for
its human, failed, or a child whose parent is paused. Each watcher poll first
settles these watchers from SQLite alone. An ended run's watchers are cancelled
with a visible reason. A paused run's watchers are held: their checks still run
on their schedule, so a finished job shows as fired while the run waits for its
human, but they take no check-in, no stall expiry and no delivery attempt. When
Add turns, Resume or Retry makes the run live again, its fired watchers are
delivered as usual. A watcher whose run has stayed paused for `WATCHER_MAX_WAIT_SECONDS`,
counted from the pause, closes delivery with a visible reason and wakes nothing,
so turns added later start without stale wakes.

A file may add `expected_hours` and `check_in_at`, up to
`WATCHER_MAX_CHECK_INS` strictly increasing percents from 1 to 99 of that
time; `check_in_at` needs `expected_hours`. A check-in point is due once that
share of the expected time has passed since arming, while the watcher is open
and not ready. The watcher poll wakes the agent once for all its due watchers
and records the largest due percent as `checked_in_through` in the same
transaction that queues the wake, so missed points coalesce and a crash never
delivers twice. A check-in wake names its watchers apart from completed ones,
so they stay open; a job that finishes first takes its ordinary completion wake
and its remaining points never fire. Routing follows completion wakes: a
member-armed watcher takes an ordinary wake that continues the chat session,
and one an Experiment turn armed wakes its live episode as a free turn that
takes the next turn number but spends no budget. A live turn, a paused,
stopping or spent episode, or an unready session writes nothing and the next
poll retries. An ended episode, or an Auto-research actor or child Work route,
takes no check-ins. Editing the schedule keeps `checked_in_through`.

A new Experiment Run gets a new agent. Continuing an existing Run with
additional turns keeps its agent and watchers. Cancelling a watcher ends
observation and leaves the underlying job running.

Each external check records a literal `check_command`, absolute `log_path`, and
absolute `cwd`. Checks sharing a file wake together. Each Experiment invocation
commits its watcher changes with the episode session binding. An empty folder
requires an explicit graph exit or a durable pending question.

The graph vocabulary is exactly: a named node reaching one of named statuses,
or any Proposal related to a named node being resolved after arming. There is no arbitrary query,
standing predicate, new-node arrival, or relation predicate.

## Graph-condition delivery

Graph conditions evaluate at accepted revision boundaries and at startup, using
the exact target's canonical transition order. The startup sweep runs on the
watcher retry worker immediately after the API is ready, never on the readiness
path; a remote read that fails there retries with the ordinary poll-pass
backoff. A staged draft never fires them.
Halted/degraded replay means not yet for that target; other targets still
reconcile, and their callbacks cannot clear a pending transient retry elsewhere.
A node removed after arming retires its condition.

Each condition stores its arming head. A node status already true at that head
is immediately ready; Proposal resolution is prospective and requires a later
resolution of a Proposal related to that node. A resolved Blocker transition is observed from
the retained final node/event, with no delete operation.

Every graph wake spends one permitted invocation, including one caused by a
human Sync. External and graph completions that become ready together coalesce
into one target-consistent wake. Canonical event watermarks make crash/restart
delivery idempotent.

## External observation

Shell checks run in a cold login shell with a hard timeout. A timeout kills
the check's process group on its execution machine, including shell children;
it never cancels the separate external job being observed. SSH checks carry
their own bounded timeout owner so a lost client cannot abandon the check.
Exit `0` means the named work is gone, `1` means still present, and any other result is
unobservable. Active observations use the normal interval; repeated failures
persist bounded exponential backoff and identity jitter. Exit `0` or `1` resets
the error count. A degraded observation is never inferred complete or dead, but
an observer still unobservable after as many consecutive errors as a group member
needs wakes its agent once with the error, alone or in its group, and then stops
checking. A lone check that loses sight of its job, as `squeue` does once Slurm
forgets a finished job, therefore cannot hold its episode shut.
No watcher waits forever. One still open `WATCHER_MAX_WAIT_SECONDS` after it
was armed expires, and one whose check has failed continuously for about
`WATCHER_ERROR_STREAK_WAKE_SECONDS` stops waiting for its healthy siblings.
The poll marks each pending check unobservable with the reason as its error,
so the watcher wakes its agent like any fired watcher. The wake names each
check's error, and the agent can re-arm.
A watcher that has woken its agent or closed delivery is finished and shows each
check finished; an unobservable check's last error stays as a note, not a
failure. An open watcher whose checks are all complete has fired: it still
waits to wake its agent, so it keeps the chat Watching and blocks archive like
any other open watcher.

Shell completion reports operational liveness, not scientific success. The
Experiment watcher-state file and generic Work wake message, including child
Work, retain the shell watcher's log-path evidence and ordinary coalescing and
claim path. The [machines and compute spec](machines-and-compute.md) owns direct scheduler
submission, generic helper launch, and human cancellation.
A completed observation whose wake fails or is deferred stays pending and offered
on every poll. Its watcher's current error names the latest reason, and the claim
that finally wakes it clears that error.

A human may also retire one live Experiment observer directly once its episode
carries a durable ending. While the episode can still take a graceful **Stop**,
that control owns its watchers; after the ending fence Stop is refused, so
the observer would otherwise keep the loop shut with no control but Cancel.
Retiring is not cancelling: the observed job keeps running, and the retired
observer can no longer deliver a retained completion. It is offered for a live external check and releases
that check's whole watcher. A completed observation is a retained result to claim
rather than an observer to retire, and an Experiment graph condition runs no job,
so this control is not its answer. A live condition can therefore still hold an ended
episode shut.

An optional saved `cancel_command` runs only on a member's Cancel request, from
Runs or from the agent that armed the watcher through that agent's watcher
route, following the
[human Cancel contract](machines-and-compute.md#one-watcher-and-human-cancel-contract).
A project agent's Cancel also needs project write admission. An accepted Cancel
also ends the watcher. Transfer removes executable actions; offline restore
stops open watchers and keeps their saved cancel commands; ordinary restart
preserves them.

Prompt guidance lets short jobs finish inline and recommends a watcher for
roughly more than ten minutes of waiting. This is not a runtime cutoff. It also asks
for a check-in schedule on jobs expected to run more than a few hours, and for an
in-job watchdog on long or costly jobs: a startup timeout and a progress timeout
that checkpoint, exit nonzero and free the GPUs, because RCP observes only
whether a job is present, not whether it progresses.

A watcher file with several checks is a group. A group wakes once when no check
remains active and every remaining check is either complete or persistently
unobservable at the capped tier. The latter is diagnostic readiness, not
scientific success. Editing a file keeps the checks that still match, retires the
rest, and adds new ones. An agent retires any staged watcher, external checks or
graph condition alike, by deleting its `watchers/<name>.json` file. Retiring a
condition discards only a future graph delivery, so the agent that armed one
withdraws it the same way it withdraws an observer; a watcher it has stopped
needing otherwise holds the loop open and spends an invocation when it fires. A
retirement still never claims RCP cancelled the process.

Initial validation, grouping, retirement, replacement, and insert commit
atomically. One invalid file arms none. A check may not repeat another check or
graph condition across the agent's staged watcher files; a check's identity is
its machine, check command, log path, directory, and cancel command. Only live
(watching or failing) watchers are staged, so a finished watcher is never
compared. A file's name is the watcher's label among its agent's live
watchers. It keeps that name across turns and may reuse the name of a watcher
that ended or that another agent holds. Watcher ids are internal; agent-facing
wake text names the watcher. The Experiment loop control file still lists
`delivered_watcher_ids`, and the staged watcher-state file maps each id to its
name. Retiring one check does not strand its siblings, because a group's
readiness ignores retired checks. Generic Work and child Work arming is
unchanged. Observing one
job through genuinely different commands cannot be told apart mechanically, so
the staged watcher state is what every surface that arms an Experiment observer
reconciles against first. An empty final watcher declaration is
legal with a success, Proposal, or Blocker Patch exit, or an open human question
or undelivered answer belonging to that human-started episode. A question never
excuses unwatched compute. An answer wake is a free Experiment turn and preserves
the session, scope, target, Stop fence and ceiling; a spent episode still needs
human reauthorization. Continuation episodes reopen their predecessor's questions
without changing origin provenance. Only Stop withdraws an episode's cards: an
ending turn may ask several questions, and its human answers them after the
ending, the last open card naming the turns that continue the episode. In the
continuation's creation transaction, unreceived, unclaimed answers, oldest first
up to the 32-record question snapshot cap, are claimed by invocation 1 when its
binding passes the answer-wake origin checks. The rest wait for later answer wakes. Its first
question snapshot carries those answers without spending another invocation.
The human-started continuation keeps its own prompt text and message identity;
claimed answers retain their separate, stable question-answer message identities
and ordinary projection retries.
If the saved origin authority or matching execution binding cannot be proved,
the answered card remains read-only.
Missing or malformed
handoff enters same-session correction without spending another unit and may not
repeat operational work.

At Work, child Work, and Experiment-loop settlement, RCP also refreshes every
job launched by the turn. A still-running job absent from the declared job
observers is a correctable handoff defect listing the unobserved job ids. The same correction
round repairs it without another invocation; jobs already exited need no
observer, and a turn that launched nothing is unaffected. Child Work uses the
ordinary Work reader, validator, and reconcile path for its `watchers/` folder.

A child watcher claim creates one continuation atomically and spends no parent
budget. It requires a running parent, a route without a Stop fence, and a
succeeded current child task. A repeated delivery cannot create a second wake. A succeeded child with an armed,
undelivered watcher is waiting, which blocks the root's guarded finish. Episode
Stop and the root's child `stop` verb retire the child's watchers within their
admission fence. They never cancel the observed jobs.

## Live artifact reconciliation

The existing background reconciliation pass refreshes helper-job state and
captures eligible final live-artifact snapshots, including versions whose
watched episode ended without a job. Capture runs without a viewer. An
incomplete read retains a diagnostic and a persisted retry deadline; an outage
never becomes a complete final result. Capture changes no episode verdict,
budget, Stop fence, or graph state.

## Visual wrap-up

Completion, budget exhaustion, unrecoverable failure and authority pause fence
operational work and enter one hidden report allocation. Explicit Stop declines
it. An ending with no provider session terminalizes directly without a report
record or error.

The report resumes the exact session/stage with the durable ending, report
skill/output pointer and immutable compact mode receipt, never a rebuilt graph
or transcript. Its optional method catalogue comes from current Project Settings
alongside the required `episode-report` skill, which remains required even for an
empty optional selection. The frozen mandatory-skill version is checked before
optional staging; the report invokes that exact method on every provider pass
and does not inherit an earlier operational turn's invocation. Optional methods
cannot add operational inputs or outputs. The [Codex transcript-refusal exception](providers-and-containment.md#continuation-prompts)
permits a fresh report session while retaining the stage, allocation and budget.
Receipt compaction follows a fixed order and storage-encoded size
bound. Permanent admission defects record one failed wrap-up and terminalize;
transient locks/outages retry. Existing rows reuse their receipt; warnings are
once per process, episode and failure kind. At most three provider attempts clear
the exact output before each run and spend no operational budget.

Startup, or a verified sign-in, retries a stopped report on a new hidden child
task, as every other recovery does. The interrupted, paused or sign-in-failed
task keeps its status. The child takes the wrap-up's allocation, any attempt that
never called the provider, and the Codex refusal and fresh-session records. The
retry spends no attempt; a call the stop cut off still counts. A report that an
older RCP requeued in place launches as it is, under its dispatch-reset fence.
Old attempts remain history.

Valid `episode-report.html` becomes an Artifact whose lifecycle binds its
original version in the opaque sandbox. It waits in its chat for the member's
[Save to Artifacts](paper-artifacts-and-result-views.md#episode-reports). A continuation chain keeps one report:
a continuation's report becomes the next version of the newest surviving report
of the episodes it continues, and binds that version. Its report turn also reads
that report's current version as a staged input and rewrites it to cover the
whole chain. When no earlier report survives, the first report written creates
the chain's artifact. An upgrade folded chains that already had several report
artifacts into their oldest one as later versions, keeping bytes, comments, pins
and Keep; a folded id redirects to the chain artifact.
**Why:** one continuous stream of work needs one overall report, not one per stop. It has no graph, Proposal, watcher
or command channel and cannot change the ending. Final report failure is visible
beside the ending, nonblocking, with no manual report Retry; it never becomes
episode health, a recommendation or a reason to withhold controls.

A member may delete a report once its wrap-up is ready. The report row stays,
marked deleted, as lineage: the episode shows no report and recommends nothing
about it, and the lifecycle never writes another. Delete waits while the wrap-up
is still publishing, because the report row commits with the ready wrap-up.

**Why:** a ready wrap-up without its report row reads as broken history to
transfer and would let the report lifecycle run again.

## Runs projection

The backend publishes one health, Runs section, recommended next step and exact
controls from episode, task, Stop, budget, watcher, report and node state. The
ending fence decides whether the episode is over. A `wrapping_up` episode whose
wrap-up has a report task shows Wrapping up until `EPISODE_REPORT_STALL_SECONDS` pass after the last change to
the episode, its wrap-up or its report task with no queued, running or pausing
task on the episode, report included, or on an Auto-research child Experiment.
It then shows Needs action with `report_stalled` and Review, since the ending
masks every turn control and the report has no manual Retry. A scheduled
automatic recovery keeps it waiting; a sign-in block keeps its own reason.
A failed Auto-research orchestrator turn without a Stop request reads Recovering, with no Retry, until
its settlement records a recovery, an ending, or its own failure. Retry before
then would race the automatic recovery, so the backend refuses it too. An open
question on the running episode still reads Needs action first. A
terminal episode on a closed Experiment reads Completed even after human Stop,
whose ending remains history.
The browser neither rebuilds health from task rows nor suggests unavailable actions.

Every run also carries one presentation,
[`RunPresentation`](../../src/rcp/run_presentation.py): phase, title, label,
state line, tone, pane section, whether it needs the member, recommendation,
and actions that name the exact episode, turn, report, or node they act on.
Chat, pane, Runs and Space Runs render it as published, and that module
holds the only label and tone table. The episode owner fills it from episode
health. The Experiment owner refines it with its node, watcher and session
rules, and its control's embedded episode carries the refined value, so one
response never shows two states. A run that ended at its invocation limit
shows as paused at the limit with the actionable tone, for both run kinds. A
run the member stopped is ended and does not ask for them; Runs still groups a
stopped Experiment under its actionable section. An Experiment with no run has
no presentation.

Report availability is independent of current episode: the newest surviving
report for that Experiment and target remains linked to its owner. `report_is_current`
selects **Open report** or **Previous episode report**.

Active observers show **Waiting on watchers**; completed observations show
**Completion pending delivery**. A receiving Auto-research parent unable to admit
work or out of shared Experiment allowance shows **Needs action** with its current
reason. Parent facts are read live, not saved as delivery errors.

Runtime, parent, tasks, usage and report come from one SQLite read snapshot.
Recovery controls address only its exact current operation; missing rows offer
none. Admission rejects older attempts or overlapping episode work. Accepted
recovery refreshes the authoritative projection before releasing busy controls;
refresh errors stay separate from admission errors.

Details retain target, history, pinned budgets, next limit, guidance validity,
watcher provenance/groups, session continuity, diagnostics and report.
Ordinary chats and Paper stay outside Runs.

### Episode browser preference

Each bounded episode stores one `browser_requested` launch preference. Its
Experiment projection and API response carry that value. Human Continue keeps
the source episode's preference. Retry, watcher wakes, queued follow-ups, and
bounded Experiment turns preserve the admitted preference and stable stage.
Watcher continuation policy includes the preference.

Each turn exposes a durable browser status: `not_requested`, `granted`,
`unavailable`, or `lost`. A browser failure does not fail the provider task.
