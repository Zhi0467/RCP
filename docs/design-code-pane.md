# Code pane

Read, edit and comment on a chat's code beside the chat. This extends Paper's editor
and the chat's side pane to repository files. Its rules move into the owning specs
before merge, and this file goes.

## What the member sees

- A Code button in the header of any chat that belongs to a project. It opens the pane
  beside the chat; under 900px the pane covers the chat until closed.
- A file link in a reply opens that file in the pane at its line.
- The pane holds a foldable file tree with one search box (names and contents), the open
  file, Save, and Close. Its width is dragged and kept per browser.
- Save is manual. Unsaved text survives closing the pane and switching chats, not a reload;
  leaving the page with unsaved text asks first.
- An agent's change to the open file shows at once and unsaved edits elsewhere stay. When
  both changed the same lines the pane asks which to keep.

Not here: creating, renaming or deleting files, committing, and a checkout picker.

## Which files

A chat shows every repository of its project. The one bound to the chat's worktree, or to
an Auto-research run's, is read from that worktree while it is ready. The server resolves
the folder from the chat id and repository alias, so no request names a folder.
Files are what `git ls-files` tracks or would track. `.git` and `.research` are refused at
any depth and in any letter case. Links, special files, binaries and files over 2 MiB do
not open.

## Writing

Save sends the text and the hash it was edited from. The host refuses when the file no
longer has that hash, and swaps the new bytes in atomically otherwise. If another writer
lands between the two, the displaced bytes go back and the save is refused. Paper's folder
module already owns that swap; the code operations call it, and both run in process locally
and as shipped source over SSH. Saving is a human act behind the project's write admission,
like a member terminal. It creates no Patch, task or graph change.

## Comments

A code comment is a shared thread with a new target kind, `code`, whose id is
`<chat id>:<repository alias>:<path>`. It is readable by the chat's readers and goes to that chat, so
it docks, queues, steers and sends exactly as a reply comment does. The anchor is the
existing text anchor. The storage check on target kinds needs one migration.

## Rejected

- Monaco or an embedded VS Code: far larger, with its own sign-in and process per member.
- Autosave: an agent and a member share the folder, and a half-typed line would break a run.
- Watching files: SSH hosts have no watch channel, so the open file is polled by hash.
