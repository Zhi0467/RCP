# Design: deploy-key step and member picker in server setup

This adds to the shipped one-button **Set up** page. When this design ships, its rules
move into `docs/specs/api-web-and-desktop-projections.md` and
`docs/specs/server-and-machine-operations.md`, and this file is deleted.

## 1. GitHub deploy key

### Does the member still add it?

Yes, for every GitHub repository. Server-only repositories need no key.

RCP holds no GitHub account credential, by design: the spec says transfer and
setup use "no GitHub user authentication". The backend creates one
repository-scoped deploy key per checkout. Only someone with admin rights on
the repository can attach that key on GitHub. The backend could do this itself
only if it held a GitHub token or GitHub App with admin rights on the repository.
That would be a new standing credential with lab-wide reach, so this design
keeps the human step.

### Where it happens

Set up generates the key, then the write check fails with
`github_grant_needed`. The run stops at `operator_action_needed` with the key in
`operator_action.fields`. The member adds the key on GitHub and resumes.

### Problem with the current pause

The pause renders the generic `OperatorActionPanel`, so the same sentence
appears three times: in the error strip, in the panel, and on the repository
row. The panel also shows a target table, a fingerprint, a "Why" disclosure,
and a `sudo … rcp server project provision` resume command. The member never
needs that command now that Set up resumes in the backend.

### New pause

The key action moves into the paused repository's checklist row.

- The row expands beneath itself with:
  - **Add on GitHub**, a link button to `target.destination_url`.
  - The key in a monospace field with **Copy**.
  - The title in a monospace field with **Copy**.
  - One amber chip, `Allow write access`. It is the only requirement GitHub
    adds.
- The primary button above reads **Resume setup**. The member presses it after
  adding the key.
- Hover notes:
  - The fingerprint and the `expected_success` text go on the row's hover note.
  - `message` goes on the status dot's hover note.
- Removed for this step on the team page:
  - the error strip, when it repeats `operator_action.message`
  - the separate `OperatorActionPanel`
  - the resume command
- The transfer page keeps `OperatorActionPanel` unchanged.

**Selection rule.** Only a deploy-key step is shown inline:
`operator_action.phase in {"repository_key", "repository_write"}` with a
`destination_url`, and `fields` holding `title` and `key`. The step attaches to
the repository row whose `deploy_key_label` equals the `title` field. Any other
operator action keeps rendering `OperatorActionPanel`, without the resume
command: the team page passes no route, and it drops `resume_argv` lines whose
execution is `server_shell`. The Web reads only fields the backend publishes.
It never parses `message`.

The page already polls while `can_run_setup`, so the row updates when Resume
proves write access.

## 2. Member picker

### Where

The picker goes in **Final review**, beside **Confirm and create project**.
The project does not exist until Confirm, and invitations are made per project
(`POST /api/projects/{id}/invitations` with `{user_id}`). Choosing people at the
moment of creation needs no new stored field on the request.

### Control

- A compact multi-select dropdown, **Invite**, lists current space members
  except the viewer. It is the same `SpaceUserSummary` list the project Members
  panel uses.
- Picked members show as removable chips.
- The dropdown is hidden when no one else is in the space.
- It is hidden for `add_repository` and `connect_repository` requests, because
  those projects already have members.

### Flow

1. Confirm completes the request, as it does today.
2. The page then invites each picked member through the existing endpoint, in
   order.
3. The page opens the project, as it does today.

A failed invitation does not undo the project. The project still opens, and the
error strip names who was not invited. The member can retry from the project's
Members panel. Invitations are not sent until creation succeeds, so a refused
Confirm sends none.

## Checks

- **Web:** the deploy-key pause renders the row action and no resume command
  or duplicate message. Any other operator action still renders the panel.
  Confirm with picked members posts completion, then one invitation per member,
  then calls `onCreated`.
- **Served drive:** pause at the key, resume, review, and Confirm with two
  members picked. The invitations appear for those members. Check at 390px.
