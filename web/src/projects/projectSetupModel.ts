import type { ServerOperatorProbe, ServerOperatorRoute } from "../core/desktopRuntime";
import type {
  ProjectCreationControl,
  ProjectCreationIntent,
  ProjectProvisioningCreateRequest,
  ProjectProvisioningProviderProjection,
  ProjectProvisioningResponse,
  ProviderCheckNeeds,
  ProviderId,
} from "../core/types";

const UUID4_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

export interface ProjectMoveSetupRouteInput {
  sourceProjectId: string;
  sourceRequestId?: string | null;
  targetRequestId?: string | null;
}

export type ProjectSetupRoute =
  | { kind: "none" }
  | { kind: "create"; requestId: string | null; groupId?: string }
  | ({ kind: "move"; intent: "move_personal_project_to_team" } & ProjectMoveSetupRouteInput & {
        sourceRequestId: string | null;
        targetRequestId: string | null;
      })
  | { kind: "invalid"; reason: "invalid_provisioning_route" | "invalid_move_route" };

function isCanonicalUuid4(value: string): boolean {
  return UUID4_PATTERN.test(value);
}

function requireCanonicalUuid4(value: string, label: string): string {
  if (!isCanonicalUuid4(value)) {
    throw new Error(`${label} must be a canonical UUID4.`);
  }
  return value;
}

function optionalCanonicalUuid4(value: string | null | undefined, label: string): string | null {
  if (value === null || value === undefined) return null;
  return requireCanonicalUuid4(value, label);
}

function oneQueryValue(params: URLSearchParams, name: string): string | null | undefined {
  const values = params.getAll(name);
  return values.length > 1 ? undefined : (values[0] ?? null);
}

/**
 * Parse the one visible project-setup route. The move variant is deliberately
 * separate from ordinary provisioning so a source project can never be
 * inferred from a generic `request` link.
 */
export function parseProjectSetupRoute(hash: string): ProjectSetupRoute {
  if (hash === "#/projects/new") return { kind: "create", requestId: null };
  if (!hash.startsWith("#/projects/new?")) return { kind: "none" };

  const params = new URLSearchParams(hash.slice(hash.indexOf("?") + 1));
  const intent = oneQueryValue(params, "intent");
  if (intent === "move_personal_project_to_team") {
    const sourceProjectId = oneQueryValue(params, "source_project_id");
    const sourceRequestId = oneQueryValue(params, "source_request_id");
    const targetRequestId = oneQueryValue(params, "target_request_id");
    const allowed = new Set([
      "intent",
      "source_project_id",
      "source_request_id",
      "target_request_id",
    ]);
    const hasUnknown = [...params.keys()].some((name) => !allowed.has(name));
    if (
      hasUnknown ||
      sourceProjectId === null ||
      sourceProjectId === undefined ||
      !isCanonicalUuid4(sourceProjectId) ||
      sourceRequestId === undefined ||
      targetRequestId === undefined
    ) {
      return { kind: "invalid", reason: "invalid_move_route" };
    }
    if ((sourceRequestId === null) !== (targetRequestId === null)) {
      return { kind: "invalid", reason: "invalid_move_route" };
    }
    if (
      (sourceRequestId !== null && !isCanonicalUuid4(sourceRequestId)) ||
      (targetRequestId !== null && !isCanonicalUuid4(targetRequestId))
    ) {
      return { kind: "invalid", reason: "invalid_move_route" };
    }
    return {
      kind: "move",
      intent,
      sourceProjectId,
      sourceRequestId,
      targetRequestId,
    };
  }

  // Preserve the existing create/resume behavior. Its old parser ignored
  // unrelated query keys, so keep accepting them for compatibility.
  const requestId = oneQueryValue(params, "request");
  const groupId = oneQueryValue(params, "group");
  if (
    requestId === undefined ||
    groupId === undefined ||
    (requestId !== null && !isCanonicalUuid4(requestId)) ||
    (groupId !== null && !isCanonicalUuid4(groupId)) ||
    (requestId === null && groupId === null)
  ) {
    return { kind: "invalid", reason: "invalid_provisioning_route" };
  }
  return { kind: "create", requestId, ...(groupId ? { groupId } : {}) };
}

export function routeGroupId(hash: string): string | undefined {
  const route = parseProjectSetupRoute(hash);
  return route.kind === "create" ? route.groupId : undefined;
}

export function projectCreateSetupHash(groupId?: string | null): string {
  if (!groupId) return "#/projects/new";
  return `#/projects/new?group=${requireCanonicalUuid4(groupId, "Project group identity")}`;
}

