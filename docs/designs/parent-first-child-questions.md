# Parent-first child questions, Send back, readable questions

Design for human decisions 9, 10, 10b, 10c, 11, 14. Framing: **extend the parent/child
mailbox** so a child question has one holder at a time, and **extend `ask`** with a short
limit and a details file.

References are to checkout `697e49d25`. Paths are under `src/rcp/` unless they start with
`docs/`, `web/` or `tests/`.

Simplicity is the top goal. Cut along the way: every hand-over trigger but the time
bound, the hold counter, the `--reason` flag and column, every form of choice rewriting,
the `sent_back` mail kind, a seventh lifecycle machine, and the legacy relay-withdraw
code path.

---

## 0. The design in one page

1. **One row, one holder.** The child's own `questions` row is the only card
   (decision 10b). A column `held_by` (`human` | `parent`) says who may resolve it.
2. **A child of a chat starts with the parent.** The member sees nothing.
3. **The parent answers, or escalates.** `episode --answer` exists. New:
   `episode --escalate <question-id> [--question <text>] [--details-file <file>]`. It
   hands the same row to the human. The two options reword the row's display in place
   and are optional. Choices are never edited.
4. **Send back** hands the row to the parent again. The parent must then answer.
5. **One bound, no other trigger.** A parent hold lasts at most
   `PARENT_QUESTION_HOLD_SECONDS` (600). Then RCP hands the question to the human,
   marked "Not reviewed by the agent" (decision 10c).
6. **No race.** Every transition is a compare-and-set on `held_by` and `state`.
7. **Readable asks.** New asks are limited to 300 characters and 80 per choice. Longer
   background goes in `--details-file`, shown folded under the question.
8. **Decide by default.** The parent's prompt says: answer unless one of four listed
   reasons applies.

---

## 1. What exists today (evidence)

- Row states are `pending | answered | dismissed` plus `withdrawn_readonly`
  (`storage/questions.py:77,90`).
- Parent mail and the member's attention event are written in the creation transaction
  (`storage/questions.py:172-192`). The member sees the card at once.
- `append_episode_parent_mail` writes nothing when the chain has no starting chat, and
  serves Experiment and Auto-research alike (`storage/episodes.py:3680-3694`).
- The parent answers through `api/work_episodes.py:296-321`, recorded as the turn's
  authorizing member (`:312`). Nothing records that the agent answered.
- Human answer and dismiss: `api/questions.py:399-453`, then `_resolve_question`
  (`storage/questions.py:292-343`).
- One constant bounds the agent's input, the stored record and the reply
  (`limits.py:173-175`, `agents/command_protocol.py:511-514,623`,
  `storage/question_models.py:69-72`).
- Creation and keyed polling are the same call (`runs/questions.py:76-99`); a changed
  argument is a hash conflict (`storage/questions.py:123-151`).
- #450 removed `ask --relays` because one decision showed twice (commit `f5eb4b841`).

---

## 2. Lifecycle

| Name | `state` | `held_by` | Mark | Member sees |
|---|---|---|---|---|
| With parent | pending | parent | `sent_back=0` | nothing |
| Sent back | pending | parent | `sent_back=1` | nothing |
| Escalated by parent | pending | human | `handed_by='parent'` | one card |
| Handed over by RCP | pending | human | `handed_by='rcp'` | one card, "Not reviewed by the agent" |
| Answered by parent | answered | parent | `resolved_via='parent'` | history |
| Answered / dismissed by human | answered / dismissed | human | | history |
| Withdrawn (Stop) | any | any | `withdrawn_readonly=1` | history, as today |

```
create, chain started from a chat   -> With parent
create, anything else               -> held_by=human, as today
parent-held --episode --answer-->   Answered by parent
With parent --episode --escalate--> Escalated by parent
parent-held --bound passes-->       Handed over by RCP
human-held  --answer / dismiss-->   resolved
human-held  --Send back-->          Sent back
```

Rules:

- **Send back means "you decide".** A row with `sent_back=1` refuses `--escalate` with
  `question_sent_back`, for good. That covers a legacy question the member sends back.
  If the parent still does not answer, the bound returns the card to the human.
