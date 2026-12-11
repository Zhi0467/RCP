import { projectAgentPath, threadPath } from "../agents/agentRoutes.ts";
import type { MachineSettingsRecord } from "../projects/spaceMachines";
import type {
  AddProjectMachineRequest,
  EvidenceFlag,
  ChatBrowserPreference,
  MachineBrowserReadiness,
  DependencyStatus,
  AgentQuestion,
  AnswerQuestionRequest,
  UpdateNotice,
  MachinePowerStatus,
  Machine,
  ExternalWatcherRecord,
  ChatAttachmentDescriptor,
  ChatDisplay,
  ChatTranscript,
  ChatReads,
  ChatMessage,
  SteerRequest,
  Episode,
  GraphRef,
  EpisodeMessage,
  EpisodeTimelineResponse,
  MergeEpisodeBody,
  MergePreview,
  EpisodeTimelineText,
  EpisodeMode,
  ExperimentLoopIndex,
  ExperimentStartResponse,
  AgentTaskRequest,
  IdentityResponse,
  MachineDirectoryListing,
  MachineDirectoryRequest,
  AllProjectCacheClearResult,
  ProjectCacheClearResult,
  ProjectDigest,
  ProjectDigestMark,
  ProjectProvisioningCreateRequest,
  ProjectProvisioningResponse,
  ProjectSnapshot,
  ProjectDeletionPreview,
  ProviderId,
  ProviderLoginAccount,
  ProviderLoginSetting,
  ProviderLoginSettings,
  ProviderLoginSettingValue,
  ProviderLoginState,
  ProviderSignInStatus,
  ProviderResumeSummary,
  ServerStatus,
  ServiceConnection,
  ServiceAddress,
  ServiceConnectionCreateRequest,
  ServiceConnections,
  ServiceConnectionUpdate,
  ServiceModels,
  TranscriptionResult,
  SpaceMachineCreateRequest,
  SpaceMachineUpdateRequest,
  SpaceRunIndexEntry,
  SpaceUserSummary,
  StartEpisodeRequest,
  TeamInvitation,
  TeamInvitationIssue,
  TeamDevicePairing,
  TeamDevicePairingStatus,
  TeamSession,
  VoiceSessionResponse,
  VoiceSettings,
  GraphTargetRef,
} from "./types";
import { graphTargetUrl, MAIN_GRAPH } from "./graphTarget.ts";
import { pageStays } from "./pageExit.ts";

type MutationFailureHandler = (path: string) => Promise<void>;
type IdentityNameRequiredHandler = () => Promise<boolean>;
type TransportFailureHandler = () => void;
type AccessLossHandler = () => void;

let mutationFailureHandler: MutationFailureHandler | null = null;
let transportFailureHandler: TransportFailureHandler | null = null;
let identityNameRequiredHandler: IdentityNameRequiredHandler | null = null;
let accessLossHandler: AccessLossHandler | null = null;
let pinnedInstanceId: string | null = null;

export const TEAM_SHELL_PROTOCOL_HEADER = "RCP-Team-Shell-Protocol";
export const TEAM_SHELL_PROTOCOL_VERSION = 3;

export class ApiError extends Error {
  readonly status: number;
  readonly code: string | undefined;
  /** The route's structured `detail`, for callers that read its fields. */
  readonly detail: Record<string, unknown> | undefined;

  constructor(message: string, status: number, detail?: Record<string, unknown>) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.code = typeof detail?.code === "string" ? detail.code : undefined;
  }
}