export function projectMoveSetupHash(input: ProjectMoveSetupRouteInput): string {
  const sourceProjectId = requireCanonicalUuid4(input.sourceProjectId, "Source project identity");
  const sourceRequestId = optionalCanonicalUuid4(input.sourceRequestId, "Source request identity");
  const targetRequestId = optionalCanonicalUuid4(input.targetRequestId, "Target request identity");
  if ((sourceRequestId === null) !== (targetRequestId === null)) {
    throw new Error("Source and target request identities must be created as one pair.");
  }
  const params = new URLSearchParams({
    intent: "move_personal_project_to_team",
    source_project_id: sourceProjectId,
  });
  if (sourceRequestId) params.set("source_request_id", sourceRequestId);
  if (targetRequestId) params.set("target_request_id", targetRequestId);
  return `#/projects/new?${params.toString()}`;
}

export function stateRepositoryAfterRemoval(
  repositories: Array<{ id: number; alias: string }>,
  removedId: number,
  stateRepository: string,
): string {
  const removed = repositories.find((repository) => repository.id === removedId);
  if (removed?.alias !== stateRepository) return stateRepository;
  return repositories.find((repository) => repository.id !== removedId)?.alias ?? "";
}

/** The backend's repository name rule: `[a-z][a-z0-9-]{0,47}`. */
const REPOSITORY_NAME_MAX_LENGTH = 48;

/** A folder path's last segment. */
export function repositoryFolderName(path: string): string {
  return (
    path
      .trim()
      .replace(/[/\\]+$/, "")
      .split(/[/\\]/)
      .at(-1) ?? ""
  );
}

/** A GitHub URL's repository name, or "" until the URL names one. */
export function githubRepositoryName(source: string): string {
  return source.trim().match(/github\.com[/:][^/\s]+\/([^/\s]+?)(?:\.git)?\/?$/i)?.[1] ?? "";
}

function repositoryNameSlug(name: string): string {
  return name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^[^a-z]+/, "")
    .slice(0, REPOSITORY_NAME_MAX_LENGTH)
    .replace(/-+$/, "");
}

/**
 * A new repository's name: the first candidate that makes a valid name, else
 * "research", numbered past the names the project already uses.
 */
export function defaultRepositoryName(
  candidates: readonly string[],
  taken: readonly string[],
): string {
  const base = candidates.map(repositoryNameSlug).find(Boolean) ?? "research";
  const used = new Set(taken);
  if (!used.has(base)) return base;
  for (let index = 2; ; index += 1) {
    const suffix = `-${index}`;
    const stem = base.slice(0, REPOSITORY_NAME_MAX_LENGTH - suffix.length).replace(/-+$/, "");
    if (!used.has(`${stem}${suffix}`)) return `${stem}${suffix}`;
  }
}

/** Draft repositories: one re-derives its name from its source until a name is typed. */
export function withDefaultRepositoryName<
  T extends { id: number; alias: string; nameEdited: boolean },
>(drafts: readonly T[], id: number, candidates: readonly string[]): T[] {
  const draft = drafts.find((item) => item.id === id);
  if (!draft || draft.nameEdited) return [...drafts];
  const taken = drafts.filter((item) => item.id !== id).map((item) => item.alias.trim());
  const alias = defaultRepositoryName(candidates, taken);
  return drafts.map((item) => (item.id === id ? { ...item, alias } : item));
}

/** The canonical choice follows its repository through a rename. */
export function stateRepositoryAfterRename(
  before: ReadonlyArray<{ id: number; alias: string }>,
  after: ReadonlyArray<{ id: number; alias: string }>,
  stateRepository: string,
): string {
  const id = before.find((repository) => repository.alias === stateRepository)?.id;
  return after.find((repository) => repository.id === id)?.alias ?? stateRepository;
}

export function repositoryPickerPresentation(location: "local" | "ssh", desktop: boolean) {
  return {
    showPicker: location === "local" && desktop,
    showSshBrowser: location === "ssh",
    hint:
      location === "local" && !desktop
        ? "Paste an absolute path. Finder selection is available in the desktop app."
        : null,
  };
}

export function selectedProjectCreationIntent(
  control: ProjectCreationControl,
): ProjectCreationIntent {
  const preselected = control.intents.filter((intent) => intent.eligible && intent.preselected);
  if (preselected.length === 1) return preselected[0].intent;
  const eligible = control.intents.filter((intent) => intent.eligible);
  if (eligible.length === 1) return eligible[0].intent;
  throw new Error("The backend did not select one available project setup intent.");
}