- **Every "parent cannot look" case waits for the bound**, closed and archived threads
  included (decision 10c): busy, cooldown, chain cap, usage limit, provider down,
  expired session, ended chain (`storage/agent_tasks.py:486-523,678-695`,
  `storage/chat_display.py:443-463`). There is no immediate hand-over.
- **Send back is not offered where it cannot work** (section 3.3).

### 2.1 Which chat is the parent

The parent is **the chat whose Work turn started the chain**, read live from the chain
root (`storage/episodes.py:316-345`). Mail, child status and `episode --answer` already
use that one lookup.

- When that chat is a **branch thread**, the branch is the parent. Nothing moves to the
  original thread. A later branch of it inherits no child question: the fork design gives
  inherited questions and child episodes to the source chat.
- Once the human holds the row, the card shows under its run in that same chat, by the
  card-read rule in
  [the fork design](branch-agents-from-any-turn.md) (private-thread section, "Cards").
  This design adds no read rule.
- **Space.** A Space thread starts no episode
  (`docs/specs/conversations-episodes-and-watchers.md:66-71`), so it is never a parent.
  Its member-wide relay reads `list_questions(open_only=True)`
  (`api/agent_threads.py:459`), which is `HUMAN_OPEN_SQL` below, so a parent-held
  question never appears there under any `threadId`.

---

## 3. Data model

Migration **101 `parent_first_questions_v1`**. The ruling named 91, but the registry
already ends at `(99, "agent_mail_chat_versions_v1")` (`storage/base.py:170,178`). The
fork design takes 100 and fast mode 102.

Columns on `questions`:

| Column | Type | Meaning |
|---|---|---|
| `held_by` | `TEXT NOT NULL DEFAULT 'human'` | who may resolve |
| `held_at` | `TEXT` | time of the last holder change; null on rows never held by a parent |
| `sent_back` | `INTEGER NOT NULL DEFAULT 0` | set by the first Send back, never cleared |
| `handed_by` | `TEXT` | `parent` or `rcp`: who last gave it to the human |
| `shown_question` | `TEXT` | the parent's wording, if it reworded |
| `shown_details` | `TEXT` | the parent's details, if it gave any |
| `details` | `TEXT` | the asker's details file |
| `resolved_via` | `TEXT` | `parent` when `episode --answer` resolved it |

`question`, `choices_json`, `chosen_choices_json` and `argument_hash` always hold the
child's own values.

The wording columns are written once, by `--escalate`, and never cleared. A row can be
escalated only once, so there is no second wording. The parent sees its own wording in
its child status. Every party therefore reads the same text at every moment.

One predicate beside the table, used by every member surface:

```
HUMAN_OPEN_SQL = "state='pending' AND withdrawn_readonly=0 AND held_by='human'"
```

`list_questions(open_only=True)` (`storage/questions.py:221-222`) uses it, which already
covers the relayed-question read (`api/agent_threads.py:459`), the Bulletin roster
(`bulletin.py:78`) and branch attention (`api/episode_branches.py:92`).

### 3.1 Transitions (all in `storage/questions.py`, each one `BEGIN IMMEDIATE`)

Each is one `UPDATE ... WHERE state='pending' AND withdrawn_readonly=0 AND held_by=?`.
No caller passes a counter.

| Function | Requires | Effect |
|---|---|---|
| `create_or_get_question` | parent mail was inserted | `held_by='parent', held_at=now` |
| `_resolve_question(via)` | `held_by=via` | resolve; `resolved_via` when parent |
| `escalate_question` | `held_by='parent' AND sent_back=0` | to human, `handed_by='parent'`, wording set |
| `hand_over_expired(now)` | `held_by='parent' AND held_at <= now - bound` | to human, `handed_by='rcp'` |
| `send_back_question` | `held_by='human'` | to parent, `sent_back=1`, one mail item |

Each holder change sets `held_at=now`, calls `append_question_attention` and deletes the
question's `notification_question_events` row, in the same transaction.

