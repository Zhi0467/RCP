# Interface and visual design

This file owns Web layout and visual grammar. The
[API spec](api-web-and-desktop-projections.md) owns projections and shell behavior.
[Paper and artifacts](paper-artifacts-and-result-views.md) owns content interaction.

## Visual grammar

**Classic** borrows Margin Dev's paper, sheet, walnut, and oxblood grammar.
It uses warm rules and shadows, compatible typography, and tactile book materials.
Covers share an oxblood base. They differ only through restrained bookcloth or
paper textures. They never use decorative per-card colors, loud dye, mosaic,
or simulated wood. Semantic accents identify type or state.
RCP keeps its own architecture.

**Aqua**, the default, uses pearl-gray or dark-slate surfaces, rounded controls,
shallow bevels, and blue highlights. Upper-left light gives raised controls a
bright top edge and lower shadow. Fields and selected or pressed controls are inset.
Project tiles are plain raised surfaces. Clickable Overview rows, Runs headers,
space Runs rows, and available artifacts rise and press inward.
Expanded detail and unavailable artifacts do not.
Artifact preview targets span the row. Source chat is a separate target.
Type, status, warning, and focus remain distinct.

**Snowbound** is an 8-bit cabin in snowy woods: a snowy day in Light mode and a
starry night in Dark mode. It shares Aqua's element rules and swaps their
materials for pixel ones. Only Aqua's own light and dark token blocks stay
Aqua-only, so the two themes keep one structure and cannot drift. Corners are
square everywhere; one theme-wide rule does this because the app has no radius
token. Frames are 2px with the corner pixels knocked out. Shadows are hard and
unblurred, offset down and right. Controls rise a pixel on hover and press into
their shadow on click, with the usual short transitions. The selected tab,
segment, or Settings section is a lit square inside the notched frame. Focus is
a dashed outline in the accent color.

On the space home, Snowbound draws a band of pixel woods with the cabin centered
at every width, and slow pixel snow falls behind the content. On the Projects
tab the band sits at the page bottom, below padding that keeps it clear of
cards and Runs. On the Agent tab the band is fixed to the window floor behind
the chat, and the chat keeps a solid background over it. The Agent panel uses
the same available height and bottom gutter as the other themes; scenery does
not reserve space below the chat. The scene
sits behind the content without a new stacking context, so space-home dialogs
stay above the voice window.