export async function api<T>(
  path: string,
  init?: RequestInit,
  options: {
    retryIdentity?: boolean;
    /** Bounds each attempt, never the human's display-name prompt between them. */
    attemptTimeoutMs?: number;
    /** A POST display read must not trigger mutation-failure reconciliation. */
    readOnly?: boolean;
    /** The body a previous read returned with its ETag; a 304 answer returns it again. */
    kept?: { etag: string; body: unknown };
    onEtag?: (etag: string | null) => void;
  } = {},
): Promise<T> {
  const mutation = !options.readOnly && isMutationRequest(init);
  const headers = new Headers(init?.headers);
  if (options.kept) headers.set("If-None-Match", options.kept.etag);
  if (!headers.has("Content-Type") && !(init?.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  if (
    path === "/api/projects" ||
    path === "/api/team/session/exchange" ||
    (init?.method === "DELETE" && /^\/api\/projects\/[^/]+$/.test(path))
  ) {
    headers.set(TEAM_SHELL_PROTOCOL_HEADER, String(TEAM_SHELL_PROTOCOL_VERSION));
  }
  if (mutation && pinnedInstanceId) headers.set("X-RCP-Instance-ID", pinnedInstanceId);
  const request = () =>
    fetch(path, {
      ...init,
      headers,
      ...(options.attemptTimeoutMs !== undefined
        ? {
            signal: init?.signal
              ? AbortSignal.any([init.signal, AbortSignal.timeout(options.attemptTimeoutMs)])
              : AbortSignal.timeout(options.attemptTimeoutMs),
          }
        : {}),
    });
  let response: Response;
  try {
    response = await request();
  } catch (error) {
    await pageStays(error);
    notifyTransportFailure(error);
    if (mutation) await notifyMutationFailure(path);
    throw error;
  }
  if (response.status === 304 && options.kept) return options.kept.body as T;
  if (!response.ok) {
    if (
      typeof window !== "undefined" &&
      response.status === 401 &&
      path !== "/api/owner/exchange" &&
      path !== "/api/owner/redeem"
    ) {
      window.dispatchEvent(new Event("rcp:session-required"));
    }
    if (!mutation && (response.status === 401 || response.status === 403)) accessLossHandler?.();
    const body = await readErrorBody(response);
    if (
      mutation &&
      options.retryIdentity !== false &&
      identityNameIsRequired(response.status, body) &&
      identityNameRequiredHandler
    ) {
      const originalError = apiError(response.status, body);
      if (!(await identityNameRequiredHandler())) throw originalError;
      try {
        response = await request();
      } catch (error) {
        await pageStays(error);
        notifyTransportFailure(error);
        await notifyMutationFailure(path);
        throw error;
      }
      if (response.ok) return readJson<T>(response);
      const retryBody = await readErrorBody(response);
      await notifyMutationFailure(path);
      throw apiError(response.status, retryBody);
    }
    if (mutation) await notifyMutationFailure(path);
    throw apiError(response.status, body);
  }
  options.onEtag?.(response.headers.get("ETag"));
  return readJson<T>(response);
}

// A body can also be cut off by a dropped transport; a parse error cannot.
async function readJson<T>(response: Response): Promise<T> {
  if (response.status === 204) return undefined as T;
  try {
    return (await response.json()) as T;
  } catch (error) {
    await pageStays(error);
    if (error instanceof TypeError) notifyTransportFailure(error);
    throw error;
  }
}

function readErrorBody(response: Response): Promise<unknown> {
  return readJson(response).catch(() => ({ detail: response.statusText }));
}

export function isMutationRequest(init?: RequestInit): boolean {
  return !["GET", "HEAD", "OPTIONS"].includes((init?.method ?? "GET").toUpperCase());
}

export function registerMutationFailureHandler(handler: MutationFailureHandler | null): void {
  mutationFailureHandler = handler;
}

/** Called whenever a read is refused with 401 or 403: the page lost its identity or access. */
export function registerAccessLossHandler(handler: AccessLossHandler | null): void {
  accessLossHandler = handler;
}

/** Called, without waiting, whenever a request never reached the backend. */
export function registerTransportFailureHandler(handler: TransportFailureHandler | null): void {
  transportFailureHandler = handler;
}

function notifyTransportFailure(error: unknown): void {
  // fetch reports an unreachable server as TypeError; an abort rejects with its
  // reason (AbortError, TimeoutError, or the caller's own error) and is no outage.
  if (!(error instanceof TypeError)) return;
  transportFailureHandler?.();
}

export function registerIdentityNameRequiredHandler(
  handler: IdentityNameRequiredHandler | null,
): void {
  identityNameRequiredHandler = handler;
}

export function pinApiInstance(instanceId: string | null): void {
  pinnedInstanceId = instanceId;
}

export function exchangeTeamSession(token: string): Promise<IdentityResponse> {
  return api<IdentityResponse>("/api/team/session/exchange", {
    method: "POST",
    body: JSON.stringify({ token }),
  });
}

export function loadTeamInvitations(): Promise<TeamInvitation[]> {
  return api<TeamInvitation[]>("/api/team/invitations");
}

export function loadTeamSessions(): Promise<TeamSession[]> {
  return api<TeamSession[]>("/api/team/sessions");
}

export function createTeamDevicePairing(): Promise<TeamDevicePairing> {
  return api<TeamDevicePairing>("/api/team/devices/pairings", {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export function loadTeamDevicePairing(pairingId: string): Promise<TeamDevicePairingStatus> {
  return api<TeamDevicePairingStatus>(
    `/api/team/devices/pairings/${encodeURIComponent(pairingId)}`,
  );
}

export function pairTeamDevice(code: string, label: string): Promise<IdentityResponse> {
  return api<IdentityResponse>("/api/team/devices/pair", {
    method: "POST",
    body: JSON.stringify({ code, label }),
  });
}

export function revokeTeamSession(sessionId: string): Promise<{ ok: boolean }> {
  return api<{ ok: boolean }>(`/api/team/sessions/${encodeURIComponent(sessionId)}/revoke`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export function loadSpaceUsers(): Promise<SpaceUserSummary[]> {
  return api<SpaceUserSummary[]>("/api/space/users");
}

export function createTeamInvitation(): Promise<TeamInvitationIssue> {
  return api<TeamInvitationIssue>("/api/team/invitations", {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export function revokeTeamInvitation(invitationId: string): Promise<TeamInvitation> {
  return api<TeamInvitation>(`/api/team/invitations/${encodeURIComponent(invitationId)}/revoke`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export function createTeamProjectProvisioning(
  body: ProjectProvisioningCreateRequest,
): Promise<ProjectProvisioningResponse> {
  return api<ProjectProvisioningResponse>("/api/project-provisioning/requests", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function loadUpdateNotice(): Promise<UpdateNotice> {
  return api<UpdateNotice>("/api/update-notice");
}

/** `refresh` asks the server to look up the latest release again first. */
export function loadServerStatus(refresh = false): Promise<ServerStatus> {
  return api<ServerStatus>(refresh ? "/api/server-status?refresh=true" : "/api/server-status");
}

export type ProjectRepositoryRequest =
  | {
      kind: "add_repository";
      repository: {
        alias: string;
        /** One of the two: a GitHub URL cloned onto the base, or a folder already there. */
        source?: string;
        path?: string;
        count_as_project_truth: boolean;
      };
    }
  | { kind: "connect_repository"; alias: string; source: string };

export function createProjectRepositoryRequest(
  projectId: string,
  body: ProjectRepositoryRequest,
): Promise<ProjectProvisioningResponse> {
  return api<ProjectProvisioningResponse>(
    `/api/projects/${encodeURIComponent(projectId)}/repository-requests`,
    { method: "POST", body: JSON.stringify(body) },
  );
}

export function loadProjectProvisioningRequests(): Promise<ProjectProvisioningResponse[]> {
  return api<ProjectProvisioningResponse[]>("/api/project-provisioning/requests");
}

export function loadProjectProvisioningRequest(
  requestId: string,
): Promise<ProjectProvisioningResponse> {
  return api<ProjectProvisioningResponse>(
    `/api/project-provisioning/requests/${encodeURIComponent(requestId)}`,
  );
}

export function startProjectProvisioningSetup(
  requestId: string,
): Promise<ProjectProvisioningResponse> {
  return api<ProjectProvisioningResponse>(
    `/api/project-provisioning/requests/${encodeURIComponent(requestId)}/setup`,
    { method: "POST", body: JSON.stringify({}) },
  );
}

export function cancelProjectProvisioningRequest(
  requestId: string,
): Promise<ProjectProvisioningResponse> {
  return api<ProjectProvisioningResponse>(
    `/api/project-provisioning/requests/${encodeURIComponent(requestId)}/cancel`,
    { method: "POST", body: JSON.stringify({}) },
  );
}

export function completeProjectProvisioningRequest(
  requestId: string,
  finalReviewDigest: string,
  inviteUserIds: string[] = [],
): Promise<ProjectProvisioningResponse> {
  return api<ProjectProvisioningResponse>(
    `/api/project-provisioning/requests/${encodeURIComponent(requestId)}/complete`,
    {
      method: "POST",
      body: JSON.stringify({
        final_review_digest: finalReviewDigest,
        invite_user_ids: inviteUserIds,
      }),
    },
  );
}

async function notifyMutationFailure(path: string): Promise<void> {
  if (mutationFailureHandler) await mutationFailureHandler(path);
}

function identityNameIsRequired(status: number, body: unknown): boolean {
  if (status !== 428 || !body || typeof body !== "object") return false;
  const detail = (body as { detail?: unknown }).detail;
  return (
    Boolean(detail) &&
    typeof detail === "object" &&
    (detail as { code?: unknown }).code === "identity_name_required"
  );
}

/** Stable admission codes share one human-readable explanation across composers. */
export const TURN_REFUSAL_REASONS: Readonly<Record<string, string>> = {
  episode_merge_reserved:
    "This branch is being merged. Send your message after the merge finishes.",
  episode_isolation_unavailable:
    "This branch's code worktree is no longer available. Start a conversation on Main to continue.",
  auto_research_child_read_only:
    "The orchestrator lineage or its child Experiment is still running. Message the orchestrator in Runs.",
  auto_research_child_episode_owned:
    "This turn belongs to its Auto-research episode. Message the orchestrator or use Add N turns.",
  chat_fork_source_moved:
    "The source conversation moved on after this branch was made. Branch from a newer turn to continue.",
  chat_fork_source_unavailable:
    "The source conversation's session is no longer available. Branch it again or start a new conversation.",
  chat_session_expired: "This chat's agent session was cleared. Start a new session to continue.",
  chat_turn_not_branchable: "This turn cannot be branched. Try the newest finished turn.",
  chat_branch_request_reused: "This branch request already opened another chat. Try again.",
  default_thread_cannot_be_archived: "Your original agent cannot be archived.",
  graph_branch_archived: "This graph branch is archived. Unarchive it to continue here.",
  chat_archived: "This chat is archived. Restore it to continue.",
  chat_has_live_work:
    "This chat still has a running or paused turn, Experiment, or watcher. Stop it before archiving.",
};

/** Stable request refusal codes outside turn admission, each read as one sentence. */
export const REQUEST_REFUSAL_REASONS: Readonly<Record<string, string>> = {
  host_invalid:
    "RCP did not accept the address this page was opened from. Open RCP at its usual address.",
};

function knownReason(code: unknown): string | undefined {
  if (typeof code !== "string") return undefined;
  if (Object.hasOwn(TURN_REFUSAL_REASONS, code)) return TURN_REFUSAL_REASONS[code];
  return Object.hasOwn(REQUEST_REFUSAL_REASONS, code) ? REQUEST_REFUSAL_REASONS[code] : undefined;
}

/** What a refusal without a readable reason says, rather than its raw body. */
function unexplained(status: number): string {
  return `The server refused this request (${status}).`;
}

function apiError(status: number, body: unknown): ApiError {
  const detail =
    body && typeof body === "object" && "detail" in body
      ? (body as { detail: unknown }).detail
      : undefined;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const { message, code } = detail as { message?: unknown; code?: unknown };
    return new ApiError(
      knownReason(code) ?? (typeof message === "string" ? message : unexplained(status)),
      status,
      detail as Record<string, unknown>,
    );
  }
  // Task admission currently returns its stable refusal code as string detail.
  const codeReason = knownReason(detail);
  if (codeReason !== undefined) return new ApiError(codeReason, status, { code: detail as string });
  if (Array.isArray(detail) && typeof detail[0]?.msg === "string") {
    return new ApiError(detail[0].msg, status);
  }
  const reason = (body as { reason?: unknown } | null)?.reason;
  if (detail === undefined && typeof reason === "string") {
    return new ApiError(reason, status, { reason });
  }
  return new ApiError(typeof detail === "string" ? detail : unexplained(status), status);
}

export function clearProjectCaches(apiBase: string): Promise<ProjectCacheClearResult> {
  return api<ProjectCacheClearResult>(`${apiBase}/caches`, { method: "DELETE" });
}

export function clearAllProjectCaches(projectId: string): Promise<AllProjectCacheClearResult> {
  return api<AllProjectCacheClearResult>(
    `/api/projects/${encodeURIComponent(projectId)}/caches/all`,
    {
      method: "DELETE",
    },
  );
}

/** The official skills a Space offers; it has no project Settings. */
export function loadSpaceSkills(): Promise<
  Pick<ProjectSnapshot, "skill_catalog" | "skill_defaults">
> {
  return api("/api/skills");
}

export async function loadSpaceMachines(): Promise<MachineSettingsRecord[]> {
  return (await api<{ machines: MachineSettingsRecord[] }>("/api/space/machines")).machines;
}

/** Record the host key the member compared; the route refuses one that moved or is recorded. */
export function trustMachineHostKey(
  host: string,
  fingerprint: string,
): Promise<{ trusted: string }> {
  return api("/api/space/machines/host-key", {
    method: "POST",
    body: JSON.stringify({ host, fingerprint }),
  });
}

export function createSpaceMachine(
  request: SpaceMachineCreateRequest,
): Promise<MachineSettingsRecord> {
  return api<MachineSettingsRecord>("/api/space/machines", {
    method: "POST",
    body: JSON.stringify(request),
  });
}

export function updateSpaceMachine(
  machineId: string,
  request: SpaceMachineUpdateRequest,
): Promise<MachineSettingsRecord> {
  return api<MachineSettingsRecord>(`/api/space/machines/${encodeURIComponent(machineId)}`, {
    method: "PATCH",
    body: JSON.stringify(request),
  });
}

export function deleteSpaceMachine(machineId: string): Promise<unknown> {
  return api<unknown>(`/api/space/machines/${encodeURIComponent(machineId)}`, {
    method: "DELETE",
  });
}

export function listMachineDirectory(
  machineId: string,
  request: MachineDirectoryRequest,
  signal?: AbortSignal,
): Promise<MachineDirectoryListing> {
  return api<MachineDirectoryListing>(
    `/api/space/machines/${encodeURIComponent(machineId)}/directories`,
    { method: "POST", body: JSON.stringify(request), signal },
  );
}

/** Finds the provider's executable on the machine and records it on the space card. */
export function resolveSpaceMachineProvider(
  machineId: string,
  provider: ProviderId,
): Promise<MachineSettingsRecord> {
  return api<MachineSettingsRecord>(
    `/api/space/machines/${encodeURIComponent(machineId)}/providers/${encodeURIComponent(provider)}/resolve`,
    { method: "POST" },
  );
}

const providerUpdatePath = (machineId: string, provider: ProviderId) =>
  `/api/space/machines/${encodeURIComponent(machineId)}/providers/${encodeURIComponent(provider)}/update`;

/** Starts the in-app update of the provider's CLI on the machine. */
export function startProviderUpdate(machineId: string, provider: ProviderId): Promise<void> {
  return api(providerUpdatePath(machineId, provider), { method: "POST" });
}

/** Re-runs the card's scheduler, helper, and reach probes now. */
export function checkSpaceMachineCompute(machineId: string): Promise<MachineSettingsRecord> {
  return api<MachineSettingsRecord>(
    `/api/space/machines/${encodeURIComponent(machineId)}/compute/check`,
    { method: "POST" },
  );
}

/** Unlinks a machine from a project; the space card stays. */
export function removeProjectMachine(
  projectId: string,
  machineId: string,
): Promise<ProjectSnapshot> {
  return api<ProjectSnapshot>(
    `/api/projects/${encodeURIComponent(projectId)}/machines/${encodeURIComponent(machineId)}`,
    { method: "DELETE" },
  );
}

/** Appends a space machine to a project's manifest. */
export function addProjectMachine(projectId: string, machineId: string): Promise<ProjectSnapshot> {
  const request: AddProjectMachineRequest = { machine_id: machineId };
  return api<ProjectSnapshot>(`/api/projects/${encodeURIComponent(projectId)}/machines`, {
    method: "POST",
    body: JSON.stringify(request),
  });
}

export function loadProjectReadiness(
  apiBase: string,
  refresh = false,
): Promise<
  Pick<
    ProjectSnapshot,
    | "provider_logins"
    | "provider_readiness"
    | "providers"
    | "provider_skill_inventories"
    | "agent_profiles"
    | "run_on"
  >
> {
  return api(`${apiBase}/readiness${refresh ? "?refresh=true" : ""}`);
}

export interface ChatAttachmentUpload {
  attachment_set_id: string;
  attachment: ChatAttachmentDescriptor;
}

export function uploadChatAttachment(
  apiBase: string,
  chatId: string,
  file: File,
  clientId: string,
  attachmentSetId?: string | null,
): Promise<ChatAttachmentUpload> {
  return uploadComposerAttachment(
    projectAgentPath(apiBase, chatId, "attachments"),
    file,
    clientId,
    attachmentSetId,
  );
}

/** Upload to the owner's attachment collection with the shared multipart contract. */
export function uploadComposerAttachment(
  attachmentsUrl: string,
  file: File,
  clientId: string,
  attachmentSetId?: string | null,
): Promise<ChatAttachmentUpload> {
  const body = new FormData();
  body.append("file", file, file.name);
  body.append("client_id", clientId);
  if (attachmentSetId) body.append("attachment_set_id", attachmentSetId);
  return api<ChatAttachmentUpload>(attachmentsUrl, {
    method: "POST",
    body,
  });
}

export function removeChatAttachment(
  apiBase: string,
  chatId: string,
  attachmentSetId: string,
  attachmentId: string,
  clientId: string,
): Promise<{ removed: boolean }> {
  return removeComposerAttachment(
    projectAgentPath(apiBase, chatId, "attachments"),
    attachmentSetId,
    attachmentId,
    clientId,
  );
}

export function removeComposerAttachment(
  attachmentsUrl: string,
  attachmentSetId: string,
  attachmentId: string,
  clientId: string,
): Promise<{ removed: boolean }> {
  const [path, search] = attachmentsUrl.split("?");
  const query = new URLSearchParams(search);
  query.set("attachment_set_id", attachmentSetId);
  query.set("client_id", clientId);
  return api<{ removed: boolean }>(`${path}/${encodeURIComponent(attachmentId)}?${query}`, {
    method: "DELETE",
  });
}

/** Opens a new chat whose history ends at one finished turn of this chat. */
export function branchChat(
  chatId: string,
  operationId: string,
  requestId: string,
): Promise<ChatTranscript> {
  return api<ChatTranscript>(`${threadPath(chatId)}/branch`, {
    method: "POST",
    body: JSON.stringify({ operation_id: operationId, request_id: requestId }),
  });
}

export function loadGraphRefs(projectId: string): Promise<GraphRef[]> {
  return api<GraphRef[]>(`/api/projects/${encodeURIComponent(projectId)}/graph-refs`);
}

export function createGraphFork(
  projectId: string,
  target: GraphTargetRef,
  revision: number,
  requestId: string,
  name?: string,
): Promise<GraphRef> {
  const ref = target.kind === "main" ? "main" : `branch:${target.branch_id}`;
  return api<GraphRef>(`/api/projects/${encodeURIComponent(projectId)}/graph-refs`, {
    method: "POST",
    body: JSON.stringify({
      request_id: requestId,
      at: `${ref}@${revision}`,
      name: name || undefined,
    }),
  });
}

export function mergeGraphFork(
  projectId: string,
  branchId: string,
  requestId: string,
): Promise<{ operation_id: string; status: string }> {
  return api(
    `/api/projects/${encodeURIComponent(projectId)}/graph-refs/${encodeURIComponent(branchId)}/merge`,
    { method: "POST", body: JSON.stringify({ request_id: requestId }) },
  );
}

export function renameGraphBranch(
  projectId: string,
  branchId: string,
  name: string,
): Promise<GraphRef> {
  return api<GraphRef>(
    `/api/projects/${encodeURIComponent(projectId)}/graph-refs/${encodeURIComponent(branchId)}/name`,
    { method: "PUT", body: JSON.stringify({ name }) },
  );
}

export function setGraphBranchArchived(
  projectId: string,
  branchId: string,
  archived: boolean,
): Promise<GraphRef> {
  return api<GraphRef>(
    `/api/projects/${encodeURIComponent(projectId)}/graph-refs/${encodeURIComponent(branchId)}/archived`,
    { method: "PUT", body: JSON.stringify({ archived }) },
  );
}

export function loadEpisodes(
  apiBase: string,
  mode?: EpisodeMode,
  episodeId?: string,
): Promise<Episode[]> {
  const query = new URLSearchParams();
  if (mode) query.set("mode", mode);
  if (episodeId) query.set("episode_id", episodeId);
  const suffix = query.size ? `?${query}` : "";
  return api<Episode[]>(`${apiBase}/episodes${suffix}`);
}

/** Start on the supplied graph route and retain the server's overlap receipt. */
export function startExperimentRun(
  path: string,
  request: AgentTaskRequest,
  requestId?: string,
): Promise<ExperimentStartResponse> {
  return api<ExperimentStartResponse>(path, {
    method: "POST",
    body: JSON.stringify(request),
    ...(requestId ? { headers: { "Idempotency-Key": requestId } } : {}),
  });
}

export function loadExperimentEpisodes(): Promise<ExperimentLoopIndex> {
  return api<ExperimentLoopIndex>("/api/episodes?mode=experiment_loop");
}

export function loadProjectExperimentEpisodes(projectId: string): Promise<ExperimentLoopIndex> {
  return api<ExperimentLoopIndex>(
    `/api/projects/${encodeURIComponent(projectId)}/experiment-episodes?mode=experiment_loop`,
  );
}

export function loadSpaceRuns(): Promise<SpaceRunIndexEntry[]> {
  return api<SpaceRunIndexEntry[]>("/api/space/runs");
}

export function startEpisode(
  apiBase: string,
  request: StartEpisodeRequest,
  requestId?: string,
): Promise<Episode> {
  return api<Episode>(`${apiBase}/episodes`, {
    method: "POST",
    ...(requestId ? { headers: { "Idempotency-Key": requestId } } : {}),
    body: JSON.stringify(request),
  });
}

export function stopEpisode(apiBase: string, episodeId: string): Promise<Episode> {
  return api<Episode>(`${apiBase}/episodes/${encodeURIComponent(episodeId)}/stop`, {
    method: "POST",
  });
}

export function archiveEpisode(
  apiBase: string,
  episodeId: string,
  archived: boolean,
): Promise<Episode> {
  return api<Episode>(`${apiBase}/episodes/${encodeURIComponent(episodeId)}/archive`, {
    method: "POST",
    body: JSON.stringify({ archived }),
  });
}

/** Add turns to an ended episode; the request id makes a retried click return the same continuation. */
export function continueEpisode(
  apiBase: string,
  episodeId: string,
  invocationCeiling: number,
  requestId: string,
  overrideBlockerIds: readonly string[] = [],
): Promise<Episode> {
  return api<Episode>(`${apiBase}/episodes/${encodeURIComponent(episodeId)}/continue`, {
    method: "POST",
    body: JSON.stringify({
      invocation_ceiling: invocationCeiling,
      request_id: requestId,
      ...(overrideBlockerIds.length ? { override_blocker_ids: overrideBlockerIds } : {}),
    }),
  });
}

export function mergeEpisodeToMain(
  apiBase: string,
  episodeId: string,
  body: MergeEpisodeBody = {},
): Promise<Episode> {
  return api<Episode>(`${apiBase}/episodes/${encodeURIComponent(episodeId)}/merge`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function loadMergePreview(
  apiBase: string,
  episodeId: string,
  targetBranch: string | null,
): Promise<MergePreview> {
  const query = targetBranch ? `?target_branch=${encodeURIComponent(targetBranch)}` : "";
  return api<MergePreview>(
    `${apiBase}/episodes/${encodeURIComponent(episodeId)}/merge-preview${query}`,
  );
}

export function fetchEpisodeTimeline(
  apiBase: string,
  episodeId: string,
): Promise<EpisodeTimelineResponse> {
  return api<EpisodeTimelineResponse>(
    `${apiBase}/episodes/${encodeURIComponent(episodeId)}/timeline`,
  );
}

export function fetchTimelineText(
  apiBase: string,
  episodeId: string,
  textRef: string,
): Promise<EpisodeTimelineText> {
  return api<EpisodeTimelineText>(
    `${apiBase}/episodes/${encodeURIComponent(episodeId)}/timeline/text/${encodeURIComponent(textRef)}`,
  );
}

export function loadEpisodeMessages(apiBase: string, episodeId: string): Promise<EpisodeMessage[]> {
  return api<EpisodeMessage[]>(`${apiBase}/episodes/${encodeURIComponent(episodeId)}/messages`);
}

export function sendEpisodeMessage(
  apiBase: string,
  episodeId: string,
  body: string,
  invocationCeiling?: number,
  requestId?: string,
): Promise<EpisodeMessage> {
  return api<EpisodeMessage>(`${apiBase}/episodes/${encodeURIComponent(episodeId)}/messages`, {
    method: "POST",
    body: JSON.stringify({
      body,
      invocation_ceiling: invocationCeiling ?? null,
      request_id: requestId,
    }),
  });
}

export function steerChatTurn(
  agentId: string,
  operationId: string,
  request: SteerRequest,
): Promise<ChatMessage> {
  return api<ChatMessage>(
    `${threadPath(agentId)}/tasks/${encodeURIComponent(operationId)}/steer`,
    { method: "POST", body: JSON.stringify(request) },
    { retryIdentity: false },
  );
}

export function checkMachineCompute(
  apiBase: string,
  machineId: string,
): Promise<Machine["compute_probes"]> {
  return api(`${apiBase}/machines/${encodeURIComponent(machineId)}/compute/check`, {
    method: "POST",
  });
}

export function loadChatDisplay(apiBase: string): Promise<ChatDisplay> {
  return api(`${apiBase}/chat-display`);
}

export function setChatArchived(
  apiBase: string,
  chatId: string,
  archived: boolean,
): Promise<ChatDisplay> {
  return api(projectAgentPath(apiBase, chatId, "archive"), {
    method: "POST",
    body: JSON.stringify({ archived }),
  });
}

/** `path` already names the graph target, as the chat list's does. */
export function loadChatReads(path: string): Promise<ChatReads> {
  return api(path);
}

/** `readThrough` is a turn's server-reported finish time; the marker never moves back. */
export function markChatRead(path: string, readThrough: string): Promise<ChatReads> {
  return api(path, { method: "POST", body: JSON.stringify({ read_through: readThrough }) });
}

/** The digest of the open graph target; Caught up is offered on main only. */
export function loadProjectDigest(
  projectId: string,
  target: GraphTargetRef,
): Promise<ProjectDigest> {
  const path = `/api/projects/${encodeURIComponent(projectId)}/digest`;
  return api(
    target.kind === "main" ? path : `${path}?branch_id=${encodeURIComponent(target.branch_id)}`,
  );
}

/** `seq` is the cursor of the digest on screen, never "now"; the mark never moves back. */
export function markDigestCaughtUp(
  projectId: string,
  seq: number,
): Promise<{ mark: ProjectDigestMark }> {
  return api(`/api/projects/${encodeURIComponent(projectId)}/digest/caught-up`, {
    method: "POST",
    body: JSON.stringify({ seq }),
  });
}

export function setChatPinned(
  apiBase: string,
  chatId: string,
  pinned: boolean,
): Promise<ChatDisplay> {
  return api(`${apiBase}/chats/${encodeURIComponent(chatId)}/pin`, {
    method: "POST",
    body: JSON.stringify({ pinned }),
  });
}

/** Renames the agent; the server refuses a blank title. */
export function setChatTitle(apiBase: string, chatId: string, title: string): Promise<ChatDisplay> {
  return api(projectAgentPath(apiBase, chatId, "title"), {
    method: "POST",
    body: JSON.stringify({ title }),
  });
}

export function cancelWatcher(apiBase: string, watcherId: string): Promise<ExternalWatcherRecord> {
  return api(`${apiBase}/watchers/${encodeURIComponent(watcherId)}/cancel`, { method: "POST" });
}

export function loadProjectDeletionPreview(projectId: string): Promise<ProjectDeletionPreview> {
  return api(`/api/projects/${encodeURIComponent(projectId)}/deletion-preview`);
}

export function loadProviderLogins(): Promise<ProviderLoginAccount[]> {
  return api("/api/providers/logins");
}

const providerLoginsPath = (provider: string, route: string) =>
  `/api/providers/${encodeURIComponent(provider)}/logins/${route}`;

const postProviderLogin = <T>(provider: string, route: string, body: object): Promise<T> =>
  api(providerLoginsPath(provider, route), { method: "POST", body: JSON.stringify(body) });

/** Add a shared login, or the caller's own; Codex answers with a started device sign-in. */
export function addProviderLogin(
  provider: string,
  machineId: string,
  kind: "shared" | "own",
): Promise<{
  login_id: string;
  state: ProviderLoginState;
  sign_in: ProviderSignInStatus | null;
}> {
  return postProviderLogin(provider, "add", { machine_id: machineId, kind });
}

export function removeProviderLogin(
  provider: string,
  machineId: string,
  loginId: string,
): Promise<{
  state: ProviderLoginState;
  draining_since: string | null;
  removed_at: string | null;
  bound_running: number;
}> {
  return postProviderLogin(provider, "remove", { machine_id: machineId, login_id: loginId });
}

/** The signed-in member's own choice, the same in every chat. */
export function loadLimitResume(): Promise<{ enabled: boolean }> {
  return api("/api/providers/limit-resume");
}

export function saveLimitResume(enabled: boolean): Promise<{ enabled: boolean }> {
  return api("/api/providers/limit-resume", {
    method: "PUT",
    body: JSON.stringify({ enabled }),
  });
}

export function loadProviderLoginSettings(): Promise<ProviderLoginSettings> {
  return api("/api/providers/logins/settings");
}

export function saveProviderLoginSetting(
  provider: string,
  machineId: string,
  setting: ProviderLoginSettingValue,
): Promise<ProviderLoginSetting & { resumed: ProviderResumeSummary }> {
  return api(providerLoginsPath(provider, "setting"), {
    method: "PUT",
    body: JSON.stringify({ machine_id: machineId, setting }),
  });
}

export function startProviderSignIn(
  provider: string,
  machineId: string,
  loginId: string,
): Promise<ProviderSignInStatus> {
  return postProviderLogin(provider, "sign-in", { machine_id: machineId, login_id: loginId });
}

export function providerSignInStatus(
  provider: string,
  attemptId: string,
): Promise<ProviderSignInStatus> {
  return api(providerLoginsPath(provider, `sign-in/${encodeURIComponent(attemptId)}`));
}

export function submitProviderSignInCode(
  provider: string,
  attemptId: string,
  code: string,
): Promise<ProviderSignInStatus> {
  return api(providerLoginsPath(provider, `sign-in/${encodeURIComponent(attemptId)}/code`), {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

export function cancelProviderSignIn(
  provider: string,
  attemptId: string,
): Promise<ProviderSignInStatus> {
  return api(providerLoginsPath(provider, `sign-in/${encodeURIComponent(attemptId)}/cancel`), {
    method: "POST",
  });
}

export function saveProviderToken(
  provider: string,
  machineId: string,
  loginId: string,
  token: string,
): Promise<{ state: ProviderLoginState; resumed: ProviderResumeSummary }> {
  return postProviderLogin(provider, "token", { machine_id: machineId, login_id: loginId, token });
}

export function signOutProvider(
  provider: string,
  machineId: string,
  loginId: string,
): Promise<{ state: ProviderLoginState }> {
  return postProviderLogin(provider, "sign-out", { machine_id: machineId, login_id: loginId });
}

export function verifyProviderLogin(
  provider: string,
  machineId: string,
  loginId: string,
): Promise<{
  state: ProviderLoginState;
  resumed: ProviderResumeSummary;
}> {
  return postProviderLogin(provider, "verify", { machine_id: machineId, login_id: loginId });
}

export function loadServiceConnections(): Promise<ServiceConnections> {
  return api("/api/service-connections");
}

export function connectServiceConnection(
  request: ServiceConnectionCreateRequest,
): Promise<ServiceConnection> {
  return api("/api/service-connections", { method: "POST", body: JSON.stringify(request) });
}

export function disconnectServiceConnection(connectionId: string): Promise<void> {
  return api(`/api/service-connections/${encodeURIComponent(connectionId)}`, {
    method: "DELETE",
  });
}

export function selectDictationService(dictation: string): Promise<unknown> {
  return api("/api/service-connections/selection", {
    method: "PUT",
    body: JSON.stringify({ dictation }),
  });
}

/** Change uses and models; RCP checks each changed one with the stored key. */
export function updateServiceConnection(
  connectionId: string,
  update: ServiceConnectionUpdate,
): Promise<ServiceConnection> {
  return api(`/api/service-connections/${encodeURIComponent(connectionId)}`, {
    method: "PUT",
    body: JSON.stringify(update),
  });
}

/** The provider's models for a key not yet saved. */
export function loadServiceModels(address: ServiceAddress): Promise<ServiceModels> {
  return api("/api/service-connections/models", {
    method: "POST",
    body: JSON.stringify(address),
  });
}

/** The provider's models, asked with a saved connection's key. */
export function loadConnectionModels(connectionId: string): Promise<ServiceModels> {
  return api(`/api/service-connections/${encodeURIComponent(connectionId)}/models`);
}

export function loadVoiceSettings(): Promise<VoiceSettings> {
  return api("/api/voice/settings");
}

/** The confirm toggle and idle limit; voice models change through the checked connection update. */
export function saveVoiceSettings(
  settings: Partial<Pick<VoiceSettings, "confirm" | "idle_minutes">>,
): Promise<VoiceSettings> {
  return api("/api/voice/settings", { method: "PUT", body: JSON.stringify(settings) });
}

/** Exchange the offer for a session bound to one agent thread. */
export function createVoiceSession(
  body: { sdp_offer: string; tools: unknown[]; playbook: string; thread_id: string },
  signal?: AbortSignal,
): Promise<VoiceSessionResponse> {
  return api("/api/voice/sessions", { method: "POST", body: JSON.stringify(body), signal });
}

/** Upload one recorded segment as raw audio; the chosen MIME type is the request's type. */
export function transcribeAudio(
  connectionId: string,
  audio: Blob,
  mimeType: string,
): Promise<TranscriptionResult> {
  return api(`/api/service-connections/${encodeURIComponent(connectionId)}/transcribe`, {
    method: "POST",
    headers: { "Content-Type": mimeType },
    body: audio,
  });
}

export function loadMachinePower(): Promise<MachinePowerStatus> {
  return api("/api/machine-power");
}

export function updateMachinePower(body: {
  idle_hold?: boolean;
  lid_mode?: boolean;
}): Promise<MachinePowerStatus> {
  return api("/api/machine-power", { method: "PUT", body: JSON.stringify(body) });
}

export function installMachinePower(): Promise<MachinePowerStatus> {
  return api("/api/machine-power/install", { method: "POST" });
}

export function uninstallMachinePower(): Promise<MachinePowerStatus> {
  return api("/api/machine-power/uninstall", { method: "POST" });
}

export function answerQuestion(apiBase: string, questionId: string, body: AnswerQuestionRequest) {
  return api<AgentQuestion>(`${apiBase}/questions/${encodeURIComponent(questionId)}/answer`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function dismissQuestion(apiBase: string, questionId: string) {
  return api<AgentQuestion>(`${apiBase}/questions/${encodeURIComponent(questionId)}/dismiss`, {
    method: "POST",
    body: "{}",
  });
}

export function sendBackQuestion(apiBase: string, questionId: string) {
  return api<AgentQuestion>(`${apiBase}/questions/${encodeURIComponent(questionId)}/send-back`, {
    method: "POST",
    body: "{}",
  });
}

export function loadChatBrowser(apiBase: string, chatId: string): Promise<ChatBrowserPreference> {
  return api(projectAgentPath(apiBase, chatId, "browser"));
}

export function loadProjectMachineBrowser(
  apiBase: string,
  machineId: string,
): Promise<MachineBrowserReadiness> {
  return api(`${apiBase}/machines/${encodeURIComponent(machineId)}/browser`);
}

export function setChatBrowser(
  apiBase: string,
  chatId: string,
  browserRequested: boolean,
): Promise<ChatBrowserPreference> {
  return api(projectAgentPath(apiBase, chatId, "browser"), {
    method: "PUT",
    body: JSON.stringify({ browser_requested: browserRequested }),
  });
}

export function loadMachineBrowser(machineId: string): Promise<MachineBrowserReadiness> {
  return api(`/api/space/machines/${encodeURIComponent(machineId)}/browser`);
}

export function loadMachineDependencies(
  machineId: string,
  refresh = false,
): Promise<DependencyStatus> {
  const query = refresh ? "?refresh=1" : "";
  return api(`/api/space/machines/${encodeURIComponent(machineId)}/dependencies${query}`);
}

export function installMachineBrowser(machineId: string): Promise<MachineBrowserReadiness> {
  return api(`/api/space/machines/${encodeURIComponent(machineId)}/browser/install`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export function enableMachineLinger(machineId: string): Promise<MachineBrowserReadiness> {
  return api(`/api/space/machines/${encodeURIComponent(machineId)}/linger`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

/** A same-origin GET whose caller owns bounded body reading, including error bodies. */
export async function apiReadResponse(path: string, signal: AbortSignal): Promise<Response> {
  const url = new URL(path, window.location.origin);
  if (url.origin !== window.location.origin || url.username || url.password || url.hash) {
    throw new Error("Read URL must stay on this origin.");
  }
  let response: Response;
  try {
    response = await fetch(url.href, {
      method: "GET",
      credentials: "same-origin",
      redirect: "manual",
      headers: { "Content-Type": "application/json" },
      signal,
    });
  } catch (error) {
    notifyTransportFailure(error);
    throw error;
  }
  if (
    response.status === 401 &&
    !["/api/owner/exchange", "/api/owner/redeem"].includes(url.pathname)
  ) {
    window.dispatchEvent(new Event("rcp:session-required"));
  }
  if (response.status === 401 || response.status === 403) {
    accessLossHandler?.();
    window.dispatchEvent(new Event("rcp:read-access-lost"));
  }
  return response;
}

export function loadClientRequest(
  projectId: string,
  requestId: string,
): Promise<{ route: string; operation_id?: string; episode_id?: string }> {
  return api(
    `/api/projects/${encodeURIComponent(projectId)}/client-requests/${encodeURIComponent(requestId)}`,
  );
}

export function dismissEvidenceFlag(
  apiBase: string,
  flagId: string,
): Promise<{ flag: EvidenceFlag }> {
  return api(`${apiBase}/consolidation/evidence-flags/${encodeURIComponent(flagId)}/dismiss`, {
    method: "POST",
  });
}

/** Server-keyed per Proposal, so a repeat or a second member reuses the first chat. */
export function refreshProposal(
  apiBase: string,
  proposalId: string,
  target: GraphTargetRef,
): Promise<{ chat_id: string; operation_id: string }> {
  return startRefresh(apiBase, "proposals", proposalId, {}, target);
}

/** Keyed per edge and the Evidence revision shown, so a repeat reuses the first chat. */
export function refreshEdge(
  apiBase: string,
  edgeId: string,
  evidenceRev: number,
): Promise<{ chat_id: string; operation_id: string }> {
  return startRefresh(apiBase, "edges", edgeId, { evidence_rev: evidenceRev });
}

function startRefresh(
  apiBase: string,
  collection: "proposals" | "edges",
  id: string,
  body: Record<string, number> = {},
  target: GraphTargetRef = MAIN_GRAPH,
): Promise<{ chat_id: string; operation_id: string }> {
  // Ids keep their slashes; the route takes the rest of the path.
  return api(
    graphTargetUrl(
      `${apiBase}/${collection}/${id.split("/").map(encodeURIComponent).join("/")}/refresh`,
      target,
    ),
    {
      method: "POST",
      body: JSON.stringify(body),
    },
  );
}

export function addressEvidenceFlag(
  apiBase: string,
  flagId: string,
  requestId: string,
): Promise<{ flag: EvidenceFlag; chat_id: string; operation_id: string }> {
  return api(`${apiBase}/consolidation/evidence-flags/${encodeURIComponent(flagId)}/address`, {
    method: "POST",
    body: JSON.stringify({ request_id: requestId }),
  });
}

export function addressEvidenceFlags(
  apiBase: string,
  flagIds: string[],
  requestId: string,
): Promise<{ flags: EvidenceFlag[]; chat_id: string; operation_id: string }> {
  return api(`${apiBase}/consolidation/evidence-flags/address`, {
    method: "POST",
    body: JSON.stringify({ request_id: requestId, flag_ids: flagIds }),
  });
}