Send-back mail reuses `item_kind='question'` and `source_ref=<question_id>`. Only the
message id differs: `episode:<episode>:question:<question_id>:<held_at>`
(`storage/episodes.py:3692` builds it today). The first hold keeps today's id. No mail
schema changes.

### 3.2 The bound

- `hand_over_expired` is one `UPDATE`. It reads no mail claim, diagnostic or task status.
- One function, `reconcile_parent_holds()`, runs it and then arms a deferred pass
  (`background.py:2712-2734`) for the earliest live `held_at + bound`, keyed
  `parent_question_holds:<deadline>`. An armed key cannot be replaced
  (`background.py:2731`), so an earlier deadline gets its own key; every pass is the same
  idempotent function.
- It is called when a hold starts (creation, Send back), at startup, and after a
  continuation unwithdraws a chain's questions (`storage/episodes.py:2607-2610`,
  `storage/questions.py:574-590`). A restored row whose bound already passed is handed
  over in that call; one with time left gets its timer.
- Startup enumerates parent-held rows directly, not undelivered mail.

### 3.3 Send back: who may, and when

A question is a **child question** when `owner_kind='episode'` and its chain root has a
starting chat, by the lookup in 2.1. This is computed live, so it holds for legacy rows
too; it does not depend on an existing mail row. That chat is the mail target.

`can_send_back` is true, and the route accepts, only when all hold:

- it is a child question, else `question_not_child`;
- `held_by='human'` and pending, else `question_with_agent`;
- the parent chat can take a turn (`storage/chat_display.py:443-463`), else
  `thread_closed` or `chat_archived`;
- answering would not need continuation turns (`api/questions.py:101-123`), else
  `question_needs_continuation`.

### 3.4 Wake rule (one change)

Today a mail item never wakes the chat when a wake-caused turn wrote it
(`storage/agent_tasks.py:540-551,579-580`). Nearly every orchestrator turn is wake-caused
(`runs/auto_research.py:160`). Question items whose question is pending with the parent
are exempt from that one suppression. The recipient chat's own-turn suppression, the
cooldown and the chain cap stay. The "question already resolved" suppression
(`storage/agent_tasks.py:552-560,583-584`) becomes "not pending with the parent", so a
handed-over question never spends a wake.

### 3.5 Race-freedom

- One writer wins each compare-and-set. While the human holds the row,
  `episode --answer` gets `question_with_human`. While the parent holds it, the human's
  answer gets 409 `question_with_agent`.
- The bound can fire while the parent's turn is still running. Its late answer loses.
- A parent answer that arrives after a Send back, from a turn that began before it, is
  accepted. That is what Send back asked for.
- The wording never changes after escalation, so a stale tab cannot answer different
  text.
- After Send back the card leaves every surface in the same transaction.

### 3.6 Old records

- Every existing row has `held_by='human'` and `held_at` null: visible as before. The
  member can send an old child question back. A parent's `--answer` on it is refused
  with `question_with_human` until then; state this in the PR.
- **Legacy relay copies are retired by the migration.** It sets `withdrawn_readonly=1`
  on every pending row with `relays_question_id` and writes its attention event. History
  stays. `_withdraw_relayed_copies` (`storage/questions.py:345-356`) and its call are
  deleted; no client can create a copy since #450.
- Old long rows load: stored bounds keep today's values (section 5).
- Questions are operational SQLite rows, not Patch history (invariant 1 is not involved).

---

## 4. Escalation and what the child gets back

`episode --escalate` hands over the child's row. The parent **may** reword it:

- `--question <text>`: replaces the shown question.
- `--details-file <file>`: replaces the shown details.

The human picks from the child's own choices; `_resolve_question` validates and stores
them as today.

A reworded question can change what "Yes" or free text means. One helper,
`answer_provenance(question)`, beside `_ask_result`, returns:

- `answered_by`: `human` or `parent`, from `resolved_via`.
- `answered_question`: `shown_question`, when the parent reworded.

Every answer delivery uses it:

