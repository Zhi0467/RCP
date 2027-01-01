# API, Web, and desktop projections

This specification owns public project projections, current Web surfaces,
revision reconciliation, navigation and tab state, and desktop-shell lifecycle.
It does not grant graph authority; mutation routes delegate to the state
workspace and transition manager.

## Resource watermarks

`POST /api/resource-watermarks` takes `client_id`, the complete `open` project
set with refs and resource keys, `due` project ids, and optional `activated` id.
It resolves aliases and membership before reading counters or renewing sync
demand. Unknown and forbidden ids both appear in `unavailable`; only due projects
receive tokens. Responses carry `epoch`, one `as_of`, per-resource keys (`name`,
optional `ref` and `entity`) with `version` and `valid_until`, plus remote sync
health.

Set-based SQLite reads cover authorization/aliases, transactional counters,
indexed deadlines, and, when progress is watched, which projects have a running
task. The route never opens a project, replays history, completes a snapshot, or
waits for snapshot locks or SSH. File families use published catalog
generations; terminal runtime uses its owner's generation. Graph tokens fold in
whether sync health reports an error, because the graph payload carries
canonical reachability. While a task runs, `tasks.progress` and task details
take a clock tick, because elapsed time and progress are computed from the clock.
Entity counters are project-scoped; chat read/pin counters are member-scoped.
The project `comments` counter moves on every comment thread, post, and mention
change. An open comment rail re-reads only its own target's threads, and Inbox
re-reads mentions.
Only Bulletin, digest, task inventory and task detail tokens include the Space's
`chats` counter: these reads render Space-thread names. Project `chats` tokens
remain project-scoped.

A request with `agent_threads: true` also gets `agent_threads: {version, reads}`, the
caller's own counters, read without any project id; otherwise the field is null.
Triggers bump only the owning member on that member's thread rows, thread turns,
names, browser choice, thread questions, approval cards, schedules,
project membership and handoff creation, delivery and settlement. A turn's file-backed transcript
append publishes through its task row; a voice append bumps the owner's counter
directly. The member's chat read markers move only `reads`, so marking a thread
read reloads the thread list for its unread marks and nothing else. A first open
with no list yet reads it at once, before the first watermark answer. The refresh
scheduler asks for it on its own beat while a thread list
is shown or a voice session is open, with or without an open project. A changed
version reloads the thread list and the open thread's transcript, questions,
and schedules. The transcript, queue and chat question reads carry a strong
ETag; the client sends the tag it holds and reuses its kept body on a 304.
An agent window reads its thread's newest 50 turns (`turns`); a turn is the
lines that share one operation, and a line without one is a turn of its own. The
server cuts the window before joining task detail, comments and times, so a
read's cost follows the window, not the thread. `older` says earlier turns exist.
Each reload lays the new window over the lines already shown, so turns read
earlier stay. Scrolling within one view of the top reads the turns `before` the
oldest shown line, and so does a `turn` link to a turn not yet shown. The
reader's row holds still while older turns are added above it. Without `turns`
or `before`, the routes return the whole transcript. While
the open thread's turn
runs, only that task is read, every 2 s while the page shows, one read at a time.
After the first read, the task read sends `X-RCP-After-Event` and gets only
newer events, without receipts or contracts until the turn has settled, so
each poll stays one request.
Earlier turns load their task detail once, when their row nears the view, at
most two reads at a time. A later change to the thread does not read a finished
turn again until a newer turn starts. The task read carries a strong ETag too, so a
finished turn the client still holds is confirmed, not sent. A first open of a
thread reads its newest six turns' detail before it shows, waiting at most 1.5 s.
A task list row carries its live status `messages` only while the task is
active, so a project chat shows a running turn's messages from the list it
already reads. Settled rows and the transcript's joined `agent_status` send
them empty; the task detail always carries them.
Space artifact state uses that same member counter. Global interests stay out of
the request's project set. Like project observations, global observations carry
a ticket captured before dispatch: a response issued before view entry cannot
admit cached content into that entry, and a failed observation exposes an error.

A request with `agent_cards: true` also gets `agent_cards: {version}`, a digest
of the epoch, the member, each `(project_id, graph:main generation)` pair
for the member's open project threads (not closed, not archived, project not
retired), and each open branch of those projects as
`(project_id, branch_id, graph:branch:<id> generation)`. The generation is the workspace's in-memory token, so the read opens
no project. The digest also covers the member's own `agent_threads` counter,
each member project's `episodes` and `watchers` counters, and the open
questions the member can see in those projects and the Space, with whether
each asking chat still admits turns. That set is read
directly because the project `questions` counter also moves on another
member's private-thread question; `tasks.status` is left out for the same
reason. Card fetches and the Running list key on this version and on the `agent_threads` version,
so a finished turn brings its new cards and a main or open-branch commit clears
decided ones. A card list has one read in flight; version moves during it share the
one read that follows, so a slow link never stacks card reads behind each other.
Graph generations stay out of the `agent_threads` version because that version
reloads the open thread's transcript, questions and task. A remote project's
generation moves only when this process publishes or captures it, so a card
decided on another device can look open until then; its tap answers
`proposal_decided`. A project with no display workspace yet has the token
`unavailable`, so its cards refresh only on thread events until a tab opens it.
Task, episode timeline, run-artifact, Bulletin and digest profiles also watch
project `chats`; the client combines that token with the resource's own version.
Graph snapshots, history, refs and episode inventories do not watch `chats`, so
chat activity does not refetch those heavier reads. These dependencies use existing
counters without changing graph history or adding storage triggers.

`tasks.status` and chat, episode, and terminal inventories exclude progress;
`tasks.progress` and entity details include it. Terminal input renews idle expiry
without invalidating inventory; retirement does invalidate it. Question liveness
renews its deadline without advancing the counter until it returns to waiting;
publication failure is logged without failing the ask. Experiment runtime and
report changes invalidate graph controls; unrelated episode ledgers do not.

Tokens include the latest elapsed deadline. `valid_until` is the next boundary
for finished-chat visibility, question liveness, artifact expiry, consolidation
authorization, or readiness. `epoch` fences restart, restore, and projection
contract changes. Payload shapes stay independent of watermarks: a read commits
the token observed before it started, so a change during the read triggers another.

Watermarks alone renew remote-sync demand: membership-filtered client leases last
60 seconds and are unioned by canonical workspace root. The coordinator captures
open remote projects every 10 seconds without overlap; activation bypasses cadence
and coalesces a follow-up when busy. Local projects bypass it. One-shot requests
inside cadence remain scheduled for its end.

Captures stage privately under the remote refresh lock, reuse unchanged files,
validate, sync files and descriptors, then atomically publish an immutable
generation. Reads pin it until finished; capture and write publication share
sequencing so an older capture cannot replace a newer commit. Invalid display
inputs retain the last good generation with sync error. A torn trailing chat
record waits for completion. Unchanged captures update freshness only and write
nothing; a busy canonical writer skips a round without reporting outage. Each
capture and canonical refresh first reads one unlocked metadata signature of the
remote tree (path, type, size, inode and times of every entry). When it equals
the signature last pulled into the mirror, the round takes no lock and no
transfer. Any writer lock this process takes forgets the signature, so a local
write never hides behind it.

Display services, graph snapshots, readiness, and digest reuse the generation's
replay; current owners supply operational controls and sync health. Cold reads
schedule capture and return loading/unavailable, never await transfer. Writes
still validate canonical state; repository ownership reads the canonical manifest
under the writer lock. Display publication failure cannot undo a canonical write.

## Response compression

Text bodies of 1 KB or more (JSON, HTML, scripts, styles) are gzipped for clients that
accept it, because team clients read through an SSH tunnel or a phone link where
transfer time dominates. Range and HEAD answers, downloads, archives, event streams
and media keep their exact bytes. An ETag names the uncompressed body.

## Project graph-ref inventory

`GET /api/projects/{project_id}/graph-refs` returns main first, then one row per
published branch record, episode branches and forks alike, archives included,
newest first (an owned branch by its newest chain member, a member fork by its
own creation), under project membership. A fork reserved but not yet published
has no row. `POST .../graph-refs` and `POST .../graph-refs/{branch_id}/merge`
fork and merge forks as described in
[Forks](auto-research-and-branch-merge.md#forks).
`GET .../graph-refs/{branch_id}/merge-preview` returns that fork's `MergePreview`.

Rows carry `kind`, `branch_id`, `head`, `base_head`, `episode_id` (chain root),
`current_episode_id` (newest member), graph-isolation `archived`, and merge fields
`merge_state`, `merge_eligible`, `merge_blocked_reason`,
`latest_successful_merge`, `active_merge_task_id`, and `merge_diagnostic`.
Branch rows also carry `parent_head`, and branches carry the root's `mode` (null for a
member fork), `created_at`, resolved `name`, `running`, and `needs_you`; there is
no `title`. Running means an active task on that target; attention means an open
Decision/Blocker or answerable question. Names use the shared SQLite owner with
date fallbacks. On an episode branch, `branch_id == episode_id` names the root.
Main has its exact head, name `main`, false flags, and null branch/episode/base/
merge details. Merge state reads every merge task out of the branch, whoever
dispatched it; eligibility uses the isolation reservation and writer checks.

`PUT .../graph-refs/{branch_id}/name` takes `{"name": str}`;
`PUT .../graph-refs/{branch_id}/archived` takes `{"archived": bool}`.
Both require project write admission and return the GraphRef. Rename returns 422
`branch_name_invalid` or 409 `branch_name_taken`; unknown branches return 404.
Main cannot be renamed or archived. Archive updates the branch record and mirrors
the flag into isolation state only for an episode's own target branch, creating
that state if missing. It changes neither Patch history nor episode-history archive state.

The `⑂ <name>` picker sits after view tabs, or beside the project name on phones,
even on main with no branch. Its last row, New branch, opens a name field (empty
lets the server choose) and forks the viewed head through `POST .../graph-refs`
with `{request_id, at, name}`, then switches to the new branch. A refused name
(`branch_name_taken`, `branch_name_invalid`) reddens the field; any other failure
reddens the row and offers one retry icon, reusing the request id only after a
network or 5xx failure. The artifact viewer's pin picker offers no New branch and
hides on main with no live branch. An amber dot signals attention on another
unarchived branch. Rows list main first, then each parent before its indented forks, running then
newest among siblings. Every live branch shows a Merge control, with the server's
eligibility and refusal reason. Eligible branches offer Merge after confirmation.
The icon says **Merge** on hover. Project and artifact pin pickers and run cards
share task dispatch; an artifact picker targets its artifact's project even from
outside that project. Episode branches retain code integration. Picker defaults
keep the graph branch, worktree, and code branch. Run cards retain their cleanup choices. Submission
closes the confirmation and picker while admission runs; navigation stays usable.
Accepted tasks use the existing task activity indicator and a merge status notice.
All entry points offer the same explicit unfinished-job confirmation. Rows hide archived branches
except the active one, which offers Unarchive. Rows show running/attention marks,
rename/archive icons, and a check for selection. Rename is inline; archiving an
unmerged branch asks first. A failed list disables the picker but retains its name.