export function assertSupportedProjectCreationIntent(
  control: ProjectCreationControl,
  intent: ProjectCreationIntent,
): void {
  const selected = control.intents.find((item) => item.intent === intent);
  if (!selected?.eligible) {
    throw new Error("The selected project setup intent is not available from this backend.");
  }
  const expectedFields: Record<ProjectCreationIntent, string[]> = {
    use_existing_checkout_personally: [
      "name",
      "repositories",
      "state_repository",
      "execution",
      "confirmed",
    ],
    create_shared_team_project: ["machines", "repositories", "provider_checks"],
    move_personal_project_to_team: ["source_project", "team_connection"],
  };
  const actualFields = new Set(selected.required_fields);
  if (
    actualFields.size !== selected.required_fields.length ||
    actualFields.size !== expectedFields[intent].length ||
    expectedFields[intent].some((field) => !actualFields.has(field))
  ) {
    throw new Error("This build does not support the backend's project setup field contract.");
  }
  if (intent !== "move_personal_project_to_team" && selected.pinned_source_project_id !== null) {
    throw new Error("Only a personal-to-team move may pin an existing source project.");
  }
}

export function projectCreationPrimaryLabel(control: ProjectCreationControl): string {
  const selected = selectedProjectCreationIntent(control);
  return control.intents.find((intent) => intent.intent === selected)?.primary_action_label ?? "";
}

export function projectProvisioningRequestId(hash: string): string | null {
  const route = parseProjectSetupRoute(hash);
  return route.kind === "create" ? route.requestId : null;
}

export function invalidProjectProvisioningHash(hash: string): boolean {
  return hash.startsWith("#/projects/new?") && parseProjectSetupRoute(hash).kind === "invalid";
}

export function projectProvisioningHash(requestId: string, groupId?: string): string {
  if (!isCanonicalUuid4(requestId)) {
    throw new Error("Project provisioning request identity must be a canonical UUID4.");
  }
  const params = new URLSearchParams({ request: requestId });
  // A resumed setup still files the project into the group it started from.
  if (groupId) params.set("group", requireCanonicalUuid4(groupId, "Project group identity"));
  return `#/projects/new?${params.toString()}`;
}

export function formatCommandArgv(argv: string[]): string {
  return argv
    .map((value) =>
      value && /^[A-Za-z0-9_@%+=:,./-]+$/.test(value)
        ? value
        : `'${value.replaceAll("'", "'\\''")}'`,
    )
    .join(" ");
}

export function buildTeamProvisioningRequest({
  name,
  stateRepository,
  defaultAutoResearchInvocationCeiling,
  machines,
  repositories,
  providerChecks,
}: {
  name: string;
  stateRepository: string;
  defaultAutoResearchInvocationCeiling: number;
  machines: ProjectProvisioningCreateRequest["machines"];
  repositories: ProjectProvisioningCreateRequest["repositories"];
  providerChecks: ProjectProvisioningCreateRequest["provider_checks"];
}): ProjectProvisioningCreateRequest {
  const aliases = repositories.map((repository) => repository.alias);
  return {
    name: name.trim(),
    state_repository: stateRepository,
    project_truth_scope: aliases,
    // Agents read every repository; the create API still takes a default, the whole scope.
    default_run_truth_scope: aliases,
    default_auto_research_invocation_ceiling: defaultAutoResearchInvocationCeiling,
    machines,
    repositories,
    provider_checks: providerChecks,
  };
}

/** The route a successful probe proved, while it is for the connection on screen. */
export function provedRoute(
  probe: ServerOperatorProbe | null | undefined,
  connectionId: string | null | undefined,
): ServerOperatorRoute | null {
  return probe?.available && connectionId && probe.connection_id === connectionId
    ? probe.route
    : null;
}

/** A machine card's name, or its id when the card is not in the list. */
export function machineCardName(
  machines: ReadonlyArray<{ machine_id: string; name: string }>,
  machineId: string,
): string {
  return machines.find((machine) => machine.machine_id === machineId)?.name ?? machineId;
}

/**
 * A poll replaces the view only when no Set up click started or settled while
 * it was in flight, and never with an older revision, so an answer that
 * overlapped a click cannot put an older state back.
 */
export function provisioningPollReplaces(
  current: Pick<ProjectProvisioningResponse, "revision"> | null,
  next: Pick<ProjectProvisioningResponse, "revision">,
  issuedAfterLastClick: boolean,
): boolean {
  return issuedAfterLastClick && (!current || next.revision >= current.revision);
}

