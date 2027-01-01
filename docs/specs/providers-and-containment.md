# Providers and containment

This specification owns provider capabilities, launch construction, exact
project write scopes, remote execution, provider
readiness, skills, and durable launch receipts. Semantic graph authority is
separate and defined in [Authority and Proposals](authority-and-proposals.md).

## Fixed task capabilities

Capabilities are fixed by each run owner; shared launch plumbing does not select
policy. [Authority and Proposals](authority-and-proposals.md) owns graph authority.

| Run | Operational contract |
| --- | --- |
| Discuss | Historical Discuss chat turns, their question follow-ups, and the scratch artifact edit only. Writable conversation scratch and shared project memory, read-only project context, public web; a historical chat turn may ask and query graph history. No active Patch contract. |
| Work | Noninteractive tools, public web, exact repository roots, optional Patch. [Consolidation](graph-consolidation-and-lessons.md) may commit keyed Patches during its turn. |
| Experiment-loop | Work-like access with focused Experiment and watcher authority. |
| Auto-research orchestrate | Work-like access, staged command client, orchestrator graph profile. |
| Episode merge | Scratch candidate; code landing additionally admits the episode worktree and shared checkout. |
| Correction | Work-like repair retains the session and exact Work scope. |
| Artifact edit | Discuss scratch-only access on the admitted session, stage and version; no operational commands or master. Admitted only for a chat that refuses human turns; elsewhere a viewer or composer comment is an ordinary Work turn in that chat. |
| Paper chat | Work, plus the project's Paper folder as one more write root ([Paper write root](#paper-write-root)). Every other run reads the Paper folder and never writes it. |