Switching ref keeps the view, valid destination-owned chat/episode selections,
and nodes present in the new snapshot. The destination panel shows loading until
this entry has current data. An entry shown before in this backend epoch, and
any chat with a current-epoch cached transcript, paints its cache at once and the
fresh read replaces it ([instant switch](interface-and-visual-design.md)). An
entry never shown before waits for admission. Navigation stays usable. Failed admission
shows its error and Retry rather than a previous panel. Each ref retains its draft;
resource ownership and subscription rules are in [Revision observation and drafts](#revision-observation-and-drafts).
One URL helper owns project/ref/view plus chat or episode; exact Experiment routes
retain their separate `experiment`/`target`/`branch` fields.

## Personal owner admission

Personal API requests, API documentation, and terminal upgrades require an owner
session. Public entrances are the Web shell, GET/HEAD health, owner exchange/code
redemption, and OPTIONS. Public personal health exposes adoption identity only;
team health retains runtime bootstrap fields. The separate notify-only phone
listener grants no owner access. Owner cookies are host-only, HttpOnly,
SameSite=Strict, and Secure on HTTPS; team cookie policy is separate.

The Web reads identity before protected boot data. A 401 opens sign-in, accepting
a pasted one-time code or URL fragment. Project locator intent survives sign-in
and needs human confirmation before registration. Display-name entry is separate.
Authenticated `/api/health/details` supplies runtime and project-creation data.
A native owner-session 401 clears the cached session and returns the verified
identity with `owner_authenticated=false`; Quit and Update still require
protected active-work counts.

Personal mutations check Origin. Simple POST content types, including absent
Content-Type, return 415 `personal_simple_request_refused`; bounded multipart
chat attachments and Paper uploads are the exceptions. JSON and transfer-proof octet streams remain
admitted. Session provisioning belongs to
[personal sign-in](projects-spaces-and-operations.md#personal-sign-in).

**Why:** Loopback is reachable by local agents and web pages; network location
cannot grant human approval authority. API sessions close accidental and trivial
access paths, but do not isolate credentials from determined same-account code.
No agent launch receives an owner credential.

## Machine hidden folders

The machine payload includes persisted `hidden_folders` and computed `hidden_read`
shaped as `MachineHiddenReadProjection`: `default_paths` (code-owned defaults; a
remote machine's paths are `~/` display templates), `user_folders`, and
`readiness`. `readiness` is a `HiddenReadStatus` (`enforced` or `unhidden` with
stable reason codes, including key and browser gaps) for the backend's own
machine, and `null` for a remote machine, whose status is checked at launch.
The resolved per-launch `HiddenReadScope` is not projected. Defaults and status
are read-only projections, not writable settings.

The existing `PATCH /api/space/machines/{machine_id}` accepts `hidden_folders`
as a whole replacement list. Omission preserves the list; an empty list clears
only user additions. The same member admission as writable paths applies.
Validation runs on the execution host and delegates overlap policy to
`validate_machine_hidden_folders`; refusals return HTTP 422 with
`detail.code` and `detail.message`. A refused edit changes none of the card's
fields. Launch-time validation remains necessary after a successful save.

## Agent browser Web consumers

The chat Options menu reads and updates the `browser_requested` preference at
`/api/agent-threads/{chat_id}/browser`. The API also accepts an optional
`project_id` query parameter for a project agent that has no row yet. The strict PUT body contains only that
boolean. The preference exists before the chat has messages. Turning it off
deletes the chat's browser profile after the response; an active turn keeps its
browser until it ends. A failed write
triggers a read to reconcile the server value before another change.

Experiment launch requests and Auto-research episode starts send
`browser_requested`. Episode responses expose the persisted preference.
Chat transcript messages and episode tasks expose `browser_status`; the Web
renders unavailable and lost status on the corresponding turn. Experiment
Runs loads its exact episode alongside the timeline for those task statuses.

Machine cards independently GET `/api/space/machines/{machine_id}/browser`.
Their explicit Install action POSTs `{}` to that path's `/install` endpoint
and replaces readiness with the response. These calls never block the machine
list or the rest of a card. Unknown readiness and reason codes retain the
server detail in a generic failure notice.

## Member terminal API

Project terminal routes under `/api/projects/{project_id}/terminals` are:

| Route | Contract |
| --- | --- |
| `GET /repositories` | Repository/start path, machine capability, running Work identities. |
| `GET` | Open sessions and live/idle state. |
| `POST /probe` | Invalidate machine probes and schedule fresh results. |
| `POST` | Open or return the repository's session, or with `worktree_chat` the session on that chat's worktree of it; `require_new: true` returns 409 if one exists, under the manager lock. |
| `DELETE /{session_id}` | End the session. |
| `WS /{session_id}/ws` | Binary PTY output; JSON `input` (`data`), `resize` (`cols`, `rows`), `ended` (with a `reason` when the SSH link dropped), and `detached` (`reason`) when output falls behind. |

HTTP checks membership. WebSocket upgrades independently check identity,
membership, origin, and maintenance, then recheck before input, periodically,
and at a short interval before output. Revocation closes the socket. Unknown
and nonmember projects are indistinguishable. Output checks are interval-based
because synchronous store reads per PTY frame would be costly.

Repository rows expose `eligible`, `unavailable_reason`, machine/backend identity,
`containment`, `os_name`, `probe_state`, and `reason`. Available machines are
`mirrored` or `cooperative`; unavailable ones have null containment. Remote states
are pending, reachable, incapable, unreachable, authentication_failed, and
host_key_failed. Cold reads schedule one probe per machine and return pending;
Refresh or changed machine metadata invalidates the cache. Projection and launch
share capability resolution; mirrored launch failure never downgrades silently.
Space kind does not decide eligibility.

`worktree_chat` answers 404 for another member's private chat and 409 when the chat
has no ready worktree of that repository. Sessions name the chat whose worktree they
are on, and one on another member's private chat is unlisted and refuses End and
attach.

Sessions expose `containment` and `protection_notice`. The Terminal button remains
visible for capable machines, open sessions, or pending/failed remote probes.
Empty projects and unavailable-local-only projects without sessions hide it.
SSH loss ends and removes a session; its diagnostic survives refresh in the open
view, but not departure. Elsewhere, the reason remains in its persisted record.
Opening again creates a new shell, never a silent reconnect.

[Providers and containment](providers-and-containment.md#member-terminals) owns
machine capability and canonical-path refusal; [terminal lifecycle](projects-spaces-and-operations.md#member-terminal-lifecycle)
owns expiry and metadata; [Terminals](interface-and-visual-design.md#terminals)
owns layout and the cooperative-session warning.

## Chat code API

Routes under `/api/projects/{project_id}/chats/{chat_id}/code` read and edit the
folders one chat's agent works in:

| Route | Contract |
| --- | --- |
| `GET` | The repositories: `alias`, `root`, and `worktree` when the folder is the chat's own. |
| `GET /{alias}/files` | `branch`, sorted `files`, and `truncated` past the listing limit. |
| `GET /{alias}/search?query=` | Case-insensitive literal line matches and `truncated`. |
| `GET /{alias}/file?path=&known_sha=` | `sha` and `text`. A null `sha` is a missing file; a null `text` is the version the caller holds. |
| `GET /{alias}/view?path=` | The artifact viewer's inline shell around a Markdown, HTML, image or video file; 404 for any other type. |
| `GET`, `HEAD /{alias}/content?path=` | The file rendered through the [artifact boundary](paper-artifacts-and-result-views.md), or its bytes for an image, video or PDF, up to `CODE_VIEW_MAX_BYTES`. The `ETag` names the file's bytes. |
| `PUT /{alias}/file` | Saves `text` over `expect_sha` and returns the new `sha`. A file that moved answers 409 `code_file_changed` with its current `sha` and `text`. |
| `GET /{alias}/changes` | [`CodeChanges`](../../src/rcp/api/chat_code.py): the branch, its upstream and distance, the staged and not staged files, and `index`, which names the staged content over its commit. |
| `GET /{alias}/diff?path=&staged=` | Unified diff `lines` from the first hunk, `more` for lines left out, and `binary`. |
| `POST /{alias}/stage`, `/unstage` | Moves the named `paths` and returns the new changes, as every action below does. |
| `POST /{alias}/commit` | Commits the staged files with `message` if `index` still names them; otherwise 409 `code_index_changed` with the current `changes`. |
| `POST /{alias}/remote/{action}` | `fetch`, `pull` or `push`. Commits on both sides answer 422 `code_git_diverged`. |

Every repository of the project shows. The one bound to the chat's ready
[worktree](conversations-episodes-and-watchers.md#conversation-worktrees), or to its
Auto-research run's, is that worktree. The server resolves the folder from the chat and
alias, so no request names one. A chat not started yet reads the shared checkouts.
Reads need project membership, and another member's private chat answers 404. Saving
needs write admission. A refused path or file answers 422 with a `code` and `message`,
and an unreachable host 503.

The same `GET` routes under `/api/projects/{project_id}/repositories/code` read the
project's shared checkouts without a chat. They need project membership, never save, and have no changes, diff or Git actions.

[Member code edits](providers-and-containment.md#member-code-edits) owns which files
open and how a save lands; [Code pane](interface-and-visual-design.md#code-pane) owns
the surface.

## Since you last looked

The pull-only digest follows the open graph target and is private to a member.
`GET /api/projects/{id}/digest` reads main; `?branch_id=` reads an existing branch
or returns 404. It returns `cursor`, `mark`, `target`, `needs_you`, `changed`,
`reports`, `changed_node_ids`, and rendered-line `count`.

There is one member mark across targets. Only main offers Caught up, so a branch
cannot acknowledge unseen main lines. Reads never advance a mark. After the
projector baselines main, existing branches, and episodes, a new member starts
at the current event cursor with an empty digest; project cards do not create
marks. Before that checkpoint, GET signals projection and returns `mark: null`,
`cursor: 0`, and no lines; Caught up is 409 and landing counts are zero.

`POST .../digest/caught-up {"seq": ...}` acknowledges only the displayed cursor,
returns `{mark: {seq, marked_at}}`, and never moves backward. Missing marks or
future cursors return 409. Later events remain new; sequence high-water survives
project deletion. This action skips project work admission but keeps maintenance,
membership, origin, and JSON checks. Overview shows `marked_at` in browser time.

Needs you contains the target's new, still-open Proposals, ready/revisit Decisions,
answerable questions, and episodes needing a human. An Auto-research chain is one
branch-named item on main while it needs attention; on its branch the questions,
Proposals, and Decisions appear individually and the run stands for its
orchestrator. Children never become items or surface their parent. Standalone
Experiments use node names. Archived branches contribute no attention.

Changed groups semantic changes by source, assigning each node to its latest
eligible source. First exclude the viewer's direct edits and requested Work turns
already reached by their chat read marker; earlier eligible touches remain.
Unseen completed turns remain until the chat is read. Provider authorship is
unchanged. Removed nodes and changed edge endpoints participate. Main lists only
main changes; unmerged work appears on its branch. `changed_node_ids` includes
only surviving main nodes and is empty on branches. Reports opens the target's
episode/consolidation artifacts; a report whose artifact was deleted leaves the
list and the count. Jobs, failed tasks, ended episodes, memory notes,
and chat messages alone are not lines.

Links open ordinary in-app routes: a run's branch orchestrator, exact Experiment
Runs entry, Inbox item, or consolidation report. Attribution precedence is merge,
consolidation, identified human, ingestion (old Seed and Refresh steps), captured Work, other agent, system,
then unattributed human. Stable source keys do not depend on display titles or
optional task enrichment.
Conversation-source group labels follow the [canonical agent-name rule](conversations-episodes-and-watchers.md#agent-names).
Episode merge groups retain branch labels.

SQLite owns the append-only commit-ordered events and marks. Operational events
commit with their source writes. A background projector follows accepted history,
repairs missed signals, and never writes canonical state. A non-prefix restore
rebaselines that target with one transactional reset; attention and graph-change
rows at/before that reset are ignored, while operational events remain. Requests
never replay or project history, and notification sender state is independent.

Project cards use the same main grouping, bounded by `DIGEST_LANDING_EVENT_LIMIT`;
counts are floors for truncated backlogs and zero for unmarked projects. Full
digests are exact. Events, marks, and projector heads are backed up/restored,
excluded from project transfer, and deleted with project control-plane data.

## Desktop notification delivery

The backend exposes a desktop delivery target through
`POST /api/notifications/devices/desktop`. Personal registration belongs to the
local owner; team registration belongs to the calling member's current session.
Registration is idempotent for that owner/session. A member cannot pull or
acknowledge another session's device, including another of their own sessions.

`GET /api/notifications/devices/{device_id}/pending` returns due, unresolved
items younger than 24 hours. Each item carries its stable notification id and
only a fixed reason code, project name, and hash-route deep link as content.
Links use `#/projects/{project_id}/targets/{target}/{kind}/{item_id}`, with
each value URL-escaped; both episode reasons use `episode` as the link kind.
Chat questions link to their chat (`?view=chats&chat=`), agent-thread items to
`#/agent/{thread_id}`, and Bulletin mentions use the channel query link
described in [Bulletin channels](#bulletin-channels). Comment mentions use the
kind `comment` with the thread id ([Comment API](#comment-api)).
The same pattern names project references with the kinds `artifact`, `node`,
and `paper` (item id `introduction`); `target` is the node's source target.
[Share links](#share-links) also use `chat` (chat id) and `reply` (operation id).
Graph item age starts at its accepted Patch, and terminal episode age starts
at its latest lifecycle update, so downtime does not renew the 24-hour TTL.
`POST /api/notifications/devices/{device_id}/items/{notification_id}` accepts
`status: posted` or `status: failed`. Posted means the native notification
center accepted the request, not proof of display. A failed attempt is retried
with backoff; an unacknowledged attempt remains eligible for retry with the same
id. Success for one device does not settle another device's row.
Each episode item retains its observed health and blocked reason internally;
delivery drops it if the current pair differs, even within the same toggle.

Delivery pulls and acknowledgments authenticate without refreshing the team's
idle session expiry or cookie lifetime. Shell polling must call these endpoints
directly, without an identity-refresh request before each poll.

The Mac shell posts through a small native adapter over
`UNUserNotificationCenter` (`web/src-tauri/src/notifications.m`), not
`tauri-plugin-notification`, which on desktop drops the notification id and
click data and discards delivery errors. The stable notification id is the
request identifier, so a repeat replaces rather than stacks; the deep link rides
in `userInfo`, and a click routes the window to it, including a click that
launches the app. On its first pull after launch, more than three waiting items
post as one summary that opens the app; a summary macOS accepts acknowledges
every item it covers, and a rejected one leaves them for retry.

`GET` and `PATCH /api/projects/{project_id}/notifications` read and update the
calling member's toggles: `proposal`, `decision`, `blocker`,
`episode_needs_action`, `episode_finished`, `consolidation`,
`bulletin_mention`, `comment_mention`, and `agent_thread`. All default on except
`episode_finished`. These routes require project membership. Project Settings
shows every toggle in a **Notifications** card after Machines.

The Web app resolves a notification link once, at load or on a hash change,
into the item's ordinary route: a Proposal, Decision, or Blocker opens the Inbox.
A Decision or Blocker then opens its node detail as soon as the graph holds it,
resolved or not. A pending Proposal scrolls to its card; a resolved one shows
its outcome as a notice. An episode opens its exact run when it is still
listed, else Runs. The link is read
at module load, so a team sign-in in between still continues to it.
A reference link opens the current item: an artifact opens its viewer, a node
opens on its source target, and the paper opens in Paper. A comment link reads
its thread, opens the artifact, Paper file, or chat reply it sits on, and
scrolls to its anchor. An HTML artifact repeats that once its page loads and keeps
the anchor outlined until another thread is chosen. A chat link opens the Chats view on that chat. A reply
link reads its task, opens its chat with `turn=<operation_id>`, and the
transcript scrolls to that reply and flashes it. A reply whose chat is unknown
opens the Chats view alone. Copy reference writes the full URL. The chat
composer turns a same-project reference link into a reference chip.

## Phone push delivery

Phones use standard Web Push with VAPID. `GET /api/notifications/web-push/key`
returns the space's application server key; the signing key lives in SQLite,
so it is part of every backup, and restore keeps it while detaching every
device. A missing key is never silently replaced while phones still depend on
it. No Apple or Google account is involved, and the server needs no public
address. Encryption and signing use `cryptography` sent through the existing
`httpx`, not `pywebpush`, which would add `requests` and `aiohttp`.

`POST /api/notifications/devices/web-push` takes the browser's
`PushSubscription.toJSON()` shape and binds it to the calling team session,
replacing that session's previous phone. A personal space refuses it on the
owner API. The endpoint must be `https` on the default port at an allowlisted
push service, and every resolved address must be public; anything else is
refused before a connection. A resolver outage is not a refusal: registration
answers 503 and a queued send retries. The request's HTTPS `Origin` becomes the VAPID
subject. Each send validates again, connects to the checked address with TLS
verified against the push service's name, and never follows a redirect.

The sender loop delivers due phone items with the same qualification, TTL, and
backoff as the desktop pull, requalifying each item and rereading the
subscription just before its send. The stable notification id is the `Topic`. A 2xx
reply means the push service accepted the message; display is best effort. A
404 or 410 deletes the device, 429 and 5xx retry (honoring `Retry-After`), and
any other reply drops the item and marks the device Delivery failed.
`GET /api/notifications/devices` lists the caller's devices.
`POST /api/notifications/devices/{device_id}/test` sends one test push now and
sets the device status from its outcome. `DELETE
/api/notifications/devices/{device_id}` removes the caller's own device of
either kind. The encrypted payload holds the notification id, reason code,
project name, and, for a device that may open items, the deep link.

A personal space pairs notify-only phones instead. `POST
/api/notifications/phone-pairings` issues one code in the team device-code
format, with the same expiry and lockout, and withdraws any earlier live code.
While a code is live the backend serves a separate loopback listener on port
8422; it stops once no code is live. The person routes one HTTPS name to it,
for example `tailscale serve`. That listener never reaches the owner API: it
serves only the pairing page, the web-app manifest, the service worker, its
icons, the public key, and `POST /api/register`, which redeems the code and
registers the subscription in one transaction. Redemption creates no session
and returns nothing that grants read access; the phone's payload has no deep
link. Restore voids every code along with every device.

## API composition and mutation boundary

One FastAPI backend serves JSON and the built React/Vite app; Tauri starts or
reuses it. `api/app.py` owns composition, dispatch, startup recovery, and watcher
runtime. Routes resolve identity/membership, validate and stage intent, then
call the concrete owner. Canonical mutation follows
[design invariants](../design.md#cross-cutting-invariants).

Graph mutation responses atomically project target, head, graph, Experiment
controls, guidance validity, transition/ruleset identity, primary question,
counts, and causal/attention inputs from one final state. Previews are explicitly
noncanonical and name their base head/ruleset. Backend-only derivations belong in
these projections; UI inputs such as the trust lens stay client-side.
`web/src/core/types.ts` restates shapes, using opaque lifecycle types to prevent
raw-status branching.

The Web client turns a refusal into one sentence where it reads the error
body, in `apiError`: a known stable `code` reads as its shared reason, else the
route's `message` or string `detail`, else a plain sentence naming the status.
A notice never shows a raw JSON body.

Attention publishes exact Proposal, Decision, and asserted-open-Blocker ids,
plus `stale_proposal_ids`, the pending Proposals the Sync gate would withdraw,
and its subset `refreshable_proposal_ids` that ordinary Work can re-file, and
`stale_edge_ids`, the
[stale assessments](graph-history-and-transitions.md#stale-assessments).
A display cache written before one of these staleness fields existed takes all
three from the graph it carries.
Proposal action lines include removed incident relations and `before`/`text`
field values. Counts use that membership. Inbox, Overview, and Runs map the
projection, never reapply predicates. Backend previews carry candidate membership;
rule-inert drafts retain the current membership. Missing/malformed membership,
action sets, graph member types, or inconsistent counts invalidate a snapshot.

Experiment controls publish budgets, reasons, history, health, recommendation,
Runs section, liveness, Stop state, exact Start/Resume/Retry/provider-switch/report
offers, and human-closed node state. Runtime, parent, tasks, budget, and report
come from one SQLite snapshot. Task polling cannot override it. Recovery binds
the named operation and disappears if its row is unavailable. A candidate graph
must be synced before Start; a rule-inert prose draft needs no such fence.
Snapshots also publish canonical mutation availability.

Reads are start-order fenced per project/target even at equal revision. New reads,
settings saves, and Sync fence older graph/control responses. Every branch route
proves project and episode ownership; branch id alone grants no lookup. Both
Experiment and Auto-research branches support lists, targets, indexes, Research,
Inbox, Chats, and merge eligibility.

Graph, snapshot, history, Sync/preview, and ordinary chat/task routes take optional
`branch_id`; omission selects main, except project-wide task/watcher lists retain
their all-target default. Snapshots include `graph_target`, exact `graph_head`,
and `graph_changes` (null on main). A legacy cache missing the transition id keeps
the client's known id at that revision. `graph/changes?branch_id=...` returns one
coherent base-to-head semantic delta, neighbors, values, and Patch/task provenance.

Durable display caches are main-only; branch cached-snapshot reads explicitly
miss. Authoritative branch reads validate without repairing/publishing graph
outputs and fail if refresh is unavailable. Target resources never replace each
other. An active merge makes graph mutation unavailable, rejects Sync/new writers,
and fences new Discuss runs on the reserved binding through cleanup.

## Human question API and cards

Project members read shared questions; private-thread questions are visible only
to their owner. Reads use
`GET /api/projects/{project_id}/chats/{chat_id}/questions` and
`GET /api/projects/{project_id}/episodes/{episode_id}/questions`. Episode lists
include predecessor questions without changing their origin, excluding pending
parent-held questions. A chat list also includes episode questions whose asking
turn ran in that chat, so an Experiment runner's ask shows as a card in its chat. Each question
publishes its id, owner and asking operation, origin capability, text, choices,
multiple-selection flag, state, answer, chosen choices, human resolver and time,
creation time, `withdrawn_readonly`, the server's `can_answer` offer,
`answer_continues`, and `agent_waiting`. `answer_continues` is `turns` on the last
open card of an episode that ended other than by Stop, `ending` while that
episode still settles, and otherwise null. The latter is true for an open, non-withdrawn question whose last
pending ask round arrived less than 10 seconds ago, using the server's monotonic
clock. This process-local freshness tolerates the remote mailbox polling cadence.
Open questions whose asking turn has settled, and orchestrator questions, project
as `parked`.

The response exposes `held_by`, `held_at`, `handed_by`, `answered_by` and
`can_send_back`. Display `question` and `details` use the parent's replacements
when present; `asked_question` and `asked_details` preserve replaced originals.
A private parent's replacements come from its owner's context, so only that owner
reads them; other members, and the project digest, see the original.
`can_answer` requires human holding. Open-card watermarks include holder-change
time; resource versions track holder and time. Parent-held rows are absent from
card reads, episode questions, Needs you, Runs health, Bulletin, digest and push.
Notification observation and delivery verify the current holder and hand-over
occurrence. Legacy null holder times retain the original outbox identity.

`POST .../questions/{question_id}/send-back` accepts an empty body and uses answer
access gates. It refuses nonchildren (`question_not_child`), another member's
private parent (`question_private`), non-human holds
(`question_with_agent`), closed/archived parents (`thread_closed`, `chat_archived`)
and required continuation (`question_needs_continuation`), each as 409. The
transition removes the card from all member surfaces and invalidates its
notification occurrence. Repeating a completed Send back returns the question
unchanged, so a retried tap succeeds.
The [parent mailbox contract](conversations-episodes-and-watchers.md#work-started-episodes) owns the
hold bound, escalation and answer provenance.

`POST /api/projects/{project_id}/questions/{question_id}/answer` accepts
`answer` text and `choices`, plus `invocation_ceiling` and a `request_id` that a
`turns` card requires: the answer then creates the episode's continuation, as
**Add turns** does. Answering a `turns` card without both returns 409
`question_continuation_required`. If the continuation cannot start, the answer
reopens and the error is returned. A retry once a continuation began after the
answer replays the answer and adds no turns. A card whose
episode still settles refuses with `episode_still_ending`. The store validates
the answer and records the authenticated human. An exact retry is idempotent; a conflicting resolution or
a withdrawn question returns 409. The endpoint enforces the store's resolution
rules independently of the displayed offer. Both a new answer and an exact retry
call the idempotent chat/Experiment answer reconciler, or record orchestrator
answer mail and invoke ordinary mail delivery. Immediate delivery failures are
logged with the question id and exception; the committed answer remains a
successful response. An exact retry or durable reconciliation retries delivery.
Answer input cannot change the original capability, scope, graph target, or mode.
The strict request rejects additional fields.
`POST .../questions/{question_id}/dismiss` accepts an empty object, resolves the
card only, and never wakes an owner.

Approval questions add `card: {request_id, kind, action, pinned, pinned_sha256,
expires_at, state, result, shelved_at, revised_at, revised_by,
revised_operation_id, run_here_operation_id}`. The server owns `state`, in this
precedence: `expired`; `running_here` or `ran_here` for a card a Run in this chat
settled; `running` once a tap claims the card, which stays after it settles, so a
client reads `result` first for the outcome; `parked`; `pending`.
`revised_by` is `{kind: "agent" | "member", name}`, and a member's also carries
`user_id`;
`result` carries only `outcome`, `rejected` and `reason`. Ordinary answer and dismiss
return `409 approval_card` for these questions. The owner, or for a shared-chat
plan card any member `plan_card_actor` admits, resolves through
`POST /api/approval-cards/{question_id}` with
`{decision: "approve" | "decline" | "park" | "unpark" | "save" | "run_here", pinned_sha256,
start?}`; approving a plan card requires `start`. `park`, `unpark` and `save` are plan
card decisions that write the member's `start` fields into the card without
settling it and return `{outcome: "parked" | "unparked" | "saved", pinned_sha256}` with the
new hash; `save` without `start` answers `422 start_required`. `run_here`, the
decision behind Run in this chat, is an Experiment plan card's and requires
`start` (`422 experiment_start_required`). Another kind answers
`422 decision_not_available`. A Run in this chat message longer than the chat
queue's limit answers `422 run_here_too_long`, and a card whose chat no longer
exists answers `409 run_here_chat_unavailable`; both leave the card open.
Approve and decline accept parked cards. The response is
`{outcome: "approved" | "declined" | "stale" | "failed" | "expired" | "run_here", result?, reason?}`.
A presented hash the card no longer carries returns `409 plan_revised` and
leaves the card open;
a second tap returns `409 card_taken`. A declined card that approves a
Proposal adds `rejected` (and `reason` when false) unless the Proposal was
already decided. A derived Proposal card decides through
`POST /api/approval-cards/proposals/{project_id}/{proposal_id:path}` with
`{decision: "approved" | "rejected", branch_id?: string}`, where a null or absent
`branch_id` means main; ids contain slashes, so the web encodes
them. It returns `{proposal_id, status}`, `409 proposal_decided` with its
`status` when the Proposal is decided or withdrawn, `409 proposal_stale` when
approving a stale one (a stale one can still be rejected), `409 graph_changed`, admission and fence
refusals, 403, 404, 422 or 503. The
[authority spec](authority-and-proposals.md#private-thread-approval-cards) owns
pinning, admission and delivery.

Node and project chats show every question card in the transcript scroll, the
chat's own in its turn, after the turn's answer while it waits on the member, and its runs' at the time they became the member's;
resolved ones are read-only. The composer retains its steering behavior.
A single choice submits immediately; multiple choices use toggles and explicit
submission. Free text remains available with either choice format, and
Cmd+Enter (Ctrl+Enter) in it submits like the submit control. A parked
chat answer with no running turn names its continuation on its submit control,
matching the asking turn's capability: Work, or Discuss for a question a
historical Discuss turn asked.
Experiment and Auto-research detail show the same cards; a `turns` card adds an
**Add turns** field beside Answer, and cards a Stop withdrew retain their history
with an **Episode ended** state, as do legacy relay copies. Chat and episode views select
questions from the shared project resource, refreshed by its watermark,
including an episode's status or ending change, and invalidated by question
commands. Fresh pending rounds show a cobalt **Agent is waiting**
pill; otherwise the open card shows **Needs you**.
Question notifications open the corresponding chat or expanded episode view.

## Episode merge API

`POST /api/projects/{project_id}/episodes/{episode_id}/merge` resolves the
isolation owner from any member. It also accepts a code-only owner. The optional
body names `target_branch`, `history_mode` (`merge` or `squash`),
`remove_worktree`, `delete_code_branch`, `archive_graph_branch`, and
`keep_branch_open`, and optional UUID `request_id`. A keyed request binds its
resolved isolation owner, acting member, normalized choices, attempt, and accepted
task. An identical retry returns that accepted task, including after a later
attempt; changed choices or actor conflict. `accepted_merge_task` identifies this
request's task while the rest of the response describes the current episode.
If that request still owns an incomplete reservation, its retry reconciles the
recorded attempt before replaying acceptance. A historical request never resumes
a newer attempt.
Agent-landed code retains the first verified target commit and tree before cleanup;
later target advances do not rewrite that request's delivery proof.
Unkeyed clients retain their existing behavior. A fresh keyed request that only
settles an earlier attempt returns `episode_merge_previous_attempt_settled` rather
than accepting that older task under a new identity. Cleanup defaults to all
three steps. Squash disallows Keep
branch open. Deleting the code branch requires worktree removal and delivery.
Merge stays human-dispatched. A clean merge runs without a provider turn.
Episode responses include the server-owned `can_merge` offer (see
[Runs projection](auto-research-and-branch-merge.md#runs-projection)) and the
owner's nullable `isolation_state`. The state carries
the reservation, attempt phase, recorded cleanup steps and errors, delivered
code commit and target, squash commit, and graph archive flag. Graph receipts
remain the independent graph delivery record.

`GET /api/projects/{project_id}/episodes/{episode_id}/merge-preview` accepts an
optional `target_branch`. It recomputes `MergePreview`; no preview is stored.
The response contains `delivered_baseline`, a `graph` object with the counts
`direct`, `conflicts`, and `reviews` (one per connected review group) and per-path
`paths`, an optional `code` status, and `needs_agent`. Each path names its entity, id, and
field path (`$` for whole-entity presence), its base, branch, and destination
(`main`) values, and the plan's `delivered`, `conflict`, `needs_agent`, and
`needs_proposal`, all from the same merge plan. `needs_agent` is true when the
plan has a conflict or a review group, or code conflicts. Code reports its
repository alias, source and target branches, commits ahead, leftovers, and
conflict files. Its status is `clean`, `conflict`, `already_merged`,
`target_dirty`, or `target_missing`.

`POST /api/projects/{project_id}/episodes/{episode_id}/cleanup` accepts the
three cleanup choices and `confirm_discard`. Unmerged removal or graph archive
requires that confirmation. Each step is recorded and retryable. Graph archive
only hides the branch's ended episodes from the default episode list; a live
episode stays listed so its Stop remains reachable. The list query
`include_archived_branches=true` includes it again. Explicit episode and branch
reads remain available, and Patch history is unchanged. The default episode
list is the 50 most recent plus every live episode, retained archives, and the
current member of every Auto-research chain, so each orchestrator card in Agents
has its episode.

Merge and cleanup pause on the
[job gate](machines-and-compute.md#episode-merge-and-removal-gate): a live or
unobservable job returns 409 with a `jobs` list, and resending with
`confirm_unfinished_jobs: true` proceeds.

## Compute setup and job APIs

Project machine entries carry `machine_id`, `removable` (no repository lives on
it and it is not the base), the space card's `compute` block, and live
`compute_probes`, one `ComputeBackendProbe` or null per route. Name, host and
account come from the space card list. Both are read from the card and storage
even when the graph snapshot is cached. Project Settings saves no machine
settings. A repository entry's `machine` is a card id or `""`.
`POST /api/projects/{project_id}/machines` takes `{machine_id}` (404 for a card
the space lacks) and appends it to the manifest through the state workspace.
`DELETE /api/projects/{project_id}/machines/{machine_id}` uses project write
admission, refuses with 422 a machine a repository lives on, and returns the
project snapshot; the space card stays.
`POST /api/projects/{project_id}/machines/{machine_id}/compute/check` uses
project write admission, re-probes every route that machine offers, and
returns both route slots.
`GET /api/projects/{project_id}/machines/{machine_id}/browser` returns the
browser readiness of that machine's execution account; the composer reads it
while a chat's Browser toggle is on and warns when it is not ready.

`GET /api/projects/{project_id}/watchers` supplies the external job rows for both
scheduler and helper work. Every external row includes its required shell check,
log path and cwd, optional cancel command, check state/diagnostic, and cancellation
requester/time/diagnostic. The backend exports `can_cancel`; the browser does not
derive it from watcher status. There is no separate compute-job list request.
Without `branch_id` the list carries every target's rows. With `branch_id` it
carries that target's rows, or every target's with `all_targets=true`, which a
branch view's Runs uses for sibling loops. `can_stop_watching` is true only for
a live external observer whose Experiment episode has ended, on whichever target
it was armed. `POST /api/projects/{project_id}/watchers/{watcher_id}/stop`
retires that observer and leaves its job running; any other watcher returns 409,
and a missing or foreign-project one 404.

`POST /api/projects/{project_id}/watchers/{watcher_id}/cancel` requires project
write admission and an attributed human. A missing or foreign-project watcher
returns 404. The route claims the Cancel only while the watcher is open, its
check is neither removed nor completed, it has a cancel command, and no earlier
Cancel is pending without an error. Otherwise it returns 409, including a repeat
after an accepted Cancel. A claimed Cancel runs the saved command once, with no
precheck. Success ends the watcher with status `stopped` and `stopped_by`
`human`. A failure records `cancel_error`, and Cancel stays offered.

`GET /api/agent-threads/{thread_id}/watchers` lists the same rows for one agent,
keyed by its agent id, so a Space agent's jobs show in its chat.
`POST /api/agent-threads/{thread_id}/watchers/{watcher_id}/cancel` is the same
Cancel for a member who can see that agent; a watcher of another agent returns
404, and a project agent's Cancel keeps project write admission. The project
Cancel route stays as an alias.

The machine card's Compute fold holds **Slurm**, helper `jobs_root`, and the
access hint; RCP exposes no resource-argument inputs. Each saves on its own.
Runs offers **Check again** through
`POST .../machines/{machine_id}/compute/check`. Each stored probe supplies
its own label, tone, and diagnostic.

Chat and Experiment use the existing watcher refreshes to show one external job
row. It displays the log path, observation state, check diagnostic, and Cancel
history. Human Cancel follows the backend's capability even for a stopped
watcher, independent of graph read-only mode; the API enforces project write
admission. The immediate action response updates its row without adding a
second job-list polling lifecycle.

## Atomic client project snapshots

The Web client holds one atomic `graph` resource per project and ref. Graph,
control, guidance, attention, and head are accepted together, including control
changes at an equal graph revision. History and the parameterized transition
manifest use the same graph watermark. The client never overlays a new graph on
an old control map and never implements transition rules. Human drafts and
preview coordination remain local per ref and reconcile against accepted data.
Chats, watchers, episode indexes and entity timelines use their own resources;
transcripts are keyed by their owning ref. Merge previews remain demand-only,
keyed by the episode, target, and preview inputs.

Human edits that the backend manifest proves rule-inert may update a local draft
immediately. A possible trigger, absent manifest, or stale tag previews through
the backend. A preview conflict retains the invalid edit and last valid draft
separately. Sync revalidates the complete batch against the live canonical target
and commits once or not at all.

Human Sync accepts built-in and active custom nodes through the existing
`custom_nodes` collection, plus `added_edges` and `removed_edge_ids`. Preview and
commit share the same backend owner. A draft of node edits and new nodes rebases onto
the live head: each edited node carries its own base, and only that node moving
refuses it, so agents writing elsewhere never block a member's Sync. Proposal judgments,
edge changes, node removals and ontology edits keep the draft's exact base revision. Edge replacements
remove the old edge before creating its replacement in the same transition;
layers are resolved by the backend. The membership-protected `graph-edit-options`
endpoint publishes built-in relation names with their endpoint types and
same-type rule, Evidence-assessment requirements and node ID prefixes from
backend rules without replaying project history. The
client reads custom relations from the displayed ontology; backend preview completes
new node defaults and resolves edge layers. A draft with edge
changes retains its original edge-edit revision across refresh/reload; it cannot
silently rebase connection edits onto a newer graph.
These controls remain human-only and add no WebMCP graph-writing tool.

Resolved/superseded Blockers remain canonical but are omitted from active
Research-flow and attention projections. Stale Experiment summaries and next
actions are labelled historical and never rendered as current guidance.

## Revision observation and drafts

One store per backend/member holds resources keyed by project, resource, and
applicable ref/entity/query. Feature-owned profiles supply fetch and reconciliation;
components select from that store. Tabs retain UI state only: selections, panels,
drafts, scroll, and editor generations. Each open tab subscribes to its current
ref; other visited refs stay dormant until reopened. There is no count cap or
unvisited-ref warming. Closing a tab releases its resources.

One completion-scheduled watermark request sends the complete open set. Active
projects are due every beat, hidden projects every third beat, and expired
deadlines immediately. A run open on the space Agent page holds its project, which
then beats as the active one without an open tab. A beat is one second, or 300 ms while the open agent thread's
turn runs or a tapped card run awaits its read. Only one request runs at a time, with a 15-second
browser timeout, which also covers time queued behind the browser's
per-origin connection limit, and failure backoff of 3, 6, 12, then 30 seconds. A resource is marked
stale, and the backend-contact mark shows, only after
`RESOURCE_STALE_AFTER_FAILURES` (3) consecutive failed reads or watermark
requests, so a short network wobble retries silently and header retries appear
only when a human click may be needed. A timed-out watermark request fails no
entry; it only backs off and counts toward the mark. A one-shot lookup still fails
on its first error. Hidden pages
pause; becoming visible coalesces validation. Payload reads use three slots,
at most one for background work, with active priority and aging to prevent
starvation. A new presentation entry withholds retained payloads synchronously,
including the first render before effects. Backend/member, project, ref, tab, and
selected entity identify the entry. A watermark request issued after entry must
validate its resources. A matching epoch/version admits accepted cache; otherwise
the entry waits for the matching payload. An older in-flight observation cannot
admit it. Independent shared owners keep separate entries. Failure shows loading
or an error with retry, never a previous saved view. Ordinary active polling keeps
the admitted view, drafts, and focus; a backend epoch change requires admission
again. Two exceptions apply. Returning to the project entry last left, or to a kept
agent view, admits its current-epoch values at once and revalidates them in place,
so the cached-panel edit lock does not apply. The other covers every view the member
already saw in this backend epoch. A presentation started with `showCached` exposes each id's current-epoch
cache before admission while its status stays loading. Agent views (transcripts,
cards, task progress) always use it, and the project panel uses it for any entry
it has shown before, so returning to a tab, a view, or a chat paints its cached
values at once while the usual reads revalidate it in place. Graph edits stay
disabled until the panel is admitted. The project barrier uses these same rules
for the whole panel, and direct chat transcript reads also participate.

Every read captures its immutable key, lifecycle generation, and start sequence;
only a matching read commits. Observed and committed tokens are separate: failed
or superseded reads keep their refresh debt. Epoch changes fence all resources
and clear both tokens. Backend/member changes reset the store. Unavailable
projects lose route, tab, resources, and viewport. After admission, contact
failures preserve the active data
with an accessible stale marker; remote-sync health has its own marker.

All open tabs watch project-wide task status; only the active tab watches progress
and displayed task details. Other resources have their own tokens/profiles. Task
completion does not trigger a reload bundle. Paper is an ordinary profile reading
the live tree and the member's Paper chats. Source text and durable
acknowledgements belong to the
[live editor](paper-artifacts-and-result-views.md#editing). Paper links use
`paper_file=<stable file id>` to select a file, including in an already-open editor.

Commands fence affected reads and install operation-id pending overlays;
conflicting commands serialize. Success replaces the overlay with the response;
a definite failure removes only that overlay and offers retry without losing
newer state or typed text. Ambiguous chat sends retain their card and idempotency
key for Resend; ambiguous task actions reread the task and retain the key, rather
than claim failure. Reads cannot regress behind accepted mutation responses.

**Why:** One resource owner and one acceptance rule prevent active/hidden tabs,
restored UI state, and late target reads from overwriting each other. Status-only
subscriptions keep progress from causing hidden-tab traffic.

Draft previews are demand-only and input-keyed. PTY sockets, artifact execution
and viewer live data, voice watches, and the landing Runs ledger stay outside
this refresh loop. Explicit probes and mutations publish or invalidate resources.
A staged node stays committable if its canonical revision did not move; otherwise
it is behind and excluded from Sync until edited or an incoming field is
reversibly swapped in. Paper uses its whole-document equivalent. Display caches
are never canonical input. When a graph-capable turn closes, RCP rebuilds the main
display cache from canonical state, replacing a missing or invalid one too.
A Patch's graph token moves before that rebuild, so a project read replays canonical
state when the cache was built from less of the Patch log than is published. The client
keeps what it reads under a token until the token moves again. A cache records the log
head read before its snapshot was built, so a commit during the build still counts as newer.
Committed branch merges, including agentless and no-change deliveries, use
[durable merge settlement](auto-research-and-branch-merge.md#semantic-rebase-and-merge)
to publish attention as well as the graph before recording publication complete.

## Project index and identity

The index leads with project cards, then a space Runs ledger across visible
projects. Backend projections select Experiment parents and Auto-research chains,
health/section, project identity, and exact routes. Needs Action/In progress mix
modes newest first; Completed folds by mode and keeps seven days without deleting
records. Exact Auto-research parents outside bounded lists are fetched separately.

Project cards carry `group_id`, and `GET /api/project-groups` lists the
[groups](projects-spaces-and-operations.md#project-groups) the caller sees, so
empty groups appear too. The index shows each group as one box-set tile, the
size of a cover, with a strip of its projects' cover colours. Opening a tile
shows that group's shelf, whose breadcrumb leads back to the space; the open
group lives in the URL hash. Dragging a cover onto a tile moves the project into
that group, and dropping it on the breadcrumb takes it out. The cover menu's
**Move to group** does the same without dragging, for phones. `POST`/`PATCH`/
`DELETE /api/project-groups[/{id}]` create, rename, and delete (409 while not
empty); `PUT /api/projects/{id}/group` moves one project.

The header profile card edits display name, shows a copyable user id, and links
to Space Settings' Members (team) and Devices panes, with their counts. A personal
space's card also names saved team spaces and offers Add team space.
An unnamed personal owner's Sign in names their durable identity; authentication
is separate. Team members manage their credential through the team boundary.
Pending invitations appear here. The space home re-reads them every minute
and when the window regains focus. Its Refresh button, left of Space settings,
re-reads the project index and invitations at once. Membership-hidden projects never appear locked;
access loss closes their tabs and returns to index.

Space Settings → Devices lists the member's unexpired sessions, refreshing on open
and revoke. Current device uses Logout, never Revoke. `GET
/api/team/sessions` returns `session_id`, label, creation/last-seen/expiry times,
`is_current`, and backend `can_revoke`. Public ids are random UUIDs unrelated to
secrets; listing does not renew other sessions. `POST .../sessions/{id}/revoke`
returns `{ok: true}`; unknown/expired/foreign ids share 404, current returns 409.
These routes are 404 in personal spaces and retain auth/origin checks.

Connect a device POSTs `/api/team/devices/pairings`. One live code per member
replaces the previous unused one. Codes have ten unambiguous characters, display
as `ABCD-EFGHJK`, expire in ten minutes, are single use, lock after five failures,
and store only secret hashes. Ending the issuing session revokes its code.
Connect a device opens a numbered guide: install Tailscale, get the operator's
share, then Show code. The visible code polls `.../pairings/{id}` for waiting/consumed/expired/revoked/locked;
consumed refreshes Devices.

Operator `access_url` in `/etc/rcp/team.toml` (source: `RCP_TEAM_ACCESS_URL`) is a
read-only HTTPS origin. GET `/api/team/space` returns it; PATCH changes only name;
doctor reports `team_access_url`. Configured codes include
`connect_url = <access_url>/#pair=<code>` for QR; otherwise the card names setup.
See [device pairing](../device-pairing.md) for the operator/member journey.

Without an operator address, phone access gives one. Any member may turn it on.
Start downloads Tailscale's checksum-pinned standalone binaries into
`<data>/phone-access/bin` when they are missing, as the service account. The
backend runs `tailscaled` as its own child in userspace networking, with state,
socket and the Tailscale API access token under `<data>/phone-access/`. The token file is 0600 and no route returns
it. `GET /api/team/phone-access`, `POST .../start` and `PUT .../token {token}`
return `{status, login_url, address}`. An operator address on a `.ts.net` host
keeps the operator's node: status is `needs_token` or `ready` with that address,
start is 409, and the token is checked by finding a device of that name in the
token's tailnet, which invites then share. Status is `operator` for any other
operator address (start is then 409), `off` when the binaries or the node's state
are absent, `signing_in` with Tailscale's `login_url`, `needs_token` and `ready`
with the `https://<node>.ts.net` `address`, or `unreachable` when the node does not
answer, is not running, or Serve fails. Start brings the node back after a
failure; a failed download or daemon start is 503 with the reason. A
running node serves the backend port over HTTPS once per daemon start. Backend
startup resumes a node whose binaries and state exist. The token is checked against
Tailscale's device API before it is stored. `POST .../invites` returns
`{invite_url}`: a single-use device share invite for the node, which the member
accepts in their own Tailscale account. A running node's address is the team
address for `connect_url`, share links and `GET /api/team/space`, and the
request host guard accepts its authority while the node runs. Forwarded headers
still grant nothing.

Public `POST /api/team/devices/pair` accepts Device code and required Name this
device, creates an ordinary labelled session, and sets the exchange cookie.
It neither receives nor returns the permanent token or needs shell negotiation.
Public enrollment/exchange body bounds apply. Failure codes are 401 invalid,
409 used, 410 expired, 429 locked. Login also offers team-token sign-in.
Session exchange accepts optional untrusted `label` <=80 characters, defaulting
to Unnamed device without fingerprint inference. There is no rename route.

The desktop retains one session per saved connection. Keychain stores only its
cookie secret (not the oversized Set-Cookie line), alongside the member token.
Native launch, Reconnect, and requests verify identity; only 401 triggers exchange.
Forgetting discards the local copy; the server session expires or is revoked.

Personal Devices instead lists notification targets (This Mac/notify-only phones)
with Remove and Connect a phone. Team rows show notification on/off/Delivery failed;
only the current device offers Turn on/off/Test. Native uses macOS notifications,
browsers Web Push, with permission requested only on tap. Unsupported browsers
get Home Screen guidance. Visits re-register live subscriptions and remove server
registrations whose browser subscription is gone.

## Confirmed team desktop target

The macOS desktop groups personal projects and saved team connections on its
local index. Each connection holds nonsecret routing, expected `space_id`,
compatibility metadata, and bounded cached cards. Permanent tokens stay in the OS
credential store, never URLs, page storage, registry JSON, logs, or command output.
**Add team space** opens the SSH tunnel, checks identity, then enrolls with a code
and name or exchanges an existing token. Native storage captures issued tokens;
the secret field and IPC request are cleared after that operation.

The saved rows are listed when the app starts and kept across index visits, so the
index paints them on its first frame. A row being checked keeps its **Open team
space** action in place, inert, and a row already available stays available while
it is checked again.

Before enrollment, token exchange, project-card reads, or cookie installation,
the shell negotiates the highest overlap of inclusive integer protocol ranges
and requires the exact echoed integer. Missing/mismatched negotiation or changed
`space_id` refuses the connection; diagnostics name both source commits and a
compatible release/update path. Semantic versions and commit order are not the
protocol. Personal work remains usable; unavailable team cards remain labelled.

Desktop supports `[3, 8]`, server `[1, 8]`. Protocol 1 forbids team deletion;
2 permits deletion only with negotiated support and the exact confirmation;
3 adds optional reviewed `source_commit` and `rcp-transfer-v2` Git archives,
while accepting omitted commits/v1 archives; 4 through 7 carried record
versions 2 through 7. Protocol 8 carries only `record_schema_version=8`, whose
records name space machine cards by id instead of host aliases. The source names
no machines; the target request places each repository on one of its own cards.
Servers write and accept only version 8, so the desktop relays a transfer only
over protocol 8. It refuses preparation, before any target mutation, when the
negotiated protocol lacks the source's record version, so a new record
version needs a new protocol. Archive-free transfers retain prior bytes; incompatible peers refuse preparation before source release.
Breaking contracts get a new immutable version; retirement is explicit.
The range governs native bootstrap and relay, not server operations, provider
work, or the server-served Web/API. Negotiation is live, never durable authority.
Registry version 3 migrates version 2 without changing identity, routing, cards,
operator metadata, or Keychain references. Unknown versions/fields fail closed,
except cached cards and extensible sign-in responses. Cards keep id, name, and
attention count, ignore other fields, and are dropped to fit the size bound;
server display text cannot fail a connection.

Each space serves its own index. Leaving a project returns there; **Exit team
space** on the team index reloads the personal backend. Only the personal index
shows multiple spaces. HTML uses `Cache-Control: no-cache` with ETag validation
so reload/entry sees updates; hashed assets retain normal caching.

The shell runs `/usr/bin/ssh` directly with argv, batch authentication, no remote
command/TTY, exit-on-forward-failure, bounded timers, keepalives, no control
sharing/backgrounding, and one loopback forward to the configured server port.
Existing SSH config/agent supplies host and key policy; RCP never prompts for an
SSH password. A dual-stack loopback TLS listener forwards only to that private
SSH listener. Healthy tunnels are reused only while origin, target, and port
match; failed/changed tunnels back off before replacement. A team page starts
that reconnect only when fetch itself fails to reach the server; a timed-out or
cancelled request is not an outage.

Each saved connection has a stable origin:
`https://rcp-<connection-id-without-hyphens>.rcp.localhost:<local-port>`.
The main window admits the personal backend, applicable Vite origin, and exact
validated saved HTTPS origins. A bounded Tauri hostname capability is not
navigation authority. The backend recognizes only the corresponding generated
HTTPS Origin over its private HTTP tunnel boundary.
A reconnect rebinds that same local port at once, even while the closed
connections of the last tunnel linger in TIME_WAIT; a live listener still refuses
the bind.

One desktop certificate/private-key pair lives in an authenticated encrypted
0600 file; only its 32-byte AES-256-GCM sealing key is in Keychain. Apple's signed
Keychain tool carries the key through pipes, never argv, using its stable tool
ACL. The version-4 record holds expiration; its 365-day non-CA leaf covers
`*.rcp.localhost`, includes TLS server/key usage, and rotates atomically in its
last seven days. Valid older records are reissued; malformed, unauthenticated,
unknown-version, or partial file/key pairs fail startup. New identity is generated
only when both halves are absent. Exact old `.localhost` registry origins migrate
without replacing connection identity or credentials.

WKWebView trusts only the pinned leaf after hostname, validity, and server-use
checks. ATS has a narrow exception for `rcp.localhost` and its direct subdomains;
there is no system trust installation or HTTP app navigation. Each TLS listener
rejects another team's SNI before opening upstream. Team tokens have a versioned
credential-store service and a distinct account per connection.

**Why:** Cookies ignore ports, and WKWebView requires HTTPS for the Secure team
cookie. Distinct hosts isolate sessions; `*.rcp.localhost` gives a normal one-label
wildcard. Exact origin, certificate pin, and per-listener SNI checks serve separate
purposes. The tool ACL survives unsigned rebuilds but gives no same-account read
isolation, for source or prebuilt apps; app-bound credentials need a stable
signing identity.

Tunnel admission closes before removal, Quit, or Update drains children. Failed
lifecycle work reopens admission only on return to service; unconfirmed cleanup
retains ownership for retry/diagnostics. Personal pages can connect any saved row;
a team page can reconnect only its own. Native Reconnect is single-flight with
capped backoff, then rechecks identity without restarting the remote service.
A recovered tunnel, Dock reopen, or notification revalidates the shown project
through one immediate watermark beat; the page stays interactive, and only a ref
switch holds it inert.

Backend contact failure keeps the rendered page beneath a blocking overlay,
preserving panels, scroll, and text. Same version/instance/data-directory/space
recovery reconciles normally; changed identity requires explicit reconnect and
a fresh project open. A changed watermark epoch reverifies identity, so a restart
offers Reconnect before the next write. A write the instance fence refuses
(409 `backend_instance_replaced`) admits nothing: the composer keeps its text,
and Reconnect reopens the chat the route names. Ordinary browsers can use a
reachable team UI but cannot own tunnels, credentials, multi-space routing, or
native commands, and do not offer Add team space.

A page leaving through a space switch does not report the reads the switch
cancels. The switch commands mark the exit before navigating. If the page is still
shown when the exit window closes, the held failures surface as usual and count as
transport failures.

**Why:** WebKit rejects a leaving page's in-flight reads as network failures while
that page is still on screen. Reporting them flashed error notices on every space
switch and started tunnel recovery for a tunnel that was fine.

One project wizard offers **Use an existing checkout personally**, **Create a
shared team project**, and **Move an existing personal project to a team**.
Project cards and Settings can preselect Move. Each backend publishes its own
eligibility, required fields, preselection, and pinned identity. Move requires
personal permission, target admission, and explicit native relay capability;
space kind or saved connections alone confer no authority.

Personal setup uses path preflight/finalization. Team creation uses durable
provisioning requests and central paths. Repositories take optional GitHub
`source` (blank/null means server-only) and `count_as_project_truth` (default true).
Responses expose `source_kind`, nullable repository/GitHub identity, and truth
choice. `POST /api/projects/{id}/repository-requests` accepts `add_repository`
(alias, exactly one of a GitHub `source` or an existing folder `path`, truth
choice defaulting to false) or `connect_repository` (alias, source). An add always
lands on the project's base machine, so it names none; Settings offers no empty
server-only add. A folder must not overlap another project repository; Connect
refuses an adopted folder and its Settings row has no `can_connect`. Existing project membership gates reads and requester confirmation.
Add commits membership/truth through a human transition bound to the reviewed
manifest/head; Connect preserves the manifest.

All requests use the same setup/review controls and
`rcp server project provision <request-id>`. Settings submission never confirms.
Team direct `/api/projects` registration and `/api/project-setup/{preflight,create}`
are refused before parsing or filesystem access. Only the validated provisioning
finalizer reaches registration. Server-only review warns code is not backed up;
empty setup announces its first main commit and optional GitHub push. RCP collects
no GitHub user authentication.

Transfer links requests in both backends. GitHub repositories retain their origin;
server-only repositories require the reviewed commit and Git bundle. Native parsing
preserves nullable sources. Target URLs are not selected during transfer.

Health details publish package `version`, installed-process `running_commit`,
nullable package `build` and hexadecimal `commit`, and `schema_ledger_head`.
Their `project_creation` projection names all three intents and exact actions.
Provisioning projects labels/tones, diagnostics, paths, readiness counts,
`can_run_setup`, `can_review`, `can_cancel`, safe operator argv, and review binding.
Ready provider checks include executable/version/runtime/account/time proof,
never credentials or provider-home paths. The Web renders these answers; native
subprocess success alone never proves completion.

Team setup is one action. `can_start_setup` offers **Set up** to the
authorizer, and `setup_running` reports the backend run; a poll replaces the
view only with a newer revision or the same revision once that run ended. The
page shows a status dot (grey waiting, pulsing in the accent colour while the run works, amber at
a human stop), the button, Cancel, and one checklist row per machine and
repository, a GitHub repository named by its owner/name. Agent CLIs share one
fold with one line per CLI and machine, however many roles use it; it opens while
any CLI needs action. Each provider check records what it `needs` (install,
update, sign-in, settings or connection), so the page never parses diagnostic
text. Paths and facts go on hover. When `provider_stop` says the current stop is
a CLI's own need, the status line names the CLI and the need, and no operator
panel renders: a sign-in need shows the machine login's Sign in flow on the row,
an update need shows **Update**, and any other need shows its diagnostic.
Setup never names agent roles. While a repository
waits for its deploy key, its `deploy_key_grant` carries the GitHub add link,
title, key and fingerprint, and the row expands with them; **Resume setup**
continues once the key is added. `diagnostic` is null while an operator action
is the current stop, because `next_action` already says it. Any other operator
action renders the operator panel without a resume command. Final review of a
new team project offers an **Invite** picker of space members. Confirm sends the
picks as `invite_user_ids`; after completion seats the confirmer, the backend
invites each pick not already seated or invited, so a replayed Confirm is
idempotent. An unseated confirmer sends none. Failures come back as
`invitation_failures` and never undo the project; the page then stays, names
them, and offers **Open project**. Incoming transfer keeps
a native operator route: a saved route, else the team login, as direct
service-account SSH for `rcp@…` or noninteractive sudo. Every advance probes
that route before its first transition, so release never starts without it. Native execution takes
only a validated request id, bounds/screens structured events, and verifies
durable readback from the expected team space. No arbitrary server-returned command is executed.

CLI progress is presentation only; the CLI reports state through the backend's
private control channel. Final human review alone creates/re-homes a project.
Transfer confirms target admission before source release, each with its own actor;
a partial confirmation remains resumable. Cold operations restore the exact saved
tunnel/session. Nonzero relay exit or incomplete proof/cleanup remains a retryable
error, never silent manual fallback. Operator events carry responsibility, target,
safe commands/actions, values, success check, and resume command shared with CLI.

## Project tabs

The project shell keeps a session-scoped dock between the panel picker and its
+ control, which returns to the index. Opening
a project appends and activates one tab; reopening activates without duplicating
or reordering. Inactive tabs shrink within the capped dock while the active one
retains more width. Tabs cannot be reordered.

Each tab retains bounded in-session view, panel, scroll, selection, draft, and
exact Runs-route state. Every project view writes its route, and leaving a tab
remembers the exact route it left, so returning lands on that page even when the
tab's snapshot is gone (for example after a backend restart). Within a project,
each view tab reopens the sub-view the viewer last had open there (Research its
graph, Agents the chat or branch thread it was left on while that chat still
exists, on its own graph, else the member's own project thread), remembered per project in browser storage. Activating a tab is
cache-only and never blocks on remote I/O. Closing a tab changes no canonical state, task, draft, conversation, or
project data. Closing the active tab selects the right neighbor, otherwise the
left, and the last close returns to the index. In the desktop app, ⌘T returns
to the index, and ⌥⌘← and ⌥⌘→ activate the previous or next tab, wrapping,
except while an editable field has focus.

Open tabs survive hiding/reopening the same desktop window but reset on full
page reload or app quit. An inactive tab is not kept mounted merely because it
is open. A browser reload keeps the project route, so a phone browser that
reloads a discarded tab returns to the same project; a desktop reload or
relaunch starts on the index with an empty dock. A successful team sign-in
keeps the route it interrupted. A restored route never skips identity
admission: the project open still checks access. Retained project state and all
project tab snapshots belong to the backend and member that loaded them. A
change of backend or actor identity discards them before restoring the route,
including when another member signs in on the same backend.

An explicit Runs route is authoritative over cached selection, including a route
with an absent or malformed branch identifier. Invalid branch identity resolves
to no selected Experiment rather than restoring a cached main-target selection.

## Browser-agent WebMCP surface

When `document.modelContext.registerTool` exists, the verified project index
exposes listing/navigation; a loaded project exposes overview, nodes, provider
sign-in status, views, artifacts/reports, conversations/Send, Experiment controls,
Auto-research authorization, and graceful Stop. Login, setup, loading, invalid
identity, and reconnect retire tools. Overview supplies role agents and stoppable
Auto-research ids. Actions exist only while possible or while an accepted call
returns. Stable proxies update without aborting calls; navigation returns before
its old surface retires.

`web/src/voice/toolCatalog.ts` owns the host-independent catalog, schemas, local
`confirm(args)`, Responses serialization, and page-state `resolve(name)` refusal.
Confirmation applies to every Send, Experiment Start, Auto-research authorization,
and terminal commands. It is local to voice, not WebMCP host confirmation. The two
terminal tools are voice-only because WebMCP has no RCP confirmation card.

Calls revalidate exact ids against the current page. Named reads return bounded
JSON, omit storage locators, and mark shortened node paths. Conversation listing
includes loaded ids and total; inspection/Send fetch the latest exact task outside
the list window to retain graph-target/session ownership. Branch chats resume only
on their target.

Project memory is agent-managed file data, with no lesson read in WebMCP and no
lesson CRUD API. Its ownership and migration live in the
[memory spec](graph-consolidation-and-lessons.md#memory).

Artifact listing combines task/episode windows (reporting their sizes) with the
Artifacts inventory. Duplicates gain `in_artifacts_panel`; panel-only records use
`saved:` ids. Filters use source identity; exact old task/episode ids are fetched
rather than declared missing. Opening checks availability and uses the existing
viewer. Desktop PDF opening uses the panel's system-viewer command; browsers and
download-only files instead say where the member can tap Download. Tools never
download. Artifact payloads and omissions follow
[artifact ownership](paper-artifacts-and-result-views.md#answer-and-artifacts-are-independent).

`rcp_get_playbook` returns the plain-language playbook in `webmcp/playbook.ts`;
voice sends the same text. `rcp_list_read_routes` and `rcp_read` share the broad
reader in `webmcp/reads.ts`. Its code-owned policy intersects backend OpenAPI for
discovery and enforcement. It admits open-project GETs except downloads,
redirect-only routes, and side-effecting reads: terminal/Experiment/digest
reconciliation, episode merge preview, worktree Git contact, machine browser probes, and
live artifact file snapshots. `refresh` and chat `inventory` flags are refused.
Repository and code-view file and diff reads reject credential path components, and code
search is refused because a match can quote a credential file. Requests use validated route
templates, remain same-origin/project, refuse redirects/SSE/binary, and cap bytes
and duration. Identity loss cancels them. Branch-aware routes use the displayed
branch; history requires a bounded revision window. Results are paged and marked
untrusted; voice envelopes also name source and arguments. These broad reads
retain backend paths, unlike named reads.

Send launches one asynchronous ordinary Work turn with the composer's
admission, profile, skill, session, and execution owners, returning its task id.
It takes no `mode` input.
Attachments, references, and compute choices remain visible-composer controls.
Start/Stop reuse readiness, Sync, budget, single-start, exact-episode, and graceful
Stop guards. Auto-research takes integer `invocation_ceiling >= 1`, optional
`starting_instruction`, and `code_worktree`, through the header's start/refusal
owner. Stop takes exact episode id, using Experiment Stop when `experiment_id`
is present or the Auto-research episode route otherwise.

`rcp_open_view({kind, id})` opens an exact node, conversation, run, artifact, or
project tab (Inbox included) within the current project/target. A run without an
Experiment board entry, or on another target, is refused. First-turn chats open from their task.
Run ids resolve through notification routing. Only `rcp_open_project` changes
project; opening a view never changes branch.

Calls use the member's authenticated page and existing owners. There are no tools
for Proposal judgment, Decision choice, graph edits/Sync, Keep/Undo, settings,
membership, or project creation/deletion. Voice gets no browser/page-driving tool:
it could press its own Confirm and send the screen to OpenAI.

## Voice agent

The voice button in a private agent thread opens one GPT-Live session bound to
that thread; a second click ends it. Audio goes between the page and OpenAI
over WebRTC; RCP never receives it. Closed threads return 404 on voice access.
The backend checks thread ownership and current project membership before
reading its transcript or private memory.

`POST /api/voice/sessions` takes `{sdp_offer, tools, playbook, thread_id}`.
The member's OpenAI connection supplies the live and delegation models. The
backend sends the bound thread's newest historical text as `session.input`,
within `VOICE_RESUME_MAX_MESSAGES` and the byte budget that guarantees the
8,192-token limit. Historical text is labelled as context, never fresh authority.
The session uses `store: false`, Responses delegation, serial tool calls and
non-strict function tools, with fixed instructions before the bounded playbook.
`store: false` is not a zero-retention promise. Private thread text and memory
reach the member's own OpenAI connection.

The response is `{sdp_answer, input_truncated, limits}`. No voice session record
is created. The record list, generation, save, delete and Resume routes are gone;
`resume_id` is refused. Existing records retain the 30-day expiration rule and
are pruned when voice starts. Missing voice credentials return
`voice_not_connected` (409); upstream failures return `voice_upstream_failed`
(502), without upstream diagnostics or credentials.

`POST /api/agent-threads/{thread_id}/voice-entries` accepts
`{entries: [{entry_id, speaker, text, at}]}` and returns `{appended}`. Speaker is
`member` or `agent`. Entries are bounded display-only transcript records with
`source: "voice"`, no task operation and the thread's private owner. Repeating
an entry id in the same thread never appends it twice. A member voice utterance
runs backend work only through a separate thread Send, under its normal admission.
The page tool `rcp_thread_send({text})` makes that Send under the existing tap
confirmation. A running turn that takes input is steered instead; otherwise
voice gets `thread_busy` and nothing is sent. `rcp_thread_memory()` reads the
memory route below.

`GET /api/agent-threads/{thread_id}/memory` returns the bound project's
`shared_index?` and `truncated`. The index is bounded by
`MEMORY_INDEX_MAX_BYTES`, read on the project base, and refuses symlinks. A
Space thread has no bound project
and returns only `truncated: false`. Voice asks the backend agent to write memory.

Each voice write (a conversation Send, an Experiment Start, an Auto-research
authorization) carries a page-minted UUID4 request id. The page saves it in the
receipt before dispatch and sends it as the `Idempotency-Key` header. The
admission route records (project, member, key) with the admitted task or
episode in the same transaction as the admission; a repeat by the same member
returns the original result, and the key from another member or route is a
409. Rows are never pruned; a retried client request can reuse its key at any
later time. They go with their task or episode.
`GET /api/projects/{id}/client-requests/{key}` returns the admitted ids (an
Experiment start also names its episode), or 404
when nothing was admitted or the row is not the caller's. A recovered key becomes an accepted receipt with a watch; a 404, which may be an admission
still in flight, or an unanswered lookup leaves the receipt unknown. A
re-ask reuses the receipt's key, so a send still in flight is never admitted
twice.

`GET /api/voice/settings` returns `{live_model, delegation_model, confirm,
idle_minutes}` from the member's private settings file; a session uses the
saved `live_model` (default `gpt-live-1`) and `delegation_model`, and its
`idle_seconds` limit comes from `idle_minutes` (default 5, range 1 to 60, in
`limits.py`). `PUT` takes `confirm`, `idle_minutes`, or both, and keeps the
other field: the voice models change only through the checked connection update
below, and the card sends only the models the member changed.
`confirm` is `tap` (the default) or `none`; the panel's toggle sets it. In the Dictation and voice card, the
**Standby voice agent** section picks the connection it **Runs on** (Off, or an
OpenAI connection). Choosing a connection gives it the `voice` purpose, which
RCP checks against OpenAI before saving. The voice models are set on that
connection's card (see Dictation below). With a connection chosen, **Ends
after silence (minutes)** sets `idle_minutes`.

The page runs each delegated function call through the shared catalog's
`resolve`, as the member. It runs one call at a time, ignores a repeated
`call_id`, and refuses an identical repeat of a call whose outcome is unknown.
A call the page cannot run now, including a Send its provider is not ready
for, is refused before any card. The panel transcript shows one line per call
with its outcome.
In `tap` mode, a Work Send, Experiment Start, or Auto-research authorization
first shows a card that pins the project, graph target, arguments, budget, and
for a message its mode and provider profile. The session then speaks one fixed
line pointing at the card. Confirm rereads page state and runs nothing if a
pinned value changed; a decline or timeout returns "not confirmed".

Voice can also use a project terminal. `rcp_list_terminals` reads the open
project's terminal repositories, the machine each runs on, whether it can open
a terminal now, and the open sessions. `rcp_run_terminal_command` takes a
listed `repository_id` and one `command` line of 1 to 1000 characters with no
control characters; the tool adds the Enter. Every run shows a card, even when
the panel is set to **Run without confirming**. The card pins the repository,
the machine, and the exact command, and Confirm rereads the listing. Voice
never reuses a shell. Each run opens a fresh one with `require_new`, so a
confirmed line never joins a half-typed line or feeds a running program; when
the repository's shared checkout already has an open terminal, the run is refused before the
card, and the server's 409 covers one opened after that check. The run waits
for the new shell's prompt to settle, types the line once, and reads output
until the same prompt returns on its own line or 10 seconds pass (with no
prompt to recognize, until output is quiet for 1.5 seconds). A command that
finished closes its shell. One still running stays open in the terminal pane,
and voice does not type into it again. The result strips terminal escape codes
and returns the last 4000 characters as untrusted content, with `finished`,
`still_running`, and truncation flags. A confirmed command has the member's
full terminal power.

The page owns the session's lifetime. It ends the session on End, the idle
limit, the hard cap, identity or team-session loss, a 401 or 403 on a read,
leaving the space, and the page freezing or going away. The idle and hard-cap
deadlines are absolute times checked every second and on every event, so an
event that arrives after a late tick ends the session instead of extending it.
Hiding the page also ends it, except in a desktop window that keeps running
while hidden: the main window disables WebKit background throttling, which
macOS 14 and later honor, and `desktop_keeps_voice_while_hidden` reports
whether this window does. Browsers, macOS 13, and an older shell end on hiding,
and the panel says why. It sends
`session.close`, waits a bounded time for `session.closed`, then closes the
peer. After End, it runs no further calls. While open, the session speaks
first only when a Work turn, Experiment, or Auto-research episode it started
finishes or needs the member, polling that record through its own project's
routes; the spoken text is a fixed template with no authored content. A finish
offers its result; `rcp_open_finished_result` opens it only on the member's
next reply, under the current project and graph guards, and the offer expires
after that reply or the next agent response. Nothing opens on its own.

## Private thread schedule API

A member who can see the agent lists the schedules their own turns created with
`GET /api/agent-threads/{thread_id}/schedules`, returning `{schedules: [...]}`.
Each schedule exposes its id, cron, interval minutes or local one-shot time, local
start and until, fires left, timezone, note, state, disabled reason, next fire,
last fire, pending-since and deferred reason. Cancel works on any row. Cancel uses
`DELETE /api/agent-threads/{thread_id}/schedules/{schedule_id}` and returns 204.
`POST /api/agent-threads/{thread_id}/schedules/{schedule_id}/enable` re-enables a
disabled schedule and returns it; invalid state, no fire left (such as an elapsed
one-shot time) or the active-schedule cap returns 409 with a plain reason.
`POST .../{schedule_id}/pause` pauses an active schedule and
`POST .../{schedule_id}/resume` resumes a paused one; each returns the schedule,
and another state or the cap returns 409. Another member's private agent and
another member's schedule return 404.
Creation is through the thread's `schedule add` command; the
[scheduling spec](graph-consolidation-and-lessons.md#private-agent-schedules)
owns the grammar and wake lifecycle.

## Consolidation API

`GET /api/projects/{project_id}/consolidation` returns `can_write`, `schedule`,
consolidation `inbox` rows, `recent_nights`, and `evidence_flags`. The last array
contains only open and addressing flags. Each flag has `flag_id`, `target` (the
consolidation run's graph target), nullable `run_id` and `occurrence_date`,
`evidence_id`, `evidence_revision` (the target's revision when flagged), `kind` (`overclaim`, `underclaim`, `no_source`,
`unverified`, or `consolidation_added`), `finding`, nullable `source`, `state`
(`open`, `addressing`, or `dismissed`), nullable `chat_id`, and `created_at`.
Findings are non-blank single lines of at most 400 characters; sources are at
most 1000 characters and use an absolute host path or `<alias>/<relative path>`
with optional `:LINE`, or an `http(s)` URL.

Both Evidence flag mutations require project write admission and a patch-capable
identity:

- `POST .../consolidation/evidence-flags/{flag_id}/dismiss` returns
  `{"flag": EvidenceFlag}`; unknown flags return 404 and dismissed flags 409.
- `POST .../consolidation/evidence-flags/{flag_id}/address` takes
  `{"request_id": string}` and returns `{"flag": EvidenceFlag, "chat_id": string,
  "operation_id": string}`. It admits an ordinary node Work chat on the flag's target using
  the human node-chat path and default node-chat provider profile. The first human
  message is composed on the backend from flag context and fixed instructions;
  it adds no authority. The request id is recorded as the admitted turn's client
  request, so replaying it returns that turn's chat and operation even after a
  later attempt or the turn's own end settled the flag. Addressing an addressing
  flag returns its current chat and records the request against that turn. Neither starts another turn, whatever the target now
  holds. An open flag
  that keeps a `chat_id` was reopened by a failed turn, and a new request id
  starts another. Addressing an open flag whose Evidence is absent or retired on
  the target, a dismissed flag, or an `unverified` or `consolidation_added` notice
  returns 409; unknown flags return 404.
- `POST .../consolidation/evidence-flags/address` takes
  `{"request_id": string, "flag_ids": [string]}` with 1 to 10 unique ids and
  returns `{"flags": [EvidenceFlag], "chat_id": string, "operation_id": string}`.
  One id admits the same node Work chat as the single route; two or more admit
  one project Work chat on their target bound to every flag. Every flag must be
  open and share one target, so an addressing flag or mixed targets return 409 here. The request key is bound to the exact id
  set, and a replay returns that request's own turn.

The [consolidation spec](graph-consolidation-and-lessons.md#evidence-to-check)
owns fact-check behavior, flag lifecycle, and the Evidence to check Inbox rows.

`POST .../proposals/{proposal_id}/refresh` (empty body, optional `branch_id`
query parameter; the id may contain slashes) returns
`{"chat_id": string, "operation_id": string}`. It admits a light node Work chat
on main, or on that branch, on the Proposal's subject node, with a backend
message holding the Proposal, its moved dependencies, and its stale cause edges.
Its request key is derived from the Proposal and its target, so any repeat by any
member returns the first chat.
Once that chat exists, every repeat returns it, whatever the Proposal's state.
Before it does, a Proposal that is not pending, not stale, a form ordinary
Work cannot file, or names no current node returns 409 with code `proposal_not_pending`,
`proposal_not_stale`, `proposal_not_refileable`, or
`proposal_target_unavailable`.

`POST .../edges/{edge_id}/refresh` (body `{"evidence_rev": int}`, the
Evidence revision the caller saw; the id may contain slashes) returns the same
shape. It admits the same light chat on the edge's Evidence. Its key is derived
from the edge id and that revision, so every repeat returns the first chat, even
after the agent removed the edge. Before that chat exists, an absent edge or one
that is not a [stale assessment](graph-history-and-transitions.md#stale-assessments)
returns 409 `edge_not_stale`, and a revision the Evidence has moved past returns
409 `edge_evidence_moved`.

## Application surfaces

### Overview

Overview shows current project state and latest plain-language revision summary.
History names the canonical list **Project revisions**, attributes new records
from their stored snapshots, labels legacy records **Unattributed**, and derives
truthful operation fallbacks without inventing causality.

### Inbox

Inbox contains pending protected-belief Proposals, Decisions in `ready` or
`revisit`, and asserted open Blockers. A Mentions section above Proposals lists
the caller's comment mentions whose thread is open and readable; each row opens
the thread's comment link. On main, Needs you lists the project card list
(`GET /api/projects/{project_id}/cards`) newest first: Proposals, plan cards and
questions, drawn by the same card components a chat draws and decided through the
same card routes, so the chat and the Inbox never diverge. Main's and every open
branch's cards share the list; a branch card shows a branch tag. Each card names
the chat it came from, which opens that chat on its target. Inside a chat the tag
shows only when the card's target differs from the chat's. A collapsed Parked fold below holds parked
Proposals, stale ones included, and plan cards in their one-line form. Every
Inbox count, the Needs you badge, the Inbox heading and the nav badge, takes its
cards from the length of that Needs you list, parked cards left out; a failed card
read shows the amber cards icon in place of the list. On a branch target, the
Inbox judges that branch's Proposals inline in place of the card list, because a
Proposal is not a node. Its proposed action links each existing node the Proposal
changes, both ends of a relation included. A stale Proposal card has a red edge and
drops Approve. In the card list, a refreshable one, on main or a branch, shows one
icon-only Refresh. Like an Evidence flag's Address, it keeps the member in place:
while that card's refresh turn is queued or running, the card reads Refreshing and
offers Open chat in place of Refresh. A failed
Refresh turns the icon red and stays the retry. A form ordinary Work cannot file
or one whose nodes are all gone is not refreshable and offers Reject alone. Inline
on a branch target, every stale Proposal offers Reject alone, including one only a
staged draft makes stale. A Decision row opens the existing node-detail
ballot. That
ballot marks the prior choice on the matching option, and shows it separately
when no option matches: an agent may reword a Decision's options but never
writes `selected_option`, so a reopened ballot would otherwise not say what is
being revisited. Accepted or contested open Blockers remain graph state but
leave human attention.
Historical Ambiguities never render or count.

### Research

Research presents a question drill-down and a bounded DAG. The drill-down
follows relations, not nearest-question assignment, so a shared Hypothesis,
Experiment, or Evidence appears under every question that reaches it, and a
Hypothesis page links its other questions. Inputs include Decisions attached
by `has_decision`, Decisions governing its Experiments, and Blockers stopping
those Experiments, with shared Decisions deduplicated. A Hypothesis attachment
alone never gates an Experiment. A pure Experiment input Decision needs no
Hypothesis attachment. Each Experiment's Evidence carries its verdict on that
Hypothesis; the Hypothesis tally also counts Evidence no listed Experiment
produced. Historical Question→Decision, Question/Decision→Blocker, and
`requires_decision` paths remain visible, including their one-hop question
counts. An Experiment that tests no Hypothesis remains reachable through the
question's attached Hypotheses' inputs or historical Decision/Blocker paths
that it or its Evidence touches. The trail is session-scoped per project and
graph target.

Relation choices offer only authorable relations and legal endpoint types.
Existing legacy edges still support inspection and removal; history readers do
not require their relations to appear in the current authoring choices.

The DAG's Research flow uses one column per node type, ordered ResearchQuestion, Hypothesis, Decision, Blocker,
Experiment, then Evidence. All question depths share the ResearchQuestion column;
relations affect ordering within a column, never type placement. Columns start at
the same top row. Manual pins remain explicit position overrides.

The node detail is a persistent, resizable, viewport-clamped inspection window.
Its stable vertical one-hop relation map shows incoming neighbors, focus, and
outgoing neighbors without a nested scroll area. At most two comparison windows
remain open. Full-screen relation inspection does not navigate or add authoring
authority. Entering Agents closes node detail.

### Runs

Run requests expose `code_worktree` and `graph_isolation`. Auto-research resolves
omitted/null code isolation by eligibility and requires graph isolation;
Experiment defaults both off and retains an existing branch's owner. Explicit
ineligible isolation refuses. Only the API Auto-research start resolves the
code default; disabled internal admission does no manifest/Git probe. Responses
publish both choices and `isolation_owner_episode_id`; Resume, Retry, and Add N
turns retain them. Clients never supply paths or ownership.

Runs lists durable Experiment-loop and Auto-research parents, using backend
health, section, recommendation, and control offers. `EpisodeResponse` and
`ExperimentControlResponse` both publish `presentation`
([owner](conversations-episodes-and-watchers.md#runs-projection)); Space Runs
`health_label` and `health_tone` are its `label` and `tone`. Experiment entries use
`ExperimentControlState`, never generic episode status. Layout belongs to
[Projections](interface-and-visual-design.md#projections). Other tasks remain in
History; Blocker judgment stays in Inbox. Old Seed and Refresh rows are history
only: they offer no Retry or Resume, and no route starts a new one.

The exhaustive episode projection reads the stopped ending first, then wrap-up
(sign-in block, report stall), then the completed, failed and exhaustion or
human-pause endings, then active state. Exhaustion/human pause needs reauthorization; revoked login needs
sign-in; stopped repeated recovery offers a changed provider/model/reasoning.
`blocked_reason` identifies the clearing action or is null. Auto-research detail
can include the cause in its recommendation and show a diagnostic; controls
appear only when valid. An ended Experiment whose human-authored node is closed
is Completed with no fresh Start until reopened. Report selection uses the newest
report-bearing episode on the exact target: `report_is_current` distinguishes
Open report from Previous episode report. A newer reportless episode cannot hide it.

Continuation fields and ordered `chain` publish every member's ceiling, usage,
ending, and report. One card represents the chain; Add N turns follows
`can_continue`, and timeline boundaries mark continuations. The branch root owns
`episode_id`; its newest member is `current_episode_id`. Settled `not_started`
wrap-up means no report was needed; sign-in-blocked reports remain wrapping up.
When reauthorization is recommended but `can_continue` is false, expanded
Auto-research detail asks the member to review the episode rather than suggesting
an unavailable action.

`GET /api/providers/logins` lists every login, shared and own, on each space
machine card, with secret-free credential summaries, labels, supported sign-in
methods, that card's name in `machines`, and active sign-ins
([row rules](providers-and-containment.md#team-execution-accounts-and-credentials)).
The project snapshot's `provider_logins` lists, for the viewer, the login each
agent's launch would use: each execution profile's provider on the base machine,
resolved through the viewer's setting. Parked work (queued tasks,
provider-auth recoveries, the current failed Experiment turn, undelivered
watcher groups) adds its provider and machine card, resolved the same way; a parked
Codex session keeps the login it is bound to. A refusal that names no login lists
every login of the refused source. Two members can therefore see different rows.
Apart from parked work, a machine no profile runs on raises no notice, and a provider whose login RCP
does not manage adds no snapshot row. Runs merges these rows with the live Settings list, so a sign-in
there clears the notice at once. The project landing instead reads the live list's
rows marked `agent_used`, which spans every project the viewer belongs to, so it
has no missing-own-login row.
Each signed-out login raises the notice described with the Sign-ins fold below;
its icon-only dismiss hides that sign-out on this device until the login signs
out again (a missing-own-login row, until an own login exists). Space Settings offers only the backend's methods: device-code flow
with polling, paste-code flow (open the link, paste the returned code), a Cancel icon
for anyone who may act on that login, one-shot token entry verified by
a real request, Check sign-in, Sign out, and, on added shared logins, Remove
from shared, confirmed once with the login's running count. Check sign-in is hidden while a token is unsent or a token-only
account has none saved. Provider names never select UI behavior.
Generic routes reject unsupported actions/fields; GET only reads. Successful
verification reconciles parked work even after leaving the page, with durable
repair and no duplicate launches. Any signed-in member may act on a shared login;
only the owner acts on an own login. Durable actions record the member.

Personal macOS Space Settings reads `GET /api/machine-power`: idle-hold toggle,
demand/status, opt-in lid-mode install, and Uninstall. `PUT` changes `idle_hold`
or `lid_mode`; enabling clears a latch. Install/uninstall are POSTs; cancelled
admin prompts return unchanged status with 200. Landing warns only for a latch
or cleanup failure, with the exact recovery command. Power policy belongs to
[Keeping a Mac awake](server-and-machine-operations.md#keeping-a-mac-awake).

**Why:** The backend knows demand and outlives the window. Lid mode extends idle
hold with one watchdog executor and revocable generations, avoiding a resumed
backend re-arming a released flag. The narrow sudo rule supports unattended
unsigned apps; a boot reset clears the persistent flag. RCP must enforce battery
and thermal release itself, and closed-lid release explicitly sleeps even with
an external display. Coarse episode demand favors preserving runs over precise
battery accounting. The enrolled account can invoke the same sudo commands;
removing the rule can strand the flag. Install/uninstall or reboot may clear a
user-set flag, and uninstall has no independent lock if the backend dies.
These controls do not guarantee network, provider, or remote-host availability.

Each Experiment target contributes only the current episode chosen by its control;
older episodes stay in History. Cards identify target, checkout, starter (a member,
Auto-research, or the Work chat that started it, linked), and historical human
authorizer; missing attribution never borrows the viewer.
Selection, Stop, and busy state bind the exact episode. Other live target loops
are informational in Run, not a launch veto. Main-loop chat opened from a branch
is read-only. Chat watcher strips show only their own/live target rows; ended
watchers remain in Runs.

[Episode archive](conversations-episodes-and-watchers.md#episode-archive) is shared.
Archived entries leave default cards/counts/child links; Show archived adds a
separate section, retaining each episode's identity, History, and Unarchive even
outside recent/space windows. Storage refreshes archive metadata on cached controls.

Both `/api/episodes?mode=experiment_loop` and project
`/api/projects/{id}/experiment-episodes?mode=experiment_loop` return `{entries, unavailable}` with
non-null current episodes. Main entries use completed controls; branches use
exact branch read models. Unreadable live or needs-action loops yield
identity/target/node/episode/diagnostic rows without hiding healthy loops; other
historical failures log and skip. A project whose required cache is invalid,
missing, or of the wrong JSON shape makes only its main loops unreadable.
`/api/space/runs` lists each such unreadable loop as a degraded
"Unavailable" row beside the healthy runs, so one project never empties the
space ledger. These index reads write nothing: a requested Stop settles at task
settlement and in the background watcher poll, never on a read.
Task rows publish role/depth rather than client parsing.
Project lists paint cached data, share in-flight reads, and refresh while Runs
is visible. A child Experiment appears as one subordinate navigation actor on
its orchestrator's timeline, never a second budget/lifecycle; it gets a Runs card
of its own only while a route opens it, and the space ledger never lists it.

### Episode timeline

`GET /api/projects/{project_id}/episodes/{episode_id}/timeline` is a read-only
actor projection shared by Auto-research and Experiment run detail. It returns
`episode_id`, `mode`, `generated_at`, `truncated`, continuation-chain `members`,
and typed `actors`, `spans`, `handoffs`, `messages`, `signals`, and `marks`.
Actors carry stable identity, kind, label, row key, lifetime, outcome, recorded
starting span, and navigation links. Spans carry turn/attempt/report kind,
times, status, attempt and invocation numbers, nullable cause/error/headline,
and task and episode ids. Headlines are bounded first sentences from stored
answers; reports have no headline. The browser groups actors by `row_key` and
derives summary counts, relations, and per-turn wake details from this
single response, without a parallel event-list model.

Hand-offs join recorded admission commands to their starting span and worker or
Experiment actor. Messages retain sender and recipient, sent and delivered
spans and times, and one disposition: `wake`, `harvested`, `cleared`,
`failed_attempt`, `undelivered`, or `unknown`. Delivery records allocation,
never proof of reading. Signals contain inline notice or watcher payloads,
source actor and row, landing span/time and `woke`, `harvested`, or
`acknowledged` landing mode, plus recorded arming provenance. Graph watcher
sources name the node row, not an inferred episode. Lifecycle marks preserve
nullable issuing spans; missing provenance is never guessed.

Joins resolve across the full continuation chain before bounding the response.
The newest 400 spans, hand-offs, messages, signals, and marks are retained;
actors remain when a returned span or item references them. `truncated` means
summary counts cover shown items. Referenced actors or spans may be outside the
returned set; the chart places missing endpoints at the window edge. In
`experiment_loop` mode the roster contains the human, Experiment agent, and
shell watchers grouped by their row keys; retries and reports remain spans on
the agent row. Auto-research's graph watchers stay on its timeline; child shell
watchers stay on their Experiment timeline.

`GET /api/projects/{project_id}/episodes/{episode_id}/timeline/text/{text_ref}`
loads immutable full text on demand for `handoff:<command_id>` or
`message:<message_id>`. It returns `text_ref`, `kind` (`assignment`, `goal`, or
`message`), `owner_episode_id`, `body`, and `sha256`, checks existing project
membership and the requested continuation chain, and returns 404 for records
outside that chain. The roster response carries only bounded text previews.

The message composer sits beneath the roster. It links turn and attempt spans to the existing task inspector,
excludes reports from that navigation, and resolves child Experiment navigation
by episode id. Watcher controls remain with their existing owners. Layout,
selection, and gesture behavior follow the
[interface specification](interface-and-visual-design.md#auto-research-and-episode-history).

Experiment detail links active turns to the task inspector, labels durable
objectives separately from stale guidance, and shows `parent_watching` from the
backend. Its watcher fold contains only work that child handed off. Starting Run
opens this detail, separating historical budgets from Next episode limit and
showing watcher/session continuity and the machine card it runs on. An explicit
main route must match both episode and target; an advanced control shows a
History handoff, never the newer episode's controls/transcript.

Isolation-owning cards show branch base/head, merge state, and the server-offered Merge.
Submission rechecks current eligibility; [merge projection](auto-research-and-branch-merge.md#runs-projection)
owns admission. Run offers On a new branch and Code worktree, off by default;
existing branches hide the former. Shared Branch name accepts blank for the
server date name. Auto-research on main uses the same name plus server-eligible
code choice; on its branch Continue sends mail or adds turns with a message.

Branch DAG nodes show one merge disposition (Conflict, Needs agent, Proposal,
Already merged), else Added/Changed/Removed. Standing/status/connect appear on
hover. New nodes show a tag, omitting redundant field lists unless merge needs a
decision. Edited nodes show visible changed fields plus marked internal fields,
with main-before, branch, and competing main-now values. History names each
accepted node change and links its task. Open graph selects the branch workspace.
Historical branch Experiment routes expose transcript without an ordinary
composer; independent branch chats retain their own sessions/authority.

### Agents

Agents (route view `chats`) groups project and node conversations. Every human and assistant turn
keeps its immutable Discuss/Work label (new turns are Work); progress stays inline under the triggering
message. There is no global task banner. The composer and history remain usable
while unrelated background tasks run. A running watcher wake or episode turn has
no human message, so it holds an Activity row in its chat until its first output.

A conversation header carries the agent's live status from its current turn,
or its latest finished one: a running-subagent count, a compaction count, and a
context ring of tokens used against the window. Any of them opens one popover
with Context, Subagents, Compactions, and This turn; at phone width the header
keeps the ring and the popover opens as a bottom sheet. A window the current
turn has not reported yet comes from the chat's latest earlier turn with the
same provider and model. A provider that reports no window, such as
Antigravity, is measured against the machine's auto-compact threshold instead.
The chat route joins each assistant turn's status
into the transcript, so an older turn outside the bounded task list still
counts. A compaction also leaves a divider with its before and
after tokens in the turn where it happened. A turn that has not reported context
yet, or never will, shows its session's last known context, so the ring stays put while
a turn is queued, running, or finished. A fresh start or provider switch begins at a
dash, because the earlier session's context is gone. This turn names its runtime only
once its session has started, because the task holds a placeholder until then.

The backend stores each provider sign-in's latest usage-limit reading, keyed by
machine, provider, and login, so it survives a restart. A rate-limit event during a turn writes it. A turn that ends without one runs the
provider's limit probe, so every provider with a probe shows the same rows; a
failed probe only logs a warning. An Antigravity sign-in verification also writes
it, because its request is the usage probe. The provider profile normalizes its snapshot
into windows of label, used fraction, and reset time when known. A task carries
the reading of the sign-in it ran on as `provider_limits`; a turn without one, such as
a queued turn, shows the chat's last reading for the same provider. A window whose
reset time has passed is not shown, because the use it reports is over; it returns
with the sign-in's next reading. A chat with limits
but no context shows its most-used window in the chip. The popover then adds
one limits row per window under Context, each showing the percent used. While any window is above 90% used, the
context chip turns amber and names that window and its reset on hover. Without a
reading nothing changes.

Send asks once before a member's new message when the chat's resumed session has
had no turn for `COMPACT_OFFER_IDLE_MS` (an hour, by which time provider prompt
caches have expired), its latest context is at least `COMPACT_OFFER_MIN_TOKENS`
(200K), and its runtime can [compact first](providers-and-containment.md#compact-first).
The pop-up offers Send as is and Compact and send, shows the idle time and
context, and links to the machine settings where each provider's auto-compact
limit is set. Esc sends nothing and keeps the draft. Either choice starts a turn,
which resets the idle clock, so the next message is not asked. Watcher wakes,
schedules, queued sends, steers, Retry, and Resume never ask. While compacting,
the live row reads Compacting context. A compact-first turn that fails before
compacting refills an empty composer with its message.

Agents lists every conversation in the project: chats on main and on every graph
branch, Experiment episode conversations, Auto-research orchestrators and their
children, and conversations whose first turn has no transcript yet.
`GET /api/projects/{project_id}/chats?inventory=true` returns that whole inventory
as one snapshot from the retained main service's cached scan, so a conversation
updated between requests is never skipped; each summary carries its graph
target, a graph title, and a `conversation_kind` of `chat`, `episode`,
`auto_research_child`, `auto_research`, or `consolidation`. The Agents tab shows
only the selected graph's conversations, plus, on main, each listed Auto-research
chain's orchestrator ([interface](interface-and-visual-design.md)). It never lists
or counts a [nightly consolidation](graph-consolidation-and-lessons.md#outcomes-and-inbox-rows)
chat. The Archived column starts folded. Read markers cover the whole project;
unread finishes cover the selected target unless the read asks for the whole inventory.

Selection stays exact-target. A link to a conversation on another graph switches the
workspace through `#/projects/P?view=chats&chat=C&branch_id=B` before the
composer mounts. A link whose `branch_id` is wrong or missing reroutes to the
graph the inventory records for that chat; a chat no graph lists selects nothing.
A `branch_id` that is empty or that the backend does not know opens main with an
error notice. An orchestrator selected from main's Agents opens in place
against its own branch target without switching the workspace. Node actions select only within the viewed graph. A
conversation a task names before the inventory lists it has unknown ownership:
its composer stays closed and the inventory is fetched again. Posting
follows the ordinary chat rules on that target. While its orchestrator lineage
runs, an Auto-research child's chat is read-only and its attention belongs to the
orchestrator; once the lineage ends, the human may continue it as an ordinary
chat with ordinary attention. A read-only child shows its transcript and a link to the orchestrator in Runs,
and task admission refuses a human turn on it with
`auto_research_child_read_only`.

An Auto-research continuation chain is one `auto_research` conversation on its
branch, identified by the chain root's episode id (the branch id). Its stored
agent name starts as the branch name; subsequent naming follows
[agent names](conversations-episodes-and-watchers.md#agent-names). Its transcript
is projected from the chain's orchestrator-role
turns and the artifact edits that reply to the chain: each turn's starting
instruction or the human mail it delivered, then its answers; worker turns keep
their own cards. An artifact edit with a `chat_id` belongs to that chat's card and
refreshes its order and status, but never creates a card by itself. Loaded turns
supply live status and progress, and any `needs_action` health of the episode
files the card under needs-you. An `episode` conversation takes needs-you from
its newest run's `needs_action` health too, and a run in the running section
never reads Done. While the chain runs, the card's
`human_turn_refusal` is `auto_research_orchestrator_running` and its composer,
with the episode's open questions, sends **Message orchestrator** to the newest
chain member, gated by that member's `can_message`, `message_refusal`, and
`message_requires_continuation` exactly as Runs is. The composer explains
`episode_merge_reserved` and `episode_isolation_unavailable` refusals. Once the
chain ends, the card has the ordinary chat composer and posts project-chat turns
to its own branch, even when opened from main; those turns join the card and its
transcript beside the orchestrator turns. Add N turns stays in Runs.

The composer shows **Work in a worktree** before the first Work turn. The backend
projects eligibility and the reason a zero/multiple-repository or wrong-machine
scope cannot bind. A bound chat shows the real branch and path, an **Integrate**
menu with backend-resolved branch names and refusal reasons, and an explicit
**Remove worktree** confirmation with ahead and remote-branch evidence. These
controls dispatch the ordinary task API with a worktree choice or integration
choice; RCP supplies the integration instruction and target. Unsent drafts remain
intact when an integration turn is dispatched. A removed binding remains visible
and cannot silently become a shared-checkout chat.

`GET /api/projects/{project_id}/tasks` returns the newest tasks up to the list
limit, plus the latest turn of every chat whose latest turn is still running or
waiting on a person (queued, running, pausing, paused, failed, or interrupted),
up to `AGENT_TASK_LIST_OPEN_CHAT_LIMIT`. A chat that needs a human therefore
stays visible however many newer tasks exist; a failure followed by a later turn
in the same chat does not count. Such a latest turn also stays listed for
`AGENT_TASK_LIST_FINISHED_CHAT_SECONDS` after it finishes, so a client sees the
terminal record.

Chat task responses include `current_chat_session_id`, resolved from server task
metadata independently of the displayed historical task. AgentChatView and WebMCP
use that projection, never a search through task or transcript native-session
ids. Admission re-resolves and binds atomically; a client hint cannot pin a new
ordinary turn to a superseded session. Artifact comments keep their artifact's
ownership checks while following the chat's current session profile.

Read state is stored per user on the server, so it survives a reload, a closed
app, and a second device. `GET /api/projects/{project_id}/chat-reads` returns
the acting user's markers, one finish time per chat, plus a `baseline`: the
time the markers were introduced, which stands in for any chat without one. It
also returns `latest_finished`, each unarchived chat's newest finished turn on the
selected target (every target with `inventory=true`), so a
reply older than the task list window is still found. A chat is unread when its
newest finished turn ended after its marker. Viewing a chat
posts its newest finish time to `POST .../chats/{chat_id}/read`; the marker only
moves forward. Markers are not moved with a transferred project.

### Paper, Settings, and History

Paper owns the co-edited file tree, its previews, and the Coach's Paper chats
([Paper](paper-artifacts-and-result-views.md)). The Coach pane is the ordinary
chat view over the member's chats with `focus = "paper"`; each turn it starts
sends `focus: "paper"`. A settled turn's reply ends with its folded changed-file
list, and a row opens that file's diff beside the chat
([change list](paper-artifacts-and-result-views.md#a-turns-change-list)). Settings has two
levels. Space Settings, opened from the gear beside the identity menu, owns the
display preferences in its Appearance pane
([grammar](interface-and-visual-design.md#visual-grammar)), Members (team spaces),
Devices, the server status
(team spaces), This Mac's power controls (personal space), machine cards with
their names (renamed in place) and their Sign-ins fold, Dictation and voice,
and the personal space's clear-all-caches. A personal space shows its release
check in the Space Settings header. Project Settings owns
repositories, which space machines the project uses (the same machine cards,
read from the space), execution profiles, packages, caches, project
membership, and prospective episode limits, not ontology authoring. Each
preference has one home, so Project Settings has no Appearance pane. Project
Settings and both project setup flows list four execution profiles: node chat,
project chat, paper coach, and orchestrator. A manifest's legacy `agent.seed`
and `agent.refresh` tables are dropped on load. Without an orchestrator table,
the legacy refresh table's provider and model seed the orchestrator profile.

Both levels show a section rail beside one pane at a time. The rail lists only
the sections that exist, each with an icon and a label. The open section lives
in memory and has no link, so leaving Settings or reloading opens the first
section next time. Every pane stays mounted, so drafts, open dialogs, and
loaded data survive a switch without a refetch. Choosing a section scrolls to
the top. At phone width the rail becomes a strip at the top of the page that
scrolls within its own width. Project Settings shows its save bar under the
panes whose fields wait for Save, Agent defaults and Skills. Other panes act at
once, so they show the bar only while there are unsaved edits or a result to
report. While the auto-research ceiling is invalid, the bar says so on every pane,
since only Agent defaults shows the field. Switching projects starts Project
Settings on the new project's first section. A personal space lists This Mac
while its power status loads, so an entry point that asks for it never shows
another pane first. A status that loads as unsupported removes it.

Entry points open a given pane. The project shell's gear opens Appearance.
The project index's gear opens Appearance, or Machines with a dot when a machine
card offers a CLI update; the Machines rail entry then carries the same
attention mark. The space home's
power warning opens This Mac. A sign-in notice opens Machines at that login's
Sign-ins fold. The voice window's settings button opens Dictation and voice. In
a project, the Inbox's consolidation renewal row opens Nightly consolidation
and a compute route notice opens Machines. The tab strip and WebMCP open the
first section. An entry point
fired while Space Settings is open reopens it on the requested pane.

Project memory has no Settings screen; members manage notes through project chat.

Settings' Repos rows show each repository's **Agents can write** box, checked
for members of `project_truth_scope` and fixed on for the state repository.
`PUT /api/projects/{id}/repositories/{alias}/writable` (`{writable}`) appends the
human approval that changes that membership and returns the project snapshot.
A personal project's Add repo form posts a folder to
`POST /api/projects/{id}/repositories` and has no GitHub mode; a team's uses the
repository request below;
`PUT /api/projects/{id}/settings` no longer takes a default run scope, and no
composer or launch dialog selects repositories, except the single writable
repository a worktree uses.

Team repository descriptors include `source` (`github` or `server_only`),
nullable `github_identity`, and `can_connect`, from `effective_repositories`;
only a server-only team repository has `can_connect` set. The display
completion path reads this operational provenance afresh even for cached graph
snapshots, so a completed Connect is immediately reflected. Personal
repositories, and team repositories whose provisioning evidence cannot be
resolved, omit all three fields: nothing claims a server-only state or offers
Connect without proof. These fields describe RCP-managed provisioning, not
discovery of a personal checkout's Git remotes.

Each machine card's **Sign-ins** fold shows one raised panel per provider. Inside
it, two sunken trays, "Personal sign-ins" and "Shared on <machine>", hold raised sign-in
cards. The personal tray title explains on hover, "Only you can use these sign-ins."
The first tray is the member's preferred group. If that group has no
usable login, work tries the other group. At phone width the trays stack in
the same order. Each tray title carries its rank, 1 filled and 2 outlined. The swap
button between them reverses the order and saves it immediately. A ＋ slot ends the Shared tray, and the personal tray offers a ＋
while the member has no own login. Adding starts the provider's sign-in flow
or opens token entry on the new card. A shared card is named by the member who
last finished a sign-in or token save on it, so the team sees whose account the
pool uses. A "Check sign-in" by someone else keeps that name, and sign-out clears
it. Without a signer, as after a sign-in outside RCP, the built-in card is named
"Shared sign-in" and an added card is named by who added it; the adder and date
are on hover. A help icon beside the fold title explains personal and shared
sign-ins and the tray order on hover. The viewer's
own card is unnamed, and a Members card is named by its owner. A card shows, first match wins, Being removed,
signing in (an Open sign-in button and any device code only to the starter; others see who), Signed out
(flat and dashed, with no label; a Sign in button on the viewer's own and shared
cards), Limit until its reset time, or Usage limit when that time is unknown or
estimated (amber edge; a limited login is still used
when nothing else is free), or Ready. A failed action marks the card or panel
with a red edge and one Retry icon whose hover is the error. Only the viewer's own and shared cards act: apart from Sign in, their actions sit
behind a ⋯
shown on hover and always on touch screens and at phone width, hidden while the
card signs in, drains or takes a token. Explanations are hover text only. An open token
field keeps the provider's token instructions on an info icon inside it.
Personal and team spaces draw the same fold; a provider whose login RCP does not
manage, such as OpenCode, shows only its machine sign-in card, without state or
actions. A collapsed Members row, shown when the space has other members, counts
their signed-in own logins. A signed-out login's notice is one row: key mark,
provider, an icon (hover "Sign-ins") that opens this fold, and Dismiss. On Runs,
work waiting on another member's own login names them instead of the icon; the
landing page omits those rows. A failed list load marks
the fold itself.

`/api/space/machines` lists, creates, configures, and deletes machine cards. A
card view carries its settings (`job_manager` of `slurm`, `none`, or null while
undecided; `jobs_root`; `access_hint`; `provider_paths`), the provider rows with
cached readiness, the route probes of any project using it, `agents_run_here`
(some project's agents run on it, so its helper jobs launch there), and `reach`:
the last on-demand check from each machine an agent runs on.
`PATCH /api/space/machines/{machine_id}` changes only the fields given; an empty
provider path forgets it, and a compute change clears the card's probes and
re-checks them before it returns, so the returned card shows the new routes.
`POST /api/space/machines/{machine_id}/compute/check` re-runs the route probes
and reach now. Both settle an undecided job manager, even on a card no project
uses yet. `POST /api/space/machines/{machine_id}/providers/{provider}/resolve`
finds the executable on the machine and records it on the card. Any readiness
probe of a card with no recorded path records a discovered executable that
answers `--version`, so Resolve only re-finds a moved CLI. A card carries a boolean
`deletable`: true only when every project can be read and no repository
lives on it in any project, including as a project's base. Delete refuses
with 409 while the machine has open terminals (`detail.code`
`machine_has_terminals`), while agent work runs on it, or when a project
started using it after Delete read the listing projects. Otherwise Delete
detaches the machine from every listing project before deleting the card. If
detaching fails, the error is returned and the card stays.
A `PATCH` of `host` or `os_account` that changes the route runs the one
[edit check](projects-spaces-and-operations.md#space-machines); a host another
card holds returns 409.
A team create with a blank account fills it from a login. That login and a
route edit's login refuse with 422 and a `detail.code` of
`authentication_failed`, `host_key_unknown` (with the fingerprint),
`host_key_changed`, or `unreachable`. `POST /api/space/machines/host-key` takes
`{host, fingerprint}`, rescans, and appends the key to the route's first
`UserKnownHostsFile` only when the fingerprint still matches and no key for that
name is recorded. A `PATCH` of `writable_paths` validates each
path on its machine: absolute, an existing directory, no `:` or `$` or control
characters, not `/`, and not inside RCP's own storage.
A `PATCH` of `provider_autocompact` merges the given providers into the card's
map of provider id to auto-compact setting; each provider profile validates its own value (Claude:
`auto` or a token window, rendered as `--autocompact`; Codex: a token count,
rendered as `model_auto_compact_token_limit`; Antigravity: 30000 or more tokens,
passed as `AGY_CLI_AUTO_COMPACT_OVERRIDE`), an empty value restores the CLI
default, and a provider without the setting is refused. The launcher reads the
card at every launch on that machine, so an edit applies from the next turn and
is not recorded with any turn.
A `PATCH` of `provider_shell_timeout` uses the same per-provider merge and empty
value removal. Claude, OpenCode and Codex accept whole minutes from 2 through
120. The card exposes `shell_timeout_providers` entries with `provider`, `label`
and `default_minutes`, alongside `autocompact_providers`, and uses one setting
row component for both fields. Unset shell timeouts keep the provider default;
the resolved value also sets the ask hold, with a 30-second margin.
`/api/space/machines/{id}/directories` lists one directory level on the machine,
filtered then paged, marking protected entries; project setup's folder browser
uses the same endpoint. `GET /api/space/machines/{id}/browser` reports that
machine's agent-browser readiness, reaching the host, so cards load it one
machine at a time rather than with the list; `POST .../browser/install` is the
explicit, bounded install. Project snapshots expose non-secret compute metadata; readiness exposes a backend-owned
execution-machine/target-machine matrix with distinct unreachable, authentication,
and host-key states. Normal readiness reads reuse the last result; only an
explicit refresh runs network probes, and a machine route or execution-binding
change invalidates the cached matrix. Settings writes never accept private keys
or passwords.
History and task detail own
complete provider attempts, stages, events, diagnostics, package versions,
answers, graph outcomes, and recovery chains.

In a team space, Settings also reads one authenticated `/api/server-status`
projection. It carries backend-owned labels and presentation tones for the
running/current/managed/upstream release relationship with the running,
installed, and latest release versions and the release check time and any
failure reason, update
readiness, the
latest backup attempt and latest independently retained protected-archive
receipt, protected and uncaptured project counts, completed-restore age,
installed machine-tool readiness, and private provider-check availability. The
browser formats timestamps, byte counts, and commit abbreviations only; it does
not reconstruct operational state from raw status vocabularies. An unsafe
concrete doctor, backup-receipt, or restore read fails visibly instead of
becoming an empty or healthy panel. Each `rcp server` command it shows is the
operator's own line (`rcp.operator_commands`): `sudo` for root work and
`sudo -u <service account> -H` for the rest.

That route is GET-only and available only to an authenticated team member.
`?refresh=true`, sent by the panel's refresh button, only shortens the release
lookup bound to 1 minute. It
does not configure or run backup, update, restore, Git credential preparation,
project provisioning, provider login/check, or member removal. It also does not
enumerate the console operations that do: an operator holds machine authority
already and reads `rcp server --help` on the machine, so restating that
catalogue in a member-visible panel adds a second place for it to drift. A
command still appears in the Web surface where one specific request needs it,
carrying that request's own identifier. The desktop operator
bridge remains the only native launcher and accepts only its fixed
project-provision command.

## Causal and relation presentation

Causal layout is a read-only derived projection from the same graph revision.
Feedback strongly connected components rank together; layout never generates a
graph action or breaks a cycle by changing truth.

Evidence node detail presents observation, interpretation, role, validity,
origin, provenance, and artifacts. The Hypothesis relation/detail surface owns
each claim-relative direction, relevance, weight, scope, and qualifications.
Historical global strength is clearly legacy and never shown as current edge
weight.

[Glossary presentation](paper-artifacts-and-result-views.md#glossary-presentation)
owns inline definitions.

## Desktop shell

The desktop window is a client of backend-owned durable work. Closing or hiding
the window never cancels a task. Reopening attaches to the healthy owner and
current app state. Closing a full-screen window first leaves full screen and
keeps the window hidden once macOS finishes the transition, so no empty
full-screen Space remains.

No link strands the app on a page it does not serve. Rendered Markdown keeps
node, repository-file and in-app `#/` links; external `http(s)` and `mailto`
links open a new tab, and any other link renders as plain text. A link the page
did not handle that would leave the app document opens a new tab instead, and a
page navigation to a path the server does not serve redirects to the app. In the
desktop app a link that names a new window opens the same way, because the shell
plugin's own handler for such links fails without opening anything.

A packaged launch has one 60-second deadline, from spawn to the backend's first
healthy answer. That answer waits for app startup, which runs migrations after an
update, so a separate shorter health wait would stop a healthy backend.

A source-mode frontend rebuild preserves content-hashed assets from the prior
build so an already-open window can keep lazy-loading its coherent bundle until
the researcher reopens it. Packaging and server startup use a clean build. If a
chunk is nevertheless unavailable, the client performs one bounded document
reload; a repeated failure renders an explicit reload action instead of a blank
window or reload loop.

The shell keeps the stdout and stderr of the backend it owns for the whole
run, not only until launch, in `backend.log` in the app's log directory. Each
line carries a UTC time and its stream, and owner sign-in codes are redacted.
A marker line names each run's start and, when the shell sees it, its exit. The
file rotates at 5 MiB and keeps three older files, so the set holds at most
20 MiB. An adopted backend's output belongs to whoever started it. A failed launch still writes its whole capture to
`backend-launch-failure.log` and names it in the dialog.

App Quit gracefully asks only the backend process this shell owns to pause
recoverable work and shut down. It never kills a reused backend or unrelated
process. If graceful timeout is exhausted, the shell reports the forced path
truthfully. Singleton replacement and frontend build ownership stay in the
launcher, not manual PID cleanup.

Artifact, report, and repository-file previews open in one panel inside the main
RCP window. The desktop has no native preview-window commands, and same-origin
popups create no window: a recognised artifact or report URL opens in the main
panel, and any other popup is dropped and logged. Native downloads resolve
through shell-controlled destinations. Every surface opens a PDF artifact in the
in-app viewer.

In personal project setup, every local repository path has a native folder
action in the desktop shell. Selecting a folder fills its absolute path;
cancelling preserves the current value. An SSH repository keeps its manual
absolute-path field and also offers a backend-owned bounded browser in both Web
and desktop. The browser uses only SSH credentials already configured on the
machine running RCP, opens at the authenticated remote user's home, and lists
one directory level per request without recursive discovery. It labels direct
children that contain `.git` or `.research`. An authentication or host-key
failure names the exact RCP machine where ordinary SSH state must be repaired;
RCP never accepts or stores a password, private key, or credential path. Team
project provisioning continues to use server-managed checkout paths instead of
this personal path browser. Every SSH destination is centrally rejected before
OpenSSH when it is empty, option-shaped, or contains unsupported characters.
Editing the repository location, host, or path aborts and invalidates an
in-flight browse request, so a late response cannot replace the new target.
Strict host-key browser calls use a direct OpenSSH transport with connection
sharing disabled, so an existing multiplexed master cannot bypass the check.

The desktop may add shell-only dictation, update, reconnection, and packaging
behavior only where a native test owns it. Browser verification
does not stand in for native window lifecycle.

A local Codex thread created through RCP's app-server runtime is stored by Codex
and may therefore appear in the Codex Desktop task list. RCP uses that as an
inspection surface only. Sidebar ordering, loading, takeover, and concurrency
remain Codex Desktop behavior rather than RCP product state.

### Dictation

The composer dictates through **macOS** (desktop app only) or one of the
member's **service connections**, chosen in the member's own Dictation and
voice card in Space Settings. Network services work on the desktop app, the team
browser app, and the team phone web app; a personal paired phone stays
notify-only. A client whose member chose macOS outside the desktop app shows the
microphone disabled with a pointer to Settings. One microphone owner refuses a
second holder.

A connection is an OpenAI-compatible server (OpenAI, Groq, or a custom base URL)
or Gemini. Each member's connections, keys, and selection live in
`service-connections/<user_id>/` under the data directory, written privately
and atomically under one per-member lock that rechecks membership. Keys never
appear in a response, a validation error, or a log. For dictation, Connect
transcribes two bundled clips recorded from real `MediaRecorder` output
(WebM/Opus and fragmented MP4/AAC) of a short spoken phrase, and saves the
connection only if one returns a non-empty transcript, recording the accepted
formats. An empty transcript fails the check, because a model that cannot read
the reply or the audio looks the same as silence. The connect card does not ask what a service
is for: the Web connects with the `transcription` purpose, and the member picks
uses afterwards under **Dictate with** and **Runs on**. Picking an OpenAI
connection under **Runs on** adds `voice` and runs the voice check then. The
API still accepts `voice` at Connect, where a voice-only key skips the clips.
A custom base URL must be `https`, or `http` to loopback.

**Why:** Dictation billing and voice data belong to the member, unlike a shared
execution-account provider login. Backend calls keep service keys out of browser
scripts and provide one path for desktop, browser, and phone. Connections stay
outside backups and must be reconnected after restore. The service account can
read them; custom URLs have no internal-address fence because members already
have that network reach through terminals.

On a macOS or Windows computer, the Connect card opens by naming the keyless
route: a dictation shortcut set in the ChatGPT desktop app types into the
composer like any other text, so RCP needs no connection for it. ChatGPT's Linux
app and phones cannot type into other apps, so they never see it.

One card connects a service and later edits it. It holds every model the
service has, each with what it does: the dictation model, and for an OpenAI
key the live voice model and the thinking (delegation) model. Each model
is a dropdown of the provider's current ids plus **Other…** to type one.
`POST /api/service-connections/models` lists them for a key not yet saved, and
`GET /api/service-connections/{id}/models` with a saved connection's key. Both
return `{transcription, delegation, live}`, read live from the provider's `/models`
list, which carries ids but no capabilities, so names choose the candidates:
dictation ids contain `transcribe` or `whisper` and are not `diarize`, `live`,
or `realtime` streaming models; delegation ids are OpenAI `gpt-4` and later,
newest first, without dated snapshots or transcription, speech, realtime, live,
image, search, or instruct models; live ids start with `gpt-live` and are not
transcription models. Ids with a `shutdown_date` are hidden. Gemini lists only
its `generateContent` transcribe models, because RCP sends audio without an
instruction; a custom server lists every id, named ones first. A failed listing returns `model_list_failed` (502), or `service_access_denied` when the provider refuses the key, and the card falls
back to a text box with that reason. The save check stays the authority.
Connect takes `live_model` and `delegation_model` for an OpenAI key, with or
without `voice`, and checks each changed one with `GET models/{id}` using the
key of the connection that runs voice, or its own key when none does. Giving a
connection `voice` checks both current values with that connection's key. A
value or voice connection changed by another request during a check returns
`connection_changed` (409). The card lists models only
after a key is entered, never sends a key to another service, and lists a
custom server only once its address field is left. `PUT /api/service-connections/{id}` takes
`{purposes, model, live_model, delegation_model}` and checks only what changed
with the stored key: a new dictation model reruns the clips, a new voice model
reruns the lookup. Omitting `purposes` keeps the stored uses, so a model-only
save from the card never replays uses changed elsewhere. A voice model holding
the edited connection's key or the voice payer's key is refused before any
lookup. The key cannot be edited; a new key means disconnecting and
connecting again. The voice models stay member voice settings, written under
the same lock as the connection, because one connection holds `voice`; two
OpenAI connections show and edit the same values.

`POST /api/service-connections/{id}/transcribe` takes one raw audio body of an
accepted format, bounded by `Content-Length`, the bytes actually received, a
read deadline, and a per-member concurrency limit, and holds it only in memory.
Outbound calls skip proxies and redirects and read a size-capped response under
one deadline; upstream errors are bounded and never echo the key, and a
transcript that contains the key is discarded with an error rather than
edited. The team
middleware admits the two audio types on this route only. On the personal
loopback server another site's `audio/*` request needs a CORS preflight, which
the server refuses, and a no-cors request loses its type and gets 415.

The client records with the first accepted format `MediaRecorder` supports and
pins the connection id when recording starts. Network dictation has no length
limit. One stream records back-to-back pieces, each one upload: the first ends
at the first 0.4 s pause after 5 s, so a failing service shows within seconds;
later pieces end at the first pause after 40 s, and every piece ends by 55 s.
Pieces transcribe strictly in order and append to the dictation span while the
composer shows the elapsed time and whether a piece is transcribing. While the
microphone opens, the client also lists the connection's models and waits for
the answer before recording, so the check never holds a transcription slot an
upload needs; a 401 or 403 returns `service_access_denied` (502, with the
provider's sanitized message) and dictation fails before anything is recorded,
while any other listing failure is ignored. A piece that reaches 55 s ends even
when the next one cannot start.
Transcription failures carry `service_access_denied` (401 or 403),
`transcription_rejected` (another 4xx), or `transcription_upstream_failed`
(5xx, redirect, or transport); only the last, or a lost connection, is retried
once after 2 s. A second failure stops recording.

Speech that cannot reach the draft is kept in memory per chat while the app
runs, never on disk: the failed piece and every later one, or, when typing,
sending, or leaving the chat detaches dictation, every piece still to come.
**Retry** (or **Insert**, when every kept piece is already text) continues where
dictation stopped if the draft is unchanged, else at the cursor, and transcribes
with the current dictation choice. Starting a dictation or sending asks before
kept speech is discarded. A page hidden while recording or while dictation
starts (a phone locking or switching apps) stops like Stop and says why. macOS dictation stops at 55 s: a
ring on the microphone drains over that time and turns amber, with the seconds
shown, for the last 10. Native
dictation reports `preparing` while macOS downloads the on-device model and an
`engine` (`speech_analyzer` or `apple_server`) on `recording`; every result
carries the whole session text. `desktop_stop_dictation` takes `finish`: Stop
delivers the final result before `stopped`, invalidation cancels. SpeechAnalyzer
needs only microphone access; speech recognition permission is requested only
before the older recognizer. A desktop build without the macOS 26 SDK skips
SpeechAnalyzer with a warning; release builds require it, and CI fails if any
macOS 26 Speech symbol or Swift library is a strong import.

### Update notice

Installs follow promoted `vX.Y.Z` releases. The normal macOS install is the
unsigned prebuilt app in companion `desktop-vX.Y.Z`; source installs follow tags.
The install script and Tauri updater avoid downloaded-zip quarantine; manual zip
installation needs macOS approval. Only published prebuilt apps enable the updater.

**Why:** Release alignment avoids desktop/server drift and per-merge notices;
prebuilt apps remove developer-tool setup. Companion releases preserve the server
release's fixed asset contract. Updater signatures use a separately backed-up
minisign key, not Apple signing, with `latest.json` on `mac-latest`. Team servers
need operator authority and source builds may contain local work, so neither
self-updates. Procedures belong to [desktop](../desktop.md) and
[installation](../install.md) guides.

`GET /api/update-notice` returns the release check, looked up again first when
its cache is older than 10 minutes: space, status
(`update_available`, `current`, `pinned`, `unchecked`, `failed`, `off`,
`unknown`), current and latest versions, check times, companion readiness, a
locally built download URL, and the update command. The one update surface,
shown on the project index, setup screens, and every project view, renders it:
a team space shows `sudo rcp server update`, preceded by
`sudo rcp server supervisor update &&` when the release's supervisor wheel is
newer than the installed receipt's supervisor version; a source checkout shows
`scripts/update-from-source vX.Y.Z` (with `--desktop` from a source app); a
prebuilt app without an updater shows a Download button only once the companion
is confirmed. A published prebuilt app has the Tauri updater enabled and checks it
at launch, whenever its window is shown, and whenever the release check first
reports a newer release with a confirmed companion. Its own release is offered
only by that check: the surface shows the native **Update** button, which
replaces and relaunches the app and asks before interrupting running agent
tasks, and never the Download fallback. Its notice uses the
[shared banner dismissal](interface-and-visual-design.md#project-shell): hiding a
release also hides its compact active-work marker until a different version is
offered. A failure is a separate occurrence; clearing it lets a later failure
show again. Expanding an active-work update applies only to that offered version.
The native shell reports its build kind, version, and checkout through
`desktop_build_identity`, because a desktop may reuse a backend of the other
kind. A source app compares its own version even when the backend
reports `current` and `source_at_release` (its checkout `HEAD` is the latest
release commit; a later commit keeps the same base version), because its native shell can be older than an updated
checkout; it then shows `scripts/update-from-source vX.Y.Z --desktop`. A visible page polls the endpoint (30 s while `unchecked`, then 10 min,
and on becoming visible); dismissal is per release. A protocol mismatch names
the confirmed download, the releases page when the check is unavailable, or the
update script for a source build.

## Frontend trust boundary

Provider naming is a backend answer. Readiness exports each provider's runtime
choices and its default, and a task exports the label for the runtime it ran
on, so no surface maps a durable runtime id or
picks a default itself.

The browser may stage human drafts and render backend projections; it is not the
owner of authority, tasks, graph rules, provider authentication, watcher
delivery, or canonical state. Provider implementations own authentication
mechanics for the execution account; the shared account lifecycle owns durable
state and recovery. Client-generated ids,
cached target selection, URL fragments, artifact messages, and provider output
cannot select a different project, conversation, branch, authorizer, or graph
target.

Unsent drafts kept in browser storage (graph drafts, chat messages, chat
references, and project Settings edits) are keyed by the
signed-in member's user id, so another member on the same browser never sees
or submits them. Until a member is verified, no draft is restored or saved.
Drafts stored before this scoping have no known owner; the web client deletes
them on load instead of restoring them.

## Client error log

The web client reports what went wrong on screen to `POST /api/client-events`,
so a failure the person saw leaves a server-side trace. It sends one event for
each error notice, each uncaught window `error` or `unhandledrejection`, and
each root render failure. The send is best-effort and silent: a failed send
never shows a notice, retries, or reports itself.

The route requires the same session as every other `/api` route. An event
carries only its kind, the error message and the current view name. The backend
cuts the message to one line of `CLIENT_EVENT_MESSAGE_MAX_CHARS`, refuses any
other field or a view that is not a bare name, and writes one WARNING record on
the `rcp.client` logger with the kind, view, its own release build, the member's
user id and the message. Nothing is stored. Each member gets
`CLIENT_EVENT_RATE_MAX_EVENTS` per `CLIENT_EVENT_RATE_WINDOW_SECONDS`; the first
event past that logs one limit line and the rest of the window answers 429
unlogged. The records reach stderr, which is the service journal on a team
server and the [backend log](#desktop-shell) on the desktop.

## Provider sign-in resume response

Verified sign-in, token save, and successful device sign-in retain
`resumed: { "checked": N }`. This is a coarse count of episodes inspected
by the ordinary periodic reconciliation pass, plus queued tasks and completed
watcher groups checked for the verified account. It is not a launch count:
already-settled episodes and inputs still waiting on other conditions may be
included. The web reports items rechecked for resumption.

### Versioned live artifact data

`GET /api/projects/{project_id}/artifacts/{artifact_id}/versions/{version_id}/live`
accepts no source declaration or file path. Project membership and the stored
graph target are checked for each read. The returned `rcp-live-data` envelope
contains ordered snapshots, completeness, final/static state, a diagnostic when
applicable, and the refresh interval. Saved final bytes are authoritative for
that version. Invalid declarations expose their stored reason as static data.
A `head` query parameter names the head of the shell's cached complete
graph; a matching head returns that snapshot as unchanged after rechecking
bindings.

`/api/projects/{project_id}/research-views` lists (`GET ?branch_id=`), pins
(`POST {artifact_id, branch_id}`), and unpins (`DELETE /{artifact_id}?branch_id=`)
the acting member's pinned views for one graph target. Writes are idempotent and
recheck membership; pin eligibility, the limit, and Keep commit together. Artifact
state reports `pin_branch_id`, its display name `pin_branch_name`, `can_pin`,
and `pinned_branch_ids` for the acting member. A project route with `view=artifacts` may
carry `pin=<artifact_id>`; the shell opens that pin once its target's pins load.
Pin lists refresh through the `artifacts` watermark family.

The authenticated artifact shell pins both HTML and live reads to one version,
polls while visible, and relays through the existing private artifact channel.
The agent frame remains opaque with its existing CSP and sandbox restrictions.
The shell is frameable only by its own RCP origin. It posts `thread_ids` (1 to
50 saved comment threads) and `fresh_session`, with an `Idempotency-Key`, to
`POST /api/projects/{project_id}/artifacts/{artifact_id}/comments`, which
returns 202. It returns the started task, or `{queued: true, queue_id,
operation_id}` when the artifact's chat has an active turn or the key already
has a queue row; a key whose queue row was removed or refused gets 409
([queued comment threads](conversations-episodes-and-watchers.md#queued-comment-threads)).
A conflict keeps the comments filed. A started turn sends `rcp-artifact-edit-started`
protocol version 1 to the same-origin parent with the artifact and operation
ids. The rail's Open agent link sends `rcp-artifact-open-chat` version 1 with an
in-app `#/` href, which the parent, overlay viewer or pinned view, opens.

### Inline artifact presentation

The stored artifact `viewer` and `content` routes accept `presentation=inline`;
`panel`, the default, is unchanged and any other value is a validation error.
The inline content route also reads `theme` and `color_mode`, falling back to
the app's default appearance for an unknown value. The chat fixes every inline
frame's height; no frame reports or changes it. Inline frames speak
protocol version 1 over `postMessage`, keyed by `type`:

- chat to shell: `rcp-inline-comment-mode` with `enabled`,
  `rcp-inline-selection-clear`, and `rcp-artifact-locate` with `id`, `anchor`
  and `scroll` for comment pins. The shell maps the first two onto the existing
  `rcp-artifact-selection-enable`, `rcp-artifact-selection-disable`, and
  `rcp-artifact-selection-clear` frame messages.
- shell to chat: `rcp-artifact-selection` with the bounded `selection`, or
  null, and a one-line `description`; `rcp-artifact-position` with `id` and
  `rect` for pin placement; and, in Paper previews, `rcp-paper-source` with `word` and
  `occurrence` and `rcp-paper-selection` with `text` and `rect`.

Page errors travel unversioned and keyed by `kind`: `rcp-artifact-error` with
`message` and `count`, and `rcp-artifact-error-clear`.

The chat accepts these only from that embed's own same-origin shell frame.

### Artifact viewer and run inventory

`GET /api/projects/{project_id}/artifacts/{artifact_id}/state` returns
`ArtifactViewerState` under project membership. It names the current version,
its position among retained versions, every retained version oldest first, and
whether the storage Undo rule has a retained predecessor. The viewer route takes
an optional `version_id` of a retained version and shows it read-only. Live is null for a static or invalid declaration, live
for a valid declaration, and finished once its final snapshot is saved. An
admitted nonterminal edit supplies `editing_operation_id`.

The comment offer and fresh-session requirement reuse comments admission and
the session reservation check without launching. The reply link follows the
artifact's own chat, Experiment node chat, or Runs orchestrator thread. Viewer
URLs target stored artifacts, including reports and PDFs; download-only
artifacts have no viewer URL. Download and retention information are independent offers.

`GET /api/projects/{project_id}/episodes/{episode_id}/artifacts` returns
`RunArtifactEntry[]` for the episode, including its Auto-research workers and
child Experiment episodes. It includes unexpired or kept artifacts and undeleted
reports, with the queried episode's report first, then creation order. An entry's
`can_keep` marks output not yet saved to Artifacts. Worker and
orchestrator labels follow the [canonical agent-name rule](conversations-episodes-and-watchers.md#agent-names).
Missing worker names use the instruction heading, or Worker. Both routes enforce project
membership, and the inventory rejects an episode from another project.

`GET /api/agent-threads/{thread_id}/artifact-list` returns
`RunArtifactEntry[]` for one agent, newest first. It answers for any agent
`accessible_agent` admits: project chats, Paper coach chats, orchestrators, and
Space threads. It lists the unexpired or kept artifacts of the agent's project,
or of the Space for a Space thread, whose chat is `thread_id`. An artifact's chat
is `artifact_chat_id(*artifact_reply_origin(...))` in
[artifact replies](../../src/rcp/storage/artifact_replies.py), the same resolver
that sends the artifact's comments, so a row and its Send agree. An
orchestrator's chat is its chain root's branch, which is also its agent id. An
artifact outside any chat is skipped.

The route scans the scope's artifacts in memory, as the episode inventory
does. An unknown agent, or another member's private one, answers 404, and each
artifact must pass `private_artifact_owner`.

## Bulletin channels

Each graph target has one Bulletin channel. Member-authenticated reads use
`GET /api/projects/{project_id}/bulletin?branch_id=&cursor=` and include the
project-wide roster of every non-archived Agents-board conversation and live project
members. Each roster row carries `id`, `chat_id`, `target_key`, `name`, `kind`,
`seat_node_id`, `started_at`, `state`, and `last_post_at`. The stored conversation
name matches its Agents card; private project-thread names remain visible to
project members in this roster. Post author names follow the
[canonical agent-name rule](conversations-episodes-and-watchers.md#agent-names)
on the server, including authors absent from the current roster.
`started_at` is its first turn time. Agent snapshots
and command reads keep their own channel's roster. Text is limited to 8000 characters; the server
extracts ordered, deduplicated `#node-id` references and valid
`<@member:USER_ID>` / `<@agent:ACTOR_ID>` mentions. Requests carry text, never a
separate references field. Posts carry `artifacts` metadata (`artifact_id`,
`source_name`, `media_type`) resolved at read time from the text's
`<artifact:ID>` tokens; a token naming no readable artifact of the project stays prose.
An artifact change bumps the Bulletin watermark, so open channels drop a deleted link. The
composer's paperclip opens the existing project artifact picker and inserts the
token. Each link renders as an icon and source-name chip opening the shared
artifact viewer, including its opaque HTML sandbox. Agent tokens must identify
an agent of the project in any channel, because the mention list offers every channel's agents; unknown tokens
remain ordinary text. The composer's `@` labels are unique across the project, the
shown channel's agents keeping bare names, and picking an agent from another channel
keeps the draft in the shown channel. The list opens above the composer, or below it
when the scroll area and the phone's pinned bars leave more room there.

A page holds whole threads: up to the page size of top-level posts, newest
first, each with all of its visible replies. The cursor follows the oldest
top-level post on the page, so a reply never lands on a different page from its
parent and `reply_count` matches the replies shown. Every page also carries
`newest_post_id`, the target's latest post including a reply in an older thread;
showing the newest page marks the channel read up to it. The Agents view opens on
the channel of the workspace's graph target, and picking another channel leaves
the workspace where it is. In the workspace's channel `#node` links and
suggestions use the loaded graph; in another channel a post's own references are
links that open the node on that channel's target. An agent's name or avatar opens
its chat. A sent post shows from the accepted response at once, before the
confirming read.

`POST .../bulletin` accepts `{text, key, reply_to}`. `PATCH .../bulletin/{post_id}`
accepts `{text, key}` and reparses references and mentions. `DELETE` on the same path soft-deletes the post. Only its author may edit or delete; another author
gets `403 bulletin_not_author`. A fresh edit or delete of a deleted post gets
`409 bulletin_post_deleted`; a matching successful receipt replays before that
check. DELETE uses a stable per-post key, so repeating it returns the original
success. A channel keeps at most 200 posts; a new post drops
whole threads, least recently active first, and an oversized thread loses its
oldest replies. Deleted replies and deleted top-level posts without
replies are omitted; parents with replies remain empty placeholders. Posts
include `edited_at`, `deleted_at`, `mentions`, and `reply_count`. Replying to a
deleted post is refused with `bulletin_reply_invalid`.

`GET .../bulletin/channels` lists main first, then non-archived branches ordered
by last post descending and name. Each row includes target, branch id, name,
last post time, and unread count capped at 99. Unread excludes the member's own
posts. `POST .../bulletin/read` with `{sequence_post_id}` advances that member's
target-local cursor without moving it backwards or bumping the shared Bulletin
resource version; the read client refetches channels itself.

A member mention produces at most one `bulletin_mention` notification per post
and mentioned member, including mentions first added by an edit, excluding
self-mentions. This preference defaults on. Reconciliation retains durable
observations across restarts. Deleting a post before reconciliation suppresses
its notification; editing away a mention preserves the accepted event. Links open
the channel in the Agents view, `#/projects/{project_id}?view=chats`, with
`branch_id` for a branch channel. An agent mention can wake an idle
Work chat, Experiment chat or Auto-research orchestrator, under the rules in the
[providers spec](providers-and-containment.md).

## Comment API

[Comment routes](../../src/rcp/api/comments.py) serve
[shared comments](paper-artifacts-and-result-views.md#shared-comments) under
`/api/projects/{project_id}`. `GET comment-threads?target_kind=&target_id=`
lists a target's threads. `GET comment-threads?target_kind=reply&chat_id=` lists
every reply thread in one chat, so a chat reads its threads in one request.
`GET comment-threads/{thread_id}` reads one for a link; both need project read. `POST comment-threads` starts a thread, `POST
comment-threads/{thread_id}/posts` replies, and `POST .../resolve` and `POST
.../reopen` change its state; these need project write. Posts are never edited
or deleted. `GET comment-mentions` lists the caller's mentions. Every route also
checks that the caller can read the target and answers 404 otherwise, because
the private-path check never sees thread ids. Refusals, including thread sends,
answer `detail: {code, message}`, where `message` is short text a person can
read. Each listed thread carries `can_send` for the caller.
[Comment models](../../src/rcp/comments/models.py) own the bodies.

The viewer's Send is `POST artifacts/{artifact_id}/comments` with thread ids and
the fresh-session flag. New turns and steers take `comment_thread_ids` beside
their message, which may be empty when threads are present. `/tasks` refuses a
client-built artifact context that carries selections. A new turn and the
viewer route key repeats on `Idempotency-Key`, and a steer on its `message_id`.

Per-agent comments use `/api/agent-threads/{thread_id}`
([agent comment routes](../../src/rcp/api/space_comments.py)): list, read,
create, posts, resolve, and reopen share the project comment handlers. The
agent's placement resolves its storage scope, project membership, and private
ownership once; every target must belong to that agent. Project comment routes
remain compatible and also serve project-wide paper and artifact targets.
A Space agent's comments are owner-only, with no members, mentions, or watermark.
Its turns and steers take `comment_thread_ids` like a project agent's.

Saving a post records one mention row per readable member it names. A
`comment_mention` notification goes at most once per thread and mentioned
member. Delivery keeps it only while the mention row exists, the thread is
open, and the device's member can read the target. Its link is
`#/projects/{project_id}/targets/{target}/comment/{thread_id}`, with the
target's branch key.

## Share links

A share link lets a team member send one `https://` URL for an item. A copied
link points at RCP's public share page (`SHARE_LINK_PAGE` in
[team access](../../src/rcp/team_access.py)) as
`<page>#s=<space_id>&h=<access host>&l=<token>`, where the host drops a default
port. Any browser can load the page, so a Mac member whose desktop app has this
space saved opens the item with no network setup. Other devices still need to
reach the access host. The page is `pages/open.html`, which
`.github/workflows/pages.yml` publishes from `main`. It reads only the fragment,
which never reaches the page's host. It runs one hash-pinned script and holds
no data. In a Mac browser it shows "Open in RCP" and sets the location to the
`rcp://open` handoff below. Every browser gets a link named "Open on <host>" to
`https://<host>/open#l=<token>`. A malformed fragment shows that the link is
incomplete. The team's own
`<access_url>/open#l=<token>` page keeps serving older links and that fallback.
The token is opaque and holds no names. It rides in fragments and request
bodies, never in a request path.
[Storage](projects-spaces-and-operations.md#share-link-storage) owns the rows.

[Share-link routes](../../src/rcp/api/share_links.py) answer 404 in a personal
space.

- `POST /api/projects/{project_id}/share-links` takes `{kind, item_id,
  graph_target}` and returns `{url}`. It needs membership and a readable item,
  else 404. With no team access URL it returns 409. Only a node uses the body's
  `graph_target`; every other kind takes its item's own target.
- `POST /api/share-links/resolve` takes `{token}` and returns `{project_id,
  project_name, kind, title, link}`. `link` is the
  [notification link](#desktop-notification-delivery) for the item, with the
  bare branch id as its target. An unknown token, a non-member, and an
  unreadable or deleted item all get the same 404 body. A member whose project
  state cannot be read gets 503, and the /open page offers a retry.
- `GET /open` serves `index.html` with `no-cache`.

Every create and resolve rechecks readability. The caller must be a live
project member, and a branch target must still exist. An artifact, Paper file,
reply, or chat must pass the comment target check, which also gives its graph
target and title. A chat must exist and be unowned or the caller's own. An
Auto-research conversation is its root episode and resolves to that episode's
branch. A
comment needs its thread and then its target to pass. A node must be in the
target's current graph.

**Copy.** In a team space whose `/api/team/space` has an access URL, Copy
reference becomes Copy link wherever it appears, with a Link icon. Elsewhere it
stays Copy reference. The same condition adds Copy link to the Paper file menu,
the chat header menu, each comment thread card, and a Link button beside the
time of each finished agent reply in the chat transcript. The clipboard write
starts inside the click with the URL still pending, because WebKit drops a
write made after an `await`. Drag keeps the reference URL. Inside the app, a clicked public-page link whose
`s` is this space's id opens in place, like a same-origin `/open` link.

**The /open page.** The token is read once at load, so a team sign-in in
between keeps it. The page uses the team sign-in card. Signed in, it shows the
item's kind, project, and title. Signed out, it shows no item details. It offers
"Open here" and, in a Mac browser, "Open in app", plus Remember (its note on
hover). "Open here" resolves the link after sign-in and hands it to the
notification resolver. "Open in app" sets the location to
`rcp://open?space=<space_id>&host=<host>&l=<token>`. The card waits until the
session state is known. A 503 shows Retry, in a browser and in the desktop
shell. In a browser a 404 shows "Not available" with no buttons. Any other
failure, and a 404 in the desktop shell, settles the link and shows "This link
is not available." over the app
([failure rule](../../web/src/open/openLinkModel.ts)). The remembered choice lives in browser storage: `app`, `here`, or
`ask` (the default). `app` skips the card and, after a short wait, shows an
"Open here" fallback; where "Open in app" is not offered, `app` acts as `ask`.
`here` skips the card. Space Settings' Appearance pane shows an "Open share
links" row (Here, Ask, and In app where offered) that edits the same choice in
a team space's browser only. The desktop shell never shows the card; it
resolves and opens in place.

**In place.** A click on a share link to the current space opens it in place,
without the card. It is a link on this origin or the space's access origin, or
any link whose fragment carries this space's `s`, `h`, and `l`
(`sameSpaceShareToken` in [open links](../../web/src/open/openLinkModel.ts)). A failed in-place open shows a
notice. Other share links open in a new tab.

**Desktop.** The release app registers the `rcp` URL scheme and RCP Dev
registers `rcp-dev`, each in its own Info.plist. The shell accepts only
`<scheme>://open` with `space`, `host`, and `l`, and never logs the token. A
link waits in the same pending slot as a notification click, so a newer click
replaces it. A link that launches the app is kept. The shell matches `space`
to a saved team connection's verified space id and opens that connection's
`/open#l=<token>`. It never contacts `host`. An unconnected match is
reconnected once; if that fails, a banner names `host` with Retry and Dismiss.
With no match, an update-notice-style banner names `host` with "Add team
space", which opens the add dialog empty, first returning to the personal
space when another team space is open; `host` is shown only as text. The
link stays pending until the space is added or the banner is
dismissed.

## Paper turn API

[Paper turn routes](../../src/rcp/api/paper_turns.py) serve a Paper chat turn's
[change list](paper-artifacts-and-result-views.md#a-turns-change-list) to
whoever can read the turn's reply. `GET
/api/projects/{project_id}/paper/turns/{operation_id}` returns the turn's
before and after version ids and its changed files, clashes first, each with its
added and removed line counts. A turn that never took the Paper returns no
files and null version ids. `GET .../file?path=<path>` returns one file's turn-start
text, the agent's text, and their line hunks; a clash row also carries the
current text. An unreadable turn, and a file the turn did not change, answer
404. [Turn models](../../src/rcp/paper/turns.py) own the bodies.

## Agent thread API

`GET /api/agent-threads` returns the acting member's lazily created Space and
project threads: `thread_id`, `kind`, `is_default` (the place's original
thread; every other thread of the place is a branch), `project_id`, `project_name`,
`agent_name`, `unread`, `last_finished_at`, `last_activity_at`, `live_state`,
`chat_state`, `live_label`, `watching`, `latest_operation_id`, `browser_requested`,
`capabilities`, `archived`, and `agent` (the thread's saved agent pick, or null). The Space
thread comes first, then project threads by latest activity. `live_state` is idle, queued, running,
paused (also an interrupted turn), `failed` (the latest turn failed and no retry or resume of it started)
or `needs_you` (one of the thread's own questions or cards is open, including a
Space thread's approval card, or its turns raised an unparked pending Proposal). `chat_state` is the thread's one
[chat state](interface-and-visual-design.md), also served as `chat_state` on each
`GET /api/projects/{project_id}/chats` summary (null for an Auto-research
orchestrator); a closed thread is done. Its waiting counts every live watcher of
the chat and of the runs it started, except watchers armed by an ended run that was
not continued, and Auto-research workers' watchers. `watching` counts only the active or
degraded watchers the thread armed outside a run; a run's watchers are counted
once, on that run's Running row. `live_label` is the state's short text for the Running list, null
when idle without watchers; a failure reads as a sign-in need when its
`failure_kind` is `provider_auth`, else as a session limit when
`classify_terminal_error` says so. `latest_operation_id` names
the newest visible turn, so a view can follow a project turn whose member
message reaches the transcript only when it settles. A thread's turns are the
tasks of its own kind (`space_chat` or `project_chat`); an Experiment it started
is not one. `unread` compares the newest finished turn's finish (succeeded,
failed or interrupted, not paused), `last_finished_at`, with the member's read
marker. Messages
carry earlier times than their turn's finish, so the view marks read through the
`last_finished_at` of the listing its transcript was loaded with. Threads of projects the
member left are closed and omitted; listing reopens every other thread.
`capabilities` lists one member-facing line per capability of the thread kind,
from `AgentProfile.welcome()` in
[`agent_profile.py`](../../src/rcp/agents/agent_profile.py), which reads the
record of each verb its turns can be granted. A test holds every grantable verb to a line. Every agent queues, schedules,
forks and archives, so the view shows those controls without a flag.

`GET /api/agent-threads/cards`, with optional `thread_id`, returns
`{proposal_cards, asked_cards, questions, episodes, next_expiry_at, run}` for the member's open project threads in their
projects: not closed, not archived, and never ensured by this read. A named
thread must be the member's own; a named Space thread returns only the cards it
asked, while open and unarchived.
`proposal_cards` are `ProposalCardView`s (project, `graph_target`, `branch_name`
(null on main), raising thread, `chat_title`,
`parked`, the raising turn's first attempt and its creation time, the Proposal,
`stale`, `refreshable`, attention's change lines, and `decision`), newest turn first.
`decision` is set when the Proposal records a Decision choice: that Decision as it
reads once approved, and its node. Its change lines then cover only the other changes.
`asked_cards` are the threads' pending card questions the member can answer,
including claimed and parked ones, with `project_name`, newest first. The member-wide read's `asked_cards` also include the cards the
member's open default Space thread asked; a Space branch's cards never relay. State comes from each project's local display snapshot, so no
remote read happens. A member-wide read skips and logs a project whose main
cannot be read; for a named thread an unreadable main is 503. An unreadable branch
is skipped and logged.

The member-wide read's `questions` span every member project, except those a
member project thread already lists under its `episodes`. A named open default
project thread receives only that project's questions, excluding its own chat's
questions because those already appear inline; a project branch receives none,
only its own cards and child runs. Closed, archived and named Space
threads have no relayed questions. These are pending questions with no card that
`question_recipients` gives the member, newest first. Each row is the question serialization plus
`project_id`, `project_name`, `source_label` (the episode's Space Runs title,
or the chat or thread title, null when the chat has none) and
`answer_continues` computed as the episode question list computes it.
Answers use `POST /api/projects/{project_id}/questions/{question_id}/answer`.

`GET /api/projects/{project_id}/cards` returns `ProjectCardList`
`{proposal_cards, asked_cards, questions}`, the Inbox's cards and the union of the
member's docks for the project. `proposal_cards` lists every pending Proposal
that main and each open branch draw; `thread_id` is null when no member chat raised it, and `chat_title` is
set only for a chat the member can open. A Proposal filed by no task has an
empty `turn_id`, and its `turn_created_at` is its filing revision's time. `asked_cards` are the card questions the member
can answer from every project chat that can still take a turn, other members'
private threads left out, and from their
default Space thread when the card acts on this project, each with `chat_title`.
`questions` are the project's relayed questions for the member, as above. Each
list is newest first, parked rows included. An unreadable main is a 503; an
unreadable branch is skipped and logged.

`POST /api/projects/{project_id}/proposals/{proposal_id}/park` takes
`{"parked": bool, "branch_id"?: string}` and returns `{"parked": bool}` under
project write admission for a patch-capable member. A park applies to one graph
target: main, or the named branch. Parking a Proposal that is not pending on that
target returns 409 `proposal_not_pending`; unparking always succeeds. A park or unpark moves the
project's `chats`, `questions` and `digest` versions and both member watermark
versions (`agent_threads`, `agent_cards`).

A named thread's `asked_cards`, `questions` and `episodes` come from `chat_dock`
in [`api/agent_threads.py`](../../src/rcp/api/agent_threads.py), which
`GET /api/projects/{project_id}/chats/{chat_id}/cards` also calls for a shared or
node chat, under the chat question route's membership and private-owner checks;
that route's `proposal_cards` lists the pending Proposals this chat's own turns
raised, stale ones included, and is empty when the project state cannot be read. `episodes` lists the chat's runs, newest
first, each the current member of its continuation chain. A `chat` run is one
whose chain root names a turn of this chat. A `node` run, listed for a node chat
only, is an Experiment run of that chat's node that no chat and no
Auto-research parent started. Every run that is not completed, stopped or
failed is listed; ended runs stop at the newest
`CHAT_DOCK_ENDED_EPISODE_LIMIT`, so the list survives a reload without growing
unbounded. Each entry is `{episode, title, source, link, questions}`: the Runs
`EpisodeResponse`, the presentation title, `chat` or `node`, the Runs link, and
the chain's relayed question rows. An Experiment run that is its node's current
run carries the Experiment control's `presentation`, so the chat and Runs show
the same state; an older run of the node keeps its own with the node title, and
a run whose graph cannot be read keeps the episode presentation, titled by node
id. The buckets are disjoint by question id: the chat's own questions stay
inline, its runs' questions appear only under `episodes`, and `questions` holds
the rest of the project's relayed questions for a Project Agent thread only; a
shared or node chat's `questions` is empty. `next_expiry_at` is always null.
`run` is the chat's newest Experiment episode as an `EpisodeResponse`, with the
Experiment control's `presentation` when it is its node's current run, or null;
the header run chip reads it. Space-thread and no-thread responses omit it.
Entries serialize without graph branch summaries, so a branch-owning child
lists like any other.

A question's `card` omits the action receipt. A plan card (`experiment_start`
or `auto_research`) instead names its run: `started_episode_id` is the episode
its Start created, and `current_episode_id` is the newest member of that
episode's continuation chain. Both are null until the card starts a run.

`GET /api/agent-threads/running` returns `{rows, needs, total}` for the
acting member ([behavior](conversations-episodes-and-watchers.md#private-agent-threads)).
Each row has `kind` (`experiment_loop`, `auto_research` or `thread`), `id`,
`project_id`, `project_name`, `title`, `needs_you`, `label`, `watching`, `at`
and `link`. Episode rows exclude completed and archived episodes. They come
from `space_run_entries` in
[`api/index.py`](../../src/rcp/api/index.py), the builder `/api/space/runs`
also calls: `title`, `label` (`health_label`) and `at` (`last_activity_at`) are
that row's, `needs_you` is `run_section == "actionable"`, and `link` is
`#/projects/{project_id}/targets/{target_key}/episode/{episode_id}`. Thread
rows come from the thread projection, only when `live_state` is `needs_you`,
`running`, `queued`, `paused` or `failed`, or `watching` is above zero: `title`
is `agent_name`, `label` is
`live_label`, `at` is the thread's `last_activity_at`, `needs_you` holds for
`needs_you`, `paused` and `failed`, and `link` is `#/agent/{thread_id}`.
`watching` counts the row's own active or degraded watchers. Rows that need
the member come first, each group newest `at` first. `needs` and `total` are
counted before the list is cut to `SPACE_RUNNING_MAX_ROWS`.

Every per-agent action has one route under `/api/agent-threads/{thread_id}`:
`turns`, `transcript`, `tasks/{operation_id}` with its `steer`, `pause`,
`resume` and `retry`, `attachments`, `title`, `read`, `browser`,
`archive`, `branch` and `comment-threads`. Each of these handlers resolves the agent once
([`resolve_agent`](../../src/rcp/agents/agent_owner.py)); its placement picks
the storage scope and write admission, and another member's private agent
returns 404. `queue`, `watchers` and `schedules` check access to the agent with
`accessible_agent` and have their own rules (job Cancel above, queue and schedules in
their own sections). `agent`, `references` and `artifacts/{artifact_id}/state` serve
only the caller's own thread. `voice-entries` and `memory` serve only the thread's owner. A project agent that has no row yet takes a `project_id` query
parameter, checked against membership; once the row exists, a different
`project_id` returns 404. A project agent's `turns` body is the chat send, and
a `chat_id` naming another agent returns 422. A chat with turns or a pending
branch keeps its own scope and node, whatever the body names, so a node chat's
send stays a node turn. Its first send takes the body's `chat_scope`. `archive` and `branch`
serve project and Space agents. A private project thread's Send must be
`project_chat` Work on main; anything else returns 422.

The old project chat and task routes for these actions remain for one release
as aliases that call the same handlers. `tests/test_route_inventory.py` lists
them and refuses any new copy. The web calls only the agent routes.

Every agent's waiting work, the Space thread's included, lives at
`/api/agent-threads/{thread_id}/queue`. Another member's private agent or a
closed thread gets 404
([behavior](conversations-episodes-and-watchers.md#private-agent-threads)).
`POST` takes a [`QueuedMessageBody`](../../src/rcp/api/agent_threads.py) with a
UUID4 `Idempotency-Key`, needs a patch-capable identity, plus write admission
for a project agent, and returns 202 `{queue_id, turn_id, operation_id}`. It runs one
drain pass, so `operation_id` is set when that pass started the turn. It
returns 422 for no text, files or comment threads, text over
`AGENT_THREAD_QUEUE_MAX_CHARS`, a model or reasoning pick without its provider,
provider skills on a Space agent, unclaimable files, or a key reused with
another message. It returns 409 for an archived or refused thread, a thread
holding `AGENT_THREAD_QUEUE_MAX_ITEMS` unstarted messages, a comment admission
conflict, or a comment thread another queued message holds. `DELETE .../queue/{queue_id}`
removes an unstarted or refused message; a started one is 409. `GET` returns
`{items}` ordered by readiness: `{kind: "handoff", handoff_id, message,
source_agent_name, ready_at}` for pending handoffs whose Space turn succeeded,
`{kind: "message", queue_id, message, created_at, refusal_reason,
attachment_count, comment_thread_ids}`, and, on an Experiment agent's thread,
`{kind: "mail", message_id, sender_name, message, created_at, refusal_reason}`
for undelivered human mail, where `refusal_reason` is `resume_to_deliver`,
`add_turns_to_deliver`, or null. That chat's transcript adds each delivered mail
as a `source: "mail"` user line with `sender_name`, before the turn that claimed
it ([Experiment mail](conversations-episodes-and-watchers.md)).
`POST /api/agent-threads/{thread_id}/mail/send` delivers the live Experiment's
waiting mail now and returns `read_at`: `steered` into a turn that takes live
input, `now` for a wake, or `next_turn` when the turn cannot take it. The strip
offers it once, as Send now on the first unrefused mail row.

Chat transcripts and the Space transcript stamp each message's `shown_at`
(`stamp_shown_at` in `api/chats.py`). A member message shows its turn's first
attempt's `created_at`, so a Retry keeps the original send time. A reply shows
its task's `finished_at`. A steer, or a message with no task, has none, and the
web uses the line's own timestamp. Tasks load in one batch, plus one batch per
Retry-parent hop.

Space threads upload and remove attachments at
`POST /api/agent-threads/{thread_id}/attachments` and
`DELETE /api/agent-threads/{thread_id}/attachments/{attachment_id}`, using the
ordinary chat attachment request and response shapes. Another member's
private agent receives 404.
The attachment owner binds each set to the agent's scope, the thread id from the path,
and the client id. Turn admission claims that set under its idempotency lock and
releases it if no task was recorded. Retry retains the claimed batch.

A Space thread sends with `POST /api/agent-threads/{thread_id}/turns`, body
`{message?, provider?, model?, reasoning?, timezone?, attachment_set_id?, attachment_client_id?, comment_thread_ids?, invoked_workflow_ids?, invoked_skill_ids?, fast?, compact_first?}`.
The attachment fields must be supplied together. A turn needs a nonempty message
or `comment_thread_ids`: saved threads on this thread's replies or on artifacts
its own turns produced ([Space comments](#comment-api)). It returns 202 with
`{operation_id}`, 404 for an unowned thread, 422 for an invalid
artifact comment, or 409 when admission refuses. With an `Idempotency-Key`, a send
to a busy thread is queued and returns 202 with `operation_id: null`, `queue_id` and
`turn_id`. Without a key, or with `supersedes` or `worktree_integration`, a busy
thread returns 409. It needs a patch-capable identity. Admission
honors a UUID4 `Idempotency-Key` through the same durable receipt as
project chat: a replay by the same member and route returns the original operation.
Its task reads and controls are `GET /api/agent-threads/{thread_id}/tasks/{operation_id}`
and `POST` to that path's `steer`, `pause`, `resume` and `retry`. Resume and
Retry honor the `Idempotency-Key` the same way and return the task the first
request started. A Retry of an ordinary turn that another attempt already
continues returns that attempt and starts nothing, so a late second click is a
no-op. Project chat routes enforce the same ownership, including
empty threads before their first turn. Task and question detail/control routes
return 404 for another member's private thread; lists filter before pagination.
Chat display and read projections also exclude other members' private ids.
Task references and Bulletin artifact reads refuse another member's private
artifact.

Task rows, Patch history summaries, episode responses and Bulletin posts expose
`via_agent: {thread_id, name} | null`, derived from operational thread ownership.
This is a projection only; canonical Patch records and replay are unchanged.

Space turn artifacts use owner-checked
`/api/agent-threads/{thread_id}/tasks/{operation_id}/artifacts/{artifact_id}/{action}`
reads for `content`, `download`, and `viewer`. They share the ordinary bounded
artifact reader and sandboxed viewer. Space artifacts do not expose project
Keep or discussion controls.

Project saved-artifact lists and artifact reads enforce private-thread ownership
from the artifact's chat or producing task. Another member's private artifacts
are omitted from lists and return 404 on reads.