| Delivery | Where |
|---|---|
| `AskResult` to a live `ask` | `runs/questions.py:119-130`, `agents/command_protocol.py:612-634` |
| Orchestrator answer mail | `runs/auto_research_questions.py:49-67` (`authorized_by` stays the authorizing member) |
| Auto-research question snapshot | `runs/auto_research_questions.py:193-209` |
| Work and Experiment question snapshot | `runs/question_snapshots.py:124-137` |
| Experiment answer projected into the transcript | `runs/chat.py:1764-1768`: `trigger` becomes `agent` for a parent answer, and the text names the answered wording |

Origin, session, stage and graph-target bindings are untouched.

---

## 5. Readability

### 5.1 Limits (`limits.py`)

| Constant | Value | Used by |
|---|---|---|
| `QUESTION_STORED_MAX_LENGTH` | 8_000 (today's) | `QuestionRecord`, `AskArguments` schema |
| `CHOICE_STORED_MAX_LENGTH` | 1_000 (today's) | `QuestionRecord`, `AskArguments`, `AskResult`, `AUTO_RESEARCH_MAIL_BODY_MAX_LENGTH` |
| `ASK_QUESTION_MAX_LENGTH` | 300 | new asks, `--escalate` |
| `ASK_CHOICE_MAX_LENGTH` | 80 | new asks |
| `ASK_DETAILS_MAX_BYTES` | 16 * 1024 | details file |
| `PARENT_QUESTION_HOLD_SECONDS` | 600 | the bound |

### 5.2 Old waits keep working

`handle_ask` first looks up the owner and key (the lookup `_reused_origin` already does,
`runs/questions.py:645-675`). **If a record exists, it is returned as today**: no short
limit, no details read. The short limits and the details read apply only when the call
creates a row. The schema fields keep the stored bounds, so an old 1,500-character poll
still parses. `argument_hash` adds the details file name only when one is given, so
legacy hashes are unchanged.

### 5.3 Details file

- `--details-file <filename>` on a plain `ask` and on `--escalate`. Markdown. RCP reads
  it once, at creation, through the turn's mailbox, as `--answer-file` is read
  (`runs/work_episode_controls.py:168-177`). It is stored on the row.
- Approval-card asks (`--action`) take no details file; the card has its own body. So
  the Space thread, whose asks are cards only (`runs/questions.py:275-302`), needs no
  mailbox. The short limit still applies to its `--question <reason>`.
- **Discuss supports it.** A Discuss turn has a writable workspace: it writes
  `patch.json` there and RCP reads it back (`runs/tasks/discuss.py:417`). It also has a
  staged command mailbox (`runs/tasks/discuss.py:1085-1108`), whose `mailbox` field is
  the `RunStageMailbox` (`agents/command_mailbox.py:177-178`). Build step: pass
  `patch_inputs.validator_staged.mailbox` into `discuss_command_handler`
  (`runs/questions.py:204-210`), as Work does (`runs/tasks/work.py:3077-3080`), and
  rebuild it on resume (`runs/tasks/discuss.py:155-171`).
- A turn whose handler has no mailbox refuses the flag with `ask_details_unavailable`.

### 5.4 Refusals

`status: invalid` with a code and the numbers, from the same constants:
`ask_question_too_long {length, limit}`, `ask_choice_too_long {choice_index, length,
limit}`, `ask_details_too_large`, `ask_details_blank`, `ask_details_unavailable`. The
message says to ask only the decision and move the background to `--details-file`.

### 5.5 Rendering

One component, `QuestionCard` (`web/src/chat/QuestionCard.tsx`), draws every plain
question. Placement belongs to
[cards in the scroll](cards-in-scroll-and-fast-mode.md); this design supplies two facts
to it:

- A child question's card is a relayed item. Its anchor is `held_at`, the time it became
  the member's to act on; a legacy row has none and uses `created_at`.
- It shows while the human holds it. **Send back removes it.** Resolved, it leaves the
  chat's scroll; its resolved form is on the episode page.

On the card:

- `question` is the shown wording; `choices` are the child's.
- A closed fold under the question holds, in order: `details`; then, only when the
  parent reworded, `asked_question` and `asked_details` (section 8.3).
- A chip "Not reviewed by the agent" when `handed_by='rcp'`.
- **Send back** beside Dismiss (`web/src/chat/QuestionCard.tsx:115-129`) when
  `can_send_back`.
- "Answered by the agent" in history when `answered_by='parent'`.
- An old over-limit question renders in full.

Mockups at desktop and 390 px come before UI code (design phase step 3).

---

## 6. Which children are covered

| Asker | Now |
|---|---|
| Experiment started from a chat, and its continuations (`storage/episodes.py:316-345`) | parent first |
| Auto-research orchestrator started from a chat (today dual-visible) | parent first, same code path |
| Orchestrator from the dialog, Experiment from a node page | unchanged, human |
| Auto-research workers, child Work and child Experiments (`agents/agent_profile.py:173-181`, `runs/questions.py:152,175`) | unchanged, no `ask` |
| A chat's or thread's own question, approval and plan cards | unchanged, human |

No selector is added: the row starts with the parent exactly when the creation
transaction wrote parent mail.

Auto-research workers are not unified. They have no question row and mail the
orchestrator. Giving them `ask` would widen a code-fixed capability (invariant 4). What
is shared is the decision rule in section 7.

**Drift fix.** `agents/auto_research_prompt.py:159-161` says child Experiments "ask the
human directly". They cannot (`runs/questions.py:175`, spec line 739). The line is
rendered from the `child` grant, which has `message` and no `ask`
(`agents/agent_profile.py:181`).

---

## 7. Escalation prompt audit (decision 14)

### 7.1 Every text that tells a parent when to involve the human

| Where | Current wording | Reaches |
|---|---|---|
| `agents/prompts.py:158-160` | "Answer a question yourself when it does not need the human. Leave consequential decisions to the human: experiment design, upstream decisions, and starting runs that use significant compute." | every Work turn with `episode`: shared chats and private threads (`runs/work_episode_controls.py:550`, `agents/agent_profile.py:376`) |
| `agents/prompts.py:160-161` | "The run's question already shows the human as its own card, so never ask it again; add your advice in your reply." | same |
| `agents/prompts.py:162`, `agents/auto_research_prompt.py:170` | "Never invent an answer the human did not give." | Work, orchestrator |
| `agents/prompts.py:548-549` | "Whenever you need the human's input, preference, or design decision, use `ask`" | every asker |
| `agents/auto_research_prompt.py:155-159` | "Answer it yourself when your authority above covers the answer." | orchestrator, worker mail |
| `agents/auto_research_prompt.py:165-169` | "When the answer needs the human ... `ask` the human and pass the answer down." | orchestrator |
| `agents/auto_research_prompt.py:332-334` | hand over for "human preference, cost or risk the human carries, or a direction the starting instruction left open" | orchestrator Decisions |
| `docs/specs/conversations-episodes-and-watchers.md:1128-1131,1179-1182` | "Experiment design, upstream decisions and starting runs that use significant compute go to the human" | spec |

### 7.2 Why it escalates everything

1. A child Experiment asks about its design. "Experiment design" and "upstream
   decisions" match nearly every question it can ask. "Consequential" has no test.
2. The instruction to act is conditional; the instruction to defer is not.
3. "Never invent an answer the human did not give" reads as "do not answer".
4. Today the card is already with the member, so the prompt says to advise. Deferring is
   free.
5. The orchestrator's "cost or risk" and "left open" are just as broad.

### 7.3 New rule: decide by default

One owner holds the four reasons as data, `ESCALATION_REASONS` in
`runs/work_episode_controls.py`, beside the verb. They are prompt text only: no flag, no
column, no refusal.

| Escalate when |
|---|
| it would spend more turns, compute or money than the approved plan |
| it would change an existing protected belief, or the approved goal, hypothesis or success measure |
| it cannot be undone or leaves the project: deleting results, merging to main, publishing, sending anything outside |
| it is a preference only the human holds, and the chat, the handoff, memory and the graph do not answer it |

- Work parent text, rendered from that list and the resolved verbs: a run you started
  asks you first; answer unless a listed reason applies; then escalate, rewording only if
  the question is unclear; anything else is yours to decide, with one line of why; a
  sent-back question is yours to answer.
- The orchestrator's lines at `agents/auto_research_prompt.py:155-170` and the hand-over
  clause at `:332-334` render the same list.
- "Never invent ..." becomes "Your answer is your own decision. Never present it as the
  human's."
- `agents/prompts.py:160-161` is deleted.
- **Send back and the bound make under-escalation cheap.** A wrong parent answer costs
  one message. A needless escalation costs the member's attention every time.
- Authority is unchanged: invariant 3 already counts a member's Work chat answering an
  episode it started as that human. A protected change is still a Proposal (3b).
- The rule is checked by a real provider turn (section 9), not by wording tests.

---

## 8. Changes by owner

### 8.1 Prompts

Bump Work, Experiment loop, Auto-research and Discuss policy versions
(`agents/prompts.py:975-977`, `agents/experiment_loop_prompt.py:37`,
`agents/auto_research_prompt.py:42`) and `SPACE_MASTER_POLICY`
(`runs/space_chat.py:727`).

- **Child** (`agents/prompts.py:174-186`): `ask` reaches the agent that started you
  first; it answers or passes it to the human; the reply says who answered and, if the
  question was reworded, the wording that was answered.
- **Every asker** (`agents/prompts.py:539-577`): usage and limits from the constants and
  shared parser option records; one line on the details file. The wait text says "the
  answer", not "the human's card", when the turn has a parent chat.
- **Work parent** (`runs/work_episode_controls.py:535-576`): the escalate usage from
  parser records, like `EPISODE_ANSWER` (`agents/staged_command_client.py:96-108`); the
  rule of 7.3; refusals `question_with_human` and `question_sent_back`.
- **Parent read context** (`storage/episodes.py:178-191`): each open child question
  gains `choices`, `multiple`, `details`, `held_by`, `sent_back` and, when set,
  `shown_question`. This is where the parent gets what it needs to decide; the mail body
  stays the question text (`storage/questions.py:175-182`). Bounded by
  `CHAT_CHILD_EPISODE_CONTEXT_LIMIT` (`limits.py:898`) times `ASK_DETAILS_MAX_BYTES`.
- **Orchestrator**: section 6 drift fix and 7.3.
- **Space**: its card usage (`runs/approval_cards.py:453-467`) renders the short limit.

### 8.2 What fires when

| Signal | With parent | Reaches human | Send back |
|---|---|---|---|
| Digest `question_attention` (`storage/digest.py:246-286`) | none | active | inactive |
| Push and desktop | none | one, for this hand-over | that entry is dead |
| Card | none | one | removed |
| Runs and Running "needs you" (`episode_health.py:182-183,357-362`) | no | yes | no |
| Episode page (`api/questions.py:234-247`) | not listed | open card | not listed |
| Bulletin `needs_you` (`bulletin.py:76-79`) | no | yes | no |

- `append_question_attention` computes `active` with `held_by='human'`, and writes no
  first event for an inactive row (today it would, `storage/digest.py:266-271`).
- **Notifications are keyed on `held_at`**, with no schema change:
  - a row with `held_at` null keeps the occurrence `question_created` and the time
    `created_at`, so a legacy outbox entry keeps its hashed id
    (`notifications.py:63-69,457-483`) and is still delivered after upgrade;
  - otherwise the occurrence is `question:<held_at>` and the time is `held_at`, so a late
    hand-over is not already expired (`notifications.py:676-679`);
  - `observe_notification_question` (`storage/notifications.py:286-305`) takes the
    `held_at` it computed for and does nothing if the row's differs;
  - the delivery check (`notifications.py:706-713`) requires `held_by='human'` and that
    the entry's id equals the id for the current `held_at`;
  - `unobserved_notification_questions` (`storage/notifications.py:274-284`) skips rows
    pending with the parent.
- **Refresh**: the card watermark query (`api/resource_watermarks.py:227-236`) filters
  `held_by='human'` and adds `held_at` to each tuple; the tracked question columns
  (`storage/resource_versions.py:580`) add `held_by` and `held_at`. A rewording always
  comes with a holder change.
- `storage/episodes.py:794` and `digest.py:527` use `HUMAN_OPEN_SQL`.
- A parent answer sends no notification. It is in the parent's reply and in history.

### 8.3 API

`QuestionResponse` (`api/questions.py:55-77`) gains:

| Field | Meaning |
|---|---|
| `question` (existing) | `shown_question` if set, else the child's question |
| `details` | the details to show: `shown_details` if set, else the asker's `details`, else null |
| `asked_question` | the child's own question, only when `shown_question` is set |
| `asked_details` | the asker's `details`, only when `shown_details` replaced them |
| `held_by`, `held_at`, `handed_by` | as stored |
| `answered_by` | `human` or `parent` once answered |
| `can_send_back` | section 3.3 |

- `_can_answer` (`api/questions.py:83-84`) adds `held_by == 'human'`.
  `_answer_continues` stops using it: `others_open` (`api/questions.py:119-123`) counts
  every pending, not-withdrawn question of the chain, whoever holds it. So an ended chain
  does not continue while a parent-held question is unresolved.
- `POST .../questions/{id}/send-back`, empty body: same gates as answer
  (`api/questions.py:399-430`), refusals per section 3.3.
- Answer and dismiss bodies are unchanged. A holder conflict is 409
  `question_with_agent`.
- `MemberEpisodeControls.escalate` beside `answer` (`api/work_episodes.py:296-321`);
  `answer` resolves with `via='parent'`.
- Protocol: `EpisodeEscalateArguments` joins the union
  (`agents/command_protocol.py:462-477`); `AskArguments` gains `details_file`;
  `AskResult` gains `answered_by` and `answered_question`. All additive, so a parent
  launched before the policy bump keeps working with its old usage text.

### 8.4 Web

`web/src/core/types.ts:4015` (shared contract; edited after the fork slice and before
fast mode, adding only the fields above), `QuestionCard.tsx` per 5.5, `sendBackQuestion`
in `web/src/core/api.ts`. No new card kind.

---

## 9. Tests

- **Storage interleavings** (`tests/test_questions_store.py`): parent answer after
  hand-over is refused; human answer after Send back is refused; a sent-back row,
  legacy or not, cannot be escalated; the wording survives Send back and the bound; a
  restart with a parent-held row and no undelivered mail still hands it over.
- **Old writer**: pre-change schema with a pending child question (1,500 characters, a
  600-character choice), a pending legacy relay copy, and an undelivered notification
  outbox entry for that question. After migration 101 the question is visible,
  answerable and sendable back; the copy is withdrawn; the outbox entry is delivered
  once; an old same-key `ask` poll still returns through answer receipt and a restart.
- **Upgrade seed**: the same shapes in `tests/server_upgrade_fixture_builder.py:393`.
- **Real chat-started fixture, production scheduling**
  (`tests/test_episode_mailbox_relay.py`, which already starts an episode from a chat):
  the child asks through the real `ask` handler; the clock advances; the real deferred
  pass hands the question over; a second hold with an earlier deadline arms its own key;
  a Stop and continuation that restores an expired hold hands it over in the
  continuation call, and one with time left fires on time with no other timer armed.
  No test calls `hand_over_expired` directly for these. The same fixture started from a
  branch thread shows the branch, not the original, is the parent.
- **Lifecycle catalog**: human questions stay unmodeled in the episode explorer
  (`tests/lifecycles/episode.py:675`); record the new transitions and writers in
  `tests/lifecycles/catalog.py` and `test_writers.py`.
- **Mailbox** (`tests/test_episode_mailbox_relay.py`): no attention or notification at
  creation; parent answer continues the child; an orchestrator question from a
  wake-caused turn wakes its parent chat; mixed holders do not let an ended chain
  continue.
- **Notifications**: escalate, send back, bound; exactly one live entry, for the current
  `held_at`; a stale observation enqueues nothing.
- **Answer meaning**: a reworded question returns `answered_question` and `answered_by`
  on all five delivery paths.
- **Send back gate**: each refusal of section 3.3, including a legacy child row and a
  question that is not a child.
- **Ask protocol** (`tests/test_ask_protocol.py`): creation-only limits with codes and
  numbers; details read once, from a Work turn and from a Discuss turn; plan and approval
  cards untouched.
- **Served journey** (`tests/test_member_journeys_served.py`) with two open clients:
  child asks, no card; fake parent escalates, the card appears in both without a manual
  refresh; Send back removes it in both; fake parent answers; history shows the agent.
- **Real provider turns**: a parent given three routine child questions and one over
  budget answers three and escalates one; a child that first gets
  `ask_question_too_long` then succeeds with `--details-file`.
- Docs in the same PR: `docs/specs/conversations-episodes-and-watchers.md` lines 96-101,
  1128-1131, 1163-1182; `api-web-and-desktop-projections.md`;
  `providers-and-containment.md`. Run `scripts/regenerate_registries.py`.

---

## 10. Alternatives rejected

1. **A parent-owned card (`ask --relays`).** Two rows for one decision; excluded by 10b.
2. **Any choice rewriting.** Rewording the question and details meets 10b and 11; the
   child's choices stay its own, so no mapping exists.
3. **Extra hand-over triggers** (delivery refusal, parent turn ended, closed parent).
   They need the mail claim tied to the hold. The bound alone is the rule the human
   chose. Cost: a failed parent holds a question up to ten minutes.
4. **A hold counter on every mutation.** With write-once wording, a compare-and-set on
   `held_by` already blocks every harmful race.
5. **A required `--reason` code.** Nothing reads it, and it adds friction to escalating.
6. **A new `state` value.** Every reader of `pending` and the child's own view would
   need a mapping.
7. **Hide the card in the web only.** Push, Runs and the Bulletin would still fire.
8. **Lower `ASK_QUESTION_MAX_LENGTH` in place.** Old rows and old polls would break.

## 11. Open questions

1. **Bound only, or also hand over as soon as the parent's turn ends without acting?**
   Recommendation: bound only. Add the turn-end trigger later only if ten-minute waits
   are seen in use.
2. **Should an old pending child question be given to its parent at upgrade?**
   Recommendation: no. It is already in front of the member; Send back is there.

## 12. Risks

- A future reader of `state='pending'` could show a parent-held question. One predicate
  guards it.
- A child waits up to ten minutes when its parent is unreachable.
- A parent's rewording can mislead. The original sits under the fold, choices are never
  changed, and `answered_question` tells the child what was answered.
- Parent answers are quiet by default. `resolved_via`, history and Send back cover it.
- The chip "Not reviewed by the agent" also shows when a sent-back question times out,
  where the agent reviewed it once but did not decide.

---

## 13. Review record

| Source | Finding | Outcome |
|---|---|---|
| astra B1 | unreviewed hand-over | allowed by decision 10c; bound only, closed parents wait too |
| astra B2, egm zoom-out M2 | holder guards | compare-and-set on `held_by`; `sent_back` flag; no counter (3.1, 3.5) |
| astra B3 | legacy copies, refresh | retired in migration 101; watermark carries holder and `held_at` (3.6, 8.2) |
| astra B4 | notification outbox | keyed on `held_at`; legacy id kept (8.2) |
| astra B5 | old waits and hashes | existing record returned before creation-only limits (5.2) |
| astra B6, egm zoom-out M1 (rejected) | answer meaning | rewording kept; wording is write-once; no choice edits (3, 4) |
| astra M7 | continuation | unresolved counting; expiry after continuation (3.2, 8.3) |
| astra M8 | attribution | one provenance helper, five deliveries (4) |
| astra M9 | prompt and Space coverage | one reason list; Space needs no details mailbox (5.3, 7) |
| astra M10 | verification | real chat-started fixture with production scheduling (9) |
| egm zoom-out M3 | `--reason` | dropped; reasons are prompt text (7.3) |
| egm readiness M3 | card placement | anchor `held_at`; Send back removes the card (5.5) |
| egm readiness M4 | migration number | 101, not 91: the registry ends at 99 (3) |
| egm readiness M10 | `question_not_child` | live chain-root lookup, legacy rows included (3.3) |
| egm readiness M11 | `details` meaning | exact fields in 8.3 |
| egm readiness M12 | branch threads, Space | the starting chat is the parent (2.1) |
| egm readiness M13 | Discuss details | supported; wiring named (5.3) |
