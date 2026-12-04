# Design: Proposal cards on graph branches

Extend the main-only Proposal card path to every open graph branch. Moves into
the owning specs and is deleted before merge.

## Problem

Every Proposal card path reads only main's pending Proposals: a chat's dock
(`proposal_cards`, `chat_proposal_cards`), the project card list
(`project_proposal_cards` behind `GET /api/projects/{id}/cards`), chat state
(`chats_with_pending_proposals`), parking (`proposal_parks`), the digest's park
filter, manual Refresh, and the stale auto-refresh sweep. A chat working on a
branch, including Auto-research orchestrator and worker chats, files its
Proposal on the branch graph, so no path finds it and its turn reads Done.

## Decisions (human, 2026-12-04)

- One Inbox Needs you list holds main's and every open branch's Proposal cards,
  newest first. A branch card names its branch; one badge count covers all.
- Auto-research branches are included, like any branch.
- Card-level behavior is the same on every target: park, decide, manual
  refresh, and automatic refresh of a stale Proposal.

## Rules

1. **Which Proposals a target draws.** Main draws every pending main
   Proposal, as today. An open branch (`graph_branches` row with `archived`
   false) draws a pending Proposal when its `raised_rev` is past the branch's
   handoff revision: the later of its fork point
   (`effective_parent_head.revision`) and its merged-through revision (the
   highest `provenance.branch_head.revision` among the snapshot's `receipts`).
   Below the fork point a copy is inherited and its parent draws it. Below the
   merged-through revision the merge destination owns it, as a copied Proposal
   or a merge-review Proposal. One exception: a Proposal a merge left behind
   because it was stale is still the branch's. The merge records those ids in
   a new `BranchMergeProvenance.uncarried_proposal_ids` (default empty, so old
   Patches and receipts replay unchanged), and the branch draws any pending
   Proposal a receipt lists there. `branch_merge_provenance` fills the list
   from `context.branch_graph` and `context.main_graph` with one shared
   predicate, `uncarried_source_proposal_ids`: pending in the source, absent at
   the destination, and `proposal_is_stale`. Each rebase round builds a
   new context, so the list refreshes with it. `merge_patch` skips exactly the
   provenance's list and flags each id as `stale-source-proposal`, so the list
   and the flags agree by construction. The provenance is final before
   planning, so `_require_prepared_provenance` and every no_change receipt
   carry the same list. No id matching across targets is needed,
   and one change draws one card.
2. **Which targets are read.** Main and every open branch.
   `read_branch_snapshots` reads the branches in one pinned batch, giving each
   branch's state and receipts, with identities
   `(branch_id, owner_episode_id, project_id)` from `graph_branches`. If the
   batch raises `StateUnavailable`, `ReplayHalted`, `ValueError`, or `OSError`,
   each branch is read alone, and a branch that still raises is skipped and
   logged. A branch the batch returns as `None` (no `branch.json`) is skipped
   and logged too. An unreadable main makes the project cards route answer 503 and a
   chat's dock answer empty cards, as today; a chat on an unreadable branch
   also gets empty cards.
3. **One reader.** `raised_proposals(store, project, targets)` takes
   `(GraphTargetRef, state)` pairs, applies Rule 1, and returns
   `RaisedProposal` with its target. `_cards`, `proposal_cards`,
   `chat_proposal_cards` (via `chat_cards`), `project_proposal_cards`,
   `chats_with_pending_proposals`, and the sweep all go through it. The dock
   route and the cards route build the pairs with one shared helper.
4. **Card identity.** `ProposalCardView` gains `graph_target: GraphTargetRef`
   and `branch_name: str | None`, mirrored in `web/src/core/types.ts`. Web card
   keys (`proposalCardKey`, `listedProposalIds`) use `graph_target.key` plus
   the id.
5. **Decide.** `DecideProposalBody` gains `branch_id: str | None`, passed to
   `decide_proposal`, which already applies on a named branch. Web
   `decideProposalCard` sends `branchId`. Who may decide is unchanged
   (invariant 3).
6. **Parking.** Migration 106 rebuilds `proposal_parks` with a `target` column
   holding `GraphTargetRef.key`; the key becomes (project, target, proposal).
   Old rows copy as `main`, and the `install_project_versions` triggers are
   reinstalled. `set_proposal_parked`, `parked_proposal_ids` (now returning
   `(target, id)` pairs), and `forget_proposal_parks_except` take the target.
   The sweep forgets parks whose Proposal no target draws. `ProposalParkRequest`
   gains `branch_id`, and its pending check reads that target. Callers that
   change: `resource_watermarks.py:263`, `digest.py:391,594`,
   and `proposal_auto_refresh.py:75`. A Proposal that merges into main loses a branch
   park; main's copy is a new card.
7. **Manual Refresh.** The refresh route takes the `branch_id` query parameter
   like other target routes, reads that target's state, and starts the refresh
   chat through `start_agent_task(..., branch_id=...)` on the same target.
   `proposal_refresh_key` hashes `rcp:proposal-refresh:{id}` on main, unchanged
   so stored requests still match, and `rcp:proposal-refresh@{branch_id}:{id}`
   on a branch. The refusal text names
   the target.
8. **Automatic refresh.** Main keys stay
   `rcp:proposal-auto-refresh:{id}:{raised_rev}`. A branch key appends
   `@{branch_id}` after the revision, under the same prefix, so the pending
   check and the per-chat budget count it. `proposal_auto_refresh_due` splits
   the tail after the last `:` into revision and optional branch. For a branch
   it reads that branch alone through `read_branch_snapshots` and applies Rule
   1, so a refresh stays due only while its card is drawn. It answers `None`
   (wait) when the read raises `StateUnavailable`, `ReplayHalted`, `OSError`,
   `KeyError`, or `ValueError`, and `False` (drop) when the branch is
   archived, has no `graph_branches` row, or has no snapshot. The
   sweep queues over drawn cards, so an inherited copy never gets its own turn. It
   also runs from `on_accepted_branch_transition`, wrapped next to
   `digest_projector.signal_branch` the way `signal_graph_observers` wraps
   main. Limits are unchanged: one unstarted refresh per chat, three per day.
9. **Refresh baseline.** Migration 107 rebuilds `proposal_refresh_baselines`
   keyed by (project, target). Old rows copy as `main`. Every open branch at
   upgrade gets an untaken row, so the first sweep records its stale
   Proposals and queues no turn for them. A branch created later has no row and
   skips nothing.
10. **Polling and Web.** `_agent_cards_version` folds in each open branch's
    generation. App fetches the project cards on every view and refetches on
    that version. The Needs you badge counts all cards on every view. On main,
    `neededProposals` stays main's listed Proposals; on a branch view it is
    that branch's cards, so inherited copies leave the branch's attention list.
11. **Agent contract.** `approval_card_for_ask` resolves a Proposal on the
    chat's own target and marks it shown. Its usage text says "pending on this
    chat's graph".
12. **Display.** The Inbox source line shows the chat link and a `BranchTag`,
    or the tag alone when no chat raised it. The chat link opens the chat on
    its target. Inside a chat and on Pip's dock, the tag shows only when the
    card's target differs from the chat's. Main cards look as they do today.

## Alternatives considered

- **Group copies across targets by id and raising turn.** Rejected: a decided
  copy left the others pending, so the card came back on another target.
- **Group copies across targets by id and filing task.** Rejected: a merge
  re-files the Proposal under the merge task or folds it into a merge-review
  Proposal, so ids and filers do not match across targets.
- **Read only branches a filing task ran on.** Rejected: the store does not
  index which turn filed which Proposal.
- **A branch selector in the Inbox.** Rejected by the human: one list.

## Risks

- A merged branch Proposal shows on its destination without its raising chat,
  because the merge task refiles it. The branch chat's turn then reads Done.
- An agent that re-files an inherited Proposal on its branch makes a second,
  distinct Proposal; both draw cards because each applies to its own graph.
- Every open branch is read on the polled cards route. The batch read pins
  cached generations and publishes nothing; the Checks measure it with many
  branches.
- A stale Proposal left behind by a merge before this change has no
  `uncarried_proposal_ids` entry, so it stays hidden, as all branch Proposals
  are today.

## Non-goals

No change to who may decide. The orchestrator still cannot decide Proposals.

## Checks

- Python: a branch chat's Proposal is drawn in its dock, the project list, and
  chat state, with its target. A fork's inherited copies draw nothing. After a
  merge into main, with the branch left open, one card, on main, also after
  main's copy is decided; a merge-review fold draws only the review card; a
  stale Proposal the merge left behind still draws on the branch. A park on one target does not park the
  same id elsewhere. Decide and manual Refresh on a branch act there.
  Auto-refresh queues once for a stale branch Proposal and is due only while it
  stays drawn.
- Merge: a branch whose only change is a stale Proposal takes the no_change
  path, and its receipt lists the Proposal, which still draws on the branch.
  The persisted receipt equals the one rebuilt from the destination Patch
  (`branches.py:1192`), and prepared and candidate provenance match.
- Old-writer upgrade: 0.4.62 merge Patches and receipts replay with empty
  `uncarried_proposal_ids` and still pass both comparisons;
  0.4.62 park and baseline rows read as main; a branch open
  at upgrade gets an untaken baseline; old main refresh keys still match.
- Web: the Inbox renders the branch tag, the count includes branch cards, and
  decide, park and refresh send the branch.
- Served-app drive with a seeded branch chat Proposal, at 1280 and 390 px.
- Polled-route budget: the card list with several open branches.
