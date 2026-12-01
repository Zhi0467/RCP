# Branch agents from any turn

Extend [Branch this chat](../specs/conversations-episodes-and-watchers.md#branch-this-chat)
from "fork the source chat's latest session onto another graph target" to "fork the
session of one pinned turn, cut at that turn, on the same graph target". Extend
[Private agent threads](../specs/conversations-episodes-and-watchers.md#private-agent-threads)
from "one shown thread per place" to "the fixed original plus branches".

Checked on `feat/branch-agents-from-any-turn` at 697e49d25 and against Claude Code
2.1.333, Codex 0.172.0 and OpenCode 1.18.30 on this Mac. Paths are under `src/rcp/`
unless they start with `web/`, `tests/` or `docs/`.

## What the probes showed

Run on 2026-12-01 in a scratch folder, with real turns where a model was needed.

- **Claude.** A stream `assistant` event carries `uuid`, and it equals the transcript's
  chain-entry `uuid`. `claude -p --resume <id> --resume-session-at <that uuid>
  --fork-session` answered on a new session id and knew only the first turn's word. The
  flag is hidden from `--help` but is the Agent SDK's `resumeSessionAt` option; its help
  text in the binary reads "only messages up to and including the chain entry".
- **Codex.** `thread/fork` takes `lastTurnId`, "inclusive", and "the referenced turn
  cannot be in progress" (generated schema `v2/ThreadForkParams.json`). A turn id from one
  app-server process forked correctly in a later process and dropped the later turn. An
  unknown id fails with `-32600 turn not found`.
- **OpenCode.** `POST /session/{id}/fork` with `{messageID}` exists. Two facts differ from
  the plan:
  - `messageID` is **exclusive**. A fork at the second of three messages kept only the
    first.
  - An id that matches nothing is **not an error**. The server forks the whole session.
  So RCP must translate and verify the cut itself (see OpenCode below).

## Rule

A turn is **branchable** when all hold:

- it is an ordinary turn of a node chat, project chat, private project thread or private
  Space thread, and not an origin-bound artifact edit;
- it is settled, holds a `native_session_id` and `stage_root`, is not `history_only` or
  recovery-abandoned, and its provider is not Antigravity
  (today's `_usable_chat_fork_source`, storage/agent_tasks.py:2232-2258);
- its session is not dropped or swept. Today this reads the row's own receipts
  (agent_tasks.py:2215-2230). It now also reads the newest row that names the same
  session, because a later turn is where a stale session is discovered;
- it has a recorded **cut point**, or it is the **last turn of its session**: no other
  `graph_runs` row in the same bookkeeping scope has the same `native_session_id` and a
  later `(created_at, rowid)`. Rows of any status count, queued and running included,
  because a continuation carries its session from admission (agent_tasks.py:2647-2652).
  Two kinds of row do not count: an origin-bound artifact edit, as today
  (chat_forks.py:83-84), and a row that only names the session as its `fork_session_id`,
  which appends nothing to it.

A turn with a cut point forks at that turn, whatever the source did later. A turn
without one (every turn before this change, a failed or stopped turn, a Codex exec
turn) forks the whole session, so it is branchable only while nothing follows it in
that session. This is one rule with an optional argument, not two fork paths: the
provider call simply omits the cut.

## Data model

1. **Cut point per turn.** New nullable column `graph_runs.native_cut_point TEXT`, added
   with `_ensure_column` as migration 87 did (storage/base.py:3224-3228). It is migration
   `chat_fork_cut_points_v1`, which also clears the archive flag on default threads (see
   Old records). The registry ends at 99 (base.py:168-178), so it takes 100;
   parent-first takes 101 and fast mode 102. New field
   `AgentTaskRecord.native_cut_point`. Written once, in the transaction that completes the
   turn, only when the turn reaches `succeeded` (agent_tasks.py:6630-6634).
2. **Transport.** `ProviderStreamEvent` (providers/base.py:161-177, invariant 11) and
   `AgentEvent` gain `cut_point: str | None`. Both bridges copy it: the live one
   (agents/launcher.py:1988-1995) and the journal one (runs/recorded_turn.py:260-268).
   Both consumers then drop fields when they filter events, so the cut is captured
   **before** the filters, into `_ProviderOutcome.cut_point`, exactly where `session_id`
   is captured: at the top of the live loop, ahead of the answer/message rewrite
   (runs/shared.py:1189-1234), and at the top of `absorb_recorded_events`
   (runs/recorded_settlement.py:194-198). The last non-empty value wins. The pass owner
   copies it to `AgentTaskExecution`; `_complete_task_outcome` (background.py:2549) hands
   it to the success transition, which writes the column. Nothing is written on any
   other ending. A correction pass in the same session overwrites the value, because it
   ends later. The migration follows the whole precedent at base.py:3224-3228, including
   the resource-version comparison and `scripts/regenerate_registries.py`.
3. **Fork record** (`ChatForkRecord`, storage/chat_forks.py:21-56): `kind` adds
   `"space_chat"`. Nothing else changes.
   - `origin.source_operation_id` now means the pinned turn, not "the latest turn when
     the branch was made".
   - A Space fork stores the default `GraphTargetRef()` in both target fields, the value
     every Space task row already carries (storage/models.py:2250). So admission's target
     comparison (agent_tasks.py:2371-2375) and `chat_graph_target` need no Space case.
   - No cut field. The cut is read from the pinned row, which never changes after it
     settles. The record already dropped its pinned session for the same reason
     (chat_forks.py:34, 50-56).
4. **No carried cut.** `_FORK_FIELDS` (agent_tasks.py:7203-7208) is unchanged. The turn
   already carries `fork_source_operation_id`, and that row holds the cut for good. The
   launch reads the pinned row's `native_cut_point` once, where it builds the fork
   arguments (runs/shared.py:915-941), and passes it to the launcher. Only
   `ProviderTurnRequest` gains `fork_cut_point` beside `fork_session_id`
   (providers/base.py:205).
5. **agent_threads.** No schema change. The default-only unique indexes already allow
   more rows per place, Space included (storage/agents.py:70-78). `create_chat_fork`
   stops hard-coding `'project'` (chat_forks.py:302-306) and copies the source thread's
   `kind` and `project_id`. `ensure_agent` (chat_forks.py:307-313) gets the thread's
   `project_id`, which is null for Space, never the Space bookkeeping id: a Space id
   there would record project placement and fail the membership check
   (agents/agent_owner.py:104-110, storage/agents.py:160-166). It also stores the pinned turn's profile as the new thread's
   pick (`agent_provider`, `agent_model`, `agent_reasoning`, `agent_run_on`), so the
   picker shows the agent the fork will run.
   - **Scope id.** A fork row, its `chat_display` name and its tasks are keyed by one
     bookkeeping scope: the project id, or `store.space_id` for a Space thread, as Space
     tasks already are (storage/agent_threads.py:69-78). `ChatForkRecord.project_id`
     holds that value.
   - **Signature.** `create_chat_fork(scope_id, source_chat_id, operation_id, request_id,
     *, target_node_ids=None)`. `graph_target` leaves; the target comes from the pinned
     row. A Space caller passes no `target_node_ids`.
   - **Fast mode** adds `agent_fast` to the pick and to `FORK_PROFILE_FIELDS`
     (chat_forks.py:64); [its design](cards-in-scroll-and-fast-mode.md#fast-mode) owns
     that. The fork slice lands first; fast mode then adds only its field.
6. **Projections.** The thread row adds `is_default` (runs/agent_threads.py:175-198 omits
   it today). The task view adds `can_branch` beside `can_apply_again`
   (api/tasks.py:341). `can_branch` is an offer; the route is the gate. It is computed
   from the row alone plus one grouped query per task-list read, which returns the last
   operation id of each session among the listed rows. A row offers a branch when it is
   `succeeded`, holds a session, is not Antigravity, and has a cut or is in that set.
   The dropped-session check stays in the route, so the list needs no per-row join.

### Old records

| Old data | After the change |
|---|---|
| Turns with no cut point | Branchable only as their session's last turn. The first new turn of a chat is branchable at its own point. |
| Fork rows made before the change, already forked | Unchanged. They keep a `graph_target` that differs from the source; listing and the origin link still read them (storage/chat_display.py:156-170). |
| Old pending fork onto another graph target | Still forks onto its recorded target. The fork note states both targets from the record. |
| Fork rows made before the change, no first message yet | Pinned to their recorded turn with no cut. If the source session gained a turn since, the first message is refused with `chat_fork_source_moved`. Before, it would have forked the newer state. This is the one behavior change for old rows. |
| A first fork turn admitted before the change, awaiting Retry | Its pinned row has no cut, so the session-last rule applies. The moved check compares by session instead of by chat (chat_forks.py:118-121), which only allows more. |
| Pre-release rows with retired fields | Still dropped by the validator (chat_forks.py:50-56). |
| A default project thread archived by an older release | One migration statement clears `archived_at` on default threads' `chat_display` rows. The nightly consolidation chat has the same precedent (spec, Conversation archive). |
| Machine rekey and upgrade | Paths `$.origin.run_on` and `origin` are unchanged (storage/machine_rekey.py:41, machine_upgrade.py:792). |
| Restore | `detach_chat_forks_for_restore` is unchanged (chat_forks.py:152-157). |
| Transfer | `chat_forks` stays excluded from project transfer (transfer/records.py:83-99). |

## Lifecycle

### Create

`POST …/branch` with `{operation_id, request_id}`. One `BEGIN IMMEDIATE` transaction
(extends `create_chat_fork`, chat_forks.py:228-315):

1. `chat_id = uuid5(source_chat_id, request_id)`, as today. A replay returns the same
   record; a replay naming another `operation_id` is refused with
   `chat_branch_request_reused`.
2. The pinned row must belong to the source chat and be branchable by the rule above.
3. The record takes the pinned row's graph target, kind, node and profile. The node may
   have been deleted on that target since the turn, and node admission checks the current
   head (api/tasks.py:1787-1791). So today's conversion stays: a missing node makes the
   new chat a project chat (`target_node_ids`, api/chats.py:130-133,
   chat_forks.py:268-275).
4. For a private source, insert the `agent_threads` row and its pick.
5. Name the chat from the pinned turn's human message through `initialize_chat_name`
   (storage/chat_names.py:52-64). A turn with no human message, such as a wake, uses the
   source title.

Nothing launches. A running source chat can be branched at any earlier turn; the
running turn itself has no cut and is not settled.

### First message admission

Extends `_chat_fork_launch` (agent_tasks.py:2329-2395):

- The source is the pinned row, not the chat's latest (`_pending_chat_fork`,
  chat_forks.py:164-175).
- The turn must keep the record's target, kind, node and profile, as today
  (agent_tasks.py:2371-2379). `pending_chat_fork_profile` returns the record's own
  origin profile. The Space send builds its own request (api/agent_threads.py:1392-1408)
  and applies the same override there, as api/tasks.py:497-501 does for project kinds.
- The turn records `fork_session_id`, `fork_source_cwd`, `fork_source_machine_id`,
  `fork_source_operation_id`, as today.
- An unusable source refuses admission, as today.

### Launch

- The machine check stays (runs/shared.py:917-923).
- `chat_fork_launch_refusal` (chat_forks.py:128-150) still runs for every fork. A fork
  with a cut skips only the moved comparison (chat_forks.py:118-121); the source
  usability check (122-125) stays.
- The launch reads the cut from the pinned row and the launcher passes it to the
  provider. A fork with a cut may only use a runtime
  that supports it, the way `compact_first` narrows the candidates
  (agents/launcher.py:1391-1400). It never falls back to a runtime that would fork the
  whole session.

### The provider names the session

`checkpoint_agent_task` rechecks the source in the naming transaction
(agent_tasks.py:5923-5936). It stays, with the same narrowing: a cut skips the moved
comparison only. The "fork returned the source session" guards stay
(providers/base.py:356-369, codex/app_server.py:276-279, opencode/profile.py:125-135).

### No fresh-session recovery for an unnamed fork

A provider error on a fork turn passes the **source** session to refusal handling
(runs/shared.py:1235-1243). For a Codex encrypted-content refusal that records the
source's whole transcript (runs/codex_resume.py:50-75). Retry then clears the fork
fields (`login_switch`, agent_tasks.py:2448-2463) and tells a fresh agent to read that
transcript (codex_resume.py:105-128), which holds the turns after the cut. Failure settlement
makes the same call for replayed journals (background.py:2626-2634). Fix both callers:
`record_refusal` gets only the turn's own `session_id`, never the fork source, so
before naming no transcript is recorded. An
unnamed fork that hits this refusal just fails; its Retry forks the same cut again.
Once the fork is named, recovery names the child session, as for any chat.

### Refusal codes

| Code | Where | HTTP | Before | After |
|---|---|---|---|---|
| `chat_turn_not_branchable` | create | 422 | — | New: the turn is not this chat's, not settled, has no session, is Antigravity, or has no cut and is not last |
| `chat_branch_request_reused` | create | 409 | A plain 422 for another target (chat_forks.py:250-251) | A replayed `request_id` names another turn |
| `chat_session_expired` | create, first message | 422 | Source session dropped or swept (api/chats.py:150-158) | Unchanged |
| `default_thread_cannot_be_archived` | archive | 409 | `private_thread_cannot_be_archived`, Space thread only (chats.py:949-950) | Any default thread; replaces the old code. Raised as `AgentTaskAdmissionConflict`, like `chat_has_live_work` (chats.py:345-348) |
| `chat_fork_source_moved` | failed turn, no Retry | — | The source chat admitted any newer turn | Only a fork with no cut whose session gained a turn. Text: "branch from a newer turn" |
| `chat_fork_source_unavailable` | failed turn, no Retry | — | Source session gone, on a carried fork | Unchanged |

A provider that rejects the cut, or an OpenCode hook that fails, adds no code and no
failure kind. The turn fails with the provider's or the hook's text, like any launch
error, and keeps Retry.

### Cases

| Case | Result |
|---|---|
| Retry of a failed fork turn, cut recorded | Forks the same point again. Always allowed while the session exists. |
| Retry, no cut | As today: refused without Retry once the session moved. |
| Retry after the session was named | Resumes the new session (existing rule). |
| Source continued after the cut | No effect on what a cut fork inherits. |
| Pinned turn in an older session of the chat (fresh start, provider switch) | Forks that row's session with that row's profile. The chat's current session is not read. |
| Source session swept or dropped | Create and first message refuse `chat_session_expired`; a carried fork refuses `chat_fork_source_unavailable`. A pending fork still holds its source session from the sweep (storage/provider_session_sweeps.py:72-80). |
| Source archived | No icon in an archived chat. A fork made earlier still works; archive does not touch the session. |
| Source thread closed | The fork thread is the same member's in the same project, so it is closed too. |
| Offline restore | Detached; the next message starts fresh; the origin link stays. |
| Remote machine | Same machine as the source or the turn fails, as today. Claude's transcript copy runs in the host supervisor (transport/remote_turn_supervisor.py:173-185). |
| Fork of a fork | A fork's own turns record cuts in its new session. Before its first turn it shows no turns, so there is nothing to branch. |
| Provider rejects the cut | The turn fails with the provider's text. Retry stays. No fresh session (invariant 10g). |

## Providers

### Claude

- **Capture.** `ClaudeProfile._decode_event` (providers/claude/profile.py:736-762) sets
  `cut_point` to the `uuid` of each `assistant` event whose `parent_tool_use_id` is null.
  Subagent messages are skipped. The last one before the turn ends is the cut.
- **Fork.** `command` appends `--resume-session-at <cut>` to today's
  `--resume <id> --fork-session` (claude/profile.py:706-707).
- **Transcript copy.** `prepare_session_fork` still copies the source transcript into
  the new chat's project folder (claude/remote.py:72-110). The source chat may now be
  running, so the copy drops a partial last line. An existing copy is reused; it always
  contains the cut.
- **Verify with real turns.** Fork while the source runs. Fork at a turn before an
  auto-compaction. Fork a turn that had steering and a background-task notice. Fork on a
  remote host.

### Codex

- **Runtime.** Chat turns default to app-server (`default_runtime`,
  providers/codex/profile.py:142). Exec is the fallback candidate
  (agents/launcher.py:1463-1479).
- **Capture.** The app-server turn already holds the turn id from `turn/start`
  (codex/app_server.py:298-304). It emits it as `cut_point` on the completion event
  (app_server.py:472-494). The compaction turn is never emitted.
- **Fork.** `_thread_params` adds `lastTurnId` when the request has a cut
  (app_server.py:333-343). Fast mode later adds `serviceTier` to the same function; the
  fork slice edits it first.
- **Exec turns** record no cut. A fork with a cut refuses the exec runtime.
- **Verify with real turns.** Fork under an added login home. Fork while the source
  thread has a turn in progress in another process. Fork at a turn before a compaction.

### OpenCode

- **Capture.** The run turn sets `cut_point` to the `messageID` of the last assistant
  part it reads (opencode/profile.py:118-140, 360-378).
- **Fork.** `opencode run --session X --fork` cannot cut (opencode/profile.py:314-315),
  so a cut fork is made by the server, inside the hook that already runs on the
  execution host before the prompt is delivered: `prepare_session_fork`, called locally
  at agents/launcher.py:1637-1643 and by the supervisor at
  transport/remote_turn_supervisor.py:173-185. The hook becomes
  `prepare_session_fork(*, source_session_id, source_cwd, cwd, cut=None, binary=None,
  environment=None)`. Claude ignores the new arguments. `OpenCodeSessionFormat`
  implements it with the standard library only, and does nothing when `cut` is None:
  1. If `.rcp-fork-session` in the turn's workspace names this source and cut, stop. This
     is the Retry path, like Claude's reused copy (claude/remote.py:87-99).
  2. Start `opencode serve --pure --hostname 127.0.0.1 --port 0` with a random
     `OPENCODE_SERVER_PASSWORD`; read the port from its "listening on" line.
  3. List the source messages and find the recorded id. Fork with the **next** message's
     id. If there is none, fork with no id, then count the fork's messages. The
     expected count is the cut message's position in that listing, counted from one. More
     than expected means the source appended in between: delete the fork and repeat once, now
     with a successor. A second mismatch fails the turn.
  4. Write the new id to `.rcp-fork-session` atomically. Stop the server in `finally`.
  - **Binary and environment.** The hook also takes the resolved binary and the launch
    environment. OpenCode may live outside PATH (transport/provider_discovery.py:12), and
    the local environment is composed after today's call (launcher.py:1681), so the
    local call moves below it. The supervisor passes the provider argv's binary and its
    own environment.
  - **Stopping.** The hook has one timeout, `OPENCODE_SESSION_FORK_TIMEOUT_SECONDS = 60`
    in `limits.py`. On a host it runs in the supervisor's process group
    (remote_turn_supervisor.py:171-172), so Stop ends the server. Locally
    `asyncio.to_thread` (launcher.py:1637) cannot be stopped. So for OpenCode the local
    launcher runs the hook as a child process in a new session: the private subcommand
    `rcp _opencode-session-fork`, dispatched in `__main__.py` beside `_codex-home-run`
    (`__main__.py:221`) and started the same way, without `-m rcp` when frozen
    (providers/codex/auth.py:186-191). It takes the hook's arguments as flags and the
    environment from its own process. The launcher calls `control.attach(process)` for
    it, the call it makes for the provider process later (launcher.py:1800-1801), so
    Stop, Pause and backend shutdown signal it. The existing check right after
    (launcher.py:1651-1653) then ends the turn before any prompt launch.
- **Launch.** For a cut fork the profile's existing `sh -c` wrapper (profile.py:330) adds
  `--session "$(cat .rcp-fork-session)"` instead of `--session X --fork`. The stream then
  names the new session and the ordinary naming checkpoint records it. Local and remote
  run the same code; the backend never handles the id early.
- **Leak bound.** A kill between the fork response and the file write leaves one unused
  session per interrupted preparation, which no row names. It made no model call. Accepted.
- **Verify with real turns.** That the stream exposes `messageID`. That a server-made
  fork resumes with `opencode run --session` in the new workspace, local and remote.
  A source that appends during the fork.

### Antigravity

No cut, no fork (providers/agy/profile.py:512-513). `can_branch` is false.

## The fork note

Today's note says the chat "now works on this graph target, not the one before the
fork" (agents/prompts.py:284-289). That is no longer true. The fork turn still replaces
the master (runs/chat.py:413-434), which states the current target and head. The note
becomes data plus one instruction (`conversation_fork` delta):

- `source_title`, `cut_at` (when the pinned turn finished), `graph_target` and
  `source_graph_target` from the record. They differ only for an old pending fork; the
  instruction's graph line is chosen from that comparison, so it never claims "same
  target" falsely;
- the instruction says:
  - this is a new conversation; the history ends at `cut_at`; the source went on
    without you;
  - the graph target is the same, but read it now. It may hold changes made after
    `cut_at`, including ones the source made. Things the history calls pending may be
    done;
  - watchers, schedules, questions, plan cards, child episodes and handoffs in the
    history belong to the source. You own none and nothing will wake you for them;
  - the workspace, code worktree, artifact folder, command client, name and Bulletin
    identity are this conversation's own. Paths under the source's stage are not yours.

A Space fork turn starts with no session, so it composes as `session_start`, which
rejects any delta (runs/space_chat.py:752-757, agents/continuation_prompt.py:161-167).
There the note is one more turn part (`_space_turn_parts`, space_chat.py:818), without
the graph lines. The browser grant is still
restated on the fork turn (runs/chat.py:440-447). Tests assert the delta's fields, not
its wording.

## Private threads

- **Default is fixed.** `set_chat_archived` refuses a default thread
  (storage/chat_display.py:558-568), so both archive routes refuse it
  (api/chats.py:321-359, 936-960). The thread route stops refusing every Space thread
  (chats.py:947-950): a Space branch archives through the same store call under the
  Space id.
- **Default receives.** Already true and unchanged: the `projects` verb
  (runs/agent_thread_commands.py:55, 77-79) and `handoff` (agent_thread_commands.py:229-234,
  storage/agent_threads.py:411) name `is_default=1`.
- **Branches act.** `bound_thread` matches any thread of the member
  (storage/agent_threads.py:69-100), so a branch gets memory, `projects`, `schedule` and
  approval-card grants. A Space branch may hand off; the report returns to it.
- **Watchers and schedules** are keyed by thread and fire into their own branch. An
  archived branch refuses wakes through the one archive admission check.
- **Close and rejoin.** Losing membership closes every thread of the project
  (api/agent_threads.py:184-186). Rejoining reopens only the default today
  (storage/agent_threads.py:326-335). The same UPDATE now also reopens that project's
  threads with `closed_reason='access_lost'`. Archive state is in `chat_display` and is
  untouched. Watchers cancelled and schedules disabled at close
  (agent_threads.py:385-399) stay that way. The lock-free fast path
  (agent_threads.py:306-309) returns when every default is open, which would skip
  branches left closed by an earlier rejoin. Its test also requires that no thread of a
  member project is closed for `access_lost`.
- **Listing.** `/api/agent-threads` already returns every thread. Only the row gains
  `is_default`.
- **Cards.** This is the one place that says which cards a thread reads. The
  [cards design](cards-in-scroll-and-fast-mode.md) only places them.
  - A default project thread keeps project-wide relays. A project branch reads only its
    own cards and its child episodes: `relay_project=thread.is_default`
    (api/agent_threads.py:264-268).
  - The default Space thread keeps the member-wide read, which now collects asked cards
    from the default Space thread only, not from every open Space thread
    (agent_threads.py:270-277).
  - A Space branch reads only the cards it asked itself. They are never relayed into the
    default Space thread. The named-thread read returns nothing for a Space thread today
    (agent_threads.py:254-263); it now returns that thread's asked cards. The client
    sends `threadId: null` for every Space thread
    (web/src/agents/useAgentThread.ts:562-565), which selects the member-wide read
    (web/src/agents/agentThreadsApi.ts:379-381). Only the default keeps null; a branch
    sends its own id.
  - A question from a child episode is held by the chat that started the episode. When
    that chat is a branch, the branch reads it as one of its child episodes, under the
    [parent-first](parent-first-child-questions.md) rules.
- **Running list.** It lists project threads only (api/agent_threads.py:206-216,
  573-590). Project branches get rows. Space branches show their state in the rail.
- **Stage.** A Space branch gets its own `space-<thread id>` stage
  (runs/space_chat.py:488-501), which Claude's fork needs.

## API

- `POST /api/projects/{project_id}/chats/{chat_id}/branch` and
  `POST /api/agent-threads/{thread_id}/branch`: body `{operation_id, request_id}`,
  response `ChatTranscript`. `graph_target` leaves the body (api/chats.py:74-79). The
  thread route stops refusing a Space thread (chats.py:917-933) and returns the Space
  transcript (api/agent_threads.py:709-732), which now carries `origin` from the fork
  record, as project transcripts do.
- `GET …/branch` is removed with its client call (chats.py:82-101, 905-916). It existed
  to check before creating a graph branch.
- Thread rows add `is_default`. Task views add `can_branch`.

## Web

- `web/src/agentWindow/AgentWindowTranscript.tsx:507-529`: a git-branch button in
  `.chat-answer-annotations` beside Turn details, shown when the line ends a turn and
  its task has `can_branch`. A click opens the one-item card. A refusal shows in the
  card.
- `web/src/chat/ChatBranchPicker.tsx`: `ChatBranchPicker` is deleted. `ChatOriginLink`
  stays and links to the source turn: a project hash for project chats, the
  `#/agent/<thread>` hash for a Space source. The new chat shows this link only; it does
  not show the inherited turns.
- `web/src/core/api.ts:666-681`: `branchChat(chatId, operationId, requestId)`;
  `requireChatBranchable` is deleted. Refusal texts at 410-413 are updated.
- `web/src/chat/ChatsWorkspace.tsx:739-761`: the header picker goes. Lines 1028-1066: the
  "You" row becomes the default row plus branch rows with Rename and Archive.
- `web/src/chat/AgentChatView.tsx:1710-1731`: the picker goes; Archive shows only for a
  non-default thread.
- `web/src/App.tsx:2711-2717`: `ownThread` is the default thread, not the first match.
  The list is sorted by activity, so today's `find` would pick a branch.
- `web/src/agents/agentThreadModel.ts:25-31, 53-62`: the rail nests branches under their
  place's default; `chosenThread` falls back to the default Space thread.
- `web/src/agents/AgentHome.tsx:29-42, 162, 181`: nested rows; the Running popover stays
  on the default Space thread.
- Nothing here reads the dock. Card placement belongs to the dock-removal slice.
- `web/src/core/types.ts` is a shared contract and is edited serially: this slice
  first, then parent-first, then fast mode. Each adds only its own fields.

## Tests

- **Old writers** (`tests/test_chat_fork.py`): a pre-change pending fork whose source
  moved is refused; one whose source did not move forks; a pre-change carried fork
  retries; a pre-release row lists; an archived default thread is restored by the
  migration. The upgrade seed gains a turn with no cut and a pending old fork.
- **Storage:** cut recorded only on completion; branchable rule per case; replay of a
  request; pinned turn in an older session; a session dropped by a later turn.
- **Providers** (`tests/test_launcher.py`): each profile's cut event and fork arguments;
  a cut fork refuses Codex exec; OpenCode cut translation and the count check.
- **Fork recovery:** a Codex encrypted-content refusal before the session is named
  fails, records no source transcript, and Retry forks the same cut; after naming it
  names the child. The source swept before launch, and before naming, refuses a cut
  fork.
- **Settlement:** live and journal-settled turns record the same cut; a failed turn and
  a rejected late completion record none; a correction pass overwrites.
- **OpenCode hook** against a stub server: successor translation, the append retry, the
  reused file, the timeout, a binary outside PATH. The packaged backend runs
  `_opencode-session-fork` (the frozen entry point). Local Stop and backend shutdown
  during the hook leave no server and launch no prompt.
- **Private threads** (`tests/test_agent_thread_privacy.py`): a Space branch is private,
  archives, and cannot be a handoff target; a default thread refuses archive on both
  routes; two branches of one project, and two Space branches, each read only their own cards,
  and the default Space thread shows neither Space branch's card; a
  branch left closed by a pre-upgrade rejoin reopens; rejoin reopens
  `access_lost` branches, still archived if they were, with watchers still cancelled.
- **Served Space journey:** create, reload, first message, Retry, archive and restore,
  origin link, and another member refused.
- **Lifecycle explorer.** The agent-task explorer has no fork action. Add none; the
  plain tests above cover the fork's checks. `chat_forks` stays a catalog row (tests/lifecycles/catalog.py:1174).
- **Fake-agent journey:** three turns, branch at turn one, send, see the new chat and
  the origin link; the same for the Space thread.
- **Web:** `agentThreadModel` nesting and default choice; the icon at 390px.
- **Real turns before merge:** the per-provider lists above, on throwaway data.

## Alternatives rejected

- **Truncate Claude's copied transcript instead of the hidden flag.** It needs no flag,
  but it depends on transcript internals. The flag is the SDK's own option and passed
  the probe. Keep truncation as the fallback plan if the flag disappears.
- **Keep the cut on the fork record.** A second copy of a value the pinned row already
  holds forever.
- **A receipt for the cut.** Receipts are pruned per turn (limits.py:37-41) and are
  awkward to join for `can_branch`.
- **Drop the no-cut rule.** Simpler, but no existing chat could branch until its next
  turn, and old pending forks would all break.
- **Graph as of the turn.** Decided against (decision 4); the note covers the gap.

## Risks

- OpenCode's cut is exclusive and silent on a bad id. Without the count check a wrong
  cut would inherit later turns unnoticed.
- The OpenCode hook is the largest slice: a short-lived server and a password on the
  execution host. OpenCode turns are also refused on the free tier today, so its real
  turns need a paid model.
- Claude's flag is undocumented in the CLI. A release that drops it fails fork turns
  visibly.
- Pending forks hold their source session from the sweep with no time limit. One-click
  branching makes more of them.
- A fork gets none of the source's code worktree. Only the note tells the agent.
- The migration un-archives default threads. That reverses an archive a member chose,
  so the original is always present. The PR text says so.

## Settled

1. OpenCode cuts ship in this PR.
2. The new chat shows only the link to its source turn.
3. Rejoin reopens branches closed for `access_lost`.

## Review responses

astra's review, checked against the code. All five findings are real; fixes are above.

1. **Retry could drop the cut (Blocker).** Real (shared.py:1235-1243,
   agent_tasks.py:2448-2463). Fixed by not handing the fork source to refusal handling, in both
   callers.
   The related point is also right: only the moved comparison is skipped for a cut.
2. **Cut never reached completion.** Real: two `AgentEvent` bridges and the `succeeded`
   status. Fixed with the `AgentTaskExecution` route astra suggested.
3. **Space flow unusable.** Real on every count. Narrower fix than proposed: the Space
   fork keeps the default target the Space rows already use, so no nullable target is
   needed.
4. **OpenCode ownership and race.** Real. Moved into the existing supervised hook with a
   reuse file. Two points contested:
   - "Compare the retained prefix": a fork's messages get new ids (probe), and a fork
     with a successor id is the prefix by construction. Only the no-successor case can
     race, and the count catches it.
   - "Operation-keyed reconciliation before reforking": the reuse file covers Retry. The
     remaining window leaks one session that made no model call. Not worth a ledger.
   Round 2 added: cancellable local preparation, binary and environment passed in.
5. **Wrong "unchanged" claims.** All real: the node check stays, transfer excludes
   `chat_forks`, the note renders the record's targets, and relays are limited to
   defaults.
