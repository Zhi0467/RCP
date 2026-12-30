# Paper, artifacts, and viewing

This spec owns the shared paper, coaching, artifacts, report versions, interaction,
shared comments, storage, and repository previews. [Interface design](interface-and-visual-design.md#artifact-viewer)
owns the panel layout. [API projections](api-web-and-desktop-projections.md#artifact-viewer-and-run-inventory)
owns viewer and run payloads. Models live in [paper](../../src/rcp/paper/models.py),
[artifacts](../../src/rcp/storage/artifact_models.py),
[comments](../../src/rcp/comments/models.py), and
[live artifacts](../../src/rcp/live_artifacts.py). Limits live in `limits.py`.

## Shared paper

Paper is a member-authored file tree containing Markdown, LaTeX, Typst,
bibliographies, figures, and other files. It is non-authoritative and separate
from graph and research inputs. Paper text never becomes graph state. There is
no main file. Preview begins with the file being read. A paper may link one
GitHub repository ([GitHub sync](#github-sync)).

### The folder is the Paper

The Paper is a folder of plain files on the project's base. Members and
[Paper chats](#coach) edit the same files. There is no published copy, staging
area, or change card. The local folder is `<data_dir>/paper/<project_id>/`; an
SSH base holds it at `~/.rcp/paper/<project_id>/`. Both sit inside
`rcp_owned_paths`, outside every repository and `.research`, like
[project memory](graph-consolidation-and-lessons.md#memory). Project identity
changes move the folder and project deletion removes it, as they do memory,
with any interrupted install's staging. A transfer's source removes its folder
once the project retires there. Restore writes the archived folder only into an
empty folder, and never onto a kept SSH base, whose folder stays as it is.
**Why:** one copy cannot drift, and agents read and write what members see.

[`folder_io`](../../src/rcp/paper/folder_io.py) owns file access. It is
stdlib-only, runs in-process locally, and ships over SSH. A scan reads stat data
only and skips a code-defined ignore list: editor swap files, `.DS_Store`,
`__pycache__`, and LaTeX and Typst outputs. A symlink, hard link, or special
file is skipped and reported; the tree shows it as unsupported, and a tracked
file that becomes one leaves the editor. A file over `PAPER_MAX_UPLOAD_BYTES`
is unsupported the same way: every scan and read, local or over SSH, skips its
bytes, so it never reaches History or a turn's list. A text file over
`PAPER_MAX_DOC_BYTES` is binary: it lists, downloads, and joins a turn's list,
but never opens in the editor, and an open file that grows past it leaves the
editor like any kind change. Writing an existing file swaps a temp
file in atomically. When the swapped-out file changes after the swap, its bytes
merge as a foreign write; swapped-out bytes RCP already knew return at once, and
a hard-linked one returns nothing. A new file is created
without replacing anything.

SQLite keeps identity, caches, and history. Losing them loses no content.

- `paper_files` maps each stable `file_id` to its path and kind. Comments and
  editor documents target the `file_id`. Scans rebuild it, and the disk wins.
- `paper_doc_states` is the editor's buffer cache, with the hash of the disk
  text it equals, so browser caches still match after a restart.
- History versions and their blobs are snapshots of the folder. Restore writes
  files.
- `paper_state.revision` is the per-project counter. Every save and every scan
  that finds a change bumps it. A past state is addressed by `version_id`. Raw,
  preview, and compile requests without one read the current folder.
- `paper_turn_files` holds a Paper turn's changed files
  ([change list](#a-turns-change-list)).

### Editing

Each text file is a shared live document. Concurrent edits merge without personal
drafts or concurrency refusals. The owning RCP process holds the live documents,
including those for SSH bases. One loop per project in
[`PaperLive`](../../src/rcp/paper/live.py) loads, saves, and reloads them.

- **Load.** When the cache's hash matches the disk text, the editor uses the
  cache. Otherwise it replaces the cached text with the disk text, so the disk
  wins.
- **Save.** About a second after typing stops, when a file's last viewer
  leaves, and before a History version, the loop writes the file, then the
  cache, then acknowledges. Only acknowledgement means an edit is saved, and it
  means on disk. Disconnected browser edits wait.
- **Reload.** While a file has viewers or a Paper turn runs, a poll scans the
  folder. It hashes only paths whose stat changed and reads a file once its stat
  stays stable for one interval. `PAPER_POLL_SECONDS` and
  `PAPER_REMOTE_POLL_SECONDS` in `limits.py` set the local and SSH intervals.
  `PAPER_POLL_MAX_FILES` and `PAPER_POLL_MAX_HASH_MB` cap each poll.
- **Merge.** A disk hash that differs from the last known text is a foreign
  write. An open file merges three ways: the base, the buffer, and the disk. The
  buffer wins overlaps, so the human's text wins. Viewers receive the result as
  an ordinary live update. Any change bumps the `paper` watermark.
- **Merge base.** During a Paper turn, the base for a path is the agent's
  previous write in that turn, else the turn-start version. Human edits the
  agent never saw always count as the buffer's side. For a binary file the
  agent's bytes win, unless a member uploaded that path during the turn; then
  the member wins and the turn lists a clash.
- **Delete and rename.** A foreign delete or rename of an open file whose buffer
  changed since its base is a clash. The file is recreated. Otherwise the change
  is accepted. A vanished path and a new path with the same hash in one scan are
  a rename and keep the `file_id`. A timed poll reads a new path with the
  vanished file's inode and size at once, so it sees the rename too.
- **Outside a turn.** A foreign write still merges with the human winning. The
  next Paper turn lists it as outside a turn, one row per path, and never uses
  it as a merge base.

**Multi-file writes** are tree actions, upload, rename, History restore, and
Paper Git apply. They write through the save in path order, so only agents make
foreign writes. Each file merges three ways: the base is what the operation read,
theirs is its result, and ours is the disk or buffer now. Overlaps go to the
operation for member actions and to GitHub for Paper Git. Other keystrokes
survive. An I/O failure stops and reports the files written; a rerun is
idempotent.
**Why:** acknowledged keystrokes must survive crashes, and a slow agent must
never overwrite typing.

The editor locally refuses edits that exceed the advertised per-document limit.
It flashes red and stays editable. A server refusal ends that connection and
shows a red edge with Retry. A refusal caused only by rate limits retries
automatically. Deletion, maintenance, and transfer pause live Paper.
[Socket admission](../../src/rcp/api/paper_live.py) owns retryable and permanent
close codes. It accepts the connection before closing so browsers see those codes.
A failed stop or ended maintenance resumes live Paper. Restore and import write
the folder; the editor loads it on the next visit.

Stable file ids survive renames. File, folder, and root menus offer the applicable
Create, Upload, Rename, Download, and Delete actions. Folders exist through file
paths, so empty folders are browser-local. Folders start folded. Each browser
remembers which folders it opened, per project, and opening a file opens the
folders above it. Renaming or deleting a folder is one multi-file write.
Downloading a folder produces one zip. Desktop uses native save
dialogs. New and uploaded files open immediately. Typing focus waits for the
selected file's editor; an older editor cannot consume that request. Choosing
Preview or Coach cancels pending editor focus. Replacement uploads require
confirmation. The Files tree and the editor each have a split that retains a usable
width and the browser's preference. They support keyboard resizing and omit the
divider when stacked.

Deleting a file with unsent peer text keeps that editor read-only with Recreate.
Otherwise, deletion selects another file. Hidden deleted files with unsent text
remain behind a red icon across reloads until recreated. Restart pauses the editor
without unmounting it or losing typing. Refused or inaccessible unsent text remains
downloadable. Leaving with unsent text asks first. An early connection close never
discards it. One path rule reserves `.git` and `.publish` for editing, backup, and
transfer. Uploaded binaries deduplicate by content hash. Unknown text types
preview as source; unknown binary types download. Raster images and SVG display
inline as images. SVG loads only through `<img>`, where it runs no script, and
the raw route serves every file under a sandbox policy that allows inline style
and nothing else. Text HTML previews inside the agent
artifact sandbox (see Preview); binary HTML downloads. Paper files never execute as
same-origin documents.

An older database or state migrates at startup, once per project, after
machine cards settle and before recovery. A project whose SSH base misses a
short probe is left for its first Paper open. A project with neither SQLite Paper
rows nor a `.research/paper` publication is only marked. Migration writes the
saved snapshot with each text file's unsaved editor edits applied, else the
publication, into a sibling temp folder and renames it into place. Paths that differ only by case get distinct names, and paths the
scan would hide are logged. It folds unsaved editor updates into the cache and
keeps the old `file_id`s. A legacy draft replaces the published
`introduction.md` only when it was based on that text. Whatever the folder did
not take, the publication or a draft, stays as a named History version.
It clears legacy draft holds and drafts. It settles queued or running old Coach
turns as interrupted and rejects pending change cards, each with a notice. Old
Coach turns show as static transcript text. It then removes `.research/paper`
and records `paper_migrations`. A crash resumes at the first unfinished step.
Paper from before the file tree becomes `introduction.md`. Until a project
migrates, body collection keeps the bodies its saved tree names.

History checkpoints editing bursts and explicit requests. Before deletion,
folder rename, replacement upload, or restore, it also checkpoints a folder state
not yet covered. Restore and text upload change only the differing span to
preserve peer positions. Identical text is a no-op. Per-file restore is a new
live edit. Automatic versions form a bounded ring. Named versions have count and
byte quotas. They refuse new names instead of evicting old versions or blocking
edits. Members may delete named versions. Deleting automatic versions is refused.
Pruning keeps every version a `paper_turn` receipt of an existing chat names,
and the running turn's start version. The receipt holds only the two ids, so
it never passes the receipt cap however many files a turn changed.

### Preview

Markdown renders in the browser with images from the paper tree. Raw HTML renders
through GitHub's sanitizer allowlist, so a centered `<img>` figure shows as on
GitHub and scripts, styles, and event handlers are dropped. Paper links open
the editor. HTTP(S) links open a new tab. A `#heading` link scrolls to the heading
with that GitHub anchor. Other links are inert. Large files render
after typing pauses. Typst runs in the browser with a compiler and fonts downloaded
by the backend and pinned by hash. The compiler includes Typst's HTML feature, so a
paper that branches on `target()` or uses the `html` module still compiles to PDF. The Coach is told to
check Typst with the same feature on, so its own check matches the preview.
LaTeX runs hash-pinned Tectonic on the backend
with `--untrusted` and bounded time, output, and concurrency. Opening a Typst or LaTeX
preview installs a missing compiler once, with progress shown in the pane. A failed
install shows its error in the pane with Retry, the only way to install again. The machine Dependencies panel reports host programs only. Compilation changes
no state and is available to members. Identical concurrent requests join. A newer,
different request cancels the project's older request and shows Retry, as does a
failure that never reached the compiler. Previous
PDFs remain readable within retention. An uploaded PDF renders in the in-app PDF
viewer, with Download in the panel header and area comments, but without SyncTeX.

Returning to Paper reopens what the member left there: the open file with its
cursor and scroll, the Preview or Coach panel, and the coach chat they were in.
A link opens its file once, so it never overrides a later choice.

Preview selects the one compile root that reaches the open file. A LaTeX file
with its own `\documentclass` is its own root, so the file the user is in
compiles even when another root inputs it. If no root or multiple roots qualify,
it shows candidates. A chosen root is accepted only while it reaches that file.
LaTeX compiles with SyncTeX; the backend parses it beside the result into each
tree file's first PDF page and height per source line, bounded in `limits.py`.
After each compile and when the cursor settles, the PDF scrolls to the open
file's line, so a section opens at its own page rather than page 1. Typst and a
LaTeX file outside the map keep the per-root remembered scroll. The reverse holds
too: double-clicking a word in a Markdown, plain-text, or mapped LaTeX preview opens
its source file in the editor with that word selected, found within the lines the
clicked block renders from. In an HTML preview the page reports only the word and
how often its text showed that word before; the editor takes the same occurrence in
the source with markup and scripts blanked. Text a script writes can shift the
count, and a missing occurrence takes the last one. While the editor holds unsaved
edits the page shows an older text, so the word is looked up in the newer text and can
select another occurrence. The preview's actions
(root choice, Download) sit in the panel header beside the Preview and Coach switch,
so the PDF starts under it. A compile error shows its log in the pane, each location in
bold, over the last good PDF when there is one so the pages do not move. Its one action,
Fix with Coach, sends the log and the open file's path to the open Coach chat as the
member's message, exactly as if typed there, and switches to the Coach. Typst errors
identify the path, line, and message. Tectonic has no OS sandbox. Its `--untrusted` option
disables shell escape, but absolute inputs may expose any server-user-readable
file in the member-only PDF, including agent-hidden files. This follows the
[team trust model](server-and-machine-operations.md). Agent launches cannot read
the preview.

A text `.html` or `.htm` file previews its saved page through the inline artifact
shell and the same opaque sandbox and CSP as agent HTML
([sandbox rules](#answer-and-artifacts-are-independent)). It never runs as the top
document. Relative PNG, JPEG, GIF, WebP and SVG images resolve against the HTML's
Paper directory, and a site-root path such as `/images/a.svg` against the Paper
root, as Jekyll writes them. They are inlined from the same captured saved revision. Lookup
decodes the path once, ignores queries, retains SVG fragments and refuses paths
outside the Paper tree. It never reads arbitrary server paths or fetches URLs.
Admission checks metadata before reading bytes, deduplicates source reads and
counts every expanded reference against the limits in `limits.py`. Missing,
unsupported and oversized figures produce a bounded warning on hover in the
panel header. Other resource references still pass through the ordinary sanitizer.
Paper and HTTP(S) links do not open because the frame allows no popups.
A `#id` link scrolls the page to the element with that id or name. A leading YAML
front matter block, from a first `---` line to the next `---` or `...` line, is
hidden in HTML and Markdown previews, which show only the body; the editor keeps it.

On entry and when the saved Paper revision or HTML bytes change, the preview
checks its member-only `/preview/state` route and hides the prior page behind
loading until current state arrives. A failed check keeps the page hidden and
offers Retry, which starts another check. Its dependency key includes the HTML and
referenced image identities, paths, bytes and availability. A changed dependency
loads the captured revision; unrelated saves preserve the loaded page, scroll
and state. Obsolete reads are aborted. Reopening checks current state again.
The author's page takes no app theme, and changing theme never reloads it, even
after unrelated saves prune its captured revision. Explicit historical URLs
remain subject to ordinary retention. Unsaved typing does not reload it.

HTML text uses the packaged shared KaTeX addon for `$$...$$`, `\[...\]`,
`\(...\)` and `$...$`, with display delimiters tried first. Code, styles,
scripts and existing KaTeX remain untouched; escaped or unmatched delimiters
remain literal. Delimiters do not cross HTML elements. The renderer uses chat's
untrusted-math options, inline fonts and no external service or server Node
process. A missing renderer is an explicit preview failure. Authored script
errors remain visible through the existing private error channel.

The header has a zoom slider and a percentage that resets to 100%, from 50% to
200% in 5% steps. Zoom transforms the existing viewer without reloading it, persists while
that file stays open and starts at 100% for another file. It clears a selection
while preserving the comment draft. Making previews artifacts was rejected:
artifacts are versioned deliverables with their own chat, while Paper follows
saves and its other previews need source links and tree images.

### Commenting on the preview

A text selection in the preview offers the shared Comment button and composer,
placed at the selection; inside an HTML page the page reports the selected
text and where it sits, so it needs no mode. A drawn area, or a selection made in
an HTML page's comment mode, opens the window directly. While a comment window is
open, a selection offers no Comment button. Text selects natively, also on touch,
except inside an HTML page, which takes a mouse or pen. With a mouse or pen, a drag
that starts off text draws an area on a PDF page or image. An area on an HTML page
needs comment mode, a toggle in the panel header that starts on for each file
shown, as the artifact viewer's does; turning it off hands drags back to the
page's own scripts. The zoom slider runs on doublings, so 100% sits in its middle; it shows on
hover or focus, and always at phone width.

Comments on a Paper file are [shared threads](#shared-comments). Each comment
records its place as the anchor's `where`: path and line for Markdown and plain
text; the compile root, or an uploaded PDF's path, and page for PDFs, plus "near"
a source line from reverse SyncTeX when the compile has a map, which is
approximate because the map keeps one mark per line; path for images and HTML. An
area adds its place as percentages across and down: of the PDF page or image, or
of the visible part of an HTML page, which is approximate. A long location is cut
at its length bound, so the trailing approximate source line goes first, possibly
mid-part. A location carries no
revision, so after later edits or a rename it can point at the wrong place with no
signal; the quote is what names the text. Recording a revision was rejected:
the Coach reads only the current folder, so it could flag drift but not find the
old place.

The comments pane opens only from the toolbar's Comments button or a clicked pin,
and its header's fold button hides it again. Posting a comment or following a
comment link selects that thread and leaves the pane as it was.

A PDF area quotes the text-layer text inside it. An HTML area quotes the label, or
else the text, of up to eight elements mostly inside it, or of the element that
holds it, which can reach past the area. One with neither quotes "Selected area",
so an area over a figure in a Typst PDF, or on a LaTeX page outside the map, names
only its page and place. The HTML frame bounds each text and element itself, by
bytes and without a marker. A quote longer than a quote allows, joined area
or native selection, is cut without a marker.
[Comment models](../../src/rcp/comments/models.py) own these bounds. Areas never
send pixels: the Coach reads the source files from the folder, so text and
place are enough, and a crop would add an upload to every comment.

Cancelling the selection inside the HTML frame, including Escape there, leaving
comment mode, or showing another file closes the comment window opened from the
preview and keeps its text for the next selection; a new area or HTML selection
carries it over. Escape or Cancel in the window discards it. A reload of the HTML
frame keeps an open comment window, since its quote and place are already taken.
Comment saves the thread and docks it at the member's Coach composer, whose next
message sends it as message text, never as artifact context
([sending](#sending-threads-to-an-agent)).

The preview has no keyboard Comment button. Every Paper file takes whole-file
comments. A click or tap picks an HTML element, and on touch a long-press drag
draws an area. An HTML page runs scripts written by any member or the Coach in each
viewer's browser under the sandbox rules, and its quotes come from the page
itself.

### GitHub sync

A paper may link one GitHub repository, branch, and folder. The link belongs to the
project, and any member may push. The Paper folder stays the truth. The
repository is a transport copy. It lets a
co-author work from a clone, or from an Overleaf project linked to the same
repository. [`PaperGit`](../../src/rcp/paper/git_sync.py) owns the mechanism,
[`PaperGitLink`](../../src/rcp/storage/paper_git_links.py) the record, and
[the routes](../../src/rcp/api/paper_git.py) the member actions. Limits live in
`limits.py` as `PAPER_GIT_*`.

**Linking.** The repository is `owner/name`; a pasted GitHub URL, with or
without `.git`, or an SSH address reduces to it. It always resolves to GitHub
over SSH. RCP generates one deploy key per paper and shows the public half. A member
adds it to the repository with write access and presses Link. The backend then
proves the key can write with a dry-run push that creates nothing on GitHub,
and runs the first pull. The branch is optional. A blank branch becomes the
repository's default branch at Link. An empty repository gets `main`, which the
first push creates. A typed branch that GitHub lacks is refused when the
repository has other branches; the error names up to five of them. A failed
probe, refusal, or first pull returns its message and keeps the link pending.
Asking again for the same pending repository and branch returns the same key.
Changing them, or keying a linked paper, needs Unlink first. A relink always
makes a new key, because GitHub refuses a deploy key already attached to
another repository. Without `ssh-keygen`, linking is refused with the reason.

**Folder.** A link syncs the whole branch, or one folder of it that becomes
the Paper root. The second step of the dialog picks it, after the key is on
GitHub, because listing needs the key. A full-width button names the folder,
or the repository for the whole branch, and opens a two-column browser of the
branch's folders with a breadcrumb path; clicking a folder chooses it. The
backend fetches the branch with the pending link's key and lists one folder's
subfolders, bounded by `PAPER_GIT_FOLDER_ENTRIES`. Link carries the choice. The
folder is a repository-relative POSIX path with no empty, `.`, or `..` part
([`folder_path`](../../src/rcp/paper/git_sync.py)). A branch head must hold it
as a directory whenever the head is new to the paper; an empty repository
counts as an empty folder, which the first push creates. Changing the folder
of a linked paper needs Unlink first. A link from before folders syncs the
whole branch.
**Why:** a paper written in the project's code repository would otherwise put
the code tree in the Paper, and pushing Coach's edits to those copies would
collide with the checkout other agents work in.

When the repository is one of the team project's own repositories, ready,
write-verified and checked out on the backend's machine, the paper borrows
that repository's deploy key instead
([`shared_deploy_key`](../../src/rcp/paper/git_sync.py)). Linking then skips
the key step and goes straight to the folder and Link. The link records the repository alias, not
the key, so a re-keyed repository keeps working, and Unlink never removes the
shared key. A repository on another machine, a different repository, and
personal projects keep the paper's own key.

RCP ships GitHub's SSH host keys and trusts nothing else: no operator step and
no trust on first use. **Why:** a personal space has no operator. A GitHub host
key rotation therefore needs an RCP release, and the failure says so. Git runs
with no user or system configuration, no hooks, and no stored remote.

**Storage.** Each linked paper has one bare repository, its key, and scratch
space under `<data dir>/paper-git/<project id>/`. Nothing is ever checked out.
**Why:** remote content is untrusted, and without a checkout there are no
symlinks, submodules, or case collisions to defend against. The directory is
[hidden from and protected against every launch](providers-and-containment.md#cooperative-project-write-containment).
Fetch is shallow and takes the one branch. A repository over its disk limit
stops syncing with a stated error.

The link is machine-local, like the key. Backup and transfer never carry the
directory. Transfer carries no link. A backup's database keeps the link row,
and the missing-key check below removes it after a restore. A restored or
transferred project arrives unlinked. Project deletion removes both. A link
whose key file is missing at backend start is removed, and the backend logs
it. A paper directory without a link is removed at backend
start. An older database opens as not linked.

**Pull is automatic.** The backend checks each linked paper that has a live
editor, on a fixed interval, and once when a member opens the workspace. A
paper nobody has open is not fetched, so remote edits never apply unwatched. A
check that finds the same remote head changes nothing.
A pull that fails before the merge applies changes nothing. One that fails
after its clean edits applied keeps them and does not advance the synced
commit. Either way it records the error on the link and waits before that
paper is polled again. Network Git runs outside project admission, so a
slow remote never blocks Paper work. The merge and the link writes of a successful sync take it.
An empty repository counts as the empty tree, and the first push creates the
branch. Before the first sync, a branch missing from a repository that has other
branches refuses the pull and names them; the branch menu switches to one. A
branch that vanishes after a sync refuses the pull and keeps the Paper, and so
does a new head without the linked folder.
**Why:** treating a vanished branch or folder as empty would delete every synced file.

Every sync reads only the linked folder. Paths in the merge, the skipped
list, the Changes list, and diffs are relative to it.

**Merge.** The merge is path-wise over three versions of each file: the base
both sides last agreed on, the remote head, and the live Paper file. It never
reads Git history, so a remote force-push is only a different remote version.
Bytes pass through unchanged. A remote rename is a delete plus a create.

| Paper vs base | Remote vs base | Result |
| --- | --- | --- |
| any | same | Nothing. |
| same as remote | any | Nothing. |
| same | changed or added | Take the remote file. |
| same | deleted | Delete. |
| changed or added | changed or added, both text | Three-way text merge; GitHub wins overlaps. |
| changed or added | changed or added, binary or kinds differ | Take the remote file. |
| changed | deleted | Delete. |
| deleted | changed | Take the remote file. |

**GitHub wins overlaps.** Results apply as one
[multi-file write](#editing) by the actor `github`, after an automatic History
version that serves as the undo point. Text edits apply as minimal
replacements, so co-editors keep their cursors and keystrokes outside an
overlap survive. A merged text over the document limit takes the GitHub file
whole.
**Why:** the co-author already pushed; History keeps the Paper side, and a
second review queue would duplicate the turn change list.

**Entries Paper cannot hold.** Every pull judges the whole remote tree. It
skips, with a reason, an entry whose path Paper refuses, a symlink or submodule,
a file over the upload limit, and a new entry that would break a
Paper tree limit or collide with a local file or folder. Entries are judged in
path order, so the skipped set is stable. One bad entry never blocks the rest.
Push carries every skipped entry through unchanged. An entry that later fits
arrives as an ordinary remote file.
[`entry_reason` and `tree_reason`](../../src/rcp/paper/git_merge.py) own the
reasons.

**Push is manual.** A linked paper's file sidebar has Files and Changes tabs.
Changes lists the changed files and ends with
the commit message and Commit & push. Commit and push are one step, because Paper
keeps no local commits. Clicking a changed file shows its line diff against the
synced commit in the editor pane, bounded in `limits.py`; a binary file shows
none. The commit holds every Paper file plus the skipped
entries. A folder link writes them under the folder and keeps everything
outside it as the remote head has it; an empty Paper removes the folder. Its author and committer are that member. Its parent is the synced
commit, and it is never forced. Push sends what Paper holds. After a restore
to a version from before a pull, the changed-file list shows the co-author's
edits as removals, and pushing removes them on GitHub.

Push first fetches and merges the remote head.
**Why:** a commit built from a Paper that has not merged the remote head would
revert the co-author's work.
It then refuses with:

| Reason | Meaning |
| --- | --- |
| `collision` | A Paper path equals, contains, or sits under a skipped entry's path. |
| `retry` | The merge before the push failed. |
| The real cause | The fetch failed, or GitHub rejected the push twice. |

A rejected push refetches, merges, and tries once more before it reports
Git's message.

The Changes count compares the tree a push would send with the synced commit's
tree. An edit typed and then undone leaves no count.
The Git pill shows only the branch, so unpushed edits never read as an alarm.

**Branches.** The pill opens the repository's branch list, read from GitHub.
Switching moves the project's link to that branch and runs an ordinary pull
against it, keeping the old synced commit as the base. Files Paper left
unchanged take the branch's version, files only on the old branch go, and
unpushed edits carry over through the three-way merge, with GitHub winning
overlaps. The switch changes the branch for every member. A switch to a branch
GitHub does not have is refused.
**Why:** the merge already treats a different remote version like a
force-push, so a switch needs no second merge path.

A new branch starts at the synced commit and becomes the link's branch. Paper
does not change, and the next push goes there. A name GitHub already has is
refused.

**Unlink** deletes the link and the directory. Paper files stay.

Anyone who can write to the linked repository can put text into Paper, where
every agent reads it. Linking gives repository writers the trust of a member
typing in Paper.

### References

The paper's `.bib` files are the reference library. There is no other reference
store and no lookup service. The browser parses every `.bib` file in the tree
and reloads one when its content changes. A malformed entry shows as unreadable
and never hides the rest of its file. A key defined twice is marked duplicate.

The References panel is read-only. It folds under Files with a count, groups
entries by file, and filters by search. Choosing an entry opens its card beside
the row and inserts a cite at the cursor in the open file's syntax:
`\cite{key}` in LaTeX, `[@key]` in Markdown, `#cite(<key>)` in Typst. On a
phone the list is the Refs view, the card opens full width under the row, and
choosing an entry only opens it. The card shows the reference's title, authors,
venue, and year, as the editor's hover card does, and names the `.bib` file, which
opens at the entry. The chosen row stays highlighted while the card is open;
Escape, a press outside, or the row again closes it. Hovering a cite key in the
editor shows the same card, or says the key is unknown. Clicking a known cite key
opens its card in the list.

Adding, fixing, deleting, and checking references is [Coach](#coach) work.
The edits show in the turn's [change list](#a-turns-change-list).
**Why:** verifying an entry against its source needs the network, and every
`.bib` edit stays reviewable like any other file change.

### arXiv export

Export produces a source ZIP of the LaTeX file being read. Paper has no main
file, so that file is the root. The archive holds every file in the root's
folder and below, at paths relative to that folder, without Markdown, Typst,
and HTML files.
**Why:** arXiv compiles from the archive's top level. A LaTeX build reads files
of any type, so an allowlist would drop inputs.

RCP compiles the root once and adds the generated `.bbl` beside it, unless the
folder already has that file.
**Why:** arXiv does not run BibTeX.
A document with no bibliography exports without a `.bbl`. The export compile
shares the compile concurrency limit and never cancels a live preview.

Export refuses with `not_root` when the file is not a LaTeX root, `unavailable`
when the LaTeX engine is missing, and `failed` with the log tail when the
compile fails. For a non-LaTeX file the control is disabled.

## Coach

The Coach is an ordinary project chat whose focus is `paper`
([Paper chats](conversations-episodes-and-watchers.md#paper-chats)). Every turn
is Work with the Paper folder as one more write root
([containment](providers-and-containment.md#paper-write-root)). It edits the
Paper's files as a coding agent edits a repository, in place, while members
type. It shares chat's composer, transcript, attachments, steering, agent
picker, Resume, Retry, recovery, and per-turn artifact folder. The Coach pane
lists the member's Paper chats. History and New chat sit at the end of Paper's
view-switch row without adding a phone row. Its composer sends docked Paper
comment threads with the next message ([sending](#sending-threads-to-an-agent)).

A Paper chat's Work contract names the folder and says files change under the
agent: re-read before each edit, and keep a person's revert and mention it. It
says the Paper preview builds no sites, so the agent builds in the turn's
artifact folder and makes a self-contained HTML page or an artifact when
something does not render. Every other launch names the folder as the Paper,
read-only. There is no Undo on a turn; History restore is the undo.

A linked Paper's contract names its repository, branch, and folder from the
link ([`paper_git_facts`](../../src/rcp/runs/paper_turns.py)). When that
repository is also one of the team project's repositories, it names the alias
and checkout path, and says code is read and changed there, never in the
Paper. A personal project records no GitHub source for its repositories, so it
names only the link.

### A turn's change list

- **Start.** The editor flushes and History saves a version.
- **During.** Each foreign write adds a `paper_turn_files` row: path, base
  hash, the agent's hash, clash, and kind (`write`, `delete`, `rename`,
  `outside_turn`, `unsupported`). Bytes go into the History blobs, so a restart
  mid-turn keeps them. `paper_state` also keeps what RCP itself last wrote at
  each path, so after a restart a member's save still merges with the agent's
  next write. The timer watches a turn the previous process left running.
- **End.** After the provider process tree exits and before the task settles,
  or when recovery settles it, the editor flushes, the loop scans, and History
  saves the after version. A file that differs between the two versions joins
  the list unless RCP wrote its current bytes, which covers writes made while
  RCP was down. One `paper_turn` receipt records
  the before and after version ids; the files stay in `paper_turn_files`. A
  turn that failed before it took the Paper has no receipt and lists no files.

The turn shows "N files changed" with line totals, folded. A row opens the diff
of the before version against the agent's version beside the chat; on a
phone it takes the chat's place until it closes. A clash row is red and
sorts first. When the current file is text and not too large, its diff has a
Coach/Current switch. A diff line takes a shared comment on the reply
with an `element` anchor: `path` is the file, `label` the line, and `text` the
line's text. Send returns it to the agent. Other members'
saves never appear in a turn's list. A row whose diff base equals its last
bytes is not listed, unless it is a rename or a clash, so an outside-turn write with no open
buffer, whose base is the turn-start version, drops out. A side over
`PAPER_TURN_DIFF_MAX_BYTES` lists without counts and shows as too large to
diff, with no text sent. `GET …/paper/turns/{op}` and
`GET …/paper/turns/{op}/file?path=…` serve the list and one file.

## Answer and artifacts are independent

The labelled Markdown assistant message is the answer. Failures in discovery,
validation, expiry, rendering, SSH, or Download never change the verdict for the
answer, task, Patch, or graph. Discovery visits direct regular children of the
exact turn artifact directory in filename order. It enforces the count,
per-file, and total-byte caps in `limits.py` before reading. It ignores nested
files, symlinks, provider paths and directives, and prose URLs. Empty or oversized
files get no card. The agent's contract says every file left in the folder is
shown as a deliverable and names the workspace's `scratch` folder for logs, test
output, and other scratch. Durable omitted counts and discovery failures expose no paths.
They survive even when there are no cards or answer. In-place edits to old files
use versioning.

RCP captures bytes with origin task ids across chat, Experiments, workers, retry,
and recovery. Viewing therefore needs no live stage. Bounded background import
preserves the origin and supplier for both stage-only and repository-kept outputs.
Temporary expiry uses the stage's last-touch time. Repository-kept originals never
expire. Unresolved candidates import independently with full retention. Errors
distinguish retryable backoff from terminal missing, expired, or invalid sources.
Import cannot replace artifacts. Maintenance and shutdown drain active passes.
Once the store holds an imported repository-kept original as kept, backup and
transfer read its bytes from the store, never the original file.

HTML follows [invariant 10e](../../AGENTS.md#stable-invariants). It uses an opaque
sandbox with no RCP access or navigation, popups, forms, downloads, or ordinary
network resource APIs. Sanitized trusted HTTP(S) clicks may relay privately.
Child self-navigation can still send data, so there is no zero-network promise.
Browser-granted turns may use `rcp-artifact-preview <dir> --port 0` on the host.
It uses the production sanitizer and CSP, reports removed attributes, and scopes
access to the exact artifact folder. It refuses symlinks, uses authored fallback
colors, and applies the launcher's idle timeout. Other turns use logic checks.

| Type | Presentation |
| --- | --- |
| HTML | It opens in the sandboxed viewer without a thumbnail. |
| Raster or SVG | It opens in the viewer and as an inline picture. An inline SVG takes the frame's width, since one with only a `viewBox` has no size of its own. |
| Video | It uses the native player in chat and the viewer, with whole-file comments. |
| Markdown | The packaged shared chat Markdown and KaTeX renderer runs in an opaque frame. Raw HTML, links and image references remain inert. |
| Text, data, code, or notebook | It displays as escaped numbered text. Valid JSON and notebooks are formatted. |
| PDF | It opens in the viewer as pages with a text layer, with Download. |
| Other | It offers only Download and Keep. Recognition never changes retroactively. |

[Byte classification](../../src/rcp/artifacts.py) owns the recognized formats.
Play downloads video into a blob URL. This avoids WebKit's Range probes against
the whole-file byte route. Leaving aborts the download and revokes the URL.
Bounded text prefixes are labelled, while Download returns the full bytes.
Broken previews retain Download, Keep, and the reply. Backend offers to view,
open, download, keep, or comment on are independent. `can_open` means the RCP viewer,
not system PDF opening. Keep refreshes the task projection.

## Live HTML pages

One JSON script with `id="rcp-live"` declares needs through
[LiveTag](../../src/rcp/live_artifacts.py). Reports explicitly forbid live data.
Needs can identify helper keys, target nodes, the artifact's episode, or files
and folders on the execution host. Read roots are registered repositories and
ready conversation or episode worktrees. Stages and artifact folders are never
read roots. Paths alone grant nothing.

Folder patterns have bounded literal or fnmatch segments. Absolute, recursive,
parent, empty, and dot segments are forbidden. Descriptor walks reject symlinks
and nonregular files. They rediscover sorted matches on each read. Empty matches
succeed. Missing or unreadable folders fail. Bounded files, bytes, and rows, along
with per-file errors, preserve partial success. Remote folders use one SSH call
that runs the same reader. Models and limits own the exact pattern, row, and byte caps.

Each artifact version resolves its needs once, including edited versions. Job
keys bind to durable receipts and recovery lineage. Invalid declarations remain
static with stored reasons. Bindings, diagnostics, and final snapshots belong to
the version, so Undo cannot retarget them. Authenticated reads accept only artifact
and version ids. They recheck membership and target, then use the stored bounded
bindings. Episode budgets remain invocations. Visible viewers poll more slowly
over SSH and relay data one-way into opaque HTML.

Server reconciliation captures final data after all watched jobs and episodes
end. Failures use bounded backoff and attempts, and exhausted errors are retained.
Expired artifacts that were not kept are skipped. Invalid ownership, invalid
lineage, and history-only sources terminate reconciliation. Reads occur outside
the artifact lock. Saving rechecks state inside it. Only complete final snapshots
become immutable and survive source loss. Pages that need only nodes, graphs,
files, or folders never finalize. Snapshot bytes follow the version's backup,
transfer, and retention rules.
**Why:** the wrapper supplies declared data without giving HTML a credential or
executing agent code outside a launch. Child navigation still prevents a
zero-network promise.

### Graph views

A parameterless graph need returns the bound target's lean `GraphSnapshot`, never
node bodies. Schema bounds truncate titles with flags, never ids. Page code
filters and draws the snapshot. There is no query language. Only one graph need
is allowed, and it cannot accompany job or episode needs.

Snapshots are full, unchanged, or errors. They carry an opaque target head that
restart or restore invalidates. The shell sends its last complete head. An
unchanged response omits the graph. Graph and message caps also apply after shell
cache reconstruction. If that result is too large, the shell drops the head and
requests a full read. Reads over the cap retain the last complete graph as stale
and continue polling. Nodes and edges are never silently omitted. Oversized
immutable final snapshots or identities produce static errors.

`rcp-open-node` crosses only exact-child frame hops and accepts only ids in the
last delivered graph. Pinned views open trusted RCP detail. Other contexts ignore
it, and HTML gets no reply. Personal HTML pins appear as tabs on the Files page only
on their selected main or branch target. They are bounded per target and always
show the current version. Pin atomically keeps the artifact. Unpin removes only
the pin. Transfer omits pins. Viewer target selection defaults to the origin and
requires explicit Pin. It opens an existing pin and never changes the live binding.
**Why:** custom views inherit the member's graph access and trusted node UI, not
another request channel. Personal pins for each target can retain useful branch
views. Revision heads do not reconstruct change history.

## Episode reports

Endings other than Stop use [visual wrap-up](conversations-episodes-and-watchers.md#visual-wrap-up)
to write the exact file `episode-report.html`. RCP validates and captures bounded,
immutable bytes. The lifecycle binds the first version permanently without storing
HTML. A continuation chain has one report artifact: each continuation's report is its
next version, and an episode's Open report opens that artifact's current version.
Version retention never drops a version an episode's report is bound to. Viewing cannot resettle the episode. The official skill asks for visual
retrospectives, rather than runtime aesthetic scoring. Experiment reports cover
the method, configuration, attempts, observations, Evidence, failures, limits, and
next step. Auto-research adds belief movement, Decisions, delegation, and handback.
Reports have no mutation, watcher, command, or approval channel. They cannot decide
verdicts. Generation failure is visible and nonblocking. The viewer shows the
current version and Download without repository copies.

Every report waits for the member's Save to Artifacts and never expires. Until
then its chat card, its agent pane row, and its Runs entry turn warm and carry the
Save button; saving clears the warmth everywhere.
**Why:** the member decides which reports earn a place in Artifacts, and the
warmth shows which ones still wait for that choice.

### Report reader

Any HTML report is a long-form article, whoever writes it. The official
`episode-report` skill, enabled by default like every official skill, fixes its
skeleton for every report: a body that directly holds `article.report` with a
title block, a summary, one section per finding, `aside` side notes, captioned
figures, and one collapsed appendix. The artifact contract requires that
skeleton when an agent writes a report. Capture never rejects a report for its
shape. RCP adds the layout at the shared HTML rendering boundary and on every
HTML download, so a chat turn's preview and inline frame, the viewer, the
Artifacts panel, a Paper preview, and the episode report all read alike; it never
changes the stored bytes. The layout is a collapsible contents rail from the
section headings, a centred serif reading column, side notes in the right margin
beside the paragraph each precedes, and numbered figures. The report's own styles
sit in a lower cascade layer, so the layout and text colours win while figures keep
their styling. Below 1280px the contents fold into a bar and notes sit above their
paragraph. HTML without the skeleton, including an older episode report written
before it, shows exactly as written with its own cascade.
**Why:** one reader layout keeps every report equally readable, and adding it at
display time keeps the agent's bytes as evidence and updates older reports.

## Artifacts panel

Artifacts inventories kept outputs across all history, including archives,
listing a chain's report once. A turn's outputs and every episode report stay in
their chat until the member saves them. An upgrade marked reports that had ended
outside an Auto-research chain as saved, since they were listed before this rule.
Chain reports summarize child reports. Revisits
paint the cache first. Rows group by branch, with the branch having the newest
output first. Device folds are shared with From RCP. Archived branches sit in a
closed Archived fold. A single branch omits its header but retains row tags.

Each branch is one raised box without row rules. It shows the five newest outputs
and Show more. Rows lead with the title. The author, verified Source chat, and
node link form one quiet line. Clicking a row opens it. Copy reference, Download,
and Delete sit on the right as icons. Every Download saves under the
projection's `download_name`, the stored file name with its extension, never the
display title. An episode report whose stored row is gone has no `download_name`
and downloads under its title. Stored identities, times, and paths are
data rather than repetitive labels. Captured HTML metadata supplies titles
without rereading the artifact or changing its digest or outcome. A missing title
appears as Report. One origin resolver verifies the transcript and exact target
for the inventory and viewer, including edits and children. Orchestrator outputs
link to Runs. Unverifiable origins retain viewing without source links.
Unsupported files download. PDFs open in the viewer.

### One name per artifact

An artifact has one display name, `Artifact.display_title` or else its file
name, and every surface shows it: Files, the viewer header, a chat's artifact
pane, reply cards and embed bars, references, and agent reads. A chat card's
`name` stays the tracked file name, because inline embeds match cited paths on
it; its `display_name` is the shown name until the chat's artifact list,
which follows renames made anywhere, supplies the current one. A member renames an artifact by
clicking its name in Files or in the viewer header. In the viewer, one click
waits out a double click, so the title bar still drags and toggles full screen.
`PATCH /api/projects/{project_id}/artifacts/{artifact_id}` sets the name under the
artifact lock and project write admission. A blank name restores the default:
the file name, or a report's own title. Another member's private artifact reads
as missing. Renaming never moves, copies, or renames the stored file, so its id,
versions, comments, kept state, and download name stay.

An agent renames an HTML artifact by changing the `<title>` in its tracked file
in place. When a published version's title differs from its base's, the new title
becomes the display name; a report's stored title follows. A member's name
(`display_title_by_human`) holds over later title edits until the member clears
it. Old rows without a display name show their file name.

## Unified artifact viewer

Result HTML is an ordinary origin artifact. It is available in its chat or run
and, after Keep, in Artifacts. It never appears in unrelated chats. Stored
result-view rows migrate, and old URLs redirect. All viewable content uses the
shared panel. Its chrome is the sole action bar. The same-origin shell owns
notices, selection, comments, and Send while HTML stays opaque. Repository
source and image previews are script-free. A Markdown repository preview runs only
RCP's packaged renderer under the artifact Markdown policy. PDF and download handling follow the file type.

Visible panels poll even static artifacts for others' edits and Undo. Disposal
aborts polling. Editing stays until the server clears it. Permanent HTTP failures
stop automatic reads until Retry. Transient failures keep polling. Versions and
Undo reload frames. The HTML doctype stays before policy and bootstrap code.
An absent doctype preserves quirks mode. Uncaught errors and rejections produce
bounded plain text for the current channel. They do not hide content, live data,
or Download. Panel notices sit beneath the frame. Inline page errors use one icon
with a tooltip in the caption, never an edge around the artifact. The first error
appears immediately. Later summaries are rate-limited. Reloading or changing versions clears them. Ask to fix prefills a
comment for the human to send.

### Artifacts inside a reply

Markdown images and path links resolve registered artifacts in any turn folder
of that chat, cited by absolute path or as `turns/<turn>/artifacts/<name>`
relative to the run workspace. Resolution uses that turn's descriptors or the citing edit's new
or forked version. Episode-folder report paths resolve only for publishing turns,
including deletion history. Paths from another chat and unregistered paths never
navigate. Older turns fetch the exact task before declaring an artifact absent.
They retain it across list refreshes. HTML, images, video, Markdown, and text embed
with Expand, Keep, and Download actions; HTML and images also offer Comment. Surrounding links are dropped.
Unembedded video uses the same player. PDF and unknown embeds point to cards.
A reply also references originals where they live, never copied into the turn's
artifact folder, which holds only new files. A repository file is its absolute
path, `artifact:ID` is a saved artifact, and each links or, as an image, embeds.
An embedded file is the project's repository preview; an embedded saved artifact
is its project viewer, read-only in place. Both read through the project's own
routes, so membership and private-thread ownership apply. A project chat or
thread resolves against its own project. The Space thread's
`/api/agent-threads/{thread_id}/references` names the member project holding a
path or id, and resolves nothing outside the member's projects or another
member's private artifact. An unresolved reference stays a plain link with its
reason on hover. `artifact_contract` renders the syntax and the scope for each
thread kind.
`/viewer` is the explicit shell. `/preview` is its compatibility alias, including
old image byte requests. `/content` renders raw sandboxed content and is not
another entrance.

Inline content uses the shared shell without chrome, a transparent background,
and the reply's color scheme. RCP sets only the HTML page's `color-scheme`; the
page's own colors, through `light-dark()` or system colors, follow it. Theme changes
reload it. Expand and Download show the page as written. Markdown executes
only RCP's packaged renderer; author HTML and JavaScript remain inert. Its CSP
allows inline scripts/styles and data fonts, with no same-origin, resource-fetch,
frame, form, object or base capability. Text stays script-free. The fixed embed
height persists through loading, refreshes, and
version changes. Content scrolls internally, and images are centered. The caption
stays on one row until an action, avoiding chat motion. Frames mount near the
reader in the chat scroll box. Frames near the reader, and one being commented on, stay
loaded. Beyond eight loaded frames across all chats, the ones left longest ago unload
into their fixed-height box and load again when the reader returns, so a long session
does not keep every artifact page it passed. Only a box near the reader shimmers while
it loads; an unloaded one stays still, since its animation would redraw the app nonstop.
A mounted frame re-reads its state when the
project's artifacts watermark moves and reloads when the current version changes.
A failed re-read keeps the shown version and stays silent while it retries. After
three failures in a row the caption shows one Retry icon with the reason on hover.
Live relay is one-way.

An inline artifact opens with comment mode off, so the page takes its own
clicks and drags; a hairline marks its edge. Comment turns comment mode on and
dashes the edge, and Done hands the page back. Readers can select with a
mouse or pen; a click or tap picks an element, and on touch a long-press
drag draws an area. Comment saves a [shared thread](#shared-comments) drawn on the shown
version, and its pin shows inline and in the expanded viewer. The composer can
send open threads of one artifact of this chat as artifact context.
Cancel or Escape in the window discards its text. A cancel in the frame, a new
selection, or leaving comment mode closes or replaces the window and keeps the
text for the next selection. Version changes clear stale regions with a notice and
keep the open window's text. Sent threads are
ordinary Work turns with the chat's profile. They can combine attachments and
references, including in Experiments. A read-only lineage child takes them only
as scratch edits, without references. Both paths can publish tracked next versions. Keep follows viewer state.

### A chat's tasks and artifacts

Every agent view has one side pane for what its agent runs and makes, so runs
and artifacts are not only cards scattered through the transcript. That covers
project chats, node chats, orchestrator chats, Paper coach chats, Space threads,
and floating windows. A header button, always shown, opens and closes it. Its
count is the running runs, parked cards and artifacts, it is pressed while the
pane is open, and it has "Tasks and artifacts" as its hover name. In a dock at
least 640px wide the pane is a 340px right column beside the chat; in a narrower
dock it covers the chat at full width, and opening an artifact or going to a
card closes it. The button closes it, and so does opening Code or a terminal. Each chat keeps its open state for
the session, so a project tab or view switch reopens it as left.

The pane has up to four sections in this order: Running, Parked, Ended and
Artifacts. An empty section is hidden, and an empty pane shows only its header.
A section header folds its section and shows the count while folded; the fold
is remembered per section on the device. Running and Ended follow the
[dock feed's](api-web-and-desktop-projections.md#agent-thread-api) `episodes`
by each run's presentation section, in the server's order. Parked lists the
chat's parked plan cards and parked Proposals, newest first: a plan by when it
was parked, a Proposal by its raising turn, the one time its card carries.

Running, Parked and Ended rows are
[task cards](interface-and-visual-design.md#agent-view) in one line: the icon,
the title, the state badge, an Open agent icon on a run, and a menu. The menu
holds the run's controls, Open agent, Open report once a run ended, and Delete
on a parked plan. A parked Proposal's row has no menu; Unpark is on its card.
Clicking a row never leaves the agent view. A row whose card is in the
transcript scrolls the chat to it, and a parked card unfolds there. A run started from its node page
has no turn, so its row expands the full card in place. Only Open agent
navigates.

Each artifact row is a card, newest first: a type icon tile (table for CSV, image,
text, or file), the title, and a quiet line with the kind, any worker label,
and the relative time, with the full time on hover. Every card ends in a
Download action, and a project agent's card adds Copy reference before it and
Delete after it when the backend offers `can_delete`. The rest of the card opens
the artifact in the viewer. A file, or a Space agent's PDF, opens nowhere and
offers only those actions. A project agent's
card drags as an artifact reference.

The list comes from the
[agent artifact route](api-web-and-desktop-projections.md#artifact-viewer-and-run-inventory).
A view with no turns yet does not ask. The list refreshes on the project's
artifacts watermark and whenever the view's newest turn changes.

### Selection and comments

HTML, raster images, and SVG take gestures in comment mode. It starts on in
the viewer and off inline. The rail header's toggle and the inline Comment
button turn it on; Done turns it off. The rail header also folds the rail away,
which ends comment mode; a corner tab with the open-thread count brings it back.
The viewer, the pinned view and any other host share this rail. Text
selection highlights text. Dragging on figures or blank space selects a boxed
region. In comment mode, hovering an HTML element outlines it, and a click picks it. PDFs take page areas through their own area tool, outside comment mode, since
they never take the page's clicks. Every viewable type takes whole-file
comments; types available only for download take none. Comment saves a
[shared thread](#shared-comments). Cancel or Escape discards the comment being
written. Clicking elsewhere closes the window but retains the text for the next
selection. The rail beside the artifact lists its threads. Saving a comment or
reply only saves it, and the viewer stays where it is. Comments are never graph
annotations.

The rail's footer holds one Send button whenever the artifact has threads the
member may send (`can_send`), teammates' open threads included. A thread an
unstarted queued message still holds is not sendable; another send of it gets 409. One click sends
the oldest `maxSelections` of them, from the viewer config. When more are open,
the button names the batch, as in "Send 50 of 60 to agent", and the rest stay
open for the next click. The server's length limit refuses an oversize batch
whole, and the refusal shows in the rail. One click is always one turn. A chat-less artifact's threads are never sendable, so it has no footer.

Viewer Send names thread ids, never client-built selections, and posts them to
the artifact's `/comments` route with one key per attempt. Only the server knows
the artifact's chat, branch, node and latest profile, so it picks the route.
Sent threads resolve under the sender's name. The footer then says Sent, or
Queued when the chat was busy, with an Open agent link to the artifact's reply
link; the in-app parent, overlay viewer or pinned view, opens it. A refusal changes no thread and shows in the
rail. A started turn, never a queued one, posts `rcp-artifact-edit-started`, so
the parent marks the artifact as editing until polling ends it. Send needs a
readable, unexpired artifact context. Only a chat that refuses human turns can
require a fresh session. A later failure remains in `edit_failure` until
replaced. The theme follows the app or the standalone preference.

`ArtifactContextRequest` in [service models](../../src/rcp/service.py) owns bounded
selection inputs; only sent threads produce selections.
[Comment requests](../../src/rcp/api/artifacts.py) own viewer sends.
HTML areas identify elements by CSS path, label, text, and relative position.
Image areas use displayed fractions corrected for orientation. Raster crops
decode once from each thread's drawn version and survive recovery. A drawn
version whose bytes are gone gets no crop, and the prompt says so and gives the
place. PDF areas send the page, place, and text-layer quote, without pixels.
Animation uses the first frame and labels it. SVG and oversized images carry only positions. Legacy
viewer areas are never cropped. Both routes number human comments and regions
identically. The human message carries each thread's posts; its anchor, quote, and
context appear once, in the artifact item. The member's bubble shows the comment
send as written, like a reply-thread send below. Turns from before that name the
artifact and fold the sent threads under "Sent N comment threads". Editable context provides a
URL-encoded embed of the tracked path. All input is untrusted.

### Editing and versions

Admission freezes the version and route. Sent threads are ordinary Work
turns with that chat's profile, session, scope, graph, compute, and worktree.
Viewer Send uses the same Work path with the latest profile when the chat accepts
human turns, and [queues](conversations-episodes-and-watchers.md#queued-comment-threads)
while that chat runs a turn. This includes ordinary chats,
Experiments, and ended orchestrators. The agent decides from each comment
whether to edit. In a chat that refuses human turns, a running orchestrator or
read-only child, a comment resumes the recorded master with a scratch-only edit
that revokes graph, watcher, master, and repository rights.
A provider whose resumed session keeps its first tools (Antigravity) starts
that edit as a recorded fresh session instead.
[Edit admission](../../src/rcp/runs/artifact_edit_admission.py) owns routing.
**Why:** the recorded master defines session compatibility. After a revoking edit,
the next operational turn must reopen its master. Versions need no Accept because
Undo is reversible and never overwrites human repository files.

A scratch edit's admission atomically reserves the session and stage across
owners. A busy owner refuses it rather than queuing or steering it. Edits spend no episode
invocation. They do not change health, Stop, or operational membership. The durable
origin routes replies. Chat and child replies go to chat. Experiment replies go
to node chat. Orchestrator replies go to Runs as delivered mail with a labelled
answer. There is no new-chat routing, current-view routing, or implicit master reopening.

Artifacts track their origin-stage path and last recorded digest, using the first
version for legacy artifacts. Every artifact made on a stage tracks there,
whichever turn, episode, report or provider made it, so any later turn on that
stage that changes it in place publishes its next version. Space turns use this same lifecycle without project
live-data authority. Their owner-checked state read supplies the loaded version
and a pinned viewer URL to the shared inline renderer; the member's Agent
watermark refreshes it after publication. Comments carry that displayed version,
and admission refuses a moved version. Validation and recording of the new turn
share the artifact lock; replaying an accepted request returns its recorded turn.
Older clients that omit a version freeze current bytes at admission. Before turns,
unchanged tracked files synchronize to current versions after Undo or peer edits.
Locally changed or missing files remain as they are. Turn start also rewrites
`ARTIFACTS.md` in the workspace, listing every tracked file left ready with its
path, so an agent finds an earlier artifact to revise without a chip. A new comment restores its
selected version even over missing text or text from a failed turn. Retrying or
resuming the same comment keeps changes.
It restores current bytes only when the file is missing. Different stages get a
turn-relative copy that publishes at settlement but is not tracked later. Read-only
crops remain inputs. Question answers need no extant artifact. Other tracked-file
errors warn and defer. Failure to prepare the commented file or a saved artifact
the human attached refuses the turn; an attached artifact already deleted or
expired is skipped, and the turn proceeds without its in-place edit. An attached artifact restarts from its attached
version on every attempt and records an outcome only when it changed.

Settlement digests session files. Remote digest collection uses one SSH call;
changed files require separate byte reads. Under the
artifact lock, it publishes changed bytes against the retained version matching the
recorded digest. A moved or pruned base forks into a new artifact and tracked
file with an id prefix. Invalid types, sizes, or reads produce failures with
reason codes. Ordinary absence produces nothing. A commented file that is
unchanged or missing records that outcome. Reads stop beyond the cap. Every
outcome updates the digest, including invalid markers, so later synchronization
restores rejected or forked files. Replay retains receipts and already-published
versions. Outcomes project as published, unchanged, failed, or forked, adapting
older receipts. Replies state when publication did not occur. Artifacts deleted
during a turn drop edits without an outcome. Publication failure leaves bytes for
later settlement and cannot fail the answer. Failed turns retain their stage
without publishing. Other new files remain ordinary outputs.

Undo goes back one retained version and preserves the original. There is no redo.
Undo may run during an edit while active bases remain retained. Publish, Undo,
Keep, expiry, and pruning share a lock. Versions remain outside provider scratch.
Missing or history-only origins report unavailability. A new session and scratch
in the same thread require both an identified resumability failure and an explicit
fresh-session flag. They do not retain old authority. Viewer offers use the
durable origin, master, and reservations without SSH or hash probes. POST performs
full admission and integrity checks.

### Shape boundary

RCP defines no chart vocabulary or data encoding. Agents draw bounded HTML.
Specialist viewers retain domain computation graphs, spatial fields and meshes,
traces, and other formats. See [current exclusions](../design.md).

## Shared comments

Artifacts, Paper files, project chat replies, and code files share one comment module. A
comment is a saved thread with an author. Every member who can read its target
sees it. Members reply in one flat column. Comments are project data in SQLite,
not graph data. They never touch Patch logs, authority, or Proposals.
[Comment storage](../../src/rcp/storage/comments.py) owns threads, posts, and
mentions. [Comment rendering](../../src/rcp/comments/render.py) is the only place
a thread becomes agent text. The [Web module](../../web/src/comments/) owns the
rail, pins, composer, picker, and box tool for every surface. The viewer shell
inlines its built bundle, so author HTML stays in its opaque frame
([invariant 10e](../../AGENTS.md#stable-invariants)). Space agent threads use
the same module through `/api/agent-threads/{thread_id}/comment-threads`. They
take artifact and reply targets, never Paper or code files.

| Target | Readable by | Its agent |
| --- | --- | --- |
| Artifact | members who can read the artifact; a private one only by its owner | the artifact's origin chat |
| Paper file | project members, while the file exists | the sender's open Coach chat |
| Chat reply | members who can read its chat; a private one only by its owner | that chat |
| Code file, as one chat shows it | members who can read that chat; a private one only by its owner | that chat |
| Space thread artifact or reply | the thread owner only | that thread |

`readable_comment_target` is the single readability check. Every comment route,
the picker, mentions, the Inbox, and notification delivery use it. An unreadable
target answers 404. A read-only member reads threads but cannot post, resolve,
or send.

### Thread states

A thread is open or resolved. Resolve, or an admitted Send, resolves it. Reopen,
or a reply, opens it again. A sent thread is a resolved thread that records the
operation it went to, and the rail marks it Sent to agent. Reopening clears that
mark. Only open threads show pins, can be ticked, and list or deliver mentions.
The rail folds resolved threads under a count.

Posts are never edited or deleted. Deleting or expiring an artifact deletes its
threads ([Deleting an artifact](#deleting-an-artifact)).
Paper threads outlive their file, because a Paper file keeps its id through
delete and restore. While the file is missing, its threads are hidden and its
mentions are neither listed nor delivered.
A code thread stays with its chat and path whether or not the file still exists, and its
quote finds its lines wherever they move.
[Comment storage](projects-spaces-and-operations.md#comment-operational-storage)
owns the tables.

Post and thread limits live in `limits.py`. Saving a post refuses with 422 when
the rendered thread would pass the thread limit, so every saved thread can be
sent.

### Anchors

An anchor is the thread's place on its target. Its kinds are whole, text, box,
element, and pdf. [Comment models](../../src/rcp/comments/models.py) map each kind
to the media types that admit it. Whole works on every viewable type. Text works
on HTML, Markdown, plain text, Paper source and preview, code files, and replies. Box works
on HTML, raster images, and SVG. Element works on HTML, Paper preview, and the
diff lines of a Paper turn's reply. Pdf works on PDFs. Any kind may carry a short
location string that the browser computes.

The browser places a pin for each open thread when the target opens and when
its version or text changes. Nothing re-finds on the server. A text anchor finds
its quote inside its surrounding text, then alone. For a chat reply or the Paper
preview, the surrounding text comes from the block that holds the quote's start:
its paragraph, list item, table cell, heading, block quote, or code block. The
artifact viewer takes the text of the selection's common ancestor. The Paper source
editor takes 160 characters on each side from the whole document. The code pane takes
the quote and the 160 characters after it, so a short name that repeats nearby still
finds its own line. A reply quote that occurs once in its
reply keeps no other context, so its prompt shows the quote alone. The prompt
flattens context to one line and keeps at most `COMMENT_CONTEXT_RENDER_CHARS` on
each side of the quote. When the quote is not found exactly once in its context,
the prompt shows the whole flattened context instead. A pdf anchor keeps its page
and place on the drawn version and re-finds its quote on that page in a newer
one. An element anchor looks up its CSS path. An HTML box sits on its first
element plus its region, so scrolling and resizing do not move it. An image box
uses fractions of the image. An anchor that is not found leaves its thread in the
rail without a pin, with the reason on hover. The prompt names the version a
thread was drawn on, so the agent knows when the page has changed.

A Paper thread pins in the source editor or the preview, wherever it was drawn.
The rail lists the file's threads in both, and clicking one from the other view
switches to it. Clicking a thread scrolls to its anchor and flashes it. Clicking a
pin opens its thread. A notification or Inbox link runs the same path.

### Sending threads to an agent

Submitting a comment closes its composer at once. The pin and the chat's docked
count show it while it saves, whatever a list read returns meanwhile. A chat send
that carries it waits for its saved id, and is not sent if the save fails. A
refused comment reopens its composer with the typed text and the reason, without
taking focus; it waits for that surface to be open and for any composer already
in use to close.

Saving a comment or a reply on a thread the member may send (`can_send`) docks
the thread at its chat's composer as an "N comments" count. The count opens a
review list where each thread can be removed. The composer's next message,
Enter or Send, carries the docked thread ids, and success clears the dock. The
artifact viewer docks the same way and keeps its own Send
([viewer](#selection-and-comments)); threads it sends leave the dock. Whole threads go with their quote and
place. They ride the send path their target already uses:

| Target | Entry point | Threads arrive as |
| --- | --- | --- |
| Chat reply, Paper file, or code file | the composer's new turn | message text |
| Any, while a turn runs | the composer's steer | message text, without crops |
| Any, while a turn runs | the composer's Queue | as on a new turn, when it starts |
| One artifact of this chat | the composer's new turn | artifact context selections |
| Artifact in the viewer | the viewer's Send, queued while the chat is busy | artifact context selections |

The agent gets each text-sent thread rendered after the typed text. For every
comment send, the member's bubble shows the typed text, then each thread's chip
quote on one line with its newest sent post under it. The composer shows that
bubble at Enter, before admission, from the chips it sends. The server keeps the
same view as `sent_comments` on the turn's request or the steer's transcript
record, so admission never reshapes the bubble. It belongs to that one message: a
turn RCP starts from an earlier turn's request copies none of its
[message inputs](conversations-episodes-and-watchers.md#native-chat-context), and
a stored copy on such a turn is not shown. An origin-bound artifact edit
keeps the artifact form. Turns sent before it show their full message.

Each thread must be open and belong to the sending chat: its replies, its
artifacts, its code, or Paper for a Paper chat. Otherwise the send answers 409. A composer send carries threads of
at most one artifact, which must belong to this chat. A send carries at most
`ARTIFACT_CONTEXT_MAX_SELECTIONS` threads. The typed text plus every rendered
thread must fit `STEERING_MESSAGE_MAX_CHARS`; otherwise the send answers 422.
Any refusal changes no thread and keeps the dock.

After admission, RCP resolves the threads with the send mark. A thread someone
closed meanwhile stays as they left it. A reply posted while the send was in
flight never reached the agent, so its thread stays open. If the process stops between admission
and marking, the threads stay open and can be sent again; a duplicate repeats
only a prompt. Every send carries a client key. A repeat with the same key
renders the threads as they stood when sent and replays the original turn or
steer.

Sending needs a Patch-capable identity, plus project write access for a project
chat. Only the owner
of a private chat sends to it. Other members' comments do not dock, and they
mention the owner instead. If an admitted turn later fails, its threads stay
resolved with the mark; the failure shows in the chat, and Reopen returns them.

### Comment mentions

A post mentions a member as `<@member:ID>`. The picker lists project members.
A post that mentions a member who cannot read the target is refused, so no
mention is stored without its Inbox entry. Agent tokens are refused.
[Comment notifications and the Inbox](api-web-and-desktop-projections.md#comment-api)
own delivery.

## Keeping an artifact

Keep stops expiry without writing to the canonical repository. Inline embeds
and chat cards present it as saving to Artifacts; the viewer calls it Keep. SQLite owns the
metadata. Immutable digest files for each artifact write atomically in RCP data.
Original and recent versions are bounded. Publication checks the base and
idempotency under the shared lock. Capture guards delay pruning and unlinking.
They do not delay reads, creation, Keep, or publication that does not prune.
Backup uses a typed SQLite inventory. Transfer reads metadata, versions, and files
from one transaction. Report migration writes bytes before binding them and
removing inline HTML. Keep, publication, and Undo create no graph authority,
Proposal, or revision.
**Why:** shared RCP storage supplies version history without managed files beside
human code. Artifacts intentionally do not travel with repository clones.



### Deleting an artifact

Any member may Delete with second-click confirmation. Delete and expiry share
removal under the artifact lock and capture guard. They clear all versions, pins,
and kept chat bindings, and they delete the artifact's comment threads, posts,
and mentions in the same transaction. They leave an import tombstone: `missing` for expiry or
`deleted` for Delete. A deleted identity never recreates through import, discovery,
replay, or fork. Repeated Delete succeeds. Queued, running, or pausing readers and
editors refuse deletion. So do publishing episode reports, unreviewed consolidation
reports, and pending legacy imports. These refusals use the same route and offer
rule. Backup and transfer file copying refuse Delete, while expiry waits. Paused
or interrupted edits hold nothing, and retry refuses after deletion. Report rows
retain lineage with a deletion marker in the same transaction. Older Keep copies
in the state workspace remain. Delete only unbinds them.
**Why:** tombstones prevent import resurrection. Cleared bindings keep the backup
inventory coherent.

## Repository-file previews

Absolute host paths with an optional line resolve against configured repository
roots. Exactly one match opens escaped, numbered, script-free text that only RCP
can frame. An SVG, PNG, JPEG, GIF or WebP file cited without a line, up to the
preview size limit, shows as an image instead: a data URL in an `<img>`, so an
SVG's scripts never run. A Markdown file renders through the Markdown artifact
renderer, under the artifact Markdown policy (`ARTIFACT_MARKDOWN_CSP`) and with
the same inert links and images. A cited line marks and scrolls to the innermost
block that holds it, or, when none holds it, the last top-level block that starts
before it. Reads go through the repository's machine card: SSH to the card's
host without local retention, or a local read on the backend card. A repository
with no machine is refused. Missing, ambiguous, or nested-root matches produce a
nonnavigating error. So do unavailable hosts and files that are nonregular or
nontext. RCP never guesses the
host or selects the longest root. Large files show bounded windows. They preserve
the cited line by dropping leading context first. Without a line, they show the
beginning. Real line numbers, whole-byte size, and truncation labels identify
partial reads. Registered turn-output citations open artifacts or focus download
cards. Unregistered paths fail. Prompts render this same contract.

## Temporary chat inputs versus outputs

Inputs are claimed by a turn and never offered for later download. Project
artifact and paper references are immutable admission copies. A paper or node
source remains unchanged; a saved artifact changes only through its tracked file,
published as its next version
([owner](conversations-episodes-and-watchers.md#conversation-scratch-and-human-input)). Outputs come only from the exact turn directory. Keep changes
retention, not type or authority. Neither inputs nor outputs are canonical provenance.

## Glossary presentation

[Typed graph operations](graph-history-and-transitions.md#typed-graph-operations)
own glossary authoring. Best-effort definitions of whole terms appear inline in
node prose, answers, and Proposal cards. There is no separate destination or human editor.
