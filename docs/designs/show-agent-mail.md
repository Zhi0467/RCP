# Show agent mail

Extend the agent thread's queue strip and transcript, which already show queued member
messages and handoffs, to show the mail an episode agent receives.

## Problem

A Work chat or a member can message a running Experiment. The mail waits until the agent's next invocation and is then claimed silently.
Nothing shows it:

- The worker's transcript has no line for it, and the queue strip has no row.
- `GET /episodes/{id}/messages` returns nothing for Experiments.

So a member is told that a message was sent, but cannot see it anywhere.

## Behavior

1. **Which mail.** A chat shows `recipient_kind="episode"` rows whose episode has
   `episodes.agent_id` equal to this chat. `agent_id` is the chat an Experiment and
   all its continuations run in. It covers both an ordinary Experiment worker chat and
   an Auto-research child Experiment chat.
   - Mail is shown only when `sender_role="human"` and its `message_id` does not start
     with `question:`. Question answers already show on their cards.
   - **Out of scope:**
     - The Auto-research orchestrator chat, which already shows its human mail.
     - Auto-research child Work chats, which never receive human mail.
     - Mail addressed to a Work chat.
2. **Waiting.** Undelivered mail (`delivered_at` is null) shows as one strip row: a
   `Message` chip, the sender's name, and the body on one line, with the full body on
   hover. It sorts by `created_at` among the strip's other items.
   - Mail is deliverable while the chat's newest episode (`agent_id` is this chat,
     newest `created_at`)
     can still run another invocation. The rule is the wake path's own runtime check in
     `experiment_loop` (`experiment_loop_runtime`):
     - not paused, not exited, and no stop requested;
     - `invocations_used` below `invocation_ceiling`.

     These are the same facts that decide whether mail can wake it. A chat runs one chain, and a continuation is always newer than what it
     continues.
   - Otherwise the row takes the strip's existing refused look, with a reason that
     names the member's action:
     - Paused: `resume_to_deliver`, shown as "resume to deliver".
     - At the turn limit, exited, stopping, or ended: `add_turns_to_deliver`, shown as
       "add turns to deliver". A stopping episode accepts Add turns once it has ended.
     Adding turns delivers it, because a continuation claims its chain's mail.
   - Mail to an idle Experiment that is not woken, because of `--no-wake`, a cooldown
     or a failed wake, shows as an ordinary waiting row until the next invocation.
     This is accepted: it is still waiting.
3. **Delivered.** Once claimed, the row leaves the strip and the transcript shows a mail
   line, stamped with `delivered_at`.
   - Mail is claimed when the invocation starts, so time order puts the line before
     that turn's output, including while the turn is still running.
   - The line uses the human-line bubble, headed by the `Message` chip and the sender's
     name, with the full body below.
4. **Sender name.** The name is the member's `authorized_display_name`, or "Member"
   when it is missing. Mail sent from a member's Work chat carries that member's name.

Mockups approved on 2026-11-30: the strip row, and the transcript line before the
reply, both at 1280px and 390px.

## Mechanism

- **No change to stored records.** The feature reads `auto_research_messages`. Its only schema change is the watermark trigger below.
- **Reader.** `AppStore.agent_mail(project_id, chat_id)` in
  `storage/auto_research.py` returns `AgentMail(message_id, sender_name, body,
  created_at, delivered_at, deliverable)`.
  - It applies the rules in Behavior 1, and returns records in ascending
    `created_at` order.
  - The reader does not compute deliverability. Storage cannot import `runs`.
- **Deliverability.** A new predicate in `runs/experiment_loop.py`:
  `experiment_mail_block(runtime: ExperimentLoopRuntime) -> Literal["resume_to_deliver",
  "add_turns_to_deliver"] | None`. It returns `None` when the Experiment can take
  another invocation. It returns `None` when all of these hold, `resume_to_deliver`
  when only `paused` fails, and `add_turns_to_deliver` otherwise:
  - `not runtime.paused`
  - `not runtime.episode_exited`
  - `not runtime.stop_requested`
  - `runtime.invocation_ceiling is not None`
  - `runtime.invocations_used < runtime.invocation_ceiling`

  The wake path's check calls it, and requires `None`. It then keeps its own
  `task_active`, `chat_id`, `run_on` and machine conditions, which only the wake
  needs. A running turn still accepts mail. The queue route
  takes the chat's newest Experiment episode and calls
  `store.experiment_loop_runtime(episode.project_id, episode.control_node_id,
  graph_target=episode.graph_target)`. It sets one `deliverable` value for the chat
  from the predicate's result.
  - It returns the newest `AGENT_MAIL_DISPLAY_LIMIT` (200) items, a new entry in
    `limits.py`.
- **Queue route.** `GET /api/agent-threads/{id}/queue` calls the reader with the
  thread's `project_id` and the thread id. A Space thread has no project and reads
  nothing. The route adds each undelivered record
  as `{kind: "mail", message_id, sender_name, message, created_at, refusal_reason}`.
  `refusal_reason` is `"resume_to_deliver"` or `"add_turns_to_deliver"` when the
  mail is not deliverable. The route already sorts
  items by `ready_at` or `created_at`.
- **Transcript.** `chat()` in `api/chats.py` turns each delivered record into a
  `ChatMessage`:
  - `message_id` is the mail's `message_id`.
  - `role` is `"user"`, `source` is `"mail"`, and the new optional `sender_name` is
    set.
  - `timestamp` is `delivered_at`.
  - `operation_id` is `None`, so no artifact comments or shown-at stamp attach to it.
  - `trigger` keeps its default, `"human"`.
  - Delivered records go into the merge in ascending `delivered_at` order.
  - These messages join the transcript through the same `heapq.merge` by `timestamp`
    that `chat()` already uses for the orchestrator. The merge runs right after the
    orchestrator block, in its own block. It is guarded only by
    `summary["graph_target"] == service.history.graph_target`, so another branch's view
    of the chat never shows the mail. It runs for any chat where the reader returns
    delivered mail.
  - When `chat_transcript` returned `None` and a summary exists, the mail lines alone
    become the transcript, built from the summary as the orchestrator block does. A chat
    with mail always has a summary, because its runs give it a `chat_display` row. The 404 fallback then
    applies only when there is still nothing to show.
