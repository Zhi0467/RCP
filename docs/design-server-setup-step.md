# Design: deploy-key step and member picker in server setup

This adds to the one-button **Set up** page. When it ships, its rules move into
`docs/specs/api-web-and-desktop-projections.md` and
`docs/specs/server-and-machine-operations.md`, and this file is deleted.

## 1. GitHub deploy key

### Does the member still add it?

Yes, for each GitHub repository. Server-only repositories need no key.

RCP holds no GitHub credential. Each checkout gets one repository-scoped key
from the backend, and a repository admin attaches it on GitHub. The backend
could attach the key only through a GitHub App installation token with
Administration write permission on that repository. That is a new credential
integration, so it is out of scope. A later design can add it.

### Two GitHub stops

When the backend probes a checkout's GitHub access, it can stop in two ways
(`project_provision.py:1288`):

- `github_grant_needed`: the key is not on GitHub yet, or lacks write access.
  This is a grant-only stop.
- `github_host_trust_needed`: the server does not yet trust GitHub's SSH host
  key. Today this step also carries a fingerprint check and a server-shell
  command.

The open question below covers host trust.

### Backend contract

- **Grant field.** The repository projection gains
  `deploy_key_grant: {add_url, title, key, fingerprint} | null`. It is set only
  while that repository is paused at a grant-only stop. The fields come from the
  `DeployKeyMaterial` that `_persist_git_pause` already holds
  (`project_provision.py:1402`). The Web never matches phases, field names, or
  labels.
- **Diagnostic.** `diagnostic` is `null` while an operator action is the
  current stop. `next_action` already carries that message, so the page shows
  it once, on the status dot's hover.
- **Resume command.** The resume command is dropped for any stop the team page
  resumes in-app. The projection publishes `operator_action.resume_argv` only
  for transfer.

### Page

- **Grant row.** A repository with a non-null `deploy_key_grant` expands its row
  with:
  - **Add on GitHub**, linking to `add_url`, with a hover note: "Needs a
    repository admin".
  - The title and the key, each with **Copy**.
  - One `Allow write access` chip.
- **Status line.** It shows `operator_action.title`.
- **Resume.** The primary button reads **Resume setup**. The member who
  authorized setup presses it once the key is added.
- **Hover.** The fingerprint goes on the row's hover note.
- **Other stops.** Any other operator action, such as host trust while it
  remains, renders `OperatorActionPanel` without a resume command. A grant
  whose repository has no matching row also renders that panel.

## 2. Member picker

### Contract

- **Request.** The complete request gains `invite_user_ids: list[str]`,
  defaulting to empty.
- **Who invites.** After completion seats the reviewer, the same handler invites
  each picked member, with the reviewer as `invited_by`. It skips anyone
  already seated or with a pending invitation.
- **Replay.** A replayed Confirm re-sends the same picks, and the skip rule
  makes that idempotent. No stored field is needed, because the picks travel
  with the Confirm that creates the project.
- **Unseated confirmer.** If the confirmer is not a member of the completed
  project, because someone else confirmed first, no invitations are sent. The
  response says so through the existing `can_review` and membership answers.
- **Outcome.** The response gains `invitation_failures: [{user_id,
  display_name}]`. A failed invitation never undoes the project.

### Page

- **Placement.** A compact **Invite** multi-select sits in **Final review**,
  beside **Confirm and create project**. It lists current space members except
  the viewer (`/api/space/users`). Picks show as removable chips.
- **Hidden when empty.** The picker is hidden when no one else is in the space.
- **Hidden for existing projects.** It is also hidden for `add_repository` and
  `connect_repository`, whose projects already have members.
- **Failures.** When `invitation_failures` is not empty, the page stays put. It
  shows the strip naming those members and an **Open project** button.
  Otherwise it opens the project as today.

## Checks

- Python: `deploy_key_grant` is set for a grant-only pause and `null` for
  host trust and after write proof. `diagnostic` is `null` during an operator
  stop. Complete with `invite_user_ids` invites each pick once on a replay and
  after a crash at each finalization boundary, using the existing recovery
  test. It skips seated and already-invited members, sends nothing for an
  unseated confirmer, and reports failures.
- Web: the grant row renders from `deploy_key_grant` alone. Other stops render
  the panel without a resume command. Confirm sends the picks. Failures keep
  the page with names and **Open project**.
- Served drive: grant pause, add, resume, review, and Confirm with two picks.
  Check at 390px.

## Host trust

Set up pins GitHub's published SSH host keys into the service account's
`known_hosts` before the write probe, so `github_host_trust_needed` does not
reach a member. If GitHub rotates its keys, the probe still reports host trust,
and the existing manual stop renders through `OperatorActionPanel`.