Manifest settings and skills select execution details and methods, not capability.
Every new human chat turn is Work
([chat turns](conversations-episodes-and-watchers.md#chat-turns)). The
`node_chat` and `project_chat` profiles carry the Work permission table; a stored
table equal to an older Discuss or scratch-Patch chat table loads as Work, and any
other table is refused.

## Machine provider settings

The launcher reads each execution machine card's `provider_autocompact` at
launch using provider-owned validation and CLI rendering; unset values preserve
CLI defaults. `provider_shell_timeout` accepts whole minutes from 2 through 120,
with a default of 2 minutes for Claude, OpenCode and Codex. Antigravity has no
shell-timeout lever, so its card omits the field. A Discuss, Work, or
Experiment turn resolves its configured shell timeout once at staging and carries
that value through every launch, including Patch corrections. Unset remains
unset even if the card changes later. Every other launch, branch
merge, orchestrator, and child Work included, resolves it at
that launch.

Claude renders configured `BASH_DEFAULT_TIMEOUT_MS` and `BASH_MAX_TIMEOUT_MS`
into the `--settings` JSON's `env`, preserving other entries and overriding
user/project/local settings. The maximum is at least Claude's 600-second default.
OpenCode renders `OPENCODE_EXPERIMENTAL_BASH_DEFAULT_TIMEOUT_MS` in its process
environment. All values are milliseconds; Codex renders no timeout variable.
Local and SSH launches use the same resolved value.

For live ask calls, the staged client and prompt use that shell timeout minus
30 seconds as the ask hold (90 seconds by default). The ask hold has its
own client argument and can exceed the ordinary command deadline; other verbs
keep their deadline. Remote mailbox checkpoints retain both the configured
timeout and the hold. Missing checkpoint fields use an unset timeout and the
default hold.

## Member terminals

`terminals/` owns member shells separately from provider tasks. Membership gates
the route. Shells run as the local service or remote execution account in a
registered checkout, or in a chat's
[bound worktree](conversations-episodes-and-watchers.md#conversation-worktrees) of it. They create no agent task, Patch or research receipt.

**Why:** Members are trusted on their project's host. A terminal removes the
agent intermediary from authority Work already gives them. Mount restrictions
resist mistakes, not deliberate use of the service account; real isolation would
need a separate identity, clone and credential broker. Revisit this boundary if
Work gains real isolation or membership includes people untrusted on the host.
Read-only access to a deploy key still conveys its transport authority.

Backend selection is per machine, independent of space and compute readiness:

- Linux requires `systemd-run`, `systemctl`, `findmnt`, a reachable user manager
  and `/bin/bash`, and reports `mirrored`. A degraded manager is usable. Linger
  is unnecessary for a PTY tied to its owning session.
- Other known operating systems use a plain PTY and report `cooperative`, with
  canonical-state protection explicitly unavailable. A failed Linux probe or
  mirrored launch never downgrades to cooperative.
- Remote selection probes the remote OS and account. A nonempty registered
  `os_account` must match both the cached probe and the launch connection.
  Failures distinguish unreachable, authentication, host-key and prerequisite
  errors. Every backend requires executable `/bin/bash` before admission.

The mirrored profile uses `systemd-run --user --pty`, `ProtectHome=tmpfs`,
`ProtectSystem=strict`, writable binds for the checkout and machine grants
(a worktree shell adds its repository's Git common directory, which commits write),
and read-only Git configuration/credentials not covered by grants. It shares
the host's `/tmp`. The account's real `~/.ssh` and `~/.config/gcloud` are bound
writable and persist, created with mode 0700 when missing, so a member can run
`gcloud auth login` and `gcloud compute config-ssh` in the terminal. Inside
`~/.ssh`, `known_hosts`, `known_hosts2`, `authorized_keys`, `authorized_keys2`
(created empty with mode 0600 when missing) and existing `id_*` files stay read-only, so a terminal can neither trust a host
nor grant a login as the service account.
**Why:** members set up machine routes from the terminal; a throwaway home
discarded the keys and the sign-in. A Google sign-in saved there is readable by
agents running as the same account, which members accept. `protected_repository_paths` protects declared and resolved
`.research` paths, including read-only empty mounts for absent directories.
Overlapping or canonical-state repository roots are refused.

The launched profile must prove that each write root is writable and each
protected path exists, refuses writes and has a read-only mount (`findmnt`).
Only its readiness marker admits the PTY. Unsupported properties fail visibly.
Both backends use the repository cwd, `env -i`, a PATH of the account's
`~/.local/bin` then the system directories (the mirrored backend mounts
`~/.local/bin` and `~/.local/share/uv` read-only when they exist), and no startup scripts or saved
history; cooperative sessions perform no mount preflight.

systemd 254 or newer receives `--expand-environment=no`; older versions refuse
values containing `$`. Preflight also checks literal value preservation. D-Bus
transient units do not expand `%` specifiers, so paths are not percent-escaped.
Local and remote launchers share `terminals/profile.py`; remote Python source
is shipped, and canonicalization uses the remote stage's path resolver.

A completion marker distinguishes shell exit 255 from lost SSH. A lost session
ends rather than reconnecting to a replacement shell. Mirrored remote cleanup
confirms unit termination over a fresh connection, even after SSH exited.
Unconfirmed stops remain unfinished for startup reconciliation. Shutdown leaves
that record instead of waiting on the network.

An active Work turn in the checkout is a warning, not an admission block.
Git index locking handles ordinary collisions.

## Member code edits

[`repository_files`](../../src/rcp/repository_files.py) lists, searches, reads and saves
one checkout's files, in process on the local machine and as shipped source over SSH.
Saving is a member's act on their project's host, like a terminal command. It creates no
task, Patch or graph change, and it neither waits for nor blocks a running agent.

Files are what Git tracks or would track. `.git` and `.research` are refused at any depth
and in any letter case, and links, special files, non-text files and files over
`CODE_FILE_MAX_BYTES` do not open as text. Rendering takes the same paths, any file type
and up to `CODE_VIEW_MAX_BYTES`, and never saves. A save carries the hash of the text it was edited from
and swaps the new bytes in atomically, keeping the file's mode. If another writer lands in
between, the displaced bytes go back and the save is refused with the newer text. Paper's
folder module owns that swap.

### Member Git actions

[`repository_git`](../../src/rcp/repository_git.py) runs the Changes tab's Git on the
checkout's own machine, shipped the same way. Each action is the member's, like a terminal
command, and carries the same default Git identity. It runs the repository's hooks and uses
the checkout's own Git transport, so it may take up to
`CODE_GIT_WRITE_TIMEOUT_SECONDS`. Project write admission is checked before an action and
not held during it. **Why:** a slow hook or remote must not stop the project.

It neither waits for nor blocks a running agent, which may share the checkout and its index.
So a commit carries the `index` value the member was shown and stops if the staged content
or the commit under it changed. An agent that stages while a commit hook runs can still land
in that commit.

Pull only fast-forwards, and Git refuses it when it would replace an uncommitted edit. Push
goes to the branch of the same name and never forces. **Why:** a branch cut from
`origin/main` tracks it, and must not land there. `.research` changes are not listed until
staged, cannot be staged here, and stop a pull that brings them. **Why:** only
`StateWorkspace` writes canonical files. A Git that outlives its time limit is asked to stop
first, so it removes its own lock.

## Task-engine ownership

`BackgroundAgentTasks` owns common launch/runtime plumbing. Concrete owners keep
Auto-research, Experiment recovery, watcher admission and report policy. Follow
[AGENTS.md](../../AGENTS.md#cross-cutting-implementation-rules) for shared-code
boundaries. A change touching three or more engine entry points must move one
complete policy decision to its owner, not hide coupling behind a registry or bus.

An orchestrator-triggered chat is child Work only with a durable child-route row;
missing identity follows ordinary Work. The
[structural decision](../../AGENTS.md#cross-cutting-implementation-rules)
records the accepted coupling.

## Provider runtime selection

Chat pickers, the Coach's included, keep the member's next-turn selection, then
use the newest admitted turn's provider, model and effort before retained
conversation defaults and Settings. Admission stays visible while the
native-session checkpoint catches up. Reopening an
existing session includes its admitted continuation or provider switch. An
explicit empty effort stays empty. A model left empty for an unknown catalog
remains explicit on the admitted request, so repeated resolution cannot replace
it with a named Settings model. Omitted fields inherit prior or configured values.
Until that checkpoint, a switched turn retains its
previous held session for continuation.

Each project profile selects a provider-owned runtime. Defaults are Codex
`app-server`, Claude `stream-json`, and OpenCode `run-json`; Codex also offers
`exec`. A profile that names no runtime follows the default.
Readiness exports choices and the explicit default. Settings validates the pair,
profiles always resolve a runtime, and task requests cannot override it. One
profile's runtime covers all its capabilities, including Discuss and Work.

Fast mode is a launch-profile boolean, defaulting to off. Thread picks persist it;
forks retain the source turn's value, wakes follow the current chat pick, and child
episodes inherit their initiating agent. A request that names no Fast pick follows
its Settings profile. Profile resolution turns Fast off when the cached catalog lists
the resolved model without fast support, so a child on such a provider still runs.
Retry and continuation requests carry the resolved value. Missing values in saved
profiles, old picks and old stored requests mean off, including fork-profile
comparisons.

Codex model choices advertise fast support only when their catalog lists the
`priority` service tier. App-server start, resume and fork requests explicitly send
`serviceTier: "priority"` when enabled and `"default"` when disabled. Exec passes the
same choice through `-c service_tier`. Off is explicit because provider defaults may
select the paid priority tier. Claude advertises support for every model and merges
`fastMode: true` into its single settings JSON when enabled; account eligibility is
reported by the provider. OpenCode and Antigravity refuse fast requests.

The current profile preference applies on every invocation, even when resuming
a native session. Tasks record the actual runtime.
Codex app-server uses one fresh stdio process per turn, with shared local/SSH
launching, permissions, process control, usage and cleanup. Its persisted
threads may appear in Codex Desktop; RCP does not coordinate Desktop tasks.

App-server may use exec on the same machine and native thread only before the
new prompt could reach Codex. RCP records the actual runtime before the
`turn/start` write. Afterwards failure remains an interrupted or failed attempt.
A pre-prompt substitution records the passed-over runtime and diagnostic without
failing the human's turn. The capability, stage and scope do not change.

**Why:** Runtime is a profile preference, not permanent session identity.
Binding it to a session would prevent configuration changes taking effect on
resume. The prompt-delivery boundary prevents fallback from duplicating work.

A branched chat pins a source turn, whose native session, cwd and execution
machine are carried at first-message admission. Launch reads the immutable
`native_cut_point` from that pinned row, separately from normal resume identity.
It retains the source provider, model and reasoning, using the new conversation's
own stage and recorded graph target. Admission and launch follow
[Branch this chat](conversations-episodes-and-watchers.md#branch-this-chat).

Provider events carry optional `cut_point` through both live and journal bridges.
Consumers capture the last non-empty cut before filtering events. Only successful
completion persists it on `graph_runs`; later correction passes replace earlier
cuts. Claude captures top-level assistant UUIDs and adds `--resume-session-at` to
`--resume … --fork-session`. Its execution-host transcript copy drops a partial
last line and reuses an existing copy. Codex app-server captures the completed
turn id and supplies `lastTurnId` to `thread/fork`. Exec records no cut and refuses
a cut fork. Compaction turns supply no cut.

OpenCode captures the last assistant part's `messageID`. For cut forks its
session-format preparation starts an authenticated, loopback-only temporary
server using the resolved binary and launch environment. It finds the cut,
translates it to the successor's exclusive id and forks. Without a successor it
forks the whole session and checks the retained message count.
An append race deletes the incorrect child and retries once; another mismatch
fails. The resulting session id is atomically staged for launch and reused on
Retry. The preparation has one bounded timeout and always stops its server.
Locally `_opencode-session-fork` runs as a controlled child process, including in
the frozen backend; remotely the host supervisor owns it. Stop and shutdown end
preparation before a prompt launches. Without a cut, ordinary provider fork
arguments remain available.

Antigravity captures each finished `agent_response` step as cut `step-<index>`.
Its stream-JSON mode refuses `/fork`, so a fork launch passes the source and cut
to the agy host wrapper. Inside the login home, the wrapper runs `agy acp`,
calls `session/fork` with the cut as `_meta.jetbrains.air.fork.messageId`, and
resumes the child with `--conversation`. It stages the child id in the turn
directory and reuses it on Retry. A refused fork or a child equal to its source
fails the launch before the provider starts.

A child session must differ from its source. Failure before naming it preserves
the source binding and cut for Retry, including encrypted-content refusal; refusal
recovery never adopts the source as the child's session. After naming the child,
normal child-session refusal handling applies.

App-server usage is the change in a thread's `tokenUsage.total` between its
pre-turn resume snapshot (zero when fresh) and active turn's final snapshot.
Snapshots replace totals, never sum them; other threads/turns contribute nothing.
A failed turn retains observed usage. Reports use `codex.app-server.turn.v2`;
older observations are not rewritten. `last` counts one model response only.

Both Codex runtimes support native subagents. App-server clears ambient custom
roles/instructions but retains delegation and parent permissions. Child notices
cannot answer or end the parent turn. Usage covers the parent only; RCP does not
read private transcripts to reconstruct descendant totals. Contracts require
native subagents to finish before the reply; RCP shows the subagents the parent
stream reports ([live status](#live-agent-status)) but never waits for them. Only helper/scheduler jobs outlive turns; RCP workers have their
own lifecycle. Claude launches set `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`,
keeping subagents foreground while allowing parallel Agent calls.

Codex exec `error` events are retry traces. `turn.failed` or nonzero exit fails
the turn; without `turn.failed`, the last retry error explains a nonzero exit.
The live decoder, remote fence and replay share this rule. A journal without a
terminal event cannot finalize or claim deliverable snapshots.

A provider event over the per-event ceiling is omitted with a notice when the
provider closes its input after the prompt, since that provider still exits on
its own. One that keeps its input open (app-server, Claude stream-json) fails
the pass instead, in both the live decoder and the remote fence: neither can
read what it skipped, and a lost setup reply or turn end would leave it waiting
forever. App-server setup before prompt delivery has a deadline
(`PROVIDER_SETUP_TIMEOUT_SECONDS`); missing it is a pre-prompt failure, so the
exec fallback still applies.

Containment differs by transport: exec disables user config and execpolicy
rules with `--ignore-user-config` and `--ignore-rules`. App-server supports
neither flag; RCP overrides capability-bearing keys but cannot disable `.rules`.

Native provider memory is off for every launch, so staged context is the only
carried context. Codex runs with `--disable memories`; its store is shared by
every run on the account, across projects and members. Claude launches set
`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`.

[Live steering](#live-human-steering) follows the actual runtime. App-server
uses `turn/steer` with `expectedTurnId`. Claude stream-json retains stdin and
uses `--replay-user-messages`; Claude decides whether a message joins the running
turn or becomes its next turn. Exec, including a pre-prompt fallback, cannot
receive input. The backend publishes each runtime's action label and refusal
reason.

### Compact first

A chat turn whose request sets `compact_first` compacts its resumed native
session before the message. Codex app-server sends `thread/compact/start`, which
runs as its own provider turn, and starts the message's turn when that turn
completes. Claude stream-json and Antigravity write `/compact` as the first
stream-json input and write the message when its result arrives; Claude's
result names the input and says `local_command: "compact"`. Antigravity marks
every compaction, automatic or `/compact`, with a completed `checkpoint` step,
read as a compaction whose before count is that step's input; during compact-first
it is the manual one. agy loads its slash commands after it starts reading
input, and even after its `init` event, so a `/compact` written at launch can
reach the model as plain text: the model answers that it compacted, and no
checkpoint comes (measured on agy 1.6.7, with and without accept-edits). RCP then
writes `/compact` once more to the same process, which is ready by the time it has
answered. A second result with no checkpoint fails the turn as a failed
compaction, and the turn fence ends there too. The compaction input starts the
turn, so the launch never falls back to another runtime. A runtime that cannot
compact (Codex exec, OpenCode) fails the turn instead. A failed compaction ends
the turn with `Compaction failed: … Your message was not sent.` and the message
is never written. Only a turn's first attempt compacts; Retry and Resume never
compact again. Each remote turn fence records `compact_first` in its outcome so
replay reads the compaction's results as compaction steps, not as the answer. A task
response's `can_compact_first` says whether the runtime that holds its session
can do this.

## Cooperative project write containment

Project write scope protects cooperative users from accidental writes. It is
not same-account isolation, read secrecy, a general sandbox, network confinement
or resource supervision; see [design boundaries](../design.md#cross-cutting-invariants).

Selected-secret hiding is a separate read policy. After launch-host key
confirmation, RCP resolves one immutable `HiddenReadScope` before provider or
browser preparation. Prompts render its exact paths and effective status for
Discuss, Work, Experiment, orchestration, correction, consolidation
and Paper.

Code defaults cover RCP databases/backups/checkpoints,
mailbox checkpoints, service keys, private sockets and
selected WebKit storage. They also cover `<data dir>/paper-git`, which holds each
linked paper's deploy key and bare repository
([GitHub sync](paper-artifacts-and-result-views.md#github-sync)). It is hidden
whole from every launch, and no grant makes it writable, because RCP's data
directory is never a write root. Where a provider cannot hide reads, the
launch's `unhidden` status covers it. The key writes to one paper repository
and nothing else. Provider sign-ins, the machine's own and every added login
home, stay readable, so an agent's shell can run any signed-in provider CLI on
the member's behalf.

Private SSH identities and deploy keys are hidden only after the right agent
lists their decoded public-key SHA256 fingerprint and a bounded signing check
succeeds. Missing/stale public keys or failed confirmation
leave keys readable with a Settings/doctor reason. Public keys, SSH config and
known hosts stay readable; parents containing exempt keys cannot be masked.

Machine Settings accepts at most 64 absolute hidden folders. Host validation
canonicalizes and rejects overlap with checkouts, stages, tools, binaries,
command sockets and readable keys. Launch drops an invalid or duplicate saved
folder, and a newly conflicting one with `hidden_folder_conflict`, preserving
code defaults. Any member may edit these machine settings; they are not project
manifest policy. Tool environments keep every variable, including the
`CLAUDE_CODE_OAUTH_TOKEN` sign-in RCP exports; a lab's own tokens, cloud, and
package-index variables reach tool calls. Provider authentication stays outside the wrapper. Direct-tool credentials such as
`~/.config/gh`, `~/.netrc` and `~/.aws` are not default denies; Keychain stays open.

Deploy keys use `~/.rcp/ssh-agent/agent.sock`; user identities use the account's
`SSH_AUTH_SOCK`. The generic helper starts remote agents via systemd or launchd
when needed. A staged stdlib helper loads remote deploy keys and confirms both
agent types each launch. Provisioning/restore loads new local keys into a running
agent immediately. Git retains private-key transport and adds the stable agent
when available.

**Why:** This policy targets credential exfiltration prompted by generic untrusted
web content while retaining network, Git, SSH, schedulers, GPUs and browsers.
Research data, deliberate escapes through other process owners and targeted
RCP-content attacks are outside it. Filtering variables by name broke lab,
cloud, package-index and compute setups, so tool environments keep them.
Keychain and directly read tool credentials remain compatibility gaps.
Hiding never refuses or breaks a run. A policy that cannot be resolved,
including an execution host or account mismatch, runs the launch unhidden.
Settings/doctor show the reason, prompts state the effective scope, and no
per-turn badge or trace is added.

RCP derives `ProjectWriteScope` from manifests, catalog, repository pointers,
lineage and the admitted write set, never from client/provider requests. The
admitted aliases must lie inside the graph's truth scope at launch, so a
repository a human unticked after admission is no longer a write root; every
other project repository stays readable context only. It binds project,
execution machine id, capability, exact stage/workspace, admitted aliases and
canonical roots, protected paths and a stable fingerprint. Prompts render it.

Construction requires a complete valid manifest inventory for every registered
project. Local manifests come from the opened workspace or registration; remote
ones use validated canonical mirrors, without a new catalog-wide connectivity
probe. Relative paths resolve against registered project roots. Snapshot locks
prevent reading provisional publication/rollback state. Missing inventory fails
closed. A registered repository missing on the execution machine is skipped;
only the run's own repositories must exist.

The workspace must be inside its exact stage. Roots must belong to the same
project, repository alias and machine id, exist and be writable there.
Deduplication never replaces roots with a common parent. Machine identity comes
from the manifest's card id; a repository pointer's route describes how the
agent reaches it, not ownership. Its machine id and canonical path must match on
the execution machine.

A repository root cannot be `/`, the account home, a temp root or, locally, overlap
RCP's data directory; such a launch is refused. Canonical `.research` inside a root
stays write-protected. An admitted root overlapping
another project's or an unadmitted repository stays readable but is not a write
root, and the launch proceeds. Provider auth/session/cache exceptions are runtime
storage, not general project write roots.

### Watcher commands

Watcher check commands run as written in a fresh `bash -lic`
as the execution account, locally or over SSH. They are outside provider sandbox
and turn write scope, bounded only by timeout and process-group termination.
A member's Cancel and project deletion run a saved agent-authored `cancel_command` with the same account reach.

**Why:** Watchers outlive provider turns and need the observed job's login
environment, scheduler, network and sockets. A provider sandbox cannot supply
that contract. This cooperative boundary permits side effects beyond the turn's
roots and lifetime; hostile-agent containment would require a different owner.

### Project memory roots

The launch owner adds the shared memory directory as a code-defined writable
root for project Work and Discuss, Experiment, Auto-research roots and workers,
and consolidation. It is distinct from repository and machine-grant roots.
Both local and remote memory bases are inside `rcp_owned_paths`, so a machine
grant cannot admit them. The provider receives the same resolved root that the
prompt names. Discuss gains no repository-write or graph authority.
Branch merge and artifact edit have no memory root.
A member's Space thread and backend-run private project threads also get that
member's private memory folder as a memory root. The prompt labels it apart from
project memory. Members are one lab, so hidden-read hides no member's folder.
The [memory owner](graph-consolidation-and-lessons.md#memory) defines layout,
index bounds, migration, and the add-only prompt rule for autonomous runs.

### Paper write root

A Paper chat's Work turn carries `ProjectWriteScope.paper_root`, the project's
[Paper folder](paper-artifacts-and-result-views.md#the-folder-is-the-paper). No
other launch carries it. It is handled like a memory root: added to the writable
roots, part of the scope fingerprint when set, and carved out of the RCP-owned
deny list the same way for each provider. Both local and remote Paper folders
are inside `rcp_owned_paths`, so a machine grant cannot admit them. When a grant
covers the folder's owner, every other launch also protects the folder on its
own, so a provider that drops the owner's deny to carve out a memory root still
denies the Paper. Every other launch reads the folder, and its prompt names it
as the Paper, read-only.

### Machine writable paths

Repository-writing scopes receive machine-card `granted_roots`, plus `/tmp` and
the local temporary directory. Scratch-only/read-only launches receive no
machine-card grants.
Humans choose paths; code fixes eligible capabilities. Every launch reads the card afresh, so
a path added mid-episode applies from the next launch. The write-boundary prompt
tells a blocked agent to ask for the exact path there, rather than copy files out
of a read-only folder.

Only RCP storage constrains grants: data and installed-server folders, credentials,
checkpoints/restores, `/etc/rcp`, `/run/rcp`, account `~/.rcp`, remote
`~/.local/share/rcp`, registered `.research`, launch inputs and legacy stages.
`rcp_owned_paths` and scope construction compare filesystem identity on the host.
Save and picker refuse roots equal to or inside protected storage. A launch drops
a grant that is missing, unwritable, or inside protected storage rather than
refusing. Storage inside a kept grant remains read-only via
`granted_protected_paths`, except the launch's own workspace/jobs.

systemd uses `ReadWritePaths`/`ReadOnlyPaths`. Claude denies override allows, so a protected parent of its
own stage is left undenied. A grant covering it can expose sibling stages to file
writes; Claude's shell is already unbounded.

**Why:** Configuring roots is distinct from granting a capability. Home, SSH and
other repository paths may be explicitly granted; only RCP storage is reserved.
The Claude exception preserves usable stages without a second file-edit hook.
A separate systemd write sandbox around Claude would alter command ancestry,
Stop and recovery while still allowing escapes through compute owners; it is
not the chosen write boundary.

RCP files live under private `~/.rcp`. Long-home socket paths may use a protected
`/tmp/rcp-<id>` directory; saved legacy `/tmp/rcp-run.*` stages remain protected
and resumable. Creation uses mode 700; existing owned directories lose group/other
write access, and directories owned by another account are refused.

## Provider enforcement

Selected-secret policy is rendered from `HiddenReadScope` on every capability:
Claude receives the staged shell prefix plus native read-path denies; Codex
receives only the environment deny list, so every Codex launch reports
`unhidden` with `provider_native_tools_uncovered`; OpenCode receives the shell wrapper and native
`read` denies only; its grep and glob rules match search patterns rather than
paths, so every OpenCode launch reports `unhidden` with
`provider_native_tools_uncovered`. An uncovered native tool makes the launch
visibly unhidden. macOS shell calls use a selected
path Seatbelt deny policy; Linux uses `bwrap` without a network namespace.
On Linux the wrapper empties the parent of a glob whose wildcard is in its last
path component and binds its other existing entries back, so a match created
after a shell or browser daemon starts, such as a WAL file or a backup, stays
hidden. A wildcard above the last component is expanded instead; a later match
is hidden from the next command or browser daemon admission on. In a Codex run
only the browser daemon uses the wrapper. A hidden literal that does not exist yet is hidden the same
way under its existing parent. A shell command never empties the account home or a folder
above that parent, so deeper misses are rechecked at the next command; the
persistent browser daemon also masks at the home, so a credential folder created
mid-session never appears to it. One window is accepted: a credential whose
folder is missing directly under the home, created while a single shell command
runs, is readable by that command only, and the launch still reports `enforced`.
Masking it would write a stand-in into the home, and flagging it would mark every
launch unhidden on an account that uses only some providers. A changed mask set restarts the daemon at its
next admission. The wrapper and its policy live in `~/.rcp/hidden-read/<fingerprint>`
on the execution host, outside every write root and inside the hidden set.
Each launch records its fingerprint on its task row. A folder older than the
stage retention is swept unless a queued, running, pausing or paused task names
it: locally with each provider session sweep pass, and on a remote host with
its stage sweep. Install touches the folder before checking it, so a sweep does
not age it out mid-install.
Install tightens a loose mode on the wrapper folders instead of refusing.
When the hiding wrapper is unavailable at command time, the shell runs the
command unwrapped, without a per-command trace.

A durable chat or episode worktree binding replaces exactly one registered alias's
root with its validated worktree root on the same execution machine.
Catalog ownership and overlap checks validate the registered checkout and
the planned sibling before creation, and the replacement before launch. The
binding also pins Git's canonical common metadata directory: it is admitted as
an exact metadata write root so Git can update the branch and index without
admitting shared checkout files. The scope prompt renders this same root. The shared checkout is excluded from ordinary Work scope;
Discuss receives the same worktree pointer as read context only. A
human-selected local integration turn alone admits both exact roots. Its target
is backend-resolved and persisted, never taken from a client-supplied path.

Episode Work and orchestrate use the owner's binding. They never receive the
shared checkout as a repository write root. Each launch omits any machine or
default temporary grant overlapping that checkout.
Repository context renders the same bound worktree used by enforcement.

### Codex

Every Codex launch, exec and app-server alike, runs with
`sandbox_mode="danger-full-access"` and `approval_policy="never"`. App-server
threads and turns also request the `dangerFullAccess` sandbox, and a thread
that reports any other sandbox stops before the prompt. Write roots are not
enforced for Codex. Fresh launches set the exact working directory; native
resume uses the process working directory. Public web search remains enabled.
RCP still collects graph changes only from the stage, and Discuss stays
read-only by its prompt and because RCP collects no Patch from it.

**Why:** Codex's Linux sandbox runs every shell command through `bwrap`, which
made every command fail on an account where it could not start, and its
permission profiles left stand-in files that broke later sandboxes. As with
[Claude](#claude), Work on this provider is meant to run real compute, and a
containment that forbids that is not usable containment.

### Browser grants

Browser is a per-chat human grant, on until a member turns it off, resolved
immutably at admission
and passed through launch construction. Work, orchestration and Discuss
may use it; recorded replay may not. Prompts
name the already-open session and invocation directory, starting with `goto`.
`open`, `close`, `close-all` and `kill-all` end that session for the turn;
`delete-data` also removes logins. Continuations send explicit off/unavailable.

The CLI tool directory prefixes PATH; SSH uses the host's PATH after login-shell
initialization, never the controller's. Codex's `shell_environment_policy`
inherits the whole environment, sets nothing, and excludes only the
hidden-read environment deny list, which is empty.
Owners release grants even on prompt failures. Detached remote work retains its
lease until settlement proves the provider stopped; restart restores routing and
adopts pending leases. Settlement records browser status before deferred cleanup,
without acquiring again. [Host runtime](#host-browser-runtime) owns lease cleanup.

**Why:** A headless Playwright CLI daemon preserves tabs, pages and logins between
turns on the execution host, including access to its local services. It avoids
another MCP channel and repeated tool descriptions. Every CLI feature, including
`run-code`, remains available by human consent.

The daemon runs outside provider write containment. It can write anywhere and
reach any address its account can; team agents can address each other's sessions.
The grant accepts those gaps without changing graph authority. Selected-secret
hiding has the platform limits below. RCP installs the CLI per host; Node 20+
and Linux browser libraries are prerequisites. Launches offer no MCP server or
MCP configuration UI.

### Claude

Work and orchestrate use Claude's supported unattended `dontAsk` mode with an
RCP-authored strict settings allow-list for the exact workspace and admitted
repository roots. They never use `bypassPermissions`. They load only user
settings (`--setting-sources user`), so the account's own skills and plugins
load as in Discuss. A user allow rule cannot widen RCP's allow-list, a user deny
rule can narrow it, and `disableAllHooks` keeps hooks off. Every Claude launch
passes strict empty MCP configuration. Discuss with a broker gate adds
only `Bash(python3 -I -S <staged-client-path>:*)` for that gate's exact staged client.
Its Edit denies protect the client directory itself and all descendants, including
when an additional read directory or a legacy workspace contains it. The literal
client directory is escaped for gitignore matching; intentional hidden-read globs
keep their glob semantics. These denies merge with the launch's hidden-read
settings. A browser grant separately adds
`Bash(playwright-cli:*)` and the artifact preview command. Public WebSearch and WebFetch remain available under
the provider contract. Discuss receives its read context as
`Read`, `Glob`, and `Grep` allow rules per directory, never `--add-dir`: under
`acceptEdits` an added directory is also editable, which would hand Discuss
write access to project files. The code-defined shared memory folder is separately
admitted through `--add-dir` for historical Discuss chat turns.

Every Claude launch names its tools with `--tools`, from one code-defined set
per capability. Work, orchestrate and Discuss get the file tools,
`Bash`, `Task`, `Skill`, `ToolSearch`, `WebFetch` and `WebSearch`. Session
summaries get
none. `--tools` decides which tools exist; the permission rules above decide
which run unprompted. The local process also drops a hosting Claude Code
session's identity and channel variables, named in `ClaudeAuthentication`.
**Why:** RCP runs Claude headless. The default set includes tools that schedule
work outside the turn, message other local sessions, switch worktrees, or
publish to outside services. A desktop session's environment would add its own
system prompt and Artifact tools to a turn started from inside it.

**Why:** Claude's OS sandbox is off because its Linux backend always unshares the network
namespace and remounts a minimal `/dev`, and no setting relaxes either, so a
sandboxed Work turn cannot reach a scheduler, a GPU device, its own command
broker, or any non-HTTP service on its execution host. Turning it off is a
deliberate capability choice: Work on this provider is meant to run real
compute, and a containment that forbids that is not usable containment.

Write roots are therefore enforced by Claude's file permission rules. `Edit(path)`
is the only rule kind Claude matches for file writes, and it covers every
file-editing tool; a `Write(path)` rule is accepted and then ignored, so RCP
emits only the `Edit` form. These rules govern file-editing tools, subject to the
[grant exception](#machine-writable-paths), and do not bound `Bash`. A Work turn's shell can therefore write outside its admitted roots
on its execution machine. That is an accepted accidental-write gap for this
provider, not a claim of containment. Nothing here widens graph authority, which stays with `patch.json`.
Every human chat turn is Work, so a message that only asks a question has this
shell reach too. That is accepted: the same member's next Work turn has it, and
the graph still changes only through the stage and Proposals.

### Session summaries

The internal `session_summary` capability forks or resumes a native session for one
summary answer. It accepts no write roots, command gate, browser grant, or graph
output collection. Codex runs unsandboxed and disables shell, subagents, and web
search. Claude disables tools,
hooks, external settings sources, and MCP servers. OpenCode and Antigravity
refuse this capability. An `unhidden` policy does not stop a summary. The [private-thread switch](conversations-episodes-and-watchers.md#private-agent-threads)
owner records the tail fallback when the old provider cannot summarize safely,
including when the captured login belongs to someone other than the member
requesting the switch.

### OpenCode

Every OpenCode launch carries its rules in `OPENCODE_CONFIG_CONTENT`, which
OpenCode merges last, and sets `OPENCODE_DISABLE_PROJECT_CONFIG`. The rules
belong to an RCP agent that the launch selects with `--agent`. OpenCode applies
agent rules after top-level ones, so neither the user's global rules nor their
own agents can widen them. The agent is named after a digest of its rules, so no
user agent can share the name and be merged in. Every launch also passes
`--pure`, because a plugin's config hook could rewrite the rules.

The rules deny every tool first, then allow only OpenCode's built-in read-only
tools, then add each capability's edit and shell rules. So OpenCode subagents
(`task`) are unavailable, since every subagent, built-in ones included, runs
under its own rules. So are MCP and custom tools from the member's global
config. Every launch also turns off formatters and language servers, which run
their own commands on edited files outside any tool rule.

Work edit rules allow everything, then deny protected paths, then allow again
each root inside a protected path, such as a stage inside RCP storage; OpenCode
applies the last rule that matches. Other capabilities deny every edit, then
allow their workspace and write folders.
Every capability may read outside its folders. OpenCode
matches them against paths relative to its project root, which is the enclosing
Git work tree, or `/` outside one. RCP writes them for `/`. A launch that carries
path rules therefore refuses to start inside a Git work tree, rather than let
the rules name the wrong paths. Task stages are outside Git.
Discuss may edit only its workspace and its own
write folders. Discuss denies general shell commands, allowing only
`python3 -I -S <staged-client-path> *` when its broker gate names that client.
Discuss also allows `playwright-cli *` and the artifact preview command when the
human granted the browser. Final edit denies protect the
client directory itself and all descendants in split and legacy stages.
Without a broker gate, including artifact edits, there is no client allowance.
Command selection and launch configuration derive the same rules, including on resumed sessions.

Every staged command client, including Work's, and its broker wrapper use Python
`-I -S`: no script-directory or `PYTHONPATH` imports, user-site imports, or site
initialization.
The prompt and exact-client shell grants derive from that same executable argv.

Work keeps the shell. Like Claude's rules, these bound every file-editing tool
and do not bound the shell, so the same accepted accidental-write gap applies.
A rule that would ask is rejected, because `opencode run` cannot ask.

OpenCode prints no event when a turn ends, and a step that stops can be followed
by another. The launch wrapper therefore prints one `rcp.provider_exit` line
after the process exits; that line ends the turn locally and in the remote
fence. Every text part is part of the reply.

### Antigravity

RCP runs the Antigravity CLI (`agy`, floor 1.5.8 on every capability) with
stream-JSON input and output and stdin left open, so a follow-up is a queued
user line. agy answers each user line with one `result`, and results carry no
input ids, so the local turn and the remote fence count results against inputs
in order. A follow-up counts as delivered once written. The first non-`SUCCESS`
result, or any result with `denied_actions`, ends the turn.

Each launch passes `--settings` with `agentMode: ""`, `request-review`,
`allowNonWorkspaceAccess` on for Work and orchestrate (so a path outside the
workspace is not a turn-ending error) and off otherwise, the terminal sandbox off, queued messages,
and all three permission lists, because `--settings` replaces each list it
names. So the member's saved `auto` mode and their own allow and deny rules
never reach an RCP launch. Every capability but session summaries runs with
`--mode accept-edits`; a turn launch never passes `-p`, `--sandbox`,
`--mode auto`, `--mode plan`, `--effort` or the skip-permissions flag. Only the usage
and skill probes use `-p`.

Work, orchestrate and the paper coach run agy's own tool set with `command(*)`
and no `--agent`, because agy bills a custom-agent request at a higher rate.
That set includes agy's scheduler and background tools; the shared watcher
prompt tells every agent that a watcher is its only way to be woken later.
Discuss and the artifact edit get file and web tools and no shell tools, as a
staged agent, `<cwd>/.agents/agents/rcp-<digest>.md`, named by a digest of its
tools and policy and selected with `--agent`. agy ends a headless turn when it meets an action no rule
allows; RCP shows that as an error naming the refused action. An explicit deny
instead fails the tool and the turn goes on.

Work's writable roots outside the stage are `write_file` allows, and admitted
roots are also `--add-dir`; read context is never `--add-dir`, which would make
it editable. Denies, matched against resolved paths: protected write paths, the
staged `.agents` folder, the client folder, each literal hidden read path, the
`provider-homes` folders whole, and the system temp folders, which agy's file
tools otherwise write on Linux under every preset. A launch whose stage or
writable root is inside a temp folder omits that deny and reports the gap. agy
rules cannot express wildcards, and agy's shell ignores RCP's hidden-read
wrapper, so every agy launch reports `unhidden` through the profile's
`hidden_read_gaps`. The Work shell is unbounded, as Claude's and OpenCode's.

Hooks in the global config, plugins, the stage and every `--add-dir` root run
outside every rule, and agy has no switch to turn them off. The member's
plugins and skills load too. This gap is accepted beside the unbounded Work
shell; the `.agents` deny keeps an agent from planting a stage hook.

Every agy process RCP starts runs through one host wrapper, shipped from
`providers/agy/remote.py`: it puts failing `open`, `xdg-open` and
`sensible-browser` shims first on `PATH` and in `BROWSER`, then execs agy. For
turns and the startup probe it also writes any staged agent and adds the host's
temp, `provider-homes` and shim-folder denies. A signed-out agy never opens
a browser on any desktop.

An agy conversation keeps the tools it started with when resumed under another
agent, so artifact edits on agy (`resume_keeps_tools`) always start a recorded
fresh session instead of resuming the master. agy history is
SQLite, so RCP indexes no agy sessions. agy declares no session summary
support, so a switch away from agy seeds the new agent with the transcript tail
without launching agy. agy's auto-compact is the
`AGY_CLI_AUTO_COMPACT_OVERRIDE` variable on the turn's process, a token count of
30000 or more: 5000 fails every turn with `maxMessageTokens must be positive`, while
30000 runs (agy 1.5.18). agy has no shell-timeout lever; `NotificationTimeoutSeconds`
only wakes the agent and never ends a command, so the machine card shows no
timeout field for it. Usage is read from each
completed `agent_response` or compaction `checkpoint` step, never from
`result.usage`, which is cumulative over the whole conversation. Only an
`agent_response` step sets the context reading.

### Version failure

Provider profiles own the minimum supported CLI contract. If the installed
supported version cannot enforce exact unattended roots, the launch fails with
a provider-compatibility diagnostic. A selected Codex app-server version or
startup that fails before prompt delivery may use the explicit exec fallback;
exec launches the same capability. RCP never treats prompt wording as
containment.

### Adding a provider

A provider is one package registered as the `rcp.providers` docstring
describes. The shared defaults were written for Codex and Claude, so a new
profile decides each of these explicitly rather than inheriting them:

1. Session files: a session format and roots, or none, which leaves RCP not
   indexing its history.
2. Turn end: the event its fence reads, or a wrapper line when the CLI prints
   none. Both the local decoder and the remote fence must end on it.
3. Login: an `auth.py` when RCP manages sign-in. Without one, the Sign-ins
   fold shows a note with the CLI's own login command.
4. Models: probed efforts may be empty, and every stored reasoning field must
   accept that.
5. Version floor: the CLI version whose containment was probed, applied to every
   capability that relies on it. Only a reported version below the floor is
   refused; a missing or unparseable version launches, because a failed
   version probe must not stop a run.

Containment is proved against the real CLI at that floor: config precedence,
path bases, and anything that can rewrite the rules, such as plugins. Tests that
cover every provider iterate `PROVIDER_IDS`; only tests of one provider's
protocol name it. Before merge, drive the served app through chat,
Sign-ins, and the model picker, locally and on an SSH execution machine.

## Continuation binding

Launch receipts record project, execution machine id, capability, canonical
write roots, fingerprint, enforcement mode and fresh/resumed state. Their
canonical-state boundary is `file_tools_only` where file tools are bounded and
the Work shell is not (Claude, OpenCode, Antigravity), and `none` where nothing is (Codex). A resumed
launch checks that its stage still belongs to the same project and machine id, then
records the scope it built; the provider receives exactly that scope.

**Why:** No turn's scope is compared with an earlier turn's. Enforcement happens
at each launch, the human chooses the repositories, and containment here is
cooperative rather than hostile-agent proof. The old comparison protected no one
and refused ordinary follow-ups whenever an input changed, such as a path, a
worktree, or a turn-only deny.

The same resolver covers Work, orchestration, children, wakes and corrections.
Runtime fallback preserves every binding and the native session. Recovery keeps
the original assignment and completed progress. Current inputs, schema,
validator, output and command metadata travel inline; they do not authorize
repeating external effects. After Work-like correction, RCP revalidates the
candidate against current state even if its bytes are unchanged.

## Provider session retention

RCP deletes a provider session it started once nothing has used it for
`PROVIDER_SESSION_RETENTION_DAYS`. Age is the newest `graph_runs.updated_at` among
rows naming the session, by `native_session_id` or by a fork turn's
`fork_session_id`. A session is held while any of these names it: a queued,
running, pausing or paused row; a branched chat that has not launched its first
turn (the source turn's session); a pending question's origin, or an answered
chat question's until its follow-up is admitted or its answer received; a
`writing_sessions` row; a pending or outdated Paper change group's Coach task; an open episode
through its rows, `experiment_episode_state` or `episode_wrapups`; a wrapup
still pending or running; or an active or degraded watcher, through its origin turn.

Only ids recorded in `graph_runs` are candidates, and admission never takes a
client-supplied session, so sessions people start in their own terminals are never
touched. The sweep never lists a provider store. It checks each id's shape
and deletes it by exact id:

- Codex: `codex delete --force <uuid>` in each home holding the rollout: the account's
  own, and the turn's added login home when it still exists and keeps its own copy. Codex refuses to delete a session while a fork of it
  exists; the fork does not need its source, so the source waits until its forks
  are swept.
- OpenCode: `opencode session delete <id>`, only when `opencode --version` reports
  major version 1, the store the use check below reads; any other version fails.
- Claude has no delete command and prunes only interactive sessions, so RCP removes
  `<config>/projects/<key>/<id>.jsonl` and the `<id>/` folder beside it, where
  `<config>` is `CLAUDE_CONFIG_DIR` or `~/.claude` and `<key>` is the project key of
  the chat's stage workspace as the host resolves it. A transcript already gone is
  logged as absent. Claude sessions outside node and project chats have no
  recorded workspace and are kept.
- Antigravity has no delete command; its sessions are kept.

The provider stores are the account's own, so the machine checks for use outside
RCP first. A Codex rollout or Claude transcript modified within the window, or an
OpenCode session whose `opencode db` row was updated within it or has any child
session (RCP denies `task`, so it never creates one), is kept: its mark is dropped and a later pass may mark it again.

A provider answer that the id does not exist counts as deleted. Any other failure
keeps the mark with its `last_error`, and a later pass retries it. After
`PROVIDER_SESSION_SWEEP_MAX_ATTEMPTS` failures, or once its machine card is
removed, the mark is abandoned and logged; the session stays swept.

`runs/provider_session_sweep.py` runs one pass at startup after recovery and then
every `PROVIDER_SESSION_SWEEP_INTERVAL_SECONDS`. Only the canonical data directory
sweeps, the desktop's platform default or the team server layout's, because a
copied data directory still reaches the live backend's hosts; any other logs once
that the sweep is off. Per execution machine a pass retries up to
`PROVIDER_SESSION_SWEEP_RETRY_BATCH` marked sessions and marks up to
`PROVIDER_SESSION_SWEEP_BATCH` new ones, so failures cannot starve new sweeping.
It deletes them with the machine's recorded provider binary, else the discovered
one, in chunks of `PROVIDER_SESSION_SWEEP_CHUNK`. The backend's own machine deletes
in-process; another machine takes one SSH call per chunk to
`transport/provider_session_delete.py` in the account's login shell, so its
`CODEX_HOME` and `CLAUDE_CONFIG_DIR` apply, and RCP reads the result from the last
output line. The update gate is held only around the store writes, and a stop
request ends the pass between chunks. An unreachable host fails its chunk. Each
pass logs one line per machine with deleted and absent counts per provider,
failures and kept sessions.

Marks live in the backend-local `provider_session_sweeps` table. One `BEGIN
IMMEDIATE` transaction rechecks the rule and inserts the marks before any deletion.
A marked session is dropped like a stale one: the chat's next turn, Retry, a
question answer and an orchestrator seed start fresh instead of resuming it, and
branching from that chat is refused as `chat_session_expired`. A turn that resumed
the session just before its mark fails as a classified stale session, and its Retry
starts fresh. The probed missing-session texts ("no thread with id", "no rollout
found for thread id", "No conversation found with session ID", OpenCode's "Session
not found: ses_…") classify as `stale_session`, so a session a provider removed costs one
failed turn.

Both tables are in backups but never travel with a project. A restored database may
predate the hosts, so restore records its time in `provider_session_sweep_state`
and the sweep then ages only sessions whose newest row is newer than the restore.

## Continuation prompts

A launch without a native session sends the owner's full contract and records
its exact bytes as the session master. Handoff, provider switch, clean Retry,
progress handoff and fresh watcher notification are session starts.

Codex first resumes or forks the requested transcript on the selected usable
sign-in. An explicit `invalid_encrypted_content` refusal records `login_switch`
and schedules one automatic Retry through the existing fresh-session path.
The owner rebuilds its full contract and master. The start context adds the old
rollout's canonical path on the execution host, under the machine Codex home's
`sessions` or `archived_sessions` store. It treats that transcript as history,
not current instructions. This applies to both Codex runtimes and local or SSH
placement. No transcript is copied into a credential home or stripped of items.

The failed turn records the refusal, source session, transcript path and retry.
The fresh turn records its history pointer. A failed fresh attempt does not
trigger another automatic transcript-refusal retry. Missing or ambiguous
transcripts produce a visible lookup failure. Patch-only repair retains its authority guard.
Origin-bound artifact edits use their existing fresh file-only edit path and keep
the artifact and graph target. Reports retain their report-attempt budget,
hidden allocation and stage. Queued or sign-in-blocked fresh calls retain ordinary
recovery. Consolidation uses its existing correction loop,
reopening the full contract on the same operation and graph target. A fresh
report or consolidation retry cannot rearm the transcript fallback.
Episode workers keep their exact-session automatic recovery guard. Their failed
card offers Retry; a human Retry starts fresh with the history pointer, the same
graph target and allocation, and no additional episode invocation debit.
Orchestrator recovery also retains its allocation.

A continuation sends its reason, new human input/skills/trigger/diagnostics,
current restrictions, and stable values that differ from the master. Paths,
command clients, write roots, repositories, skills and execution facts use this
delta. Current values override the master; omitted values retain it. Graph head
uses the owner's seen head instead. Attachments are plain listings. A watcher
maintenance correction stages its resource's current rules as a content-addressed
file and names it, since the session master may predate the resource.

One final pointer identifies the original contract and asks for a read only
after compaction or lost understanding. RCP restores the exact master bytes to
the stage before each pointer, selected by native session id even for owners
with per-turn stages. A missing stage fails closed. Only a succeeded operation's
master counts; absent records or changed master keys bootstrap a replacement.
The key includes shared master version, graph-rules digest, owner policy version
and ontology-extension mode. A Work turn in a session whose committed values lack
Work's launch values, as after Discuss, replaces its master with the Work master
rather than carrying the launch instructions inline. A branch-merge rebase sends only its reason and
changed values; its master holds no graph rules.

**Why:** A stable pointer recovers compacted context without repeating a full
contract each wake. Durable bytes prevent dangling pointers; successful delivery
prevents pointing to instructions a failed launch may never have sent. Current
authority stays inline so a master cannot restore expired commands or permissions.

Discuss, Work and Experiment share the artifact contract rendered from the media
model and enforced caps, including live-data fields. Empty output is normal;
a commented writable file is edited in place. Ongoing record notes and requested
revisions keep their original tracked path; a new copy is for a distinct
deliverable or an explicit human request. A viewable file delivered or materially
revised as the answer uses inline embed syntax at that path. Supporting files
remain optional, and prose answers stay prose. The `live-pages` package supplies
examples; only episodes offer episode needs. A written report must use the
[reader skeleton](paper-artifacts-and-result-views.md#report-reader). Existing sessions keep their master
until its version key changes.

A report is a separate prompt node: it points to its staged report contract,
revokes operational instructions inline, and carries no master pointer. The
next operational launch explicitly reopens its master until an operational
attempt succeeds. Each owner builds its parts;
`agents/continuation_prompt.py` composes them and `runs/session_master.py` owns
the durable record.

## Graph history queries

Every graph-reading run except episode reports and origin-bound artifact edits
can ask RCP how the graph changed, through two read-only command verbs:
`graph_diff <head A> <head B> [ids]` (or `--branch-changes <branch>`) and
`graph_log <id> [--at <head>]`. Heads use the target-qualified grammar in
[Graph, history, and transitions](graph-history-and-transitions.md#history-reads).
That covers Discuss, Work, Experiment loops, the Auto-research orchestrator and
its children, branch merge, and nightly
consolidation. A run may read main and every branch of its
project, except that a run on a fork reads only its
[ancestry](auto-research-and-branch-merge.md#forks). The runs that
[group read scope](#group-read-scope) names also read every project in their
group; writes stay pinned to the run's one target.

Each change in an answer gives the entity id, type, title, change kind, and
every changed field's before and after value, never unchanged fields. Each step
gives its head, producer, task id, episode id, and authored summary; inherited
main steps on a branch log are marked inherited. A log lists its steps newest
first, like `git log`. Answers are bounded by count
and encoded size in `limits.py` and continue through a cursor pinned to the
resolved heads, so a moving `@head` never shifts between pages. A long value
continues on the next page rather than being cut. Neither verb is a mutating
verb, writes a file, or contributes graph authority (invariant 4b).

Each owner resolves one read scope at launch: project, readable targets, and the
allowed verb set. The command handler checks every request and cursor against
that same object, and the prompt renders it. Discuss gains these read verbs
alongside its human-question channel; a report or artifact
edit keeps its command revocation. One prompt helper renders the query section
from the launch's read scope; a session master or shared prompt finalizer that
receives a scope appends it, so an owner passes its scope rather than writing
the section itself.

**Seen head.** RCP records, per conversation or episode lineage, provider
session, and graph target, the head of the last graph snapshot a turn received.
A turn's own Apply advances it only when no other accepted step landed between
the snapshot and that Apply, so a teammate's mid-turn edit is never hidden. It
is written when the turn commits, never at prompt construction, on a failed
attempt, or because the agent queried a later head. A continuation whose staged
head differs lists `current.graph_changed_since: <seen head>`; an unknown seen
head lists nothing and is not "unchanged". The master states once how to query
that range. A consolidation run gets its covered head, which stays separate from any seen
head.

### Group read scope

When a run's project belongs to a [project group](projects-spaces-and-operations.md#project-groups),
every project in the group shares one read scope. Discuss, Work, Experiment
loops, and the Auto-research orchestrator and its children receive it. Branch merge, reports, consolidation, and artifact edits keep their
own project only. The scope names the run's own project, which
unqualified heads still resolve to, and the readable group projects; `graph_diff`
and `graph_log` take an optional project id and read any target of a project in
that set.

The prompt renders the same object as a group section: the group, which project
is the run's own, and for each other project its canonical `graph.json` and
`research.md` paths and its repository pointers, with an SSH host when they sit
on another machine. These are pointers to live files, never staged copies.
Each of these runs renders the section every turn, and its master values keep
the group name and readable project ids, so a continued chat or episode learns
when its project leaves the group. A Patch correction reuses its launch's group.
Sibling repositories never become write roots, admitted repositories, or run
truth scope. A run may declare a sibling repository it read by its ref, which
the section lists; the refs come from the same resolver that builds the read
scope RCP stamps on the run's Patch. A Work or Experiment turn resolves that
scope from its launch context and retains it for recovery. An Auto-research
worker or orchestrator records its launch scope, and a recorded settlement with
no live group stamps that scope. Apply again stamps the scope its turn recorded.
An Auto-research command apply resolves it when its dispatcher is built. A fork
seed, consolidation, and a turn that recorded no scope stamp this project's
repositories only. A Patch still validates against the run's own
graph only (invariant 4b).

## Graph rules in task contracts

Every contract that reads or writes the research graph includes one rendered
graph-rules block, and no contract restates field or relation meaning in its own
prose. The block renders from code: node field descriptions, base relation
descriptions and authorable endpoints from `RELATION_SPEC`, which relations
carry an Evidence assessment, id prefixes, and value vocabularies. Retired
relations remain available to historical readers but are not offered as new
links; the authoring choices and validation use the same specs. A read-only
contract (Discuss) receives the definitions and the method for searching
`graph.json`. A graph-writing contract also receives the hand-written method
that spans several nodes: the Experiment input-versus-result causal check and a
short list of cross-cutting write habits. Ontology extension rules are added
where the project has extensions.

Authority is not part of the block. Each contract places its own authority
block beside it: the ordinary agent contract, the orchestrator profile, or the
Experiment-loop allowlist. A skill may teach method but does not restate the
block's definitions.

The block carries a version digest over its rendered text. It lives in the
session master, so continuations, wakes, corrections, and added turns do not
repeat it. Every master key includes the rules version, so changed rules reach
an existing session as a replacement master on its next continuation. A
human-started graph repair renders the current contract rather than relying on
the one its session began with.

## One graph output channel

The collection boundary is [invariant 4b](../../AGENTS.md#stable-invariants).
Conversation graph changes collect only `patch.json` from their exact task stage.
Ordinary Work also collects the `watchers/` folder and the required `outcome.json` there;
the latter reports the turn outcome and grants no graph authority.
Branch merge collects only `answers.json` from its stage, which must match the last
passing `merge-answers check`; RCP builds the merge Patch from it.
Local and remote collection read only regular files and never follow a link.
The labelled final assistant message is the answer, separate from traces,
reasoning, tool output and Patch verdict. Rejection preserves an existing answer.

Work stages include a Python command client. Bounded mailbox
requests let RCP prepare candidates against live state and record validation.
Exit codes distinguish valid, semantically invalid and unavailable. Apply
re-prepares bookkeeping and validates under the canonical append lock; a prior
check reserves nothing. Operations retain written order, with whole-Patch lookup
for legal forward references.

Commands return JSON within `COMMAND_CLIENT_WAIT_SECONDS`. Transport `delivery`
is `not_sent` only when RCP could not receive the call, otherwise `unknown`.
Handler fields such as `submitted` and `disposition` are separate. A keyed file
command sends its checked filename; first admission reads it, while repeats use
the recorded result even after Apply consumed the file. Mailbox/broker refusals
are bounded task events. Broker notices are signed under a notice-only prefix
and bound to their filename.

`ask --key K --question TEXT` accepts repeated `--choice` and optional `--multiple`
(which requires choices). It binds immutable origin and arguments; identical
keys reuse a question, changed arguments fail. Its result carries `question_id`
and `pending`, `answered`, `dismissed`, `parked` or `withdrawn`; answered includes
text, choices, `answered_by` and any `answered_question` wording; `withdrawn`
means the question is read-only, including retired legacy relay copies. Fresh transport ids poll the same key under one deadline. Once a round
has returned `pending`, a later transport failure returns that `pending` result with
a message that this check failed; a closed mailbox or an RCP outcome is reported as
itself. At deadline the agent may
repeat exactly or end its turn.

New plain asks accept at most 300 characters in the decision and 80 per choice.
`--details-file` reads at most 16 KiB of nonblank Markdown once through the turn's
mailbox, including Discuss. A turn without a mailbox refuses details. Approval
cards retain their own bodies and reject the flag. Stored/schema limits remain
8,000 and 1,000 characters; existing keyed polls bypass creation-only checks and
file reads. A filename joins the argument hash only when supplied. Readability
refusals give their code, measured length and limit, directing background to the
details file. `limits.py` owns these limits.

Human chat turns, human Experiment episodes and the orchestrator may ask;
viewer edits, workers and child Work/Experiments may not. The handler's resolved
verbs also drive the prompt. For live answers, the client acknowledges the
server's durable receipt token through the same authenticated request path only
after parsing the complete response. Tokens stay out of agent stdout; diagnostics
go to stderr. Receipt requires acknowledgement and successful settlement.
Publishing bytes alone never suppresses follow-up; ambiguous delivery remains
eligible after restart. Owner delivery is in
[human input](conversations-episodes-and-watchers.md#conversation-scratch-and-human-input)
and [Auto-research](auto-research-and-branch-merge.md).

**Why:** The command channel already owns authentication, idempotency, events
and delivery. Provider ask tools differ or are unavailable in unattended modes;
a separate ask MCP server would duplicate those mechanisms. Answers retain human or parent provenance, never authority to change scope, budget or protected beliefs.

Work and Experiment, including correction, bind their broker to the live provider
process tree on the execution host. Prior turns cannot gain new authority;
validate-only credentials refuse keyed commands. The helper's `launch` verb and
scheduler route are owned by [machines and compute](machines-and-compute.md).

The standalone broker bounds its stdin wait so Stop signals are handled even
when a serving thread receives the signal and its parent keeps input open.

Remote Discuss, Work, Experiment, child Work and branch-merge
mailboxes retain one thread owner through settlement. Disconnected accepted turns transfer it to reconciliation.
Settlement fences new requests and drains admitted work; shutdown suspends the
owner with a private checkpoint. Startup restores the same id, token, budget
reservations and results before liveness checks. Restoration requires both a
saved `ask` offer and current authorization; old checkpoints cannot add it.
Credential-store protections and
backup exclusion apply to checkpoints.

Listing, reading, handling and publishing retry separately on typed temporary
transport failures, with bounded jittered backoff and one outage/recovery event.
Completed responses and validation reservations are reused across lost writes
and restart. Permanent failure or Stop publishes closure; failed drains are
bounded. An unreachable host may prevent that publication but proves no provider
death. Polling and retry bounds live in `limits.py`.

## Durable task lifecycle

Agent work belongs to the backend, not a browser view. Before execution, RCP
persists the task, task attempt, authorizer, capability, target, exact stage,
provider identity, and write-scope binding. Immediately before prompt delivery
it persists the actual provider runtime. Provider events retain labelled
answers, native session ids, usage, diagnostics, Patch results, and launch
receipts. A provider that succeeds while silently dropping part of the launch
records one backend-authored note on its exit receipt, and the task projection
exports that note to every surface listing or opening the task: the run reads as
untroubled otherwise. The note is composed from what RCP requested. Provider
diagnostic output is never shown to a human as the explanation.

A provider's final result is both its answer and its accounting boundary, and a
labelled answer is withheld from the wire, so its usage is forwarded on its own
frame. A turn that succeeds is counted exactly like one that fails, and a queued
follow-up's second result is counted once more.

### Live agent status

Provider profiles also decode a display-only `AgentStatusDelta` from their
stream: context tokens at the latest model call, the context window, compaction
start and result, and native subagent changes. The background task folds the
deltas into one `agent_status` snapshot on the task row with
`fold_agent_status`, writing at most once per `AGENT_STATUS_WRITE_SECONDS` and
at once for a compaction or subagent change; the task watermark carries it to
the chat. Claude reports context per assistant message and its window only in
the final result. A refusal is an assistant message with zero usage that measured
nothing, so it reports no context. Codex app-server reports both on every token-usage update,
compactions as `contextCompaction` items, and subagents as
`subAgentActivity` and `collabAgentToolCall` items. Codex exec reports none of these, so its chats show
no context. When the machine card's auto-compact value is a token count, the
launcher adds it to the snapshot.

The status snapshot also records the latest reported fast-mode state and disabled
reason. Claude init and result events supply both; the latest report replaces the
prior one. Codex app-server derives on/off from the thread response's service tier.
Exec leaves the state absent because it cannot confirm the tier. These fields are
display-only and never grant graph authority.

The snapshot also keeps the turn's in-between messages: finished assistant text
the agent acted after. The provider runtime holds the latest top-level assistant
text; the agent's next top-level item releases it as `AgentStatusDelta.message`,
and text still held when the agent answers is the answer. Claude holds the text
blocks of one top-level message (subagent text and thinking never count) and
releases them when a later top-level message or a tool call starts; an answering
result clears them. Codex app-server
holds an `agentMessage` with `phase: "commentary"` and releases it on the next
`item/started`. Commentary is never part of the answer, unless it is still held
when a turn completes without another answer. Other phases, and a
missing one, are the answer. Codex exec items carry no phase, so it holds every
`agent_message`, releases it on the next `item.started`, and answers with the one
still held at `turn.completed`. agy holds the text deltas of one `agent_response`
step and releases them when any other step starts; its result clears them and
carries the answer. OpenCode reports none. The
fold keeps the newest `AGENT_STATUS_MESSAGE_LIMIT`, cuts each at
`AGENT_STATUS_MESSAGE_MAX_CHARS` with an ellipsis, stamps each when the
background task sees it, and writes at once. Recovered turns replay their
deltas together, so their messages order by arrival. A requeued operation starts
its snapshot afresh, so after Stop and Continue only the resumed run's messages
remain.

**Why:** the hold rule is structural, so no answer is matched by text and a
steered or corrected turn never shows its reply twice. The snapshot owns these
messages because it is display only and never exported or replayed.

**Why:** the snapshot is display only. It never enters a prompt, Patch, answer,
turn outcome, or usage accounting (invariant 4b), so a decoder gap degrades the
panel and nothing else.

Remote launch waits for the provider process group, including when its session
wrapper forks. A successful SSH exit or partial assistant message cannot complete
a Codex turn: its protocol must report completion, and the remote process group
must be confirmed stopped before a correction or recovery can reuse the stage.
Each remote pass has a unique pidfile and a durable start/stop receipt. An
unresolved pass fences stage reuse across task failure and server restart; a
read-only check may release that fence only after confirming process absence.
A host that reports no pidfile inside a stage that still stands has confirmed
that absence: the wrapper writes its pidfile before it execs anything and RCP
never removes one, so nothing was started. That is the only inference allowed,
and it is what keeps a launch that died before reaching the host from fencing
its conversation for good. It is drawn only once the launch has ended: the
post-exit confirmation and the pre-flight fence read absence that way, while a
stop racing a launch still in flight does not, because a pidfile that has not
appeared yet may only be late. A vanished stage, a stage path that now leads
somewhere else, or a directory at that path RCP would not adopt as a stage
(not the account's own, or not private) is not absence, because whatever
removed or replaced the stage could have taken a running pass's pidfile with
it. Unreachable hosts,
and pidfiles that exist but cannot be read, keep recovery blocked and preserve
the stage and receipts for reconciliation.

Pause, Resume, Retry, and correction form explicit parent/child attempt chains.
They retain task mode, graph target, capability, stage, and external-effect
diagnostics. Provider, model, and reasoning are one niche a human may change on
a recovery, because what makes a recovery worth starting is often that the
current one cannot finish the turn. A rebound recovery starts a clean native
session, since the prior continuation belongs to the binding it left, so the
rebinding reaches exactly the actors that have a clean-session path: an
Auto-research worker continues only through the exact session its dispatch bound
it to, and its recovery is refused rather than admitted as a turn that cannot
launch. No recovery moves the execution machine: every turn runs on the project's base
(see [Local and SSH execution](#local-and-ssh-execution)). A failed run retains its scratch and Patch text for bounded
same-session repair and normal retention; RCP does not delete evidence merely
because validation or transport failed. Age-based cleanup first excludes exact
stages owned by active tasks, committed native chat sessions, live episodes,
pending or running report wrap-ups, and legacy candidate and source stages
awaiting background import. One
storage projection supplies the same ownership and required-stage decisions to
cleanup and update checkpointing; terminal debris follows normal retention.

Work repairs through same-access `work_patch_correction`, which
retains the original native session and write scope and changes only the
instruction.

Unrelated tasks may run concurrently. Turns in the same conversation and native
stage do not overlap. Canonical append remains serialized by the graph target's
state workspace.

### Live human steering

Steering addresses RCP's live process for one exact ordinary chat or
Space-thread attempt. Space-thread turns steer through
`POST /api/agent-threads/{thread_id}/tasks/{operation_id}/steer`.
It cannot select a newer attempt or start work. Any running turn of a
member's chat takes a steer, watcher and Experiment turns included, so a
message sent mid-turn reaches the agent at once. Auto-research-routed work
takes none. Agent
mail uses its own channel; mail to a running Experiment invocation
[steers it](conversations-episodes-and-watchers.md#work-started-episodes) through the
same live control, without a human chat message. Input retains the attempt's mode, scope, target and
budget; [chat records](conversations-episodes-and-watchers.md#conversation-scratch-and-human-input)
own its human message.

Receipts are **delivered** (provider acknowledgement), **refused** (with reason)
or **unknown** (write may have begun without acknowledgement). Codex uses the
matching `turn/steer` response; completion fences new input but drains matching
responses before shutdown marks unresolved input unknown.

Claude becomes ready at `command_lifecycle state=started` for RCP's initial UUID.
A follow-up's `queued` acknowledges delivery; replayed user echoes do not. RCP
tracks only UUIDs it generated: `queued`/`started` add outstanding commands,
`completed` removes them, and each result removes its attributed
`user_message_uuids` or `user_message_uuid`. An outstanding accepted follow-up
keeps the process open for another result. Otherwise RCP ends it and refuses
unacknowledged follow-ups. Missing usable UUIDs fail closed to that stop rule;
`queued_turn_count` is ignored. Successful `task-notification` results with no
RCP message id remain traces in both live decoder and host fence.

Claude decides whether input joins the running turn or becomes its next one.
Both share session, stage, capability and scope. Answers join with a blank line
into one chat reply; each result counts usage separately. Work reads Patch once
at invocation end and clears scratch only on entry. No extra task or answer file
is created.

A dropped connection after writing leaves unknown delivery, except at Claude's
explicit result fence. `PROVIDER_STEER_ACK_TIMEOUT_SECONDS` bounds receipt wait,
not the turn. Late responses do not rewrite outcomes. Durable reservation occurs
before the external write; restart leaves unacknowledged reservations unknown.
RCP never retries or resends a steer to the provider; a steer the live turn
refuses becomes the chat's next queued turn
([rule](conversations-episodes-and-watchers.md#conversation-scratch-and-human-input)). SSH uses the existing stdin
pipe. Pause, Retry, Stop and restart retain their normal lifecycle; replacement
processes do not recover in-flight steering.

## Local and SSH execution

Every agent runs on the project's **base**: the machine that holds the
canonical state repository. Chat, Experiments, Auto-research,
and watchers alike; no profile, request or recovery picks
another machine, and project Settings tags the base's machine card. A manifest
whose coach names another machine loads with that choice dropped. Paper chats
edit the [Paper folder](paper-artifacts-and-result-views.md#the-folder-is-the-paper)
on the base, where the agent runs.

**Why:** graph-writing agents already had to run beside `.research/`, and a
per-launch machine made "where does the agent's SSH start" depend on the chat.
One base means one machine whose SSH settings reach the others.

Providers run with the same capability and scope locally and over SSH. Remote launches use remote canonical
roots. The remote stage owns validation, wrappers, transfers and recovery;
resumption proves its saved machine and stage. Transport failure is unavailable,
not semantic correction.

SSH connections are owned per durable unit of work: stage or lock. Short control
traffic shares a connection. Cleanup uses that shared route, not the failed
work's route, so OpenSSH can reopen it. Finished-work sockets are removed only
after probing liveness; another RCP instance may own them in the account's shared
socket directory. This limits connection coupling, not host-wide network outages.

### Project machines are every agent's compute

Every project machine is a compute resource for every agent that runs commands.
No launch selects compute, and no picker or default narrows the set. Each turn
resolves all project machines, as seen from that turn's execution machine, when
its prompt is built. The execution
machine itself is `local`. Any other machine is reached over its SSH route from
there, which is its host, prefixed by its account when the host names none. A
host-less (server-local) machine has no route from an agent running elsewhere,
so that agent is not told about it. Each machine's optional access hint, set on
its space machine card, is non-secret, single-line guidance shown
beside its route, after the machine's job manager when it has one. The list
states each named manager's rules once, from the job-manager registry. Compute
context never supplies `run_on`, never relaunches or moves a provider, and never
widens repository or write scope.

**Why:** a separate compute list repeated hosts the machine cards already held,
and agents that were not told a machine's route guessed a raw address and
failed. Giving every agent every machine keeps one source of truth.

Chat turns, Experiment Runs and continuations,
Auto-research orchestrators and their children (each from the base),
watcher wakes, Retry and recovery all state the machines as they are at launch.
The branch-merge agent receives no compute-machine context; it retains its
protected graph-history client. The first master/task context lists
each machine's card name, route, job manager and hint; data fields carry the
card id. It also tells the agent to ask the human where model weights, datasets,
caches, virtualenvs and large run outputs belong unless a hint or the human
already says. RCP does not probe disks; home folders and repositories often sit
on small disks that only the human knows about. A resumed native session receives a concise delta for added or changed
machines, with the rules of any manager they name, and only the name of a
removed one.
Compute metadata never grants authority and never includes credential contents
or paths. Older rows that carry `active_compute_ids` keep loading; the field no
longer selects anything.

A member's check of one machine card probes that machine from every other machine
that is some project's base. A machine without a host is not probed.
SSH probes use the ordinary OpenSSH credentials already configured for the
execution account, batch mode, a bounded connection timeout, and strict host-key
checking. Strict host-key probes use a direct OpenSSH transport with connection
sharing disabled, so an existing multiplexed master cannot bypass the check.
Results distinguish reachable, unreachable, authentication failure, and host-key
failure. An authentication or host-key action names the exact agent machine on
which the operator must repair ordinary SSH state. RCP has no key or password
field and never imports, stores, stages, or transmits those credentials.
Only that explicit check runs these probes. Reads return the card's last result,
kept in process memory. Changing the card's own route clears its result. Provider readiness and compute
status invalidate independently. Probe diagnostics cross one redacting,
single-line boundary before projection, and the backend exports the status label
and tone consumed by every UI surface. A changed route never inherits the old
target's status.

A manifest or backup that still holds the retired `compute_connections` list
loads with the list ignored, and the next manifest write drops it.

### Team execution accounts and credentials

The backend owns team provider calls. Local runs use the service account;
remote runs use the exact profile's configured SSH account and its provider
state. Provider logins do not change that OS account. Added Codex sign-ins have
separate homes for credentials. All other entries link to the machine home,
and sign-in, verification and logout use that same added home. Claude logins share
native sessions and change only the token.
[Member sign-in settings and selection](#member-sign-in-settings-and-selection)
owns turn selection.

Provider profiles own sign-in interactions, validation, environment, protocol,
safe metadata and evidence interpretation. The credential store owns private
atomic persistence and collision-free paths, keyed by machine id and login id.
Ambiguous legacy remote token paths require repasting, never guessed migration.

Codex device sign-in uses app-server `account/login/start` with
`chatgptDeviceCode`, the reply's URL/code, completion's `success` and
`account/login/cancel`. It parses no console prose; missing completion records
failure. Codex also owns logout and verification. Claude validates/stores a
setup-token, estimates lifetime, injects `CLAUDE_CODE_OAUTH_TOKEN` into every
process and removes conflicting inherited credentials. Antigravity signs in with
the `paste_code` method: `agy acp --login` runs under the login's home with the
browser shims, prints one Google URL, and reads the authorization code on stdin.
RCP shows the URL to the member who started the attempt, and
`POST /api/providers/{provider}/logins/sign-in/{attempt_id}/code` writes their
code to the process once. Exit 0 means the CLI took the code; the sign-in counts
after `agy -p /usage` succeeds. On the backend machine, a missing native Antigravity
credential makes the shared sign-in unavailable immediately, including after a previously
verified credential disappears. Sign-out deletes the home's token file, since
agy's own logout is interactive only. Tokens travel through
stdin/private environment, never argv, events, responses, receipts, logs or
backups. The `providers` store is backup-excluded. Required missing credentials
refuse admission even without a login row.

**Why:** Startup serialization reduces rotating-token races; Claude's static
setup-token avoids rotation entirely. A shared persistent Codex process would
need per-thread permissions and command authority independent of process ancestry,
plus remote attachment and interrupt semantics. Until those exist, turns retain
separate processes and unnecessary probes are avoided. Codex mid-turn refresh
races remain possible; verified sign-in is the recovery.

The account lifecycle owner serializes sign-in, verify and sign-out under the
gate through durable publication, keyed by `(provider, machine_id, login_id)`. A second
device sign-in on that login returns 409 and names the starter. So does device
sign-in on a verified signed-in login; sign out first to replace it. The status
route answers only the starter (404 for anyone else), because the code is theirs.
Any member who may change the login may cancel its pending sign-in, so an
abandoned attempt never holds a shared login until it times out. Verify, token
save and sign-out wait at most `PROVIDER_LOGIN_GATE_WAIT_SECONDS` for the gate and
then answer 409 busy.
Replacement first publishes a signed-out fence, so interruption cannot admit an
unverified credential. A restart settles a device-sign-in fence and a token-save
fence as interrupted, each with its own next step. A minimal real request must succeed before sign-in counts;
provider status only proves credential presence. Successful verification
invalidates readiness and releases parked work through existing owners, once.
Completion and restart reconciliation belong to the service, not HTTP polling.
Who may act on which login is set out under
[selection](#member-sign-in-settings-and-selection). Durable actions record the
member, except that a removal that drained finishes without one and member
removal records the departing member. Removed logins cannot be verified or
receive tokens, including attempts completing after removal; a credential such an
attempt wrote is deleted, or left pending for reconciliation.

`GET /api/providers/logins` lists each nonremoved login on every space machine
card, unused cards included; deleted cards are omitted. The shared row mapper
also supplies project notices, resolving new launches and parked work for the
viewer. Other members' own rows redact detail, source and
token metadata. Device codes and URLs appear only for the attempt starter.
Project responses attach these rows after reading the shared display cache.
A refused own source without a stored login appears as a signed-out own notice
with null `login_id`, the viewer's ID, provider label and `machine_id`; other
fields are empty. Its action opens Settings, Sign-ins. Every added shared row
reports its running-turn count even before draining; machine and own rows report
zero.

Human routes under `/api/providers/{provider}/logins` provide `add`, `remove`,
`sign-in`, status `sign-in/{attempt_id}`, its `cancel`, `token`, `verify` and
`sign-out`; action bodies name `login_id`, except `add`, which takes `kind` and
returns the new ID (and, for a device-code provider, the started sign-in). If
that sign-in cannot start, the login stays, signed out, and the refusal carries no
ID; its card offers Sign in. Machine sign-ins cannot be removed.
An own login has no remove action; only member removal fences it. Adding a second
own login conflicts.
Unsupported interactions refuse explicitly; status GET is read-only.
Sign-out records a new generation, `source="sign_out"` and actor.

`GET /api/providers/logins/settings` returns the viewer's effective settings:
the machine's row, migration fallback `*`, then the built-in default. PUT
`/api/providers/{provider}/logins/setting` accepts only `own`, `own_then_shared`,
`shared_then_own` or `shared`. Personal and team spaces follow the same rules;
only the built-in default differs. OpenCode has no added login or setting. No agent command reaches these routes.

Member removal fences and retains own login rows, deletes member settings and
removes credentials without deleting sessions. Shared logins stay. A credential
under a running turn, whoever's turn it is, is kept until that turn ends; each advance cleans after its
completion check, so the completing pass finds none of the member's turns
running. Pending removal retries remote deletion on each
advance, returning unreached machine ids in `provider_cleanup_unreached`,
including the completing pass; unreachable machines do not block completion.
Fencing also marks each own login draining, so after completion the removal
reconciler retries any
credential still pending, as for a shared removal. Restore's stale-member
removal fences the copied rows while preparing and deletes credentials only
after both restore boundaries are confirmed, because the archived deployment may
still be running.

### Member sign-in settings and selection

Each machine keeps a set of shared logins per provider: the machine sign-in
(`login_id = ""`, the OS account's own CLI login for Codex and OpenCode, the
stored token for Claude) plus every login a member added as shared. Each member
may also add one own login per provider and machine. Shared logins belong to the
machine: any member may add, sign in, verify, sign out or remove them, except
that the machine sign-in cannot be removed. Only the owner can use or manage a personal login.
OpenCode has only its machine sign-in, because RCP does not sign it in.

Each member chooses which source to try first per `(provider, machine_id)`.
Both their own sign-in and the shared pool are eligible. Lookup uses the
machine's row, then the member's `*` row. Team spaces default to
`own_then_shared` and personal spaces to `shared_then_own`. Older `own` and
`shared` settings give that source first priority.

The member is the task's authorizer: the sender for chats, Work and Discuss; the episode's `authorized_by` for Auto-research, Experiment turns
and reports; the origin task's member for watcher wakes; the schedule's for
consolidation; the presser for a human Resume or Retry, except episode tasks;
the original task's member for transport reattempts and automatic recovery.

Viewer readiness, Auto-research Retry preflight, and child-profile checks and
prompt catalogs probe the authorizing member's resolved login. Retry uses the
same session and lineage resolution as admission. A fresh probe's
recognized authentication failure durably signs out that login, including an
implicit machine login, so subsequent selection can use another eligible shared
login. Provider profiles own the failure signatures.

The resolver in `agents/provider_accounts.py` picks one login, first match wins:

1. A task without an authorizer, and every OpenCode task, uses the machine
   sign-in.
2. A transport reattempt or the initial `graph_repair` correction keeps its
   parent's login, and later provider passes in one task keep the turn's, while
   that login is usable and shared or owned by the turn's authorizer. The
   priority setting and drain do not interrupt this lineage.
3. Otherwise walk both sources in the member's chosen order and take the
   first with an assignable login (usable and not draining) without the limit
   mark. When every
   allowed login is limited, a continued session keeps its previous login while
   it is assignable within these sources. Otherwise take the first source with
   any assignable login.
4. Inside the shared source, keep the session's previous login while it is
   assignable, allowed and not limited; otherwise take the one assigned longest ago,
   preferring unmarked ones, ties to the machine sign-in, then the oldest add.
5. When neither source holds an assignable login, refuse and name the first
   source in the member's priority order.

A switch receipt names the first applicable reason: `different_owner` (the
previous login belongs to another member), `unhealthy`, `limited`,
`sender_setting` (another member sent the turn), `setting_changed`, or
`preferred_source_available`; `limited` reflects any recorded mark, lapsed or
not. A session's previous login is its latest provider-started turn's; a fork is
a fresh choice. RCP never starts a fresh session on a login change;
only the human Switch provider does that.

**Why:** Least-recently-used spreads load over shared accounts, and staying put
keeps the provider's prompt cache. The limit mark orders choices until its
[recorded reset](#login-state-and-failure).

| Provider | Machine sign-in | Added login, local | Added login, remote |
| --- | --- | --- | --- |
| Claude | `<account dir>/setup-token`; remote `~/.config/rcp/claude-setup-token` | `<account dir>/logins/<login_id>/setup-token` | `~/.config/rcp/logins/<login_id>/claude-setup-token` |
| Codex | Inherited `CODEX_HOME`, else `~/.codex` | `CODEX_HOME=<data dir>/provider-homes/codex/<login_id>` | `CODEX_HOME=~/.rcp/provider-homes/codex/<login_id>` |
| Antigravity | `~/.gemini/antigravity-cli/antigravity-oauth-token` | `HOME=<data dir>/provider-homes/agy/<login_id>` | `HOME=~/.rcp/provider-homes/agy/<login_id>` |

A local added Codex home lives outside the hidden `providers/` namespace; see
[selected-secret hiding](#cooperative-project-write-containment). Preparation
moves a home from its earlier path, `<account dir>/logins/<login_id>/codex-home`, together with its
retained snapshots, under the same home lease as migration. A home a process may
still use moves on a later preparation. The earlier path then links to the home,
for every added login, so a rolled-back release uses the same home and
credential. Backups and transfers exclude `provider-homes`, like `providers`.

An added Antigravity home overlays the account's whole home, because agy finds
its login only through `HOME`, and `HOME` is also every agent command's home.
Every entry links to the machine home except the folders on the way to the
token, which are real folders of links, and the token itself. Ancestors of the
overlay inside the machine home are real folders of links that leave out the
branch back to the overlay, so nothing loops. agy's conversations, brain and
config folders are created in the machine home and linked, so resume, skills,
git identity and SSH keys survive a login switch. The host wrapper sets `HOME`
only in the environment it execs agy with.

An added Codex home keeps only `auth.json` independent. Every other existing
entry links to the machine Codex home, including configuration, skills, sessions,
indexes, SQLite databases and caches. `providers/codex/homes.py`, through the shared `providers/login_homes.py` that
also prepares Antigravity homes, prepares the same layout locally and over SSH, with mode 0700. Known Codex stores are linked before
first use. Later names are discovered on preparation. Startup prepares recorded
added homes, including signed-out logins and removals whose cleanup is pending,
before recovery chooses a usable sign-in. A finished removal's home is not
recreated. Missing local homes are skipped. Unreachable remote homes are
reported without preventing startup and retried on a later startup.

Legacy rollouts move into the machine store at their relative paths. Missing
session-index lines are appended; identical rollouts are deduplicated. A differing
rollout is never overwritten. Other independent entries, including SQLite journals
and replaced configuration links, move into retained snapshots beside the login
home, under `<home-name>-retained`. Interrupted snapshots resume on preparation.
Machine state wins; retained databases are not merged or silently discarded.
The old config-only home preparation still follows the session links after rollback.

Preparation holds the credential startup gate and an execution-host home lease.
The execution wrapper inherits a shared lease through exec. For supervised SSH
turns the supervisor holds it while its provider runs. Migration requires an
exclusive lease. Older processes without a lease are checked through the execution
account's process environments. If inspection
fails or finds another process using that home, migration is visibly deferred;
launch remains available. Preparation adds missing links but leaves independent
entries alone while the home is live. A later preparation retries migration when
the home is idle.
A machine lock serializes migrations from different logins. SQLite's own WAL
locking coordinates native writers; RCP does not merge their databases.

The session indexer reads the machine Codex root. Agents read shared transcripts
at their machine-home paths.
Only the local machine sign-in keeps the cross-process credential startup lock.

Credentials live under `<data_dir>/providers/<provider>/machine-<machine_id>/`.
Every member's agents run as the same OS account, so any agent can read any
token in `providers/` and any added home; hidden read leaves them readable. Each task
records the `login_id` it ran on.

### Login state and failure

Each login has a `(provider, machine_id, login_id)` row (the machine sign-in's is
written on first use; until then its stored default is signed in, generation 0) with signed-in state
and a generation. The empty login ID names the machine sign-in. Admission dry-runs
the member's ordered own/shared setting before allocating a task or debiting an
episode. Episode turns use the episode's authorizer. Launch resolves again inside
the assignment transaction, writing the task login and advancing the shared LRU
clock. A changed session login records `provider_login_switched` with its previous
and new IDs and the resolver's reason. Provider-owned revoked-login evidence
classifies `provider_auth` across turns, wakes, workers, reports, recovery and
probes. Only the generation captured at launch can revoke that login; late
failures cannot revoke a repaired login. A turn whose login was repaired
meanwhile fails as an ordinary provider error that recovery retries, not
`provider_auth`, so nobody is asked to sign in again. Claude recognizes its remote
missing-token fence and a 401 naming authentication or OAuth (observed
2026-09-15).
An own login is unique per provider, machine and member while `removed_at IS NULL`;
removal retains the historical row and its member attribution. Assignment clocks do not publish resource versions; member login
settings do.

Every provider resolves at each turn boundary, so a continued session moves to
another allowed login when its previous one is unhealthy, removed, draining or
limited. When a historical session used another member's personal login, its
next turn must select an eligible login or wait for sign-in. A lineage login
that became unusable or removed resolves the same way. Draining logins admit no new
choices but remain usable by lineage work until its running turns end. Removal retains session files and deletes only credentials; unreachable remote
cleanup remains pending for reconciliation. Once nothing runs on the login, removal
also walks its home without following links, unlinks each link and the provider's
home credentials, and removes folders left empty. Any other real file stays, and
so do `<login_id>-retained` and the UUID-named snapshot folders beside it, which
can hold the only copy of a rollout. Deleting a machine runs the same cleanup for its added logins when the
host is reachable; otherwise it logs the machine and how many login folders
remain. Nothing else on the host is removed, because another backend may share
its `~/.rcp`. Shared removal synchronously settles
any pending device sign-in before taking the credential gate; member removal does
not, and relies on the late-credential rule above. The sign-in runner's
recovery pass also reconciles drains and pending cleanup.

The credential gate rechecks the selected login. Any launch may release the
gate and resolve once more, including a lineage continuation. A refusal carries
a typed `provider_auth` flag; classification never infers that refusal from error text. After restart,
an unavailable
captured generation cannot authorize a new fence.

Settlement marks a login limited from the turn's recorded `provider_terminal_error`
decision. A later successful turn or Verify clears the mark; an overlapping older
turn cannot clear newer evidence. The same decision supplies the failed turn's
reset and the login assignment's `limit_resets_at`; login rows expose that
decision's `estimated` value as `limit_reset_estimated`.
Both fresh and continued admission stop treating the login as limited at that reset.
Clearing the login never clears the turn's receipt.

The last in-turn usage snapshot takes precedence. Without a snapshot, settlement
probes the turn's login on its execution machine through the same environment and
transport as login verification: Gemini `/usage` or Codex
`account/rateLimits/read`; Claude has no probe. Any exhausted Gemini bucket in any
group, Codex window with `usedPercent >= 100`, or rejected or fully used Claude
window establishes a limit. Structured evidence overrides error phrases in both
directions, and the latest reset among exhausted windows governs. With no evidence,
error phrases classify the failure and Gemini's `Resets in` duration or Codex's
explicit-zone `try again at` timestamp supplies the reset. Missing resets or resets
less than `LIMIT_RESET_MIN_SECONDS` after failure use failure time plus
`PROVIDER_LOGIN_LIMIT_HINT_SECONDS`, marked `estimated`. Waiting and stopped limit
rows and limited sign-in cards show a clock time only when the reset is not
estimated. The decision records `source` as `event`, `probe`, or `text`, and
retains a failed probe's detail when text fallback was needed. All recovery readers
use the recorded decision, with phrase fallback only for historical turns without
one. Recorded-result recovery records the same decision when the failure handler
did not run.

When every allowed login carries
a live mark, an automatic launch (a watcher wake, a scheduled agent wake, or an
episode report) is refused at admission like a signed-out one, so its pending
input waits and the next poll after the earliest mark lapses launches it. A
human-started turn still takes a limited login. An
episode may retry once per session and limited login when resolution
finds a different login without a limit mark. A durable receipt prevents restart
from rearming that retry; Auto-research retains its recovery owner and Experiment
uses ordinary Retry.

Login-keyed release selects recoveries, queued work, Experiment retries and
watcher groups by the task's authorizer. A shared or own login can release work
for that member. Verified credentials and changed settings use
the same release helper, and startup runs it once for every login, so work parked
on a login that stayed unusable moves to a usable one without a new sign-in. Tasks with no selected login re-resolve the
member's priority on a setting change or verification of either source.
Authentication failures release after settlement records their park when another
allowed login is available. Ordinary Work turns retain their authorizer. With a
complete owned checkpoint and available continuation context, recovery resumes
the same session. Existing recovery rules govern handoff when that context is
unavailable. One immediate
authentication retry records a durable receipt.
A failed retry stays parked until a sign-in or setting change releases it.
An authorized Resume or Retry with no usable login remains queued. This also
applies to Experiment, Auto-research and origin-bound artifact continuations.
Waiting does not spend another episode invocation.
A busy session defers admission; task settlement retries the deferred delivery.
Transport/configuration/ordinary failures do not sign out a login.

An answered Experiment question waiting for delivery is not awaiting human input.
While another turn holds the same provider session on the same host, Runs shows
agent activity and recommends waiting. Task settlement retries answer delivery.

Provider discovery uses PATH, the OS account's `~/.local/bin`, then profile-owned
native paths, locally or in the remote interactive login shell. That shell prints a
start line just before the provider runs; probes read only the stdout after it, so a
login banner never reaches a parsed answer. An explicit path
fails as given, without choosing another installation. Successful absolute paths
preserve symlinks for native updates; home is the OS home, not inherited `HOME`.

`rcp server provider check` requires exactly one `--request` or `--project`.
It checks the configured executable, version, login, runtime, model and effort
through the normal launch abstraction, not arbitrary host/account overrides.
The running service owns probing through its private control socket; the CLI does
not open its SQLite. A SHA-256 boundary over request revision or project profiles
is rechecked before subprocesses. Request results retain only executable,
bounded version, runtime, observed account and check time; later checks reuse
that path. Doctor reports readiness-protocol support. Implementation errors stay
errors, not invented missing-install diagnoses.

Team admission uses `effective_repositories`, including completed Add/Connect
provenance. Invalid provenance refuses admission. Server-only repositories need
no deploy key or `core.sshCommand`; GitHub-backed ones retain key checks. Missing
keys refuse terminals or produce the provider transport notice. Provider login,
Git transport, SSH access and RCP membership are distinct authorities.

Each GitHub-backed checkout pins its own key with `core.sshCommand`, written by
provisioning and backfilled by verification. Every launch, including Discuss,
carries that transport. Repository writes still follow capability, but Discuss
can push existing refs or delete remote branches. `GIT_CONFIG_SYSTEM` supplies
member display name and `<member-id>@members.rcp.invalid` at lowest precedence;
shared repository/global config may override it. RCP stores no personal Git keys
or settings. Authorship is unverified; pushes authenticate as the deploy key.

**Why:** Shared-account personal keys cannot provide per-member isolation. Each
checkout needs its own key because one launch may use several repositories.
Membership therefore grants repository transport write access; removing membership
revokes product access. Discuss keeps no repository-write allowance despite its
transport access.

A remote team card always records its account, filled from a login when left
blank ([space machines](projects-spaces-and-operations.md#space-machines)), and
ordinary SSH from the service account must work. Server-local profiles use the service account.
RCP imports no member SSH key and never falls back to a laptop, personal checkout,
provider login or alternate account. Unreachable or unready targets fail visibly.
[Canonical publication](graph-history-and-transitions.md#canonical-publication)
owns remote state locking.

### A remote turn outliving its connection

Every remote launch is supervised; owners do not opt in. Ordinary Work,
Discuss, Experiment-loop, Auto-research actors and child Work, episode reports, artifact edits and branch merges
register typed, durable finalizers. Routing uses the retained contract, never chat kind.
Zero or multiple contracts leave the task visibly waiting. Local turns register
no remote finalizer.

Each owner settles its own effects: Work's Patch/watchers/reply; Discuss's reply
and session binding; the child's parent-authorized result; Experiment's joint
Patch/watch admission and wake binding; an Auto-research actor's Patch and
reply; a report's stage file; and a merge's answers. Experiment records its baseline, control
snapshot and committed wake session before launch. Recovery creates no second
child or invocation and retains the original authority, target and accounting.

Supervised Work corrections retain the primary answer in an immutable checkpoint.
Replay preserves it, even when correction failed, and starts no further correction.
A recorded deliverable needing correction is rejected; manual graph repair keeps
its separate launch path.

The host supervisor is shipped as a staged source file; launches without that
path are refused. It journals output and records prompt acceptance before any
prompt byte reaches the provider. Host acceptance, not a controller receipt,
proves work may have begun. The supervisor detects turn end but assigns no
semantic verdict; the live decoder also reads recorded bytes. It forwards from its
journal files at the link's pace, so a burst of output delays the reader and never
detaches it; only a failed write does. Its final drain after the provider exits,
and recovery's journal read, give up only after a stretch with no bytes moving,
never on a fixed deadline, so a slow live link still carries the whole turn.
Codex app-server resume asks for no past turns (`excludeTurns`): the reply
arrives before the prompt is delivered, and its size must not grow with the
session.

Recorded decoding uses the owner's original capability and retained Work write
scope. Codex app-server rechecks the actual journalled thread response against
that contract, including its sandbox; recovery does not
substitute a read-only capability or waive enforcement.

At turn end it snapshots the Patch, the `watchers/` folder and the `plans/` folder
under digests. Before reading deliverables, finalizers restore that exact set. Per-file and aggregate limits apply: overflow makes the
whole set incomplete. Journals without snapshot metadata leave files alone.
Every supervised launch also records its pinned native session, including each
correction. A mismatched recorded session is refused before restoring Patch,
adopting the session or arming watchers.

A lost SSH link does not prove provider death. Restart preserves accepted passes
with no recorded stop as waiting for their remote result. Reconciliation handles:

- Unreachable host or still-running provider: wait without a timeout.
- Stopped pass with a complete journal: finalize the original task.
- Stopped incomplete pass, or no accepted prompt: fail visibly for human Retry.
  A pass whose pid file was never written started nothing, since the wrapper
  writes it before the provider runs, and counts as stopped. Pause and project
  deletion read it the same way. A lost link's `provider_exit` receipt keeps
  ssh's stderr, the only record of why the link ended.
- Already consumed/settled pass: do nothing.

Each pass settles its tasks one at a time. A task whose saved request cannot be
decoded fails with that reason, since no retry can fix it. Any other error while
preparing a task's settlement hands its claim back, puts the error on the task's
status message, and leaves it for the next pass; the other tasks still settle.

Normal shutdown detaches a supervised remote turn after prompt delivery: it ends
the local SSH stream without signalling the remote process or recording Pause.
Its unresolved pass follows the same restart reconciliation as a lost link, and
its command mailbox is suspended until reconnect. A relaunch rebuilds each
owner's mailbox from its saved turn binding, Auto-research's command surface
included, before probing the host. Local turns and remote
turns before prompt delivery still pause on shutdown.
An explicit human Pause stops the active remote turn and settles it as paused;
signalling its local SSH client does not turn Pause into a lost-link wait.

Owners mark transport outages while reopening stages, reading, validating or
persisting results; these keep recorded finalization waiting. So does an Apply
that lost canonical state before its commit point; one that may have committed
is reported instead, never applied twice. A reachable host
reporting a removed, replaced or unowned stage is a real failure. Reading one
part successfully does not make later reads reliable. Once a live stream has
recorded its stop, reconciliation never rereads it; a later settlement outage
is reported rather than parking work whose result was already consumed.

Pause of waiting work requires a reachable host and proven process identity.
There is no delayed kill intent. If the provider already completed, or completes
before Stop reaches it, Pause refuses and preserves its journal for finalization.
Unreadable journals remain unresolved. Active reconciliation participates in
maintenance draining and bounded shutdown.

## Provider readiness and native skills

An app-process service coalesces startup executable, version, authentication,
model and machine probes. Navigation does not own warmup or block ordinary use.
Profiles probe what their CLI can enumerate and declare the rest: Codex models
and per-model efforts, Claude declared model aliases and probed provider-wide
efforts, OpenCode models and optional reasoning variants. Antigravity model ids
name their effort, so its catalog lists none. Pickers offer no effort for a catalog
whose model takes none and store an empty one, even over a saved effort. Unreadable catalogs
use the declared list; that cannot approve an explicitly saved unknown model.

Turns and credential-touching readiness/skill probes share one startup gate per
login `(provider, machine_id, login_id)`. They acquire it before environment preparation
and login-generation capture; turns recheck eligibility before spawn. Probes
hold it throughout; turns hold until a provider-authored line and the minimum
stagger, with a bounded maximum hold. Broker readiness is not provider output.
No process is signalled before the minimum hold, including Pause and probe
timeout, so a refresh can finish its credential write.

The local machine sign-in also uses an advisory lock under the account's RCP
directory across RCP processes. Only contention retries; filesystem lock errors fail the launch and
release the in-process lock. OS exit releases the file lock. Remote gates cover
one RCP process only. Mid-turn provider refresh remains outside this startup protection.

Credential-touching readiness is durable per `(provider, machine_id, login_id,
executable)` and version. Implicit reads run `--version` under the gate and reuse
an answer only when both that output and the running RCP version match. Refresh,
a CLI version change and an RCP update invalidate them; verify, sign-in and
sign-out invalidate that login's answers only. A turn refused because the CLI does
not offer its model invalidates every login's answers for that provider and machine,
because a provider can change its lineup without a CLI version change. The next read
probes the current models; the chat keeps its saved model until a member picks another.
The turn's error names the model and says that the account's plan or the lineup may have
changed, because Antigravity reports neither the reason nor the plan. The CLI's own text
stays on the turn's `operation_exception` receipt. Native
skill inventory similarly reuses matching executable/version/probe-command
results; explicit Refresh probes all targets, including edited native skills.

Claude's zero-cost Work startup probe uses enforced settings, stream-json and
closed empty stdin. It proves CLI acceptance, not containment. Its availability
and diagnostic are separate from general readiness and shown for profiles that
can launch Work, including chat. Work/orchestrate refuse launch when this probe
fails and enforce the version floor; a probe that could not run does not refuse; a historical Discuss run does
neither, except that OpenCode enforces its version floor for every capability. Paper
chats are checked as Work. Chat profiles are checked as Work, in
readiness and in `rcp server provider check`, so a provider that fails the probe
or the floor is unavailable for chat; there is no Discuss fallback. Transport failures stay transport failures.

The first decoded error includes bounded, TTY-filtered stderr, without lines that
repeat the error itself; a result lacking
text uses its subtype. Service start/end logs carry only identifiers and RCP
wording: provider, capability, runtime, host, executable, pid, operation, exit,
duration and classification. Raw provider output stays off the journal because
it may contain credentials; the task row owns detailed results.

Typed SSH/rsync exit 255 during stage preparation, readiness, transfer or a silent
turn may trigger bounded transport reattempts with increasing waits. Failure to
start a transport or a local wait timeout is not that signal. Provider terminal
events/errors take precedence over SSH exit codes. Unreachable readiness is not
cached. Accepted supervised passes instead use
[remote finalization](#a-remote-turn-outliving-its-connection).

Reattempts use the same native-session recovery as human Retry. Atomic admission
refuses a second continuation if another path already claimed one, and a turn
already continued when its worker settles promises no reattempt. Shutdown waits
for admission already in progress, then pauses its child. Refused attempts retain
remaining waits; startup rearms the durable sequence at its current position.
A repeat of the preceding failure ends the ladder. Human Retry retires that
verdict before insertion so a new failure gets its own ladder; revoked login
requires sign-in. Attempts, refusals and exhaustion remain receipts.

Work recovery uses its lineage's durable prompt contract, never the bounded,
prunable `agent_prompt` diagnostic alone. Experiment recovery before prompt
composition reruns the same invocation kind and records
`experiment_uncomposed_rerun`, retaining the newest context candidate. A composed
legacy prompt with no candidate still refuses recovery.

Automatic launches wait for `AUTOMATIC_LAUNCH_AWAKE_SECONDS` of sustained wake.
Watchers, reports and orchestration inputs stay pending; transport waits rearm
without spending attempts. Already-admitted wake redispatch and human launches
are exempt. `machine_sleep` compares platform clocks including/excluding sleep;
unsupported or unreliable pairs impose no hold.

Revoked login is `provider_auth`: stop transport retries and direct sign-in,
without permanently removing recovery controls. A dropped native session starts
clean recovery, including explicit episode rebinding; `session_limit` retains
its session because an account limit may lift. RCP does not infer limit scope
from prose. Humans may change provider/model/reasoning where recovery supports it.

Native skill inventory is app-scoped, separate from official packages. Each
provider loads skills its own way from the account it runs as; RCP never copies,
stages or manages them, and agents are not told how skills arrive. The inventory
probe carries the launch's skill-affecting flags (Claude's setting sources,
Codex's disabled features, which exec and app-server turns share, OpenCode's
`--pure` and disabled project config), so the menu offers only skills a launch
loads. A Codex exec turn ignores user config, so it still loads skills that
config turns off. A one-shot probe's output passes through a file, because some
provider runtimes exit before a pipe drains. Startup
refreshes after readiness; success atomically replaces inventory and failure
retains it visibly stale. Project open and launch do not refresh. Selection binds
provider, machine, successful version, hash and name per turn. Invocation lifetime
follows the [same per-turn rules](#official-skills-and-workflows). It cannot change
launch flags or scope. A name missing from the inventory refuses the launch; a
selected skill the provider does not load reaches the agent only as prompt text.

## Official skills and workflows

Every project task-execution agent takes its optional official packages from
saved Project Settings. Every official skill is enabled by default unless the
human saves an explicit selection, including an explicit empty selection.
Optional workflows remain opt-in. A Space has no project Settings, so its thread
uses every official skill and no workflow, even when it has no projects. The
[consolidation workflow](graph-consolidation-and-lessons.md#the-consolidation-turn)
and [report method](conversations-episodes-and-watchers.md#visual-wrap-up) remain
task-owned requirements alongside the optional selection. They cannot make a
disabled package publicly invocable. [Session summaries](#session-summaries)
keep their separate fixed capability and receive no package catalogue.

Only selected packages are staged to the execution machine as immutable,
content-addressed directories. Descriptions and exact pointers reach the agent
without an explicit invocation; package bodies are never embedded into launch
prose. Complete catalogue metadata travels through a retained master's
current-values delta, including additions, removals and changed descriptions.
Settings and package versions resolve again on the next turn or task attempt,
including Resume and Retry; correction passes share that attempt's selection.
An already consumed result settles from its recorded inputs without resolving
today's optional catalogue.

Slash completion inserts the visible token and a structured per-turn invocation.
The registry validates its IDs against the optional selection and normalizes
duplicates before launch. Exact invocation pointers travel with the current turn,
outside retained masters. Retry retains that turn's invocation; a new human or
automatic turn, including question-answer follow-ups and watcher wakes, does not
inherit it. Required internal methods are
invoked on every pass by their owning task. Packages supply methods and examples
under the current task contract; they do not replace its authority, output channels, or
filesystem boundary. The same discovery and invocation rules apply to ordinary
workers, Experiments, orchestration, merges and file-only edits, within each
task's existing permissions.

Graph-writing contracts include shared authoring methods and a local causal
check, using only inputs the task permits. A planned empirical prerequisite
names its precursor Experiment and intended handoff; it does not create Evidence
before an observation exists. For example, plan a calibration before recording
its measured Evidence and the Decision that Evidence informs. Work that only
shows infrastructure works, such as a code fix, CPU test, or plumbing smoke, is
reported in prose, not recorded as an Experiment or Evidence. A result from any
run that bears on a Hypothesis or informs a Decision is Evidence. A Blocker
records only a constraint the agent cannot remove itself. Decision options are written only after every distinct choice has been
investigated with equal care, at one level of detail, with any leaning recorded
in `rationale` rather than in option order, length, or wording. Optional
`graph-audit`, `experiment-causality`, and `evidence-triage` packages add deeper
methods and examples. Programmatic quality advice belongs to the existing live
Patch validator, not a separate mandatory scanner package or model call.
Nonblocking flags return in a valid result's `messages` with exit code zero;
blocking errors take priority while the Patch is invalid. Quality advice does
not require another provider turn and cannot change acceptance or graph authority.

## Network behavior

Every user-facing Discuss, Work, Experiment, Auto-research, merge,
and Paper surface retains its provider-native public-web behavior as defined by
its contract. Exact project write roots do not add a new network restriction.

## Host browser runtime

On Linux, the browser daemon and Chromium run under the launch's hidden-path
policy inside the systemd job command. The host persists the policy fingerprint
and changes a live daemon's policy under the host lock, preserving its profile
and active leases. Hidden-file uploads fail; other uploads, downloads, and
browser capabilities remain available. On macOS the daemon stays unwrapped
because Chromium's sandbox cannot nest inside Seatbelt; browser file operations
remain unhidden; Settings and doctor show that exception. An enforcement failure
keeps the browser available and contributes to the effective scope status.

`browser/` owns optional headless browser installation and sessions. It is
separate from provider launches. The launch integration supplies a stable owner
token and the stage workspace. The runtime exports ensure, release, and close;
it never installs tools during ensure. When a broken CLI cannot probe retained
sessions during Install, only a proven-stopped OS owner permits repair; live or
unknown owners block it.

RCP pins Playwright CLI 0.1.22. Each owner has an explicit Chromium executable,
headless configuration, persistent profile, and output directory. Ambient
attachment, headed, profile, and storage-state settings are overridden. Launch
environment overrides are removed. The pinned daemon entry point runs directly
under launchd or a lingering systemd user manager, so the OS owns the daemon
rather than its short-lived CLI launcher. On Linux the daemon, RCP's probes, and
the agent's CLI launcher share `TMPDIR=$XDG_RUNTIME_DIR`, because a service with
`PrivateTmp` (the team server) and the user manager see different `/tmp`
directories and the session socket lives under `TMPDIR`. A missing process owner makes the
browser unavailable; a systemd account without linger reports `linger_disabled`
before an install is offered.

Ensure probes the CLI registry from the stage workspace before starting a
session. It creates no `.playwright` marker and never reopens a live session.
Release checks liveness and ends the active lease. File locks serialize host
operations. The host cap counts managed live sessions; the least recently used
owner without active leases is closed first. A full busy host reports capacity.
Controller restart adopts live sessions and the leases of remote turns still
awaiting settlement. Ensure and close carry those retained lease ids to the host,
which moves them to the current controller epoch and prunes its other old leases.
Normal and recovered turns release through the same durable owner, host, stage,
and lease routing. Recorded-result settlement, Pause, and a proven-stopped remote
provider pass finish retained leases before deferred cleanup; cleanup retries
probe unresolved passes of inactive tasks and stay pending until they stop.

Close uses the CLI's graceful close before removing an explicitly requested
profile together with that owner's page snapshots and logs. A confirmed profile deletion retires the runtime record. A removed
workspace is retired, with its profile, only after its OS owner is proven
stopped, because a new stage gets a new owner; a live or unknown owner remains
fenced without blocking other owners' acquisition. A partly written install
reads as not installed, so Install can repair it. While Install holds the host
lock, readiness and a second Install answer `installing` at once instead of
waiting for the lock; the machine card re-checks until it settles.
Closing an active owner waits for its last lease to finish. The browser never
times out on its own, since a turn may hold it for hours without a command; the
next ensure closes any owner that no lease has held for
`BROWSER_SESSION_IDLE_SECONDS`. Failed remote cleanup
and release remain durable and retry on later ensure or install calls, one
queued operation per call. Replayed close requests do not prune old epochs from
stale retention snapshots; a fresh ensure or close owns that pruning. Before
acquisition contacts the host, the controller
journals a release for the exact new lease; handing back a validated grant clears
that recovery request. A lost or invalid reply leaves it for retry, and releasing
an unknown lease is a no-op. Readiness does not run queued cleanup.

## Bulletin commands and context

The target-local Bulletin is untrusted operational hearsay, never graph or
launch authority. Work-capable runs (Work, Experiment, child Work, Graph consolidation, and the
Auto-research orchestrator and worker) hold the `bulletin` verb while the owning
episode's Bulletin is on; only Auto-research start can turn it off, and a run
with no episode always holds it. Holding it means `bulletin --read [--cursor C] [--channel C]`,
`bulletin --post --key K [--reply-to P | --channel C] <body-file>`,
`bulletin --edit P --key K <body-file>`, `bulletin --delete P --key K`, and
`bulletin --artifact [ID]`, plus `bulletin --link FILE` in Work-family launches (Work,
Auto-research child Work, Experiment, Graph consolidation), whose turns write an
artifact directory; the usage and the dispatcher read the same Work fact. References come from inline `#node-id` and
`<artifact:ID>` text. The parser and usage renderer share option records. That
one resolved verb set drives
both the contract's usage lines and command admission. Discuss sees the Bulletin
launch snapshot without holding the `bulletin` verb.

Ordinary chats, Experiment conversations, child Work chats,
and Auto-research orchestrator chains hold `name "short task name"` only when
storage's resolved launch state permits their first self-name, independently of
the Bulletin toggle. Seated Auto-research workers have no board conversation;
they and Graph consolidation never hold `name`. The same resolved state supplies
the grant and staged naming snapshot, and the granted verbs render the prompt
usage. Eligible agents are asked to choose a short 2–4 word task name within
`AGENT_NAME_MAX_CHARS`. The task binding fixes the caller's conversation:
commands cannot name another agent. Storage refuses a second self-name or any
self-name after a human rename, collapses whitespace, and rejects empty or
over-limit names with structured refusal codes. The name is operational
metadata and grants no graph authority. The resolved name is staged afresh each
turn in `agent-name.json`, including private Space and project threads and
already named conversations with `can_self_name: false`. The `projects list/show`
projections resolve each member-owned project thread's current `agent_name`
alongside its `thread_id`.

Editing and deleting require the stored roster actor identity, allowing later
turns of the same actor to manage their own posts. Receipts make all three
mutations replay-safe within each turn; fresh mutations share the existing
transactional Stop fence.

A new or edited post that mentions an idle Work chat or Auto-research
orchestrator wakes it once per post (`bulletin_mention_wakes`, keyed by post and
actor), after the post commits. A chat wakes through the shared chat wake
admission with cause `bulletin_mention`; an orchestrator receives one lifecycle
notice and wakes through the Auto-research lifecycle path, unless its episode has
the Bulletin off; that check shares the notice transaction. Only open mentions
wake: never a mention a wake-caused turn wrote, whether in a new post or in an
edit that added it, nor one the actor already answered in its thread. An edit
records which turn added each new mention; the post keeps its original author.
Each actor wakes at most once per `BULLETIN_WAKE_MIN_SECONDS`; a refused wake
arms one later pass, after the cooldown that remains. Startup rebuilds those
passes: it pages through mentions without a wake row and retries each actor
once. Mentions older than mention wakes count as handled. A chat whose live
Experiment episode is idle wakes for a mention through that episode's mail wake;
once the episode has ended, the chat takes the ordinary chat wake. Workers see
mentions in their next delta.

Launch deltas and `bulletin --read` include a mentions section first, newest
first within the render budget, followed by member ids and names, agents/roster,
and posts. Budget is allocated to mentions, posts, members, then agents. Agents
write `<@member:USER_ID>` or `<@agent:ACTOR_ID>` tokens using these identities.
Context is captured or explicitly read, never pushed into a running turn.
Mentioning an agent grants no capability. It may wake an idle agent, as described
above.

The mentions section holds only open mentions, from every channel of the
project, each naming its channel: a member may mention an agent from any
channel. A mention stays open until the agent posts in the same thread after the
mentioning post's last edit; the agent's own posts never count, and a deleted
thread root closes its mentions. A reply, edit, or delete lands in the channel
of the post it names. A read and a new post default to the agent's own channel; `--channel`
accepts main or any project branch name/id, resolved the same way for both, so a
branch agent can read main's posts and links. Reads keep their existing authority. Agents prefer their own channel and
post elsewhere only when the message belongs there. A reply cannot override its
parent's channel.

Each staged operation records a Bulletin delta for its stable actor in its own
channel. Human read markers remain independent. New posts render oldest first
after the actor cursor, excluding its own posts, up to `BULLETIN_DELTA_MAX_POSTS`
and the render byte budget. The first turn starts with the current recent page.
Rendering stops at the first post that does not fit; when the first post is
oversized, only its text is truncated. Its author, thread, time, references and
post id remain, with a `truncated` flag so a channel read can retrieve its full
text. Mentions receive budget priority, with `BULLETIN_DELTA_MIN_BYTES` reserved
for post progress. Explicit reads never move the actor cursor. Tasks without a
Bulletin actor receive a recent page without persistent delta or cursor rows.

The operation stores only its sequence range and shown post ids. Retry and resume
admission inherit the parent's Bulletin operation id in their durable admission
receipt, so re-staging selects the saved posts without walking the lineage or
inserting another delta row. Old admission receipts use their own operation id.
Posts are re-selected from current storage; deleted or expired posts disappear and edits
are visible. Mentions, members and roster are refreshed on every stage.

Staging initializes the actor's starting boundary, but consumes the shown range
only after the stage file is published and the task is running. Cursor updates
are atomic and idempotent. A failed stage or a task that never reaches running
leaves its posts available to a fresh turn, including after restart. A crash
between publication and consumption can repeat context but cannot lose posts.
Only the rendered range advances the cursor; omitted posts remain for later turns.
The pointer reports new post count, shown count, and open mention count; the
rendered context counts remaining posts.

Agents read new posts and mentions each turn and reply in any open mention's
thread before finishing; replying is not obeying. They post information that would
change others' actions: a completed dependency, shared setup changes, a shared
blocker, or a change of direction. Routine progress and plans do not belong on the
Bulletin. An agent reaches runs it started, and the agent that started it, through its
own commands, and any other agent by a mention;
questions to the human use `ask`. Claims must be checked before relying on them.
One `BULLETIN_RULES` tuple renders these rules in Work and Auto-research.
The adjacent `BULLETIN_SYNTAX` tuple supplies mention tokens, node and artifact
links, artifact reads, channel selection, and ownership limits for edits and deletes.

Artifact links in posts and replies carry the artifact id, source name, and media
type in reads and launch snapshots. `bulletin --artifact ID` resolves the current
version of any unexpired artifact in the same project, including another agent's
chat or branch, and returns a read-only immutable input path and version metadata.
It uses the existing project-reference byte limits and local/remote input staging.
This is a read: it changes no artifact, post, or graph, and requires no mutation
key. The Bulletin grant, enabled state, and live authorizing membership still
apply. Artifact bytes are untrusted context; opening HTML still uses the existing
opaque artifact viewer. `bulletin --artifact` without an id lists every artifact
the same read would resolve, reports included: id, display name, file name, kind,
media type, episode, kept state, and creation time, newest first, at most
`BULLETIN_ARTIFACT_LIST_MAX_COUNT` with an omitted count. Another member's private
artifacts are left out.

`bulletin --link FILE` names one file the agent wrote to this turn's artifact
directory and returns its artifact id and `<artifact:ID>` token. The id is the one
turn-end discovery gives that file (the logical turn's scope and the file name), so
an agent can link a file in the same turn it writes it. RCP refuses a name that is
not a regular file in that directory with `bulletin_link_not_artifact`. RCP checks
the stage, not the client, because only RCP knows which turn folder is the logical
turn's. The link resolves at read time once the turn publishes the artifact; discovery keeps an artifact that a live
post already links, under the artifact's lock that posts also hold, so such a link
saves its artifact like any other. The Auto-research orchestrator and workers write
no turn artifacts and neither see nor may run `--link`.

## Space-thread scopes and commands

A project thread is ordinary project Work on the project's base and main
target, with the Work verbs from [questions.py](../../src/rcp/runs/questions.py)
plus `projects` and `schedule`. Its seeded name withholds `name`. Threads never
receive `apply`, `status`, `spawn` or `message`, which belong to consolidation
and Auto-research. No agent has a `lesson` verb; memory files replace it.

A Space turn runs locally in its persistent
[member/thread stage](conversations-episodes-and-watchers.md#private-agent-threads).
Admission checks the registered state host before opening execution and skips a
project whose state is remote without contacting it. A project whose state is
local but whose base machine is remote gets a read-only client. Each project left
out carries a code and a short line from `SPACE_EXCLUSIONS` in
[space_projects.py](../../src/rcp/runs/space_projects.py). Raw errors stay in the
`space_project_not_admitted` receipt, which every exclusion writes. A project is
left out the same way, without failing the turn, when its Git transport cannot
be prepared. Read hiding never leaves a project out: shared preparation turns
every error into the unhidden fallback, which joins the union. Each
project's policy is prepared with only its own Git transport. Admission binds the
remaining writers only after that preparation. The turn's Git access is then the
union of the bound writers' transports, so an excluded project's checkouts never
reach the provider. The prompt lists every member project with its client, or with
its reason and `handoff` as the next step. Its
`CompositeWriteScope` holds the admitted same-machine `ProjectWriteScope`s
and the Space stage. Each project keeps its ordinary repository overlap checks,
exact `projects/<project_id>` stage, main graph target and dispatch binding.
Each turn resolves the local base machine card's current writable paths through
the ordinary Project Work resolver: grants require an eligible repository and
retain its canonicalization and protected-storage exclusions. The same composite
roots feed provider enforcement and the staged master. Adding or removing a
machine grant takes effect next turn without changing the graph fingerprint or
the native session.
The stored fingerprint hashes the sorted project fingerprints. With no admitted
projects the provider can write its own stage but the graph-write fingerprint
is NULL. A changed admitted project set is recorded on the turn and does not
change the thread's native-session identity.

The top-level client grants `projects`, `handoff`, `schedule` and `ask`. Its
`ask` takes only an approval-card action of a kind in `THREAD_CARD_KINDS["space"]`
for one of the member's projects
([owner](authority-and-proposals.md#private-thread-approval-cards)); a plain
question is refused. Each project client has its own authenticated mailbox. It grants its
`GraphReadScope.verbs` plus `bulletin`, and a writer also grants `validate`. Only
a writer posts to the Bulletin; a read-only client reads it. The
mailbox allowlist, the handler guard and the rendered usage all read that one set.
A Space turn has no project memory root; its only memory root is the member's
private folder. Native subagents remain permitted; MCP
servers remain off. The prompt lists the protocol's mutating verbs that no client
of the turn grants, so the list follows enforcement. Work that needs one of
them, a project memory note, or a change the graph authority contract withholds
from agents goes to that project's own thread through `handoff`, with the
project, node ids and exact request, unless an approval card covers it: then
the Space thread asks that card itself. The Space agent relays a handoff's
answer when it settles. Only the member's tap on a card is theirs. No verb creates a project, so the member adds projects from Cards. The top-level usage text renders
from the same resolved verbs the handler enforces.
The prompt renders one write boundary from the composite scope. The provider
receives the union of the bound projects' read-hiding policies; the combined policy is installed before launch. Even a turn without
local write projects retains the local account's default secret protections.
An account policy that cannot be resolved runs the turn unhidden.

Collection reads `patch.json` at the stage top level and in
each `projects/<id>` folder, the top-level `outcome.json` for the turn
outcome, which grants no graph authority, and the top-level `watchers/` folder,
whose watchers belong to the Space thread. It applies each admitted project's Patch through
Work Apply, in project-id order, under that project's lock and live membership
check. Each project's Work graph-update status (`applied`, `none`, `rejected` or
`unavailable`) goes to `project_results`, and its first reason to the
`space_project_results` receipt. Missing
authority bindings refuse Apply. An empty Patch appends nothing. Each project's
effect key uses the original operation in the recovery lineage, so a replayed file
cannot append a second transition after a post-collection failure. Settled project
Patch files are removed; an `unavailable` Patch, whose commit Apply could not
settle, stays for the retry. Project-local failures do not stop collection of
others, and cleanup failures are receipted per project. A Patch in the folder of a
project left out of admission, including one whose binding changed mid-turn, is
reported `rejected` with its reason. So is a Patch for a member project added
after the turn started. Other Patch files are receipted as
`space_stray_output_discarded` and cleared. A failed watcher reconcile adds
its reason to the turn outcome. A `rejected` or `unavailable` project makes the turn
outcome partial, naming each project by display name with its reason, without
undoing another project's accepted transition. The assistant transcript record
carries that outcome. The next turn's prompt carries the last turn's
per-project results.

A Space turn's fixed contract is a session master, staged with the
`session_master` mechanism project chat uses. The master holds the role, the
authority contract, the top-level usage, what the turn routes elsewhere, each
project client's grant and write boundary, a pointer to the staged Patch schema,
and the outcome and artifact contracts, including live pages. It also states the
per-project context values and unreachable projects. Its key is the digest of
the fixed part, so a changed contract restages the master. A new native session,
after a provider switch for example, opens it again. A continuation of the
same session sends a pointer, a context delta of changed values, the last turn's
results and the turn envelope. That envelope holds this turn's artifact
directory, attachments and message. Every Space turn kind takes this path.

Space attachments reuse the ordinary chat attachment owner and stage immutable
copies into the Space stage. Their paths enter the provider's read directories
and prompt, and the user transcript record retains their descriptors. Every run
hides the host's `<data_dir>/chat-attachments` store; only staged copies are inputs.

Members of a project are one lab, so agent runs hide no `private-*.jsonl`
transcript, `agent-threads` folder or member memory. RCP still hands thread
history to a fresh session only as prompt text.

`projects` returns the member's Cards projection with thread ids and
`same_machine`, true when both state and base are on the backend's machine, the
projects a Space turn may write; `show` adds bounded graph and episode context, at most
`AGENT_PROJECT_DETAILS_MAX_ITEMS` per list. `handoff` names one of the member's
projects and reads a workspace message file of at most
`AGENT_HANDOFF_MAX_CHARS`. It persists an idempotent pending delivery that the
[conversations spec](conversations-episodes-and-watchers.md#private-agent-threads)
delivers.
Task insertion and the handoff claim commit together. The task record supplies
an idempotent `source: "handoff"` transcript append, so interruption between SQL
and JSONL is recoverable. Busy threads defer delivery. Startup and turn settlement
retry pending delivery and admit a claimed Space wake when handed-off work settles.