The Appearance pane of
[Space Settings](api-web-and-desktop-projections.md#paper-settings-and-history)
places Mode (System, Light, or Dark) above Theme (Classic, Aqua, or Snowbound).
A team space in a browser adds Open share links. The desktop app adds Text size.
The settings are independent. They are
remembered per origin, applied before paint, and shared across projects. System follows the OS appearance.
The defaults are the Aqua theme and System mode.
Legacy mode choices retain their mode in Aqua. Soft Aqua becomes Aqua in Light mode.
The unified logo contains RCP once, without a redundant initial tile.

Every theme sets interface and display text in Figtree and code in JetBrains
Mono. Snowbound is the one exception: it sets short titles in Pixelify Sans.
These are the space and group titles on the space home, the space Runs
heading, project and group tile titles, Settings section titles, and Settings
rail labels. Long research text reads slower in a pixel face, so
questions, node text, chat, Paper, and data stay in Figtree. All three fonts are
pinned packages bundled into the web build, so the desktop app needs no font
install. Paper has one exception in every theme: `--paper-serif`, a system
serif stack with no bundled font, sets the heading of the cite card, in the
editor's hover and beside a reference row, and nothing else.

## No commentary lines

Avoid unnecessary secondary labels and descriptions. Let the layout do the
explaining. Do not put muted explanatory subtitles beneath buttons, titles,
labels, or headings. Wording, hierarchy, shape, color, motion, and control state
carry meaning. A note that is truly needed appears on hover (a tooltip), not as
text on the page.
Errors, conflicts, required warnings, and accessibility labels stay explicit.
A failure recoverable with one action uses a visual mark and one icon-only action.
It does not use a stacked box or caption. An unsent turn has a red edge and
Resend at the top right.
A sent message shows at once and stays in place until the transcript shows that
turn's own line, so a read that has not caught up never removes it.
More detail belongs in an explicit read-only inspector.
Chat and coaching have no sample prompts, slogans, instructional empty states,
or textarea placeholders. Empty conversations are empty, except the empty agent
thread's welcome described under [Agent view](#agent-view).

## Smooth motion

State changes are smooth, never choppy. Loading, polling, and switching keep
their layout: no content jumps, no flicker between states, and no row that
resizes when its data arrives. Transitions are short and honor reduced motion.
A card that a member's press resizes moves to its new
height instead of jumping, and a chat at its bottom stays there while it moves;
a resize the data causes on its own follows at once.
An agent window's row keeps its place while its source moves from the send to
the task to the transcript, and a turn's live progress stays until its answer
shows. A turn's detail, once read, stays for the session. A failed reload keeps
the shown transcript; after three in a row a header mark says so, with the
reason on hover and Retry on click. A member's failed action holds its error
over the foot of the transcript instead of adding a row.
Ambient decoration, such as Snowbound's snowfall, may move continuously when it
sits behind content and never shifts layout. It stops under reduced motion.
Agent faces move only while on screen, and hold a still pose under reduced
motion. **Why:** many can work at once, so they must cost the page almost nothing.

## Phone layout

At phone width, pages and panels meet the screen edges.
Text wraps without horizontal page panning. Code, tables, graphs, and other wide
content scroll in their own containers. Screen-height surfaces use `dvh`.
Tall dialogs scroll to their last control without moving the page.
Open artifacts fill the screen. Pinch zoom magnifies the page without resizing
RCP windows. Verify at 390px.

## Project shell

The desktop project header is one row. From the left: Back, the panel picker,
the open project tabs, and + to open another project. On the right: View, the
branch picker, Sync, Auto-research, then History, Refresh, Space settings, Send
feedback, and the identity menu. The landing header carries the same Send feedback
control beside its Space settings.
Send feedback opens a small composer; in the ⋯ menu it opens inline and keeps the
menu open. Continue on GitHub opens a prefilled new issue on the RCP repository:
the first line is the title, and the body ends with the RCP version, build, and
space kind. RCP sends nothing itself; the member reviews and submits on GitHub.
The panel picker shows only the current panel's icon; its accessible label names
the panel. Hovering, clicking, or Enter drops
one column of every panel with its icon and badge, the current one highlighted;
choosing one or Escape closes it. Inbox's count always shows on the picker.
Project tabs look like browser tabs: the active one joins the page below and
the others recede. Each has a close control. Tabs shrink to a readable minimum,
then the strip scrolls sideways without a scrollbar, and the active tab scrolls
into view. At widths <=920px the header keeps Back, the panel picker, tabs, the
branch picker, and Sync, and moves View, Auto-research, and the utilities into
the same labelled-row ⋯ menu phones use. That menu stays mounted while closed,
so a control's own popover survives it closing, and the account panel opens in
the menu's flow rather than floating off its scroll box. When the row is still short, the
branch name truncates before the tab strip narrows below one tab and +.
No wordmark, logo, or revision label sits beside the project name.
Sync and Auto-research sit side by side, icon-only. Sync keeps its staged count,
and its icon shows progress or a conflict. Each tooltip names the control or
says why it is unavailable.
Group the icon-only History and Refresh controls together. Refresh rereads the
current panel and project settings. Its icon spins while the reads are pending.
Agent tasks are icon-only and accessible. Inbox carries a colored count.
The DAG is under Research. Research has no page heading.
View switches between the drill-down and the DAG and sets which records show.
On phones, it sits in the ⋯ menu.
The DAG toolbar's type and layer filter is its Lens menu.
Files and Paper are separate panels, with routes `artifacts` and `paper`.
Paper gets no second row, so the editor keeps
the full height. The member's pinned pages are tabs on the Files page after its
Files tab, and that row exists only while a pin does. On phones, the pin row
scrolls within its own width and pin titles truncate.
Unpin has its own icon button. The destination order ends with Agents and
Settings.

At widths <=560px, one top bar holds Back, project name (opens the project dock),
Sync while there are staged changes or the draft is behind, the branch picker with one Retry
when the graph or tasks are stale, and a labelled-row ⋯ menu. Bottom tabs show Overview,
Inbox, Research, Runs, and More. More is active for its destinations.
Status banners and the Overview
revision use one line. Provider and compute notices expand from a summary while
keeping failures visible. Inbox counts share a row.

Every page and status notice uses the shared `ui/Banner` component; the agent
view's turn status row is not a dismissible notice.
It has one icon-only Dismiss in its corner and uses one per-device store.
Its key names one occurrence: a release, a sign-out, or a failure.
A new occurrence shows again. A banner whose key cannot name its
occurrence, such as a compute route failure, forgets its dismissal once the
condition clears. A banner whose occurrence another owner holds, such as a share
link waiting in the desktop app, passes that owner's dismiss action instead of a key.
**Why:** separate banner implementations developed inconsistent dismiss controls.
Some had none, and the gaps recurred.

Node context fields render as markdown, with headings at body size.
Glossary definitions are inline, without a destination. Cached projects paint
immediately and reconcile in the background.
Mutation availability and cache boundaries follow
[revision
observation](api-web-and-desktop-projections.md#revision-observation-and-drafts).

## Projections

Research is a drill-down with one level per screen and a trail back up.
Question cards show the question and its motivation.
They skip motivation text that only restates the title.
They count only what is one relation away: sub-questions and Hypotheses, plus
undecided Decisions and open Blockers on retained legacy question links.
Transitive work does not inflate these one-hop counts.

Hypothesis cards show the statement, then three rows in page order.
The inputs row includes attached or Experiment-governing undecided Decisions and
open Experiment Blockers. The Experiments row includes active Experiments.
The Evidence row includes the verdict tally.
A question page lists sub-questions, Hypotheses, and work that tests no Hypothesis.
A Hypothesis page puts its Experiments in the middle, with one collapsed Inputs
box before them and one Evidence box after each Experiment.
The boxes and verdict tally open as their own trail step.
They never stack a box under the row.
At phone width, each Experiment keeps its Evidence box beside it.
Records that no question reaches stay explicit.
Research flow places types in the order defined by the
[Research projection](api-web-and-desktop-projections.md#research).

Runs has no page title. Needs action and In progress are unfolded lists that mix
modes in reverse chronological order. Only runs stopped pending human action belong
in Needs Action. Completed has folded groups for Experiment loop, then Auto-research.
The owning Experiment or Auto-research name leads each card.
The start time is secondary, without “Episode”. Groups name the mode once.
Collapsed cards have no muted recommendation or report commentary. Expanded
Auto-research detail shows the parent recommendation described by the
[Runs projection](api-web-and-desktop-projections.md#runs).
Backend controls select the current Experiment episode, its section, and its health.
Older episodes remain in History. Chat and coaching are not Runs rows.
Blockers stay in Inbox.

Run opens episode detail in Runs. Stop loop is the loop action.
Task-level Pause, Resume, and Retry are available in the task inspector.
Expanded Auto-research detail also exposes the current task control offered by
the parent projection, including a provider switch when that recovery permits it.

## Nodes and node detail

Nodes use ordinary language and enough context to stand alone. Relation rows
open focused one-hop DAGs. Node detail floats and resizes.
Its size is remembered per project across closing and minimizing.
It remains reachable after viewport changes. It closes on entry to Agents.

Literal prose edits stage in the project draft and reset draft standing to
asserted. They do not start chat. Artifact selections are not graph editing
or Evidence shortcuts.

A [stale assessment](graph-history-and-transitions.md#stale-assessments) has a
red relation pill, and its peer box in node detail has a red left edge. Its DAG
line and label are red. On main, one icon-only Refresh beside the pill opens the
re-judging chat. A failure turns the icon red and puts the error on hover.

Open or addressing Evidence flags mark their current nodes on the selected graph.
The graph and research cards show a red left edge. Node detail adds one icon-only
flag action that opens the Inbox. A flag on retired or absent Evidence keeps its
row, titled from the recorded node or id. It offers only Open chat, Open source,
and Dismiss, as they apply. It marks no node.

## Canvas editing

The DAG canvas is the only graph-editing surface. There are no side forms.
Every gesture makes one human-draft update and one undo step.
Undo (⌘Z) and redo (⇧⌘Z) are session-only.
Sync or a rebasing reconcile clears their history.
A node-detail edit is also one step. Its provisional standing reset folds into
Done or Cancel. Backend preview validates the batch. Sync commits it.

- To create a node, double-click empty canvas, choose `+ Node`, press N, or
  long-press. This places a staged card with a title field and type dots. The
  id, the type's main text, and an
  explicit `unknown` origin derive from the title. Refine them in node detail.
  An unknown origin is a red card edge with one icon action. Custom types with
  required fields add one field row.
- To link nodes, drag a card's handle. The wire starts at the handle.
  Eligible cards and handles light up. The wire snaps to a nearby eligible handle.
  One valid relation stages at once. Several valid relations open one inline menu.
  A relation that needs an Evidence assessment or accepts an expectation opens
  a details step in that menu. It contains the assessment and its
  qualifications, expectation, and an
  explanation. The explanation is required for matched or diverged expectations.
  Picking a link's current relation opens the same step to edit its details.
  Unchanged details stage nothing. Dropping on empty canvas creates a
  linked card.
  Clicking the handle (or L) enters pick mode for touch and keyboard.
- Links are selectable. One chip shows the relation and Unlink.
  The relation opens in place, never as a second box.
- To merge nodes, hold a card over one of the same type, or select two and press M.
  The kept node receives copies of the duplicate's links and the duplicate is
  removed, in one draft update.
- Delete and rename work on the selection. Node removal removes incident edges,
  not history. Accepted-node, staged-edit, and active-Experiment guards refuse
  by shaking or disabling, never by caption.
- Edits never refit or recenter the view. New cards stay pinned where placed.

**Why:** forms detached editing from the graph and made every structural edit a
multi-field round trip. One update per gesture keeps preview, undo, and Sync
on the existing draft path.

## Evidence to check

Inbox includes the selected target's flags in its open count. Rows show kind,
night, current Evidence title, and finding. Address keeps the member in Inbox.
Open chat enters the bound conversation. Address all appears for at least two
addressable findings. Eligibility and settlement belong to
[consolidation](graph-consolidation-and-lessons.md#evidence-to-check).

An addressing row is one strip with a spinner, kind, title, and icon-only Open chat.
Successful completed work removes it. Another ending restores the full row with
a red edge, icon-only retry, and Open chat. Open Evidence enters node detail.
Open source appears only for a URL or a configured repository file, opening a
new tab or the [code window](#code-pane) respectively. Dismiss is icon-only. Failed
actions mark the same row or control red and add one icon-only retry.
Controls wrap with phone-sized targets at 390px.

## DAG controls

One floating toolbar inside the canvas holds every control.
It contains + Node, Undo, Redo, Layout, Lens, Fit, and full screen.
The Layout menu holds layout mode, repulsion, Release all pins, and Reset layout.
The Lens menu holds projection, per-type brightness and hiding, and controls to
brighten or dim all nodes. A graph opens dim. Each node's bulb lights that node
and its own
edges, never its neighbours. A hidden type hides its edges too. Lit nodes and
hidden types are remembered per project. Dim cards stay opaque above the edges.
Menus close on an outside click or Escape.
At <=560px, the menu buttons show icons only.
Floating edit menus keep their screen size at every zoom.
Provide boundary-aware scroll chaining, fullscreen with node detail, and individual pin
release. Repulsion visibly changes spacing.
Manual dragging has room beyond auto-layout. Touchpad pinch anchors at its focal
point without turning ordinary two-finger scroll into zoom.

Fit centers horizontally without exceeding authored node size. Tall graphs start
at the top and scroll vertically. Short ones center vertically. Added rows do not
shrink columns. Fit preserves pins. Returning restores zoom, scroll, and offsets.

## Agent browser controls

The agent header's ⋯ menu holds the Browser use switch. The composer's + menu
holds Work in a worktree below its file items, and + shows a count of enabled
options. On phones, the + menu spans the screen-height composer. An outside
click, Escape, or a chat change closes either menu.
Browser use starts on in new chats. A failed save returns to the server value,
outlines the control in red, and offers one icon-only retry with the error on
hover. The Coach's Browser use sits at the bottom of its agent picker, starts on,
and is remembered per paper in this browser, since checking its own figures is
part of coaching.

Fast is a switch in an agent view's ⋯ menu, just before Browser use, offered
only while the chat's model supports it; it writes the chat's pick and is locked
while a branch awaits its first turn. The agent chip and the composer's send
button show a bolt while Fast is on. The agent picker has no Fast field, and
switching to an unsupported model clears Fast. Turn details show
“Fast mode unavailable” and the provider's reason only when the turn requested fast
mode and the provider reported it off; successful or unreported states add no notice.

Episode options sit inside the agent picker below the provider fields.
An Experiment's picker starts at its latest episode's agent, else the Node chat profile.
The chip matches Start's height and counts enabled options.
Auto-research's branch name stays outside. Browser use has no caption.
Affected turns show unavailable or lost access with its reason, server detail,
and machine fix. Unknown codes retain the detail.
Granted or unrequested access adds no notice.

Machine Browser rows load independently. A missing browser offers Install.
Missing runtime prerequisites name the fix. Missing libraries offer Copy command.
A linger refusal shows the administrator command. Install prevents repeats.
Failure leaves Check again. Readiness meanings and continuation grants follow
[browser API consumers](api-web-and-desktop-projections.md#agent-browser-web-consumers).

## Conversation composer

Chat, the Coach included, is forest. The composer has no mode control.
Each human turn keeps its recorded label; a historical Discuss turn reads Discuss
in plum. The Agents header is the one agent header described under
[agent view](#agent-view). Its menu holds Rename, Archive, and New session
before the shared rows. The worktree repository choice sits in the + menu.
Runtime information stays in the inspector. The list has search and fold controls
and a hairline divider. It has no title band or row for metadata or mode.

Cards have fixed size, one-line title, and secondary metadata. Their menus remove
unsent drafts or rename, pin, or archive chats. Rename is inline.
A blank name keeps the current name.
Archived counts include unloaded chats and offer Restore.
The shared chat shows only Restore in place of an archived composer's controls,
including floating node chats, Auto-research orchestrators, and Experiment run
conversations. It cannot send until restored. Conversation selection for node
Ask and New session skips archived conversations, including archived drafts;
when no eligible chat remains, it creates a fresh one. Revisits retain
loaded rows until refresh.
Switching from one shown transcript to another chat in the same panel paints
its cached copy at once and replaces it in place when the fresh read lands.
A newly shown transcript formats every answer before it paints, so no answer
changes height after the view opens and nothing writes the scroll position while
the reader scrolls. An answer formatted once is reused when its view remounts, as
after a project tab switch (`PARSED_ANSWER_MEMORY`). A wheel up, an upward key or a
touch on the transcript stops it following the bottom at once, before the scroll
lands, so a refresh in between cannot pull the reader back down. Every message has
a copy button, shown on hover or with the message's time on touch.
Otherwise the view waits for the fresh read, and the open and floating chats
appear together.
The Agents views of the last `KEPT_AGENT_VIEWS` shown projects stay mounted
across project tab switches, hidden inside React `Activity`, so a return shows
the same transcript, reading line, open details, list search and filter, and
composer in its first frame; fresh data then updates it in place. Rebuilding
each piece from caches would still reload frames and reset any state no cache
covers. At most one Agents view is visible. A hidden view starts no requests,
timers, or listeners. While any project shows, the member's threads in open project
tabs are read ahead as on the space Agent page, so a hidden thread whose turn starts
or ends gets its new turns; the returning view takes them before it paints. If that
read has not finished, the loading pill marks the kept transcript as still being
read, so an old "Starting turn" never passes for the current one. Each kept view
retains its own presentation, so its resources admit at once when it shows
again. A view is dropped when its project tab closes, when the backend changes,
or when it is the least recently shown past the limit. A hidden view's actions
never change the shown project. Other project views still unmount on a switch,
and leaving or closing a project still saves its route and draft. A transcript no longer shown keeps its cache without
refreshing until it is opened again, and listed chats
on the current graph whose message count or update time changes after the list
first loads (`CHAT_PREFETCH_TRANSCRIPTS`) are read before they are opened. A new backend epoch hides cached transcripts until they are reread.
On the space Agent page, the same number of most recently active threads are read
ahead, one at a time, when they are unread or were opened before and have a newer
turn. A failed read ahead waits for the thread's next change. If an opened thread
still shows its kept transcript while a newer turn, or a running turn's newer text,
is being read, a small loading pill stays at the bottom of the scroll until that
read ends. It takes no space of its own, so nothing moves when it leaves. If the
read fails, the header shows the refresh failure at once.
Display ownership and admission follow
[Agents](api-web-and-desktop-projections.md#agents).
Use the shipped provider logos, with Claude in orange, Antigravity's Gemini mark in
blue, and others in monochrome.
Use labels when a logo is unavailable.

Human requests are quiet paper cards in one readable column.
Assistant prose is unboxed. A running turn streams in its own agent row: its
in-between messages and RCP commands in order, then its current step beside a
spinner.
Failures and recovery stay explicit. The composer is a contained writing surface:
one card in every theme, with Add, the message, and the send actions on one row.
The message has no box of its own, starts one line tall, and eases taller with
its text. A second row holds the caller's own tools, such as worktree
integration, only when it has any. Docked comments show as one count above the
row.
The list groups appear in this order: Needs you, Working, Waiting, and Done.
Each chat's group is its one chat state, which the backend computes with the
conversation inventory and the agent-thread list (`chat_states` in
`runs/agent_threads.py`). Needs you holds a chat only when something in it needs
the member: a question the member holds or an unparked plan card, open in the chat or
in a run it started, an unarchived run it started whose open chain tip needs action
(such as a pause for its human) as its published `presentation` shows it, so a run
paused at its turn limit stops counting once its Experiment is closed, an unparked pending Proposal its turns raised, or a latest turn that
paused, was interrupted, or failed. A reply alone never
counts. Working holds a chat whose latest turn is queued or running. Waiting
holds a chat that a live (active or degraded) watcher will continue, armed by
the chat itself or by a run it started, loop-armed watchers included. A watcher
armed by a run that ended and was not continued, such as one at its turn limit,
waits for that run's Continue and does not count. Done holds
the rest, unsent drafts included. A draft and an Auto-research orchestrator,
which the backend does not state, read their loaded turns by the same rules.
Runs owns episode state and names. A row reads its run's published
`presentation`, the one Runs and the agent pane read: an orchestrator or
Experiment runner whose run's phase is `needs_you` is in Needs you, and a runner
whose run's phase is `running` is in Working when its chat state would be Done.
A runner row and its header show the newest run's title and offer no Rename.
Waiting rows show an eye, with the count of this view's live watchers of that
chat when it has any, in place of the age; hover lists what each waits for.
Pins lead only the All view, newest first. Filters and counts ignore pins.
Group headings carry color and counts, without redundant row dots.
Unread is separate from the state: an unread card stays in its group and has a
tint, an accent edge, a bold title, and New. Opening the chat clears it.
Retry or Resume remains visible. Working rows show phase and elapsed time.
Search matches every word against loaded card and turn content.
The filters are All and Working, plus Archived while any chat is archived.
Working shows and counts only the Working group.
A read mark the backend refuses is not retried for the same reply.

A turn's status shows once: one banner at the end of the agent view's scroll,
never in the header. A member's Stop reads Stopped., a pause or interruption its
status message, each with Resume. A failed turn shows its error in the error
palette with Retry. The transcript drops that turn's status and error rows, so
nothing repeats. Retry or Resume swaps the banner, or a usage limit's row, for the
starting turn at the click, and a second click starts nothing. A refused request
brings the banner back with the reason.
An Experiment runner's banner offers only the turn action its
run presentation offers, through the same task operation as the Runs card.
A turn stopped on a usage limit shows its limit row instead, with that task's
own Resume, Retry or Don't resume. Only the latest eligible turn offers recovery.
Artifact edits and conversation turns are compared within their own families.
Agents shows the selected graph plus listed unarchived branch orchestrators on
main. It opens orchestrators in place. There is no graph filter or tags for branch
or role. User tags remain. Children in the active lineage show Working or Done.
Attention belongs to the orchestrator. Posting and ownership follow the API spec.

Entry reopens the chat left open in this project, else the member's own project
thread; the board opens only when the member has none. A link that selects a chat
opens it. The list's board button opens the board. The columns are Needs you, Working, Waiting, Done, and Archived. Archived starts folded;
folding is per viewer.
Cards show a logo or spinner, title, provider, model, effort, type, state, age,
and offered recovery. Branch cards also show their source chat.
Setup uses the newer of the loaded turns and the chat summary's newest task or
history turn. An artifact edit never replaces it. Draft means no message.
Clicking a card opens chat with the list folded and the composer focused.
Mouse dragging, Alt+Up, or Alt+Down reorders cards within columns, with pins first.
The order is stored per project in the browser.
Cross-column moves only archive or restore eligible chats.
Dragging an unsent draft to Archived removes it, matching its Remove action.
Working chats cannot be archived.
Touch scrolls the board. Menus provide the archive action.
The layout has two columns at <=920px and one at <=560px.

At <=560px, the header stays one row: the chat name truncates beside its chips
and menu.
More → Agents follows the same entry rule. Wider layouts retain
resizable-list preferences independently of viewport changes. Only code, tables,
and display math scroll sideways. Paths and URLs wrap.
Code Copy is icon-only and copies the exact text. It has 44px phone targets.
New chats open at the bottom and follow new content. Only the reader's own move
(wheel, touch, keys, or a click that scrolls it) stops a chat following; content
above that shrinks does not. A chat that closes while following reopens at its bottom.
This browser keeps each chat's place across reloads, for the last 200 chats.
The place is its bottom, decided by distance from the bottom alone, or else the
transcript line at the top of the view and its offset. A chat left at its bottom
reopens at its bottom, below anything that arrived meanwhile. A scrolled-up chat
reopens with that line at its offset once the line renders. When the line is
missing, it falls back to the saved scroll position, or the bottom when that lies
past it. It is never moved back there later. A turn link wins over either. Away from the bottom, the line at the
top of the view stays put while content above it loads or resizes and while the
view narrows or widens, such as when the side pane opens. The place is saved on
every scroll, as the view follows, and when the chat closes.
Every agent window transcript, including chats, threads, and the Paper coach,
shows a round Jump to latest arrow centered above the composer edge once the
reader is more than one viewport above the bottom. It fades in and out, is a
44px target on phones, and names itself only on hover. Clicking it scrolls
smoothly to the bottom, instantly under reduced motion, and the chat follows new
content again from the click, even while the scroll is still moving.
While an open card that needs the member (not parked, not settled) sits outside
the visible transcript, a pill centered above the composer shows an inbox icon and the count of open cards. Every laid-out
open card that waits on the member counts, including an unparked out-of-date or
refreshing Proposal and a question labelled Agent is waiting. Each thing the member must act on counts
once: a started plan card leaves the count to its run, whose open questions count
as their own cards, and whose run card counts only while no question of its own is open. While any card is open,
Jump to latest sits above the pill's place, shown or not, so a repeated click never lands on
the other button. It hides while the agent pane covers the
transcript. It fades in and out
and names itself only on hover. Clicking it scrolls to the nearest open card
above the view, else the nearest below, else the first one outside the view,
smoothly or instantly under reduced motion, and focuses it. Lines that load or resize
while the scroll moves re-aim it at the same card until the scroll settles or the
reader scrolls. It hides once every open card is in view.
On touch phones, Return inserts a newline. Only Send sends.
In an empty composer, Up and Down scroll the transcript; once it holds text, or
the package menu is open, they move the caret or the highlight as before.

`/` selects packages. Arrow keys highlight a package, Enter chooses it,
and Escape dismisses the picker. Selections are per turn. A steer carries no
package, so while the agent runs a message with a chosen package goes with the next
turn.
Settings supplies fresh-chat defaults. Sessions retain their profile.
The + menu holds Upload file and From RCP, then the turn's options.
From RCP stays open while the reader picks several items. Click or Enter picks a
row and marks it with a check; the same on a checked row removes it. Hover or
Up and Down only highlight; ✕ closes without adding the highlighted row.
Escape first closes a preview sheet, then leaves an open folder or clears the search,
then closes.
An open Reports or Artifacts folder grows a preview column to the right of the
list, whose left edge never moves. The column shows the highlighted item through
the saved-artifact inline embed, read-only in the same sandbox. It loads only
after the pointer rests, so sweeping the list fetches nothing, and it fades in
unless the reader prefers reduced motion. Phones have no column: a tap picks or
removes, and a long press opens a bottom sheet with the preview and one Pick or
Remove button. A swipe down or a scrim tap closes the sheet.
Start episode's picker takes an optional starting message.

Machine tiles show the name, host, provider status, writable-path count, and
job status where a jobs route exists: Slurm on any machine, the helper on the base.
One card opens below the tiles. Dashed Add machine selects another space machine
and opens it. Setup uses the same tiles and New machine control.
Space and Project Settings share the card. Project Settings offers unlink only
when no repository lives on the machine and it is not the base.
The one pencil beside the card's name turns the header into the Add machine
fields, Name, SSH host and Account, prefilled, with Save and Cancel; the folds
stay below. The backend card's host is fixed. An unknown host key shows the
fingerprint and Trust as Add machine does, then Save retries. Any other failure
keeps the form open with its message.
Each card is a raised box. Its Agent CLIs list sits open at the top: each row
holds the executable path, its state with the installed version, and a menu
with Resolve and Update. A CLI found on the machine is recorded without a click;
one that is not found reads Not installed in a plain tag. After an update the
state reads Up to date or Updated,
with the previous version on hover. Rounded wells below hold Compute, Agent CLI
limits, writable paths, and hidden folders.
Folder pickers have breadcrumbs, filtering and paging within one level, protected
entries, and one button: Use, Add or Hide this folder.

Compute has no launch picker or resource form. Its Slurm and Helper rows show
status and route checks. The Helper row appears only on a machine agents run on.
The remote Helper job folder and nonsecret Access hint
use placeholders, not labels above. Fields save independently. Reach checks
distinguish reachability, authentication, and host-key failures.
They name the machine needing repair. Reads use stored results.
Edits mask those results. Saving runs the checks.
Runs offers fixes and Check again.
Compute policy belongs to [machines](machines-and-compute.md).

Card and server sections use the same fold, initially closed, with + and − controls.
Each has a bold title and short status or count. Actions stay inside.
Browser and Dependencies failures are red.
Team server keeps title, overall badge, refresh, and folded Release, Protected
backup, Restore drill, Execution readiness, and Needs attention.

Hidden folders sits beside writable paths. Immutable defaults and editable
folder-picker additions show Enforced or Unhidden with a reason.
They never imply protection. Remote status says Checked at launch.
Gaps appear here and in doctor, rather than in per-turn badges.
See [hidden-folder
projections](api-web-and-desktop-projections.md#machine-hidden-folders).

External jobs have one watcher row with logs, observations, checks, diagnostics,
and a cancellation receipt. Actions sit on the right.
Cancel requested never means stopped. Stop watching never means cancel.
Backend offers govern availability independently of graph read-only state.
Hide in the browser or project affects completed rows only.
Show hidden watchers restores them. Renewed activity overrides hiding.

Work replies that did not finish as Done show a neutral Partial · reason,
Couldn't do it · reason, or No outcome stated chip above the graph receipt, even
without graph updates. A Done reply shows no chip. The
receipt is a card as wide as the answer.
Other modes without outcome metadata show no chip.
Long reasons wrap without failure coloring.

## Turn details

The agent view shows each agent's conversation and live state. Turn details
audits one turn: its state, task contract, exact prompts, staged contracts,
event history, and the task controls. It has no list of other turns.

The header names the turn's owner, then the turn: the first line of its first
attempt's message, else its kind. Two or more attempts show as chips, newest
first. An attempt continues a parent of the same kind whose attempt number is
one less. Other parent links, such as orchestrator wakes, are not attempts.

Each turn's last line that is not the member's carries a Turn details icon in
its annotation row. In the Agents workspace it appears with the line's time:
on hover, keyboard focus, or tap.

A finished turn whose task view sets `can_branch` also carries a git-branch
icon, Branch from here, just before Turn details. Above phone width it appears
on hover or keyboard focus; at phone width or on a touch screen it always shows. It
opens a one-item
card styled like a row menu. Escape or a press outside closes it. The item opens
a new chat whose history ends at that turn, through
[branch any turn](conversations-episodes-and-watchers.md#branch-this-chat), and
a refusal shows in the card, scrolled into view. A retry for the same turn
reuses its request. The new chat starts with a link back to its source turn: the
project chat, or `#/agent/<thread>` for a Space thread, with `?turn=`. Archived
and read-only chats show no icon.

Project history lists owners, not turns, newest activity first. A conversation
Agents lists, or a nightly consolidation chat, is one agent row and opens there,
whatever started its turns. An episode is one Experiment or Auto-research row.
Each other chat or attempt lineage is one row named by its kind. Non-agent rows open their newest turn's
details. At phone width the rows scroll sideways without a heading.

## Agent view

The space home switches between Projects (the project cards) and Agent. At
phone width the switch shows its icons alone and the title aligns with the cards. A
personal space remembers the last tab per member on that browser, defaulting to
Agent on the first visit. Explicit Projects, Agent thread, project, and
project-group links take precedence. The Projects tab opens `#/cards` in every
space, so it stays an explicit link that never collides with `#/projects/<id>`.
Agent has a left rail with the member's Space thread first, then each project
thread, newest created first, so a row keeps its place as agents work. Each
place's branch threads hang under its original by a line, in the server's order;
an archived branch leaves the rail unless it is open, and an All/Archived filter
appears while any is archived. Archived lists those branches.

Rows lie flat on the rail; only the open one is lit. Each shows the agent name,
the project or Space (originals only), and a face whose shape and tone follow its
place, so a branch is its original's face, smaller. The Space alone has the
petalled shape, and no face is amber. The eyes are open while the agent works,
waits on a watcher, needs the member or is unread, and closed at rest. While a
turn is live the face glares and charges, pounds or powers up, another at random
every few seconds and each agent at its own pace. One that needs the member
stares wide-eyed under an amber "!" and hops now and then. A resting face is
still, and an unread one adds a blue dot. The first of live, needs you and unread
that holds shows. Every row ends with live or the time since it
last moved, which advances each minute; an unread row bolds its name, and an
original row also puts that time in a filled teal badge, so unread threads read
at a glance.

After its branches, a project's original lists that project's open Experiments and
Auto-research runs, newest first: the
[Running list's](conversations-episodes-and-watchers.md#private-agent-threads)
episode rows, whoever started them, so ended runs leave. A run shows its kind's
icon in place of a face, a flask that bubbles or a telescope that sweeps while it
runs, the same amber "!", its title, and its health
text on hover. The thread on screen adds the open runs it shows that the Running list
lacks, so the rail never trails the page.

A run opens on this page, at `#/agent/run/<project>/<episode>`. The rail stays with the
run's row lit, and the run's own conversation, an Experiment's chat or an
orchestrator's, takes the thread's place with the same composer, controls and cards as
in the project. The page keeps every run and the member's own threads to itself: run
cards, the Running list, plan cards and origin links open them here. Inside a project
the same links stay in the project. An open run keeps its row after it ends.
Any other project chat reached from here, such as a branch of a run's chat, opens at
`#/agent/chat/<project>/<chat>` and has a row under its project's agent only while it
is open; the project's Agents keeps it.

An original with rows beneath it carries their count, which folds and unfolds
them; the fold is remembered per device, and opening a branch or a run unfolds its
place.
While folded, the count shows its rows' most pressing signal: needs you, then
live, then unread, and it is tinted while it holds the open branch or
run.

A row's ⋯ menu takes the time's place on hover and always shows on a phone or
without hover. It holds Rename, Mark as read while unread, Stop while live or
Branch from latest turn once settled, Open project, and for a branch Archive or
Restore. Opening the menu reads the latest turn, whose task view decides whether
Stop or Branch is enabled. A refused action restores the row and shows its reason
above the list. The rail folds like
the Agents conversation list and remembers its fold per device. At phone width
the rail is the list, and a chosen thread or run fills the screen.

Inside a project, Agents opens the member's original project thread, which
leads the conversation list and counts in its filters. A first entry shows that
thread with the list folded; afterwards each project keeps the list's fold for
the session. Its mark leads its meta
line, where team rows show their provider, so every title starts in one column.
The member's branch threads follow it, indented, each with a menu of Rename and
Archive; an archived branch moves to the Archived filter, and archiving the open
branch, from its row or its chat menu, opens the original. A branch's meta line
names its graph branch when that is not main. The team's board conversations
stay in that list.

Every agent placement renders one agent view: board and node chats, the
Auto-research root, the Paper chat, Experiment chats, project threads and the
Space thread. It has one header, one composer and one running-turn display.
What differs comes from the data the view is given: a member thread loads its
own transcript and turns through the thread routes, whose Space or project path
the API module chooses. Every agent shows its queue.

Every agent view, the floating node chat included, uses one header row: the
title on the left, then icon chips that each carry a count, in this order: on
the original Space thread the Running button, then schedules, the run chip,
running subagents, compactions, the context ring (`141k / 258k`), watchers, and comments. A chip
shows only when it has something, except the context ring, which always shows: until a
turn reports context it holds the busiest usage limit or a dash. The Tasks and artifacts pane button follows
them and always shows, with its count. A ⋯ menu ends the row; a floating window adds
Minimize after it. The menu starts with Rename wherever the agent's name can be
stored: a thread, or a project chat with history whose host does not title it.
In a team space a project chat's Copy link follows the first item; a member thread has
none. The host's actions follow,
then Archive or Restore for a branch thread (an original thread never
archives), New session, Fast, Browser use, the member's
[Resume after usage limits](conversations-episodes-and-watchers.md#resume-after-provider-usage-limits)
switch, and last a
collapsible `provider · model · effort` row that opens the provider, model and
effort selects. For a model that takes no effort, the row omits effort and has no
effort select. The agent pick is never a header button. A thread's pick is
stored on the thread at once, and every later turn runs it, retries and wakes
included; opening the menu reads provider readiness again, so a sign-in from
Settings appears without a reload. Until the member picks, the row shows the
project's Settings profile, or for the Space thread the backend machine's first
signed-in provider, else its first registered provider. The schedules chip
counts the schedules that will run without the member and opens a popover of
them. The run chip shows in a chat whose agent runs an Experiment (its newest
episode, read with the chat's cards) and in an Auto-research orchestrator's
conversation. It reads `Experiment Spec`, with the node title on hover, or the
Auto-research branch name. Its label opens the Experiment's node; its chevron
opens a popover with the node title or branch name, the run's state line
(`Running · turn 3 of 4`), the full Handoff behind Show more, and Open node and
Jump to plan. Jump to plan appears only for a run a chat's plan card started and
opens that chat at the turn that raised the card. At <=560px the chip is its
glyph, which opens the popover as a bottom sheet. The watcher chip opens the chat
watcher bar, which lists the live watchers that wake the conversation. Work in a worktree sits in the composer's
+ menu and needs a project.
Browser loss shows on its turn. The composer holds the voice button where the
Space voice agent is available, else dictation. Once a thread's transcript has
loaded empty, a centered welcome lists what the agent can do under the header
that names it, rendered from the capability lines the backend gives each verb
the thread kind's turns are granted, above four starters. A starter fills the
composer without sending, and the first turn removes the welcome.
The turn-status banner sits in the message column, and Send stays on: the next
message continues the session. While a turn runs and the
composer holds a sendable message, Stop reads Stop and send: it stops the turn
and sends that message as the next one. Shared node and project chats offer the same
control beside the running status, including when a retry or resume shares its
parent's prompt. They send the draft when that attempt confirms
a member pause, while ordinary Send still steers the turn. It also reads Stop and send while a sent
message still waits to be taken. With rows already waiting it stays Stop, so a new message never jumps the queue. Resume or Retry
continues its turn, so the member's message shows once. Where the backend
queues sends, what waits for the next turn shows as one-line rows above the
composer, oldest first: a ready handoff with its chip and Space agent, each
queued message with Edit and Remove, and a refused one with its reason and Dismiss,
which, like Edit, puts its text back in the draft. Rows grow in and collapse out. Edit or
Remove on a message that already started changes nothing: its row leaves, and a quiet
notice says so and passes by itself. A failed action's notice in the chat stays until
the member dismisses it, types, or acts again. While a
turn runs, Enter always sends and Queue sits beside Send; only Queue waits for the turn to
end. Text steers a turn that takes it. Any other
[sent message](conversations-episodes-and-watchers.md#sent-messages) shows at once in the
transcript and keeps its place until a turn takes it. It carries a mark, with Edit and
Remove, only when it has to wait out the running turn: files or skills go with the next
turn, a provider without mid-turn input takes it after this one, and a later message goes
after the one above it. A refused queue send keeps its text and retries under the
same key. The message box keeps its focus and takes typing while a send is on its way.
Messages steered in a row leave one at a time, in order. One that fails goes back above
what was typed since, with any still waiting behind it. Enter pressed while a new turn or
a handed message is being submitted sends that draft next, unless it was edited or the
submit failed. Without a queue the composer keeps steer-or-wait. A provider pick
moves to that provider's first model; a provider that declares its models lists
them before any probe. A send whose start failed keeps its Resend line when the
member leaves and comes back.
While a Work turn on a backend-local stage runs, one quiet line under its running
status counts the changes its staged Patch holds so far, with their titles on hover;
an unreadable or invalid file shows nothing. The line only reads the stage: RCP
still collects the Patch at turn end (invariant 4b), and the real card replaces it.
Switching threads shows each thread's last loaded view while it reloads. Each
schedule row shows its note (in full on hover), its time and zone, the next run
of a recurring one, and since when a due wake waits. The reason a waiting wake
cannot start shows in the row. Every row has Cancel; an active row has Pause and
a member-paused row Resume, unless it is a one-shot whose time passed. A row the system disabled says why on hover and has
Enable unless it is a one-shot whose time passed; a refused Enable shows the
backend's reason. Row actions are icons. A wake shows its trigger: Handoff and
Watcher as text chips, and a schedule as a calendar chip with its fire time,
the note on hover, leading its message. Until a wake has text, only the live row
shows it. A running turn's live row lists its in-between messages and RCP
commands in order, open, above the spinner. When the turn settles, the reply
shows and the same list folds under one line that counts its messages and
commands; settling never reorders it. A recorded watcher prompt never shows its
text to a person. It leads its turn, ahead of any steer, as one row with the
Watcher chip, each watcher's purpose and whether it is done, checking in or could
not be checked; its name and log paths are on hover. The answer then repeats no
chip. A turn woken by episode mail or a Bulletin mention shows only that chip,
never RCP's instruction as a member's message. A handoff result is one row with its Handoff
chip, the agent that ran it, and how it ended; the answer stays in that agent's thread.
Project threads support node references, saved artifacts, and
artifact-selection comments. Space threads render their own turn artifacts and
accept files and the same shared comments on replies and inline artifacts, which
take comment mode like a project thread's. A Space artifact comment travels
with the next message as numbered selections on that turn file, and the agent
writes a revision at its original tracked path. Space turns synchronize earlier files and
publish changes as the same artifact's next version, just as project turns do.
Space has no Keep, node references, version controls or comment panel in its
opened viewer. Both open artifacts in the shared in-app viewer,
including on desktop. Voice and handoff source icons sit inside the human message
bubble. In every chat and thread, selected reply text starts a
[shared comment thread](paper-artifacts-and-result-views.md#shared-comments): a pin
in the answer's right margin, level with the quote's last line, opens it, the header count lists the chat's reply and
inline-artifact threads, and saved threads dock at the composer, whose next send
carries them, a steer while a turn runs. Queue carries them too. A project thread offers Work in a worktree in its + menu like a project
chat.
An Experiment or Auto-research plan and the run it starts show as one **task
card**, from proposal to result: Needs you, Parked, Starting, the run's own
state, then its outcome. The plan and the episode stay separate
[stored records](authority-and-proposals.md#episode-plan-cards); the card joins
them by the episode ids the question projection names, so the join survives a
reload. A card that names a run first paints after the chat's first successful
cards read, so opening the agent never flips it from its own state to the run's;
until then, a failed read included, it is not shown. A card is one record, so a park, revision or Start shows in every view
that lists it. "Task" names these cards only; one agent invocation is a turn.
The card stays one element from plan to run, so Start resizes it in place and
it pops in only once. A tapped button shows a spinner in place of its label,
and the card's other controls stay locked until the chat has read its runs and
then the card again, so the plan turns into its run in one step. The head time
is when the run started, else when the plan was raised.

A task card sits inside the answer of the turn that raised it, or that last
revised it, above that turn's outcome chip, in threads, shared chats and node chats
alike. It stays there while pending, parked, running and ended, so the member
decides where the agent explained the plan. A card relayed from another chat
sits at the time it became the member's.

Both plan kinds share one body. An Experiment plan shows the node chip, Design
(markdown), Done when, Handoff, then one row with the agent chip and turn limit.
An Auto-research plan shows its branch name as a chip, Handoff (the starting
instruction, whose pencil also opens the branch name), then the same row with
the Code worktree choice. Each pencil opens a text box on the card, and nothing
leaves the agent view; the node chip opens the node for reading. Done when is
edited one criterion per line. A long handoff shows six lines, a fade and Show
more, which expands in place; Show less folds it. Its editor grows with the
text to 16 lines, then scrolls inside itself. Drafts are kept per card for the
agent view, so one survives the card folding or moving.

An open Experiment card offers Don't run, Park for later, Run in this chat and
Start. An Auto-research card has no Run in this chat. Start and Run in this
chat run in this order:

1. With staged changes on the card's graph target, the tap stops and asks for a
   Sync. Nothing is written.
2. A changed Design or Done when is saved to the node through the ordinary Sync
   route, from the node revision the draft started at. A graph that only moved
   elsewhere is retried once from a new read. A node that itself changed keeps
   the card open and drops those two fields from the draft.
3. The decision is sent with the node's new revision.

Start says on hover that it saves the edits to the node. When the save lands and
the decision is refused, the edit stays on the node as ordinary graph history
and the card shows the refusal.

Park for later first saves the same node edit, then stores the handoff, turn
limit and agent on the card. The card folds in its turn to one line with its
title and Parked, and a copy travels to the pane button; with reduced motion it
only fades. Clicking the line expands the card in place and leaves it parked. A
parked card offers Unpark, Delete, Start, Run in this chat on an Experiment card, and
Save while it has unsaved edits. Delete leaves the collapsed declined card in
the transcript.

A revision moves the card to the revising turn. When the card's hash changes
under a draft that this tab did not save, the draft is dropped, and a node that
moved past a Design or Done when draft drops those fields, because the newer
plan is the one a Start would run. The card then shows who changed the plan and
when. A tap the server refuses as `plan_revised` leaves the card open and
re-reads it.

A started card shows the run's
[presentation](conversations-episodes-and-watchers.md#runs-projection): its
state line and tone, a menu of the run's controls, Show handoff, Open agent
while it runs, and Open report once it ends. A card that Run in this chat
settled reads Running in this chat while its turn is queued or running, then
Ran in this chat with Open turn, which scrolls to that turn. A failed start
keeps its failure line. No view keeps its own label or tone table.

Every card sits in the transcript scroll.
Approval cards stay where the agent raised them, before later transcript lines,
and show the action with See details on the left and Decline and Approve on
the right. A Proposal card that records a Decision choice shows that Decision as a
ballot instead: its question as the title, a node chip that opens the node without
leaving the chat, every option with the chosen one marked, then the rationale and
consequences. Their outcome replaces the need for a separate member answer
bubble. A card or question the chat's own turn asked sits after that turn's
last line while it waits for the member, then in that turn, before the answer
that followed it; a derived Proposal card sits after its raising turn's lines.
Without a shown line of the turn, either takes its time position, then the
end. Running
retries and wakes may have no shown line, so a slot after a turn's last line
would lose their cards. An own asked card stays in its turn once resolved, in
its resolved form, and its tap stays busy until the refresh shows that form;
an answered plain question stays at its time. The Space thread reads its own
asked cards from its open cards, so they leave once resolved. A relayed card,
from another chat, a child run or a node run, sits at the time it became the
member's ([placement](conversations-episodes-and-watchers.md#private-agent-threads)) and
leaves this scroll once resolved. Each card decides only itself.
A tap that decides a Proposal card or a card the chat does not own removes it at
once, and a later read that still lists it does not bring it back. A refused
tap keeps the card with its reason. The turn keeps its "sent to Inbox" chip, which
opens the Inbox. Any chat, shared, node, Experiment or private, draws a card for
each pending Proposal its own turns raised, from the same pending list the Inbox
reads, so the two never diverge. A stale one keeps its title, marks itself
"Out of date", also at phone width, and trades Approve for Refresh when the
Proposal is refreshable. Park for later sits between Decline and Approve, as on a
plan card; a parked Proposal folds to the same one-line parked form, whose head
unfolds it to Unpark. A parked Proposal that goes stale keeps that parked form and
leaves the pill's count; after Unpark it is a stale card with Decline and Refresh. A tap that finds the Proposal already decided shows "Already
approved" or "Already declined"; one that finds it stale or no longer pending
shows "Out of date" with an Open Inbox link. Each quiet line names the Proposal.
Decline on a stale one withdraws it. A chat whose turns raised an unparked pending
Proposal sits in Needs you. A failed card
fetch hides the relayed cards and leaves the transcript as it is; an amber
cards icon in the header, before the watcher button, in every agent view, says so on hover and
leaves at the next good read. In the Space thread, relayed Proposal, asked and
plain question cards name their project, and a relayed question also names
the run or chat that asked; an answer removes it. A Project Agent shows its own
Proposal, asked, plan and plain question cards, pending plan cards relayed from
other chats, its runs' questions, that project's relayed questions, and the
runs that need the member. Its own cards drop the project chip. A run that does
not need the member is not a card; the
[agent pane](paper-artifacts-and-result-views.md#a-chats-tasks-and-artifacts)
lists it. A run card names the run,
linked to Runs, with its published state, its report once ended, and the controls
Runs shows from the same presentation: an Experiment's controls follow its Runs
control state, including node readiness and Resume with the turns a pause left
unused. A run card's controls stay disabled until the cards have re-read after
an action. At phone width its report link and controls share one row where
they fit. Shared and node chats show their runs and run questions the same
way. A card arriving or resolving moves the bottom of the scroll, so a reader
at the bottom stays there; a card placed above a reader who scrolled up does
not move them, and the jump-to-latest button stays the way back. Every
question and approval card shows when it was asked: the clock time, with the
date when not today.
In the space home, the Space thread header holds a Running button, present only
while something runs, that reads needs-you over total. Its popover lists the
rows that need the member, a divider, then the rest. Each row shows its title,
project and kind, state and time, and only opens its run or thread on the page.
Transcript lines show their time only on hover or keyboard focus within the
row, and on touch a tap on the line toggles it, except on a link, control or
chip, or when it selects text. Nothing else in the row moves. A schedule wake's
row shows no time because its chip already shows the clock. A quiet divider
("Today · 19:21", "Yesterday · 08:02", "Mon 2 Nov · 19:21", with the year when
it differs) precedes the first timed line, a line on a new local day, and a line
`THREAD_TIME_GAP_MINUTES` or more after the previous one. Cards and
receipt-only lines are not counted. Times use a 24-hour clock. There is no separate Ask or voice launcher.
A turn that starts a fresh session shows a quiet chip alongside its first message,
except for the thread's first turn. Its recorded reason appears only on hover.
Revision history names an attributed member as "<member>, via <agent name>" when
the change came through their thread. The name stays plain text when the view
cannot establish that the viewer owns the private thread.

One question card draws every plain question, wherever it renders. It shows the
question's projected wording; when a parent agent reworded a child's question, the
child's original and its details sit in a Details fold under it, closed by default,
after the parent's own details. The fold's body scrolls past a short height. A
question the time bound handed over says "Not reviewed by the agent" under the
question, with why on hover. Send back sits beside Dismiss while the projection
offers it; the route decides, and a refusal shows on the card. A sent-back question
reads "With the agent" and offers no answer form. An answer the parent agent gave
names the agent where a member's name would be.

## Code pane

A Code button in the header of every chat view of a project opens the chat's code
beside it, so reading, editing and commenting never leave the chat. The Paper coach
and floating windows have no button: Paper is the coach's editor, and a floating window
has no room. Their file links open the code window. The [code API](api-web-and-desktop-projections.md#chat-code-api) owns
which folders and files show.

The pane has a file tree, one search box over names and contents, the open file, Save
and Close. The tree reads like VS Code's Explorer: compact full-width rows, a chevron on each
folder, a line under each open folder, and an icon by file type in the theme's own colors. The lines show
while the pointer is over the list and always on touch; the darker line of the open
file's folder always shows. A folder holding only one folder shares its row.
Up and Down walk the rows, Right opens a folder and Left closes it or goes to its parent. Open folders
stay at the top while their files scroll, up to five deep, and opening a file scrolls the tree to
it. The column's edge drags to a width kept per browser. A search lists each file by name with its
folder beside it, then the matching lines under their file with a count. Collapse
folders shows only while the tree has an open folder, so it never does nothing: when the
pointer or focus is in the column, or at any time on a phone or touch screen. A search hides it with the tree.
Several repositories show as top folders. The Files button folds the tree;
it starts folded over an open file in a pane narrower than 600px. The pane takes the
width its edge was dragged to, kept per browser, and always leaves the chat 360px. A
dock too narrow for both, a phone included, gets the pane over the chat, where the
tree is its own full-width step. Code, [Terminal](#terminals) and Tasks and artifacts
share the side, so opening one closes the others. Once open, the pane follows the member between chats
and each chat reopens its own file; a window of 920px or less starts it closed.

A pane beside its chat has a Full screen button. Full screen fills the Agents page
below the chat's header, hiding the chat and the agents list. The same button restores
both. The chat stays mounted behind the code, so an unsent message survives. Closing the pane, opening
another pane or switching chats also leaves full screen. A pane already over the chat
has no such button.

A repository file link in a reply, and Expand on a file embedded in one, open in the
pane at the cited line when the file is in one of the chat's folders. A Space chat has
no code of its own, so its pane opens only from such a link, on that file's project and
without comments.

Everywhere else a source file opens in the code window: the same tree, search and file
in the artifact viewer's frame, with its docking, resizing and full screen. From the
Paper coach or a floating window, a file in the chat's folders can be edited, saved and
commented on as in the pane. A file outside the chat's folders, such as the shared
checkout linked from a chat with its own worktree, and an Inbox source open from the
project's shared checkouts, read-only and without comments. **Why:** the window must
name the copy the link named, and only a chat's own folders are its to change.

Markdown, HTML, images, videos and PDFs open rendered, in the
[artifact viewer](paper-artifacts-and-result-views.md#artifacts-inside-a-reply)'s own
sandboxed shell or Paper's PDF view; every other file opens as source. Preview switches
a Markdown, HTML or SVG file between the two. A cited line, a search hit or a comment
link opens the source, which is also where comments are made. Preview shows the file as
saved, so unsaved text keeps the source open and Preview off. **Why:** rendering a stale
file beside the member's own edits would look like lost work. A rendered page follows
changes on disk like the source does; in the chat's pane, an image, video or
PDF is reread when a turn starts or ends, and the code window reads it when it opens. Links and images inside a rendered page stay inert, as in any artifact.

A reply's link to an image or Markdown file in the shared checkout keeps its own
preview window. Other files that aren't editable text show a bounded preview in place,
or say why they can't open.

Save is a button or Cmd/Ctrl+S, never automatic. **Why:** the member and the agent
share the folder, and a half-typed line would break a run. Unsaved text shows as a
dot, survives closing the pane and switching chats, and makes leaving the page ask
first. The open file is reread every two seconds, because a remote host offers
nothing to watch. A change from elsewhere merges in line by line and flashes, and the
member's own lines stay. Lines both changed stay as the member wrote them until they
choose Keep mine or Use agent's; Save waits for that. A deleted file says so, and
Save puts it back. A file with mixed line endings opens read-only.

### Changes

Where the member can save, the column has two tabs, Files and Changes, and Changes shows
how many files differ from the last commit. It works like VS Code's Source Control
panel: a commit message over the Staged and Not staged files, each with Git's letter and
a button that moves it to the other list. The tree shows the same letters. A file opens
its diff in the file's place, staged or not as clicked, and Open file leaves the diff for
the editor. The diff is reread while it shows.

Pull and Push sit beside the branch with how many commits each would move. Several
repositories stack, each with its own branch, message and buttons. The remote is asked
for new commits when the tab opens and every three minutes while it stays open. With
nothing staged the button reads Commit all and takes every listed change, but never while a
file has a merge conflict. Cmd/Ctrl+Enter commits. A typed message survives closing the
pane.

A refusal shows Git's own words. When the staged files changed since the member saw
them, the list updates and the commit waits for a second press. When the branch and its
remote both have new commits, Ask the agent puts the merge in this chat's message box,
unsent. [Member Git actions](providers-and-containment.md#member-git-actions) owns what
each button may do. The panel has no discard, branch switch or force-push.

### Code comments

A selection offers Comment, exactly as on a reply. The
[shared thread](paper-artifacts-and-result-views.md#shared-comments) pins in the
gutter of its first line, tints its lines, and docks at this chat's composer.

## Terminals

[Terminal API](api-web-and-desktop-projections.md#member-terminal-api) owns
eligibility, probe, session, and disconnect behavior. Settings has no terminal
control. Terminals live in a side pane of the chat, behind a Terminal button beside
Code that counts the project's open shells. The button hides while no machine can
hold a shell and none is open. There is no Terminals page: its old link opens the
member's chat with the pane showing.

The pane's tabs are every open shell of the project, not only this chat's, so a shell
no chat started is reachable from any of them. Each tab ends its shell; its path and
running Work show on hover. A new terminal picks a repository. A chat with a
[worktree](conversations-episodes-and-watchers.md#conversation-worktrees) offers that folder first,
marked with a branch icon, then the shared checkout. The pane opens on this chat's own
shell, else on the one last shown in the project. Closing the pane, switching to Code
or moving between chats leaves every shell running.

Repository choices show paths and unavailable reasons. Pending probes refresh.
Explicit Refresh retries them. Running Work appears above the shell and marks its tab
without blocking use. Theme changes repaint with project tokens.

SSH loss and setup failures stay explicit. Cooperative sessions visibly warn
that canonical-state protection is unavailable using semantic warning tokens in
every theme. Mirrored launch failure offers no cooperative downgrade. Trust
belongs to [Providers and containment](providers-and-containment.md#member-terminals).

## Paper

The file tree folds beside a live editor and a pane for Preview or Coach,
chosen by a segmented control. The three are floating rounded panels
on a darker ground.
Files retain their identity across renames. Copy links open that file.
The editor shows durable save coverage. Markdown previews use the
chat renderer. LaTeX and Typst previews show a PDF.
HTML previews put the zoom percentage, its hover slider, and Comment in the
panel header. Their loading and error states occupy that same preview surface, as
a LaTeX or Typst engine install and compile log do.
At phone width, Write, Preview, Coach, and Refs occupy one pane selected by the
segmented control. HTML tools occupy a second row so warnings do not displace
Comment or change the toolbar height. Files and History open as panels.

References fold under Files as one row with a count. A chosen entry opens its
cite card beside the row. At phone width, Refs shows the list, and the card opens
full width under the chosen row.

The Git pill sits in the file header and shows only the branch. Its hover shows
the last error, or else the repository. On a linked paper it opens the branch
list, with switch, new branch, and Unlink; otherwise it opens the link dialog.
Conflicts, changed and skipped files, and Commit & push live in the Changes tab
of the file sidebar, whose count is the only unpushed mark, and a changed
file's diff opens in the editor pane. At phone
width the pill keeps its place as an icon without the branch name, and hides in
Coach view with presence and History.

The arXiv export control is a box icon in the file header. It is disabled for a
non-LaTeX file, and its hover says why. At phone width it moves into the Files
panel header. A refused export opens a dialog with the reason and the log.
[Paper](paper-artifacts-and-result-views.md#github-sync) owns the behavior
behind these surfaces.

## Auto-research and episode history

Auto-research starts in the project header beside Sync. Its exact invocation budget
has its observed cost beside it. Hidden report allocation stays outside that meter.
Report lifecycle belongs to
[episode reports](paper-artifacts-and-result-views.md#episode-reports).

History is one read-only SVG roster and timeline.
Fixed labels group People, Orchestrator or Experiment agent, Workers, and
Experiments or Watchers by row key. Date and time rows sit above colored blocks
for turns, attempts, and reports. Episodes have light rails.
Failed worker attempts have red slivers. Stop is a square.
Live runs have a now line. There is no vertical grid or commentary caption.

Solid lines connect recorded starts with clickable handoff icons. Message arrows
run from envelopes to delivery. Failed delivery has a red ring.
Undelivered messages have a dashed cross. Notice diamonds and watcher dots open
payloads. Wake signals use dashed lines to turn starts.
Harvested or acknowledged signals use dotted lines to landing time.
Sources and Stop attribution use recorded provenance. Delivery never means read.

One popover shows the selected text, signal, or details for an actor or span.
Text shows loading and error states. Orchestrator turns show the cause, incoming
work, actions, and headline. Turns and attempts link to the inspector.
Children link to Experiment detail. Reports do not open task inspection.
Close, Escape, or an outside click dismisses the popover.
Selection outlines or highlights related items and dims others.
No extra panel or table sits below the chart. Counts explicitly identify truncation.

Pinch, Ctrl-wheel, and Cmd-wheel zoom at the cursor.
Buttons and double-click zoom. Shift-double-click zooms out.
Dragging, sideways scrolling, and Shift-scroll pan the timeline.
Vertical scrolling moves the page. Whole run and First 90 min presets have a
ten-minute minimum window. Dragging never selects. Overlapping numbers hide.
Keyboard focus, reduced motion, theme tokens, and container scrolling at narrow
widths apply. Watcher and task controls keep their owners.

## Artifact viewer

One shell-mounted panel survives branches for loading and identity.
It closes on project change. Artifact, report, and repository entrances use it
for supported previews. PDF viewing and downloads follow the
[file-type rules](paper-artifacts-and-result-views.md#answer-and-artifacts-are-independent).
It starts docked on the right at full height. Dragging its left edge resizes it.
Dragging its title floats it. Double-clicking the title or pressing focused Enter
or Space toggles fullscreen and restores placement.
Dock places it beside node windows. Restoring the panel docks it.
A stored artifact's header always offers Download, whatever its preview.
Settings and setup hide it until the user returns to the project.
Placement is remembered per origin and stays reachable after resizing.
There is no row of mode buttons.

Inline artifacts share the reply's width and palette without a frame.
They have a loading shimmer and a quiet caption with name, version, live state,
and action. A hairline marks the edge; comment mode dashes it.
[Artifact interaction](paper-artifacts-and-result-views.md#artifacts-inside-a-reply)
owns content, comments, versions, polling, and recovery.

The title holds the name, live state, version picker, reply link, dock, and
close controls. The picker only changes which retained version the viewer shows;
an older version shows without the comment rail. The same-origin shell owns comments and availability without
reading opaque HTML. Selection alone sends or stages nothing.

The [comment](paper-artifacts-and-result-views.md#shared-comments) rail sits
beside the artifact, the Paper source, and the Paper preview. Each thread card
shows an avatar, author, time, and quote, with replies in one flat column under
thin rules. Its reply box keeps one action row: Resolve or Reopen on the left,
Reply on the right. Open threads show red numbered pins. A quote's pin sits in
the right margin of the text that holds it, level with the quote's last line,
never over text and on screen at 390px; a box or page anchor's pin sits at its
top-right corner. Quoted text shows a soft red highlight, stronger for the
selected thread, and a selected card highlights its pin. A text selection offers
a small Comment chip above it. Clicking the chip opens the composer beside the
selection, never as a bottom sheet: its top-left aligns with the chip just
below the selection's end, or it opens above when there is no room below. The
selected text stays highlighted while it is open. The composer has one row:
Cancel on the left, Comment on the right. Enter saves, Shift+Enter starts a new
line, and Enter while the `@` member picker shows picks its first member. A
press outside the composer or Escape closes it. At 390px the rail is a bottom
sheet. A saved comment docks at
the chat composer as an "N comments" count above the field
([sending](paper-artifacts-and-result-views.md#sending-threads-to-an-agent)).
Runs preserves server order, with the report first, and labels kind, time, and worker.
Timeline popovers filter to the exact operation.
