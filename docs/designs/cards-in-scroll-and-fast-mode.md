# Cards in the scroll, scroll memory, fast mode

Three changes the human asked for in the same PR as
[branch agents from any turn](branch-agents-from-any-turn.md) and
[parent-first child questions](parent-first-child-questions.md). Paths are under
`src/rcp/` unless they start with `web/`, `tests/` or `docs/`.

## Cards in the scroll

Extend the inline card placement of the agent transcript from "a card shows inline once it
leaves the dock" to "every card shows inline; there is no dock". The mockup was approved
on 2026-12-01.

This section only places cards. Which cards a thread reads is a server rule with one
owner: [Private threads, Cards](branch-agents-from-any-turn.md#private-threads). Which
questions the member holds belongs to
[parent-first](parent-first-child-questions.md).

- **Remove** the dock above the composer: `.approval-dock` in
  `web/src/chat/AgentChatView.tsx` (~2247-2261), the `ApprovalCardStack` carousel in
  `web/src/agents/ApprovalCardStack.tsx`, the `shownInDock`/`shownElsewhere` machinery
  (`AgentChatView.tsx` ~613), the dock leave animations and the 45vh cap in
  `web/src/styles/14-agent.css`.
- **Placement** reuses `agentWindowEntries` and `planCardPlacement`
  (`web/src/agentWindow/AgentWindowTranscript.tsx` ~605-716). Two rules:
  - **Own item.** An item raised by a turn of this chat sits after that turn's answer and
    stays there once resolved, in its resolved form.
  - **Relayed item.** An item with no turn in this chat (a relayed question, approval or
    plan, a child run that needs the member, a node run) sits at the time it became the
    member's to act on: `held_at` for a question handed to the human, else `created_at`.
    It shows while it is open. Once resolved it leaves this chat's scroll; its resolved
    form lives in its source chat. Send back removes it the same way. A card that is
    sent back and later returns has a new `held_at`, so it reappears at the new time.
- **No history read.** The relay reads stay open-only (api/agent_threads.py:459). Nothing
  is added to fetch resolved relayed cards.
- **Scroll.** Card changes join the transcript, question and turn inputs of the
  stick-to-bottom effect (`web/src/agentWindow/useAgentWindowScroll.ts:101`). The existing
  jump-to-latest button stays; no new pill. A relayed card placed above the reader does
  not move them: the scroller follows the bottom only while the reader is there
  (`useAgentWindowScroll.ts:84-88`).
- Applies to every surface that mounts `AgentChatView`: Space and Project Agent threads,
  shared project chats, node and run chats, the floating chat, and Paper chat.
- Specs: rewrite the dock rules in `docs/specs/conversations-episodes-and-watchers.md`
  (~76-122) and `docs/specs/interface-and-visual-design.md` (~704-730).

## Scroll memory

Leaving a chat at the bottom returns to the bottom. It is needed here because inline
cards now change the bottom of the scroll, and a saved raw offset would land above them.

- **Store.** `chatScrollPositions` (`useAgentWindowScroll.ts:8`) stays an in-memory map
  for the page session; nothing is persisted. Its value becomes `{ atBottom, top }`
  instead of a raw `scrollTop`.
- **Default.** A chat with no entry opens at its bottom, as today. A turn deep link still
  wins over any saved state (`useAgentWindowScroll.ts:96-99`).
- `follow()` and `jumpToLatest()` record `atBottom`; `jumpToLatest` keeps following while
  content arrives.
- "At bottom" for saving is decided by distance only (`distance <= tolerance`).
  `chatReaderMovedUp` still breaks the live stick but no longer decides what is saved.
- The outgoing chat's state is written synchronously on unmount and before a `scrollKey`
  change.
- Restore with `atBottom` sticks to the bottom and ignores `top`.

## Fast mode

A Fast toggle in the agent picker, beside reasoning effort. It is part of the agent's
launch profile, like effort.

### Probes

Run on 2026-12-01 with Codex 0.172.0 and Claude Code 2.1.333, one tiny turn each.

- **Codex accepts `default`.** `codex exec -c service_tier="default"` completed a turn.
  So did `"priority"`. So did a made-up value, so exec proves nothing about what ran.
- **Codex app-server echoes the tier.** `thread/start` with `serviceTier` returned
  `serviceTier: "default"` and `"priority"` for those values and `null` for a made-up
  one. `turn/start` with `serviceTier: "default"` completed. The generated schema has
  `serviceTier` on thread start, resume and fork and on turn start.
- **Codex catalog.** `codex debug models` lists `service_tiers` per model, each entry
  with id `priority`. Some models have `default_service_tier: "priority"`, so leaving the
  tier out can bill the fast tier.
- **Claude reads the setting and reports the result.** With `--settings
  '{"fastMode":true}'` the `init` event said `fast_mode_state: "on"`. The `result` event
  said `fast_mode_state: "off"`, `fast_mode_disabled_reason: "extra_usage_disabled"`, and
  the reply's usage said `speed: "standard"`: this account refused it. With `false`, both
  events said `off` with reason `sdk_opt_in_required`.

### Contract

- **Field.** `fast: bool = False` beside `reasoning` in `AgentProfileSettings`
  (service.py:1190-1194) and in the turn request (`RunRequest`, service.py:1057). The
  thread pick gains the column `agent_fast` beside `agent_reasoning`
  (storage/agent_threads.py:50-53, 368-383). Migration 102 `agent_fast_mode_v1` adds that
  one column. Settings live in the project manifest and need no migration.
- **Absent means off.** Saved profiles, old picks and old turn requests have no value.
  Every reader treats that as false, including the fork profile comparison, which
  compares raw request values today (storage/agent_tasks.py:2357-2359, 2376-2378).
- **Where it travels.**
  - `FORK_PROFILE_FIELDS` (storage/chat_forks.py:64) gains `fast`, so a branch runs the
    source turn's value and the new thread's pick shows it.
  - `_WAKE_FOLLOWS_CHAT` (agent_tasks.py:252) gains `fast`, so a wake follows the chat's
    current agent.
  - Retry and continuations reuse the turn's request. Schedules, handoffs and queued
    sends resolve the thread pick (`thread_agent`, runs/agent_thread_commands.py:316-339).
  - A child episode takes the value of the agent that started it.
- **Support.** `ModelChoice` (providers/base.py:40-46) gains `fast: bool = False`.
  - Codex sets it from the catalog: a model whose `service_tiers` has id `priority`
    (`parse_catalog`, providers/codex/profile.py:251-283).
  - Claude sets it for every model; the account decides at run time.
  - OpenCode and Antigravity never set it. Their profiles refuse a request with
    `fast=true`, as Antigravity refuses a fork (providers/agy/profile.py:512-513).
  The toggle shows only when the chosen model has `fast`. Changing to a model without it
  clears the toggle.

### Mechanism

| Provider | On | Off |
|---|---|---|
| Codex app-server | `serviceTier: "priority"` in `_thread_params`, for start, resume and fork (providers/codex/app_server.py:315-343) | `serviceTier: "default"` |
| Codex exec | `-c service_tier="priority"` (providers/codex/profile.py:379-386) | `-c service_tier="default"` |
| Claude | `"fastMode": true` merged into the one `--settings` JSON, the way the shell timeout is merged (providers/claude/profile.py:86-98) | nothing |

- Codex off always passes the explicit standard tier, so a model or machine default never
  bills the fast tier.
- The fork slice edits `_thread_params` first (`lastTurnId`); this slice then adds
  `serviceTier`.

### Outcome on the turn

`AgentStatusDelta` (providers/base.py:143-157) gains `fast_mode_state` (`"on"`, `"off"`
or absent) and `fast_mode_disabled_reason`. It already crosses both event bridges and
both filters, and lands in the row's agent status. It is display only (invariant 4b).

- **Claude** sets them from each `init` and `result` event in `_claude_status`
  (providers/claude/profile.py:807); the last one wins.
- **Codex app-server** sets the state from the thread response's `serviceTier`: `on` for
  `priority`, else `off`.
- **Codex exec** reports nothing, so the state stays absent.

Turn details shows one line when the turn asked for fast mode and the state is `off`,
with the reason. Nothing shows when it ran as asked.

## Old records

- **Cards.** No stored data changes. Old questions and plan cards place by the same two
  rules; a held question from before parent-first has no `held_at` and places at
  `created_at`.
- **Scroll.** In-memory only; nothing to upgrade.
- **Fast mode.** Absent reads as off everywhere. An old turn branched after the change
  forks with fast off.

## Alternatives rejected

- **Keep the dock for relayed cards only.** Two places for cards is what the human asked
  to remove.
- **Keep resolved relayed cards in place.** It needs a new history read of resolved
  relays. The resolved form already lives in the source chat.
- **A "N need you" pill.** Ruled out with the mockup; the jump button stays as it is.
- **Persist scroll positions.** Not asked for, and stale offsets are worse than opening
  at the bottom.
- **Omit the tier when fast is off.** Some Codex models default to the fast tier.
- **Fast as a machine or project setting.** It would not follow a branch, a wake or a
  Retry, and the picker is where effort already lives.

## Risks

- A relayed card that arrives while the reader is scrolled up is not announced.
- A card resolving above the reader changes height and can shift what they read
  (`overflow-anchor: none`, `web/src/styles/08-chat.css:652`). The 390px check covers it.
- Many tests assert the dock's structure and must be rewritten, not deleted.
- Fast mode costs more. A wake, schedule or child episode inherits it without a new
  click.
- Codex exec cannot confirm the tier it ran.
- Claude's `fastMode` setting and stream fields are undocumented in `--help`. If a
  release drops them, turns still run, at standard speed, and the state goes absent.

## Tests

- **Web units:** placement of own and relayed items, including `held_at` ordering and a
  sent-back card that returns (`web/tests/agentWindow.test.mjs`); scroll memory restore:
  left at bottom, left scrolled up, no entry, a deep link over a saved entry, and content
  that arrived while away.
- **Web browser tests:** rewrite the dock assertions in `agentThreads`, `questions`,
  `taskCards`, `paperCoachChat`, `projectReconnect` and `dockRun` to assert cards in the
  transcript.
- **390px:** every card kind inline, no horizontal scroll, no jump when a card resolves.
- **Served journey:** a child question reaches the member in the Space thread, is
  answered, and leaves the scroll; the member's own plan card stays in place resolved.
- **Fast mode, Python:** each profile's arguments for on and off; OpenCode and
  Antigravity refuse; catalog parsing; a branch, a wake and a Retry keep the value; an
  old request without the field compares as off; the status fields from recorded Claude
  and Codex lines.
- **Fast mode, web:** the toggle shows only for a model with `fast` and clears on a
  model change.
- **Real turns before merge:** one Codex app-server turn on and off, reading the echoed
  tier; one Claude turn on, reading the reported state.
