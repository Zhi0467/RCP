import assert from "node:assert/strict";
import { after, beforeEach, test } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";
import { memberDraftKey } from "../src/core/draftStorage.ts";

const server = await createServer({
  root: new URL("..", import.meta.url).pathname,
  configFile: false,
  logLevel: "silent",
  server: { middlewareMode: true, hmr: false },
  optimizeDeps: { noDiscovery: true },
});
const { ProjectActionsMenu, ProjectDeleteDialog, ProjectLanding } = await server.ssrLoadModule(
  "/src/projects/ProjectLanding.tsx",
);
const { LandingIdentityMenu, ProfileCard } = await server.ssrLoadModule(
  "/src/projects/LandingIdentityMenu.tsx",
);
const { PersonalDevicesSettings, OperatorDeviceGuide, TeamSessionList } =
  await server.ssrLoadModule("/src/projects/SpacePeople.tsx");

after(() => server.close());

const idleCopy = { state: "idle", copy() {}, reset() {} };

beforeEach(() => {
  globalThis.localStorage = {
    getItem: (key) => (key === memberDraftKey(userId, "space-home-view") ? "cards" : null),
    setItem() {},
    removeItem() {},
  };
});

const userId = "123e4567-e89b-42d3-a456-426614174001";
const identity = {
  space_id: "123e4567-e89b-42d3-a456-426614174000",
  space_kind: "personal",
  user: {
    user_id: userId,
    display_name: "Ada Researcher",
    identity_kind: "local_owner",
    created_at: "2026-08-12T00:00:00Z",
    updated_at: "2026-08-12T00:00:00Z",
  },
};

function landingProps(identityValue = identity) {
  return {
    palette: "classic-light",
    projects: [],
    invitations: [],
    async onAnswerInvitation() {},
    spaceRuns: [],
    onOpen() {},
    onOpenExperiment() {},
    onCreate() {},
    projectCreation: {
      requires_authenticated_member: false,
      intents: [
        {
          intent: "use_existing_checkout_personally",
          eligible: true,
          preselected: true,
          primary_action_label: "Use existing checkout",
          required_fields: ["repositories"],
          pinned_source_project_id: null,
          unavailable_reason: null,
        },
      ],
    },
    onDelete() {},
    openProjectTabs: [],
    onActivateProjectTab() {},
    onCloseProjectTab() {},
    identity: identityValue,
    identityError: null,
    onRequestIdentityName() {},
  };
}

test("the project index starts with covers and exposes the named identity with its full ID", () => {
  const html = renderToStaticMarkup(React.createElement(ProjectLanding, landingProps()));

  assert.match(html, /Ada Researcher/);

  assert.match(html, new RegExp(userId));
  assert.match(html, /data-identity-record="profile-card"/);
});

test("an unnamed personal identity presents the landing sign-in action", () => {
  const unnamed = { ...identity, user: { ...identity.user, display_name: null } };
  let requests = 0;
  let trigger;
  function CaptureLanding() {
    const tree = ProjectLanding({
      ...landingProps(unnamed),
      onRequestIdentityName() {
        requests += 1;
      },
    });
    const menu = findElement(tree, (element) => element.type === LandingIdentityMenu);
    assert.ok(menu);
    const menuTree = LandingIdentityMenu(menu.props);
    trigger = findElement(
      menuTree,
      (element) =>
        element.type === "button" && element.props.className === "landing-identity-trigger",
    );
    return tree;
  }
  const html = renderToStaticMarkup(React.createElement(CaptureLanding));
  assert.ok(trigger);
  assert.equal(requests, 0);
  trigger.props.onClick();
  assert.equal(requests, 1);

  assert.doesNotMatch(html, /data-identity-record="profile-card"/);
});

test("the profile card delegates Edit and copies the user ID through its copy control", () => {
  let edits = 0;
  const copied = [];
  const tree = ProfileCard({
    identity,
    identityError: null,
    copy: { ...idleCopy, copy: (text) => copied.push(text) },
    onEdit() {
      edits += 1;
    },
  });
  const edit = findElement(tree, (element) => element.props["data-identity-action"] === "edit");
  const copy = findElement(tree, (element) => element.props["data-identity-action"] === "copy-id");

  assert.ok(edit);
  assert.ok(copy);
  edit.props.onClick();
  copy.props.control.copy(copy.props.text);

  assert.equal(edits, 1);
  assert.deepEqual(copied, [userId]);
  assert.equal(identity.user.user_id, userId);
});