/** Open requests, plus cancelled ones whose GitHub deploy keys still need removing. */
export function listedSetupRequests(
  requests: ProjectProvisioningResponse[],
): ProjectProvisioningResponse[] {
  return requests.filter(
    (request) =>
      request.completed_at === null &&
      (request.cancelled_at === null ||
        request.cancellation_disposition === "prepared_state_preserved"),
  );
}

export type AgentCliTone = "ready" | "needs" | "failed" | "checking" | "waiting";

const CLI_TONE_ORDER: AgentCliTone[] = ["needs", "failed", "checking", "waiting", "ready"];

/** The fold's summary tone: a human action outranks a CLI still being checked. */
export function agentCliFoldTone(rows: ReadonlyArray<Pick<AgentCliRow, "tone">>): AgentCliTone {
  return CLI_TONE_ORDER.find((tone) => rows.some((row) => row.tone === tone)) ?? "ready";
}

export interface AgentCliRow {
  key: string;
  provider: ProviderId;
  machineId: string;
  need: ProviderCheckNeeds | null;
  label: string;
  version: string | null;
  tone: AgentCliTone;
  state: string;
  detail: string | null;
  facts: string;
}

const CLI_NEEDS_ORDER: ProviderCheckNeeds[] = [
  "connection",
  "install",
  "update",
  "sign_in",
  "settings",
];

const CLI_NEED_TITLES: Record<ProviderCheckNeeds, (label: string) => string> = {
  connection: (label) => `Reach ${label}`,
  install: (label) => `Install ${label}`,
  update: (label) => `Update ${label}`,
  sign_in: (label) => `Sign ${label} in`,
  settings: (label) => `Check ${label} settings`,
};

/** The status line for a stop on an agent CLI: what to do, named by the CLI. */
export function agentCliStopTitle(rows: ReadonlyArray<AgentCliRow>): string | null {
  const row = rows.find((item) => item.need !== null);
  return row?.need ? CLI_NEED_TITLES[row.need](row.label) : null;
}

const CLI_NEEDS_LABELS: Record<ProviderCheckNeeds, string> = {
  connection: "Can't connect",
  install: "Needs install",
  update: "Needs update",
  sign_in: "Needs sign-in",
  settings: "Check settings",
};

/**
 * One row per agent CLI on each machine, however many roles share it. A CLI is
 * ready only when every role using it is; otherwise it shows its most basic need
 * first, since signing in cannot help a CLI that is not installed.
 */
export function agentCliRows(
  checks: ReadonlyArray<
    Pick<
      ProjectProvisioningProviderProjection,
      | "provider"
      | "provider_label"
      | "machine_id"
      | "ready"
      | "needs"
      | "version"
      | "diagnostic"
      | "binary_path"
      | "execution_account"
    >
  >,
  machineName: (machineId: string) => string,
  setupRunning: boolean,
): AgentCliRow[] {
  const groups = new Map<string, typeof checks>();
  for (const check of checks) {
    const key = `${check.machine_id}\u0000${check.provider}`;
    groups.set(key, [...(groups.get(key) ?? []), check]);
  }
  const machineCount = new Set(checks.map((check) => check.machine_id)).size;
  return [...groups].map(([key, group]) => {
    const first = group[0]!;
    const label =
      machineCount > 1
        ? `${first.provider_label} · ${machineName(first.machine_id)}`
        : first.provider_label;
    const version = group.find((check) => check.version)?.version ?? null;
    const proof = group.find((check) => check.binary_path);
    const facts = [proof?.binary_path, proof?.execution_account].filter(Boolean).join("\n");
    const row = {
      key,
      provider: first.provider,
      machineId: first.machine_id,
      label,
      version,
      facts,
      need: null,
    };
    const need = CLI_NEEDS_ORDER.find((item) => group.some((check) => check.needs === item));
    if (group.every((check) => check.ready))
      return { ...row, tone: "ready", state: "Ready", detail: null };
    if (need) {
      const detail = group.find((check) => check.needs === need)?.diagnostic ?? null;
      return { ...row, need, tone: "needs", state: CLI_NEEDS_LABELS[need], detail };
    }
    const detail = group.find((check) => check.diagnostic)?.diagnostic ?? null;
    if (detail) return { ...row, tone: "failed", state: "Needs attention", detail };
    return setupRunning
      ? { ...row, tone: "checking", state: "Checking", detail: null }
      : { ...row, tone: "waiting", state: "Waiting for setup", detail: null };
  });
}