- **Web.**
  - `AgentThreadQueueItem` gains the `mail` variant.
  - `ThreadQueue` renders it like the handoff row, before its `queue_id` filter, keyed
    by `message_id`. It has a `chat-turn-trigger mail` chip, shows the refused mark
    when `refusal_reason` is set, and never offers removal.
  - `useAgentUpcoming` passes mail items through to the strip.
  - Steer and queue decisions skip mail: `queueable` and `stopSends` filter
    `item.kind !== "mail"` before their current logic. Handoffs count as they do today.
    So waiting mail never hides Stop-and-send or changes Steer.
  - `humanLead` renders the chip and the name for `source === "mail"`.
  - Refresh: an open project chat reloads its transcript whenever its `chat:<chat_id>`
    watermark moves. `auto_research_messages` already bumps `chats` and the
    orchestrator's `chat:<root>` for delivered human mail (`_human_mail_chat_bumps`).
    - A new storage migration, `agent_mail_chat_versions_v1`, takes the next free
      version in `storage/base.py`. Like `migrate_graph_branch_versions`, it drops and
      reinstalls the table's triggers, keeping every existing bump.
    - It reuses `_human_mail_chat_bumps` with the same branch-owner root as
      `migrate_graph_branch_versions`. It adds one more bump, `chat:<worker chat id>`,
      on every insert, update or delete of a row with `recipient_kind='episode'`.
      `_install` uses one body for all three events, so the bump fires on any change
      to such a row. That is accepted, because these rows change only on insert and
      on claim.
    - The worker chat id is `(SELECT coalesce(e.agent_id, p.agent_id) FROM episodes e
      LEFT JOIN episodes p ON p.episode_id=e.continues_episode_id WHERE
      e.episode_id=ROW.episode_id)`. `ensure_turn_agent` sets `agent_id` at an
      episode's first turn, and a continuation inherits its predecessor's. So the
      fallback resolves a continuation that has no run yet. The reader applies the same
      `coalesce` when it matches episodes to the chat.
    - The strip follows the same watermark. In `AgentChatView`, the `revision` passed
      to `useAgentUpcoming` becomes the chat transcript resource's loaded version,
      joined with today's `relatedTasks.at(-1)?.updated_at`. A mail insert or claim
      therefore re-fetches the strip as well as the transcript, during a running turn
      too.

## Alternatives considered

- **Show mail only in the Runs timeline.** The timeline is not where the member
  watches the agent. This change leaves the timeline as it is.
- **Show waiting mail in the transcript, greyed.** The member chose the strip, which
  matches queued messages.
- **Anchor delivered mail to the claiming turn's first reply.** Time order already
  gives that position. It also avoids losing mail when a turn is retried, or ends with
  no reply.
- **Name the sending chat, for example "Alice".** Doing this needs a new display-only
  sender column. `sender_task_id` cannot be reused: human mail with it set fails
  validation, and it drives the wake rules. Deferred.
- **Also move the orchestrator's joined mail into separate lines.** The orchestrator's
  mail is already visible, and moving it changes old chats and turn triggers. Deferred.

## Risks

- **Long histories.** The reader returns the newest 200 items, so very old mail lines
  can be missing.
- **The sender shows as the member**, never as the chat that sent the mail.

## Files

- **Python:**
  - `src/rcp/storage/auto_research.py`
  - `src/rcp/limits.py`
  - `src/rcp/service.py`, for `ChatMessage.source` and `sender_name`
  - `src/rcp/api/agent_threads.py`
  - `src/rcp/api/chats.py`
  - `src/rcp/storage/base.py`, for the migration
- **Web:**
  - `web/src/core/types.ts`
  - `web/src/agents/agentThreadsApi.ts`
  - `web/src/agents/useAgentUpcoming.ts`, for its revision input
  - `web/src/chat/agentViewPieces.tsx`
  - `web/src/chat/AgentChatView.tsx`
  - `web/src/styles/08-chat.css`
- **Spec:** the rules move to `conversations-episodes-and-watchers.md` under
  Parent/child mailbox. This file is deleted before merge.

## Phases

1. Add the reader, with tests: Experiment mail, the filters, the sender name,
   deliverability on the newest chain episode, and the limit.
2. Add the queue route item and the transcript merge, with route tests.
3. Build the web strip row and transcript line, with a browser test at 1280px and
   390px.
4. Move the spec, delete this file, and run a live check: a Work chat messages a
   running Experiment, the row waits in the strip, then moves into the transcript at
   the next invocation.

## Checks

- **Python:**
  - Waiting Experiment mail appears in the worker's queue and not in the sender's.
  - Mail to a paused episode says "resume to deliver". Mail to an episode at its turn
    limit, exited, or stopping says "add turns to deliver".
  - Mail insert and claim each move the worker chat's `chat:<id>` watermark.
  - Delivered mail sorts before the claiming turn's output.
  - Question-answer and worker mail never appear.
  - Mail stored on an earlier chain episode, while a continuation runs, is
    deliverable.
  - The sender name falls back from the member to "Member".
  - Orchestrator chats are unchanged.
- **Web:**
  - The strip row and transcript line render.
  - Mail items never affect Steer, queue or Stop-and-send.
  - A poll that moves an item from strip to transcript leaves no duplicate.