test("the personal profile card opens the desktop Add team space flow and Devices", () => {
  const opened = [];
  let added = 0;
  const tree = ProfileCard({
    identity,
    identityError: null,
    copy: idleCopy,
    onEdit() {},
    onOpen: (section) => opened.push(section),
    onAddTeamSpace() {
      added += 1;
    },
  });
  const html = renderToStaticMarkup(tree);
  assert.doesNotMatch(html, /<(form|input|textarea|select)\b/i);
  assert.doesNotMatch(html, /data-profile-row="Members"/);

  findElement(tree, (element) => element.props.label === "Devices").props.onClick();
  findElement(tree, (element) => element.props.label === "Add team space").props.onClick();
  assert.deepEqual(opened, ["devices"]);
  assert.equal(added, 1);
});

test("a personal space lists notification targets, never team sessions", () => {
  const html = renderToStaticMarkup(React.createElement(PersonalDevicesSettings));
  assert.match(html, /data-devices="personal"/);
  assert.doesNotMatch(html, /data-devices="team"/);
});

test("the device guide starts with Tailscale and issues a code only on request", () => {
  let issued = 0;
  let closed = 0;
  const props = {
    pairing: null,
    issuing: false,
    onIssue() {
      issued += 1;
    },
    onClose() {
      closed += 1;
    },
  };
  const html = renderToStaticMarkup(React.createElement(OperatorDeviceGuide, props));
  assert.match(html, /href="https:\/\/tailscale\.com\/download"/);
  assert.doesNotMatch(html, /<code/);

  const tree = OperatorDeviceGuide(props);
  findElement(
    tree,
    (element) => element.props["data-people-action"] === "issue-code",
  ).props.onClick();
  findElement(tree, (element) => element.props["aria-label"] === "Close").props.onClick();
  assert.equal(issued, 1);
  assert.equal(closed, 1);

  const shown = renderToStaticMarkup(
    React.createElement(OperatorDeviceGuide, {
      ...props,
      pairing: {
        pairing_id: "ABCD",
        code: "ABCD-EFGHJK",
        expires_at: new Date(Date.now() + 600_000).toISOString(),
        connect_url: null,
      },
    }),
  );
  assert.match(shown, /<code[^>]*>ABCD-EFGHJK<\/code>/);
  assert.doesNotMatch(shown, /data-people-action="issue-code"/);
});

test("devices render backend current and revoke decisions and dispatch the public ID", () => {
  const session = {
    session_id: "current-public-id",
    label: 'My <img src="x" onerror="alert(1)"> phone',
    created_at: "2026-09-09T10:00:00Z",
    last_seen_at: "2026-09-09T11:00:00Z",
    expires_at: "2026-09-23T11:00:00Z",
    is_current: true,
    can_revoke: false,
  };
  const sessions = [
    session,
    { ...session, session_id: "other-public-id", is_current: false, can_revoke: true },
  ];
  let revoked = null;
  const props = {
    sessions,
    revoking: null,
    onRevoke(id) {
      revoked = id;
    },
  };
  const html = renderToStaticMarkup(React.createElement(TeamSessionList, props));

  assert.match(html, /My &lt;img/);
  assert.doesNotMatch(html, /<img/);

  assert.equal((html.match(/<button/g) ?? []).length, 1);
  const tree = TeamSessionList(props);
  findElement(tree, (element) => element.props.action).props.action.props.onClick();
  assert.equal(revoked, "other-public-id");

  const unavailable = renderToStaticMarkup(
    React.createElement(TeamSessionList, {
      ...props,
      sessions: [{ ...session, is_current: false, can_revoke: false }],
    }),
  );
  assert.doesNotMatch(unavailable, /<button/);
});

test("the profile card names the team spaces already saved on this desktop", () => {
  const html = renderToStaticMarkup(
    React.createElement(ProfileCard, {
      identity,
      identityError: null,
      copy: idleCopy,
      onEdit() {},
      onAddTeamSpace() {},
      teamSpaces: [
        { connection_id: "11111111-1111-4111-8111-111111111111", display_name: "Lab Alpha" },
        { connection_id: "22222222-2222-4222-8222-222222222222", display_name: "Causal Systems" },
      ],
    }),
  );

  assert.match(html, /Lab Alpha/);
  assert.match(html, /Causal Systems/);
  // Entering a space stays the project index's job; the roster only names them.
  assert.doesNotMatch(html, /<button[^>]*>[^<]*Lab Alpha/);
});

test("a desktop with no saved team space still offers only the Add action", () => {
  const html = renderToStaticMarkup(
    React.createElement(ProfileCard, {
      identity,
      identityError: null,
      copy: idleCopy,
      onEdit() {},
      onAddTeamSpace() {},
    }),
  );

  assert.doesNotMatch(html, /profile-card-row static/);
  assert.match(html, /data-profile-row="Add team space"/);
});

test("a team index names its space and carries the one way back to the local index", () => {
  const teamIdentity = {
    ...identity,
    space_kind: "team",
    space_name: "Causal Systems Lab",
  };
  let exits = 0;
  const html = renderToStaticMarkup(
    React.createElement(ProjectLanding, {
      ...landingProps(teamIdentity),
      onExitTeamSpace() {
        exits += 1;
      },
    }),
  );

  assert.match(html, /Causal Systems Lab/);

  assert.equal(exits, 0);

  assert.match(html, /team-space-exit/);
});

function findElement(node, predicate) {
  if (Array.isArray(node)) {
    for (const child of node) {
      const match = findElement(child, predicate);
      if (match) return match;
    }
    return null;
  }
  if (!node || typeof node !== "object") return null;
  if (node.props && predicate(node)) return node;
  const children = node.props?.children;
  for (const child of Array.isArray(children) ? children : [children]) {
    const match = findElement(child, predicate);
    if (match) return match;
  }
  return null;
}

test("a pending project invitation is shelved beside the projects you have", () => {
  const html = renderToStaticMarkup(
    React.createElement(ProjectLanding, {
      ...landingProps(),
      invitations: [
        {
          invitation_id: "invitation-1",
          project_id: "project-1",
          project_name: "Plasticity study",
          space_name: "Lab space",
          invited_by: "1e6a2f6c-2b6f-4d4a-9d0e-2f0f5a8b2c3d",
          invited_by_name: "Ada Researcher",
          created_at: "2026-08-15T00:00:00Z",
        },
      ],
    }),
  );

  assert.match(html, /Plasticity study/);
  assert.match(html, /Lab space/);
  assert.match(html, /Ada Researcher/);

  assert.equal((html.match(/class="project-invitation-actions">[^]*?<button/g) ?? []).length, 1);
  assert.equal(
    (html.match(/class="project-invitation-actions">([^]*?)<\/span>/)?.[1].match(/<button/g) ?? [])
      .length,
    2,
  );
});

test("an issued device code with an access address shows a scannable QR code and the address", () => {
  const html = renderToStaticMarkup(
    React.createElement(OperatorDeviceGuide, {
      pairing: {
        pairing_id: "ABCD",
        code: "ABCD-EFGHJK",
        expires_at: new Date(Date.now() + 600_000).toISOString(),
        connect_url: "https://lab.tail1234.ts.net/#pair=ABCD-EFGHJK",
      },
      issuing: false,
      onIssue() {},
      onClose() {},
    }),
  );
  assert.match(html, /<svg[^>]*class="landing-team-qr"/);
  assert.match(html, /https:\/\/lab\.tail1234\.ts\.net\/#pair=ABCD-EFGHJK/);
  assert.match(html, /<code>https:\/\/lab\.tail1234\.ts\.net<\/code>/);

  assert.match(html, />ABCD-EFGHJK</);
});

test("a scanned pairing link prefills the code and only accepts the code shape", async () => {
  const { pairingCodeFromHash } = await server.ssrLoadModule("/src/desktop/pairingLink.ts");
  assert.equal(pairingCodeFromHash("#pair=ABCD-EFGHJK"), "ABCD-EFGHJK");
  assert.equal(pairingCodeFromHash("#pair=abcd-efghjk"), "ABCD-EFGHJK");
  assert.equal(pairingCodeFromHash("#pair=ABCD-EFGHJK&x=1"), null);
  assert.equal(pairingCodeFromHash("#/projects/abc"), null);
  assert.equal(pairingCodeFromHash("#pair=<script>"), null);
  assert.equal(pairingCodeFromHash(""), null);
  // A malformed escape must not throw: the parser runs at module load.
  assert.equal(pairingCodeFromHash("#pair=%"), null);
  assert.equal(pairingCodeFromHash("#pair=%E0%A4"), null);
  assert.equal(pairingCodeFromHash("#pair=ABCD%2DEFGHJK"), "ABCD-EFGHJK");
});

test("the ordinary browser does not advertise the desktop Add team space action", () => {
  const html = renderToStaticMarkup(React.createElement(ProjectLanding, landingProps()));

  assert.doesNotMatch(html, /data-profile-row="Add team space"/);
});

test("the personal index never offers an exit, because there is no space to leave", () => {
  const html = renderToStaticMarkup(
    React.createElement(ProjectLanding, { ...landingProps(), onExitTeamSpace() {} }),
  );

  assert.doesNotMatch(html, /team-space-exit/);
});

test("the team profile card opens Members and Devices in Space settings", () => {
  const opened = [];
  const tree = ProfileCard({
    identity: { ...identity, space_kind: "team" },
    identityError: null,
    copy: idleCopy,
    onEdit() {},
    onOpen: (section) => opened.push(section),
    counts: { members: 3, devices: 2 },
  });
  findElement(tree, (element) => element.props.label === "Members").props.onClick();
  findElement(tree, (element) => element.props.label === "Devices").props.onClick();
  assert.deepEqual(opened, ["members", "devices"]);
});

test("the project menu renders backend deletion and personal-only move actions", () => {
  const personal = {
    id: "project-1",
    home_space_id: identity.space_id,
    name: "Personal paper",
    locator: "/tmp/personal/.research/manifest.toml",
    state_location: "/tmp/personal",
    remote: false,
    attention_count: 0,
    can_delete: true,
    delete_unavailable_reason: null,
    delete_confirmation:
      "RCP records will be erased. Repositories and their .research directories remain untouched.",
  };
  const team = {
    ...personal,
    id: "project-2",
    name: "Team paper",
    can_delete: true,
    delete_unavailable_reason: null,
    delete_confirmation:
      "RCP records will be erased. The server-managed checkout and repository deploy key remain; credentials are not revoked.",
  };
  const props = {
    cover: "wood",
    onChooseCover() {},
    onDelete() {},
  };

  const personalMenu = renderToStaticMarkup(
    React.createElement(ProjectActionsMenu, {
      ...props,
      project: personal,
      onMoveToTeam() {},
    }),
  );
  const teamMenu = renderToStaticMarkup(
    React.createElement(ProjectActionsMenu, { ...props, project: team }),
  );

  assert.match(personalMenu, /project-move-action/);
  assert.match(personalMenu, /project-delete-action/);
  assert.doesNotMatch(teamMenu, /project-move-action/);
  assert.match(teamMenu, /project-delete-action/);
});

test("the delete dialog confirms only a loaded, unblocked preview", () => {
  const project = { id: "p", name: "p", can_delete: true, delete_confirmation: "c" };
  const render = (preview) =>
    renderToStaticMarkup(
      React.createElement(ProjectDeleteDialog, {
        project,
        preview,
        busy: false,
        error: null,
        onClose() {},
        onConfirm() {},
        onRetryPreview() {},
      }),
    );
  const stops = [
    { summary: "group-a", items: ["a1", "a2"] },
    { summary: "group-b", items: [] },
  ];

  const open = render({ stops, blocked_reason: null });
  assert.equal(open.match(/class="project-delete-stops"/g)?.length, 1);
  assert.equal(open.match(/<li>/g)?.length, stops.length);
  assert.doesNotMatch(open, /<button class="button danger" type="button" disabled/);

  const blocked = render({ stops: [], blocked_reason: "blocked-sentinel" });
  assert.doesNotMatch(blocked, /project-delete-stops/);
  assert.match(blocked, /blocked-sentinel/);
  assert.match(blocked, /<button class="button danger" type="button" disabled/);

  const loading = render(null);
  assert.match(loading, /<button class="button danger" type="button" disabled/);
  assert.doesNotMatch(loading, /class="icon-button"/);

  const failed = render("failed");
  assert.match(failed, /<button class="button danger" type="button" disabled/);
  assert.equal(failed.match(/class="icon-button"/g)?.length, 1);
});

test("the delete dialog projects the selected project's backend confirmation", () => {
  for (const [id, confirmation] of [
    ["personal", "personal-confirmation-sentinel"],
    ["team", "team-confirmation-sentinel"],
  ]) {
    const project = { id, name: id, can_delete: true, delete_confirmation: confirmation };
    const html = renderToStaticMarkup(
      React.createElement(ProjectDeleteDialog, {
        project,
        busy: false,
        error: null,
        onClose() {},
        onConfirm() {},
        onRetryPreview() {},
      }),
    );
    assert.equal(
      html.match(/<p id="project-delete-warning">(.*?)<\/p>/)?.[1],
      project.delete_confirmation,
    );
  }
});
