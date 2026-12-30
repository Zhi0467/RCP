export type Standing = "asserted" | "accepted" | "contested";
export type TrustView = "working" | "accepted" | "review";
export type AppView =
  | "overview"
  | "attention"
  | "scientific"
  | "dag"
  | "execution"
  | "artifacts"
  | "paper"
  | "settings"
  | "chats";
export type AgentSurface = "node_chat" | "project_chat" | "paper_coach";
export type AgentExecutionProfile = AgentSurface | "orchestrator";
export type LegacyAgentTaskKind = "seed" | "refresh";
export type StartableAgentTaskKind =
  AgentSurface | "auto_research" | "branch_merge" | "artifact_edit";
export type AgentTaskKind = StartableAgentTaskKind | LegacyAgentTaskKind;
/**
 * Opaque on purpose, like `EpisodeStatus`. A task's lifecycle reaches the client
 * already answered, as `active`, `awaiting_human`, `settled`, `status_label`, and
 * the `can_*` controls.
 */
declare const OPAQUE_TASK_STATUS: unique symbol;
export type AgentTaskStatus = { readonly [OPAQUE_TASK_STATUS]: "AgentTaskStatus" };
/**
 * Why a provider turn failed. The backend decides what to offer because of it
 * and exports that as `recommendation`, so this is sealed: a view that branched
 * on the kind would be re-deriving a decision the projection already made.
 */
declare const OPAQUE_FAILURE_KIND: unique symbol;
export type AgentFailureKind = { readonly [OPAQUE_FAILURE_KIND]: "AgentFailureKind" };
declare const OPAQUE_STEER_RECEIPT_STATUS: unique symbol;
export type SteerReceiptStatus = {
  readonly [OPAQUE_STEER_RECEIPT_STATUS]: "SteerReceiptStatus";
};
export type ConversationMode = "discuss" | "work";
export type TaskTrigger = "human" | "orchestrator" | "experiment_run" | "watcher" | "schedule";
export type ChatTrigger = TaskTrigger | "agent";
export type GraphPatchKind = "work" | "experiment_loop";
export type AgentCapability = "discuss" | "work_auto" | "orchestrate";

export const DISPLAY_NAME_MAX_LENGTH = 120;
export const SPACE_NAME_MAX_LENGTH = 120;

export interface PublicHealth {
  status: string;
  agent_mode: "provider" | "acceptance";
  version: string;
  build?: number | null;
  commit?: string | null;
  space_id: string;
  space_kind: "personal" | "team";
  instance_id: string;
  data_dir_id: string;
  owner_kind: string;
  running_commit: string | null;
  web_build_id: string | null;
  team_shell_protocol: {
    minimum: number;
    maximum: number;
  };
  pid: number;
}

export interface Health extends PublicHealth {
  schema_ledger_head?: number | null;
  space_name: string | null;
  active_agent_tasks: number;
  projects?: number;
  project?: string | null;
  project_creation: ProjectCreationControl;
}

export type ServerStatusTone = "good" | "attention" | "bad" | "neutral";

export interface ServerStatusSummary {
  label: string;
  tone: ServerStatusTone;
}

export interface ServerReleaseStatus {
  status: ServerStatusSummary;
  running_version: string | null;
  installed_version: string | null;
  latest_version: string | null;
  managed_source_commit: string | null;
  current_release_commit: string | null;
  running_commit: string | null;
  upstream_commit: string | null;
  candidate_commit: string | null;
  update_available: boolean;
  last_update_failure: string | null;
  command: string;
}

export interface ServerBackupStatus {
  status: ServerStatusSummary;
  configured: boolean;
  destination: string | null;
  schedule: string | null;
  retention: number | null;
  last_attempt_at: string | null;
  last_protected_at: string | null;
  captured_bytes: number | null;
  protected_projects: number | null;
  uncaptured_projects: number | null;
  last_failure: string | null;
  configure_command: string;
  run_command: string;
}

export interface ServerRestoreStatus {
  status: ServerStatusSummary;
  last_completed_at: string | null;
  drill_age_days: number | null;
  command: string;
}

export interface ServerExecutionReadiness {
  machine: ServerStatusSummary;
  provider_checks: ServerStatusSummary;
  dependency_versions: string;
  provider_command: string;
}

export interface ServerStatus {
  overall: ServerStatusSummary;
  release_check: UpdateNotice;
  releases: ServerReleaseStatus;
  backup: ServerBackupStatus;
  restore: ServerRestoreStatus;
  execution: ServerExecutionReadiness;
  problems: string[];
}

export interface AuthorizedHuman {
  space_id: string;
  user_id: string;
  display_name: string;
}

export type ProjectCreationIntent =
  | "use_existing_checkout_personally"
  | "create_shared_team_project"
  | "move_personal_project_to_team";

export interface ProjectCreationIntentControl {
  intent: ProjectCreationIntent;
  eligible: boolean;
  preselected: boolean;
  primary_action_label: string;
  required_fields: string[];
  pinned_source_project_id: string | null;
  unavailable_reason: string | null;
}

export interface ProjectCreationControl {
  intents: ProjectCreationIntentControl[];
  requires_authenticated_member: boolean;
}

/**
 * Opaque because the backend publishes every display and action decision for
 * this lifecycle. The browser renders those answers instead of interpreting a
 * persisted status value.
 */
declare const OPAQUE_PROJECT_PROVISIONING_STATUS: unique symbol;
export type ProjectProvisioningStatus = {
  readonly [OPAQUE_PROJECT_PROVISIONING_STATUS]: "ProjectProvisioningStatus";
};

declare const OPAQUE_PROJECT_PROVISIONING_CHECK_STATUS: unique symbol;
export type ProjectProvisioningCheckStatus = {
  readonly [OPAQUE_PROJECT_PROVISIONING_CHECK_STATUS]: "ProjectProvisioningCheckStatus";
};

declare const OPAQUE_SERVER_STEP_STATE: unique symbol;
export type ServerStepState = { readonly [OPAQUE_SERVER_STEP_STATE]: "ServerStepState" };

export interface ProjectProvisioningMachineRequest {
  machine_id: string;
  central_root?: string | null;
}

export interface ProjectProvisioningRepositoryRequest {
  alias: string;
  source?: string | null;
  count_as_project_truth?: boolean;
  machine_id: string;
}

export interface ProjectProvisioningProviderRequest {
  fast?: boolean;
  profile: AgentExecutionProfile;
  provider: ProviderId;
  runtime_id: string;
  model: string;
  reasoning: string;
  machine_id: string;
}

export interface ProjectProvisioningCreateRequest {
  name: string;
  state_repository: string;
  project_truth_scope: string[];
  default_run_truth_scope: string[];
  default_auto_research_invocation_ceiling: number;
  machines: ProjectProvisioningMachineRequest[];
  repositories: ProjectProvisioningRepositoryRequest[];
  provider_checks: ProjectProvisioningProviderRequest[];
}

/** Native transfer setup uses the same public provisioning intent shapes. */
export type ProjectTransferMachineIntent = ProjectProvisioningMachineRequest;
export type ProjectTransferProviderIntent = ProjectProvisioningProviderRequest;

export interface ProjectTransferTargetRepository {
  alias: string;
  machine_id: string;
}

export interface ProjectTransferTargetProvisioningIntent {
  name: string;
  default_auto_research_invocation_ceiling: number;
  machines: ProjectTransferMachineIntent[];
  repositories: ProjectTransferTargetRepository[];
  state_machine_id: string;
  provider_checks: ProjectTransferProviderIntent[];
}

export interface ProjectTransferPrepareRequest {
  sourceRequestId: string;
  targetRequestId: string;
  connectionId: string;
  sourceProjectId: string;
  includeLocalCommits?: boolean;
  targetProvisioning: ProjectTransferTargetProvisioningIntent;
}

export interface ServerMachineTarget {
  kind: "machine";
  host: string;
  os_account: string;
}

export interface ServerExternalServiceTarget {
  kind: "external_service";
  service: string;
  resource: string;
  destination_url: string;
  required_authority_role: string;
}

export type ServerStepTarget = ServerMachineTarget | ServerExternalServiceTarget;

export interface ServerExecutionContext {
  kind: "server_shell";
  /** The OS account the shell must already belong to; null means the operator's own login. */
  shell_account: string | null;
}

export interface ServerCommandAction {
  kind: "command";
  argv: string[];
  /** A name for this step, when the stop had one to give. */
  title?: string | null;
  /** Absent on steps produced before the context existed, and by an older supervisor. */
  execution?: ServerExecutionContext | null;
}

export interface ServerExternalAction {
  kind: "external";
  instruction: string;
  title?: string | null;
  /** The one thing that must be true when this action is finished. */
  requirement?: string | null;
}

export type ServerOperatorAction = ServerCommandAction | ServerExternalAction;

export interface ServerNonsecretField {
  name: string;
  value: string | number | boolean;
  /** "input" is pasted somewhere; "evidence" is only compared. */
  role?: "input" | "evidence" | null;
}

export interface ServerStep {
  number: number;
  title: string;
  purpose: string;
  performed_by: "system" | "human";
  target: ServerStepTarget;
  phase: string;
  state: ServerStepState;
  expected_success: string;
  message: string;
  actions: ServerOperatorAction[];
  fields: ServerNonsecretField[];
  resume_argv: string[];
  resume_execution?: ServerExecutionContext | null;
}

export interface ProjectProvisioningMachineProjection {
  machine_id: string;
  intended_central_root: string | null;
  resolved_central_root: string | null;
  ready: boolean;
  status_label: string;
}

export interface GitHubRepositoryRef {
  identity: string;
}

export interface ProjectProvisioningRepositoryProjection {
  alias: string;
  repository: GitHubRepositoryRef | null;
  source_kind: "github" | "server_only";
  count_as_project_truth: boolean;
  https_clone_url: string | null;
  ssh_clone_url: string | null;
  settings_url: string | null;
  machine_id: string;
  intended_path: string | null;
  resolved_path: string | null;
  checkout_disposition: "request_created" | "reused_existing" | null;
  status: ProjectProvisioningCheckStatus;
  status_label: string;
  ready: boolean;
  commit: string | null;
  write_verified: boolean;
  deploy_key_label: string | null;
  public_key_fingerprint: string | null;
  checked_at: string | null;
  diagnostic: string | null;
  deploy_key_grant: ProjectProvisioningDeployKeyGrant | null;
}

export interface ProjectProvisioningDeployKeyGrant {
  add_url: string;
  title: string;
  key: string;
  fingerprint: string | null;
}

export type ProviderCheckNeeds = "install" | "update" | "sign_in" | "settings" | "connection";

export interface ProjectProvisioningProviderProjection {
  fast?: boolean;
  profile: AgentExecutionProfile | LegacyAgentTaskKind;
  provider: ProviderId;
  provider_label: string;
  runtime_id: string;
  model: string;
  reasoning: string;
  machine_id: string;
  status: ProjectProvisioningCheckStatus;
  status_label: string;
  ready: boolean;
  needs: ProviderCheckNeeds | null;
  binary_path: string | null;
  version: string | null;
  resolved_runtime_id: string | null;
  execution_account: string | null;
  checked_at: string | null;
  diagnostic: string | null;
}

export interface ProjectProvisioningReadinessProjection {
  machines_ready: number;
  machines_total: number;
  repositories_ready: number;
  repositories_total: number;
  providers_ready: number;
  providers_total: number;
  all_ready: boolean;
}

export interface ProjectProvisioningFinalReview {
  digest: string;
  proposed_project_id: string;
  authorized_by: AuthorizedHuman;
  ready_at: string;
}

export type ProjectProvisioningCancellationDisposition =
  | "nothing_to_remove"
  | "request_owned_state_removed"
  | "prepared_state_preserved"
  | "operator_cleanup_confirmed";

export interface ProjectProvisioningResponse {
  request_id: string;
  kind: "create_team_project" | "incoming_transfer" | "add_repository" | "connect_repository";
  status: ProjectProvisioningStatus;
  status_label: string;
  next_action: string | null;
  can_run_setup: boolean;
  can_start_setup: boolean;
  /** The current stop is an agent CLI's own need, shown and fixed on its CLI row. */
  provider_stop: boolean;
  setup_running: boolean;
  can_review: boolean;
  can_cancel: boolean;
  target_space_id: string;
  target_project_id: string | null;
  proposed_project_id: string;
  name: string | null;
  state_repository: string | null;
  project_truth_scope: string[];
  default_run_truth_scope: string[];
  default_auto_research_invocation_ceiling: number;
  authorized_by: AuthorizedHuman;
  machines: ProjectProvisioningMachineProjection[];
  repositories: ProjectProvisioningRepositoryProjection[];
  provider_checks: ProjectProvisioningProviderProjection[];
  readiness: ProjectProvisioningReadinessProjection;
  diagnostic: string | null;
  operator_action: ServerStep | null;
  operator_argv: string[];
  final_review: ProjectProvisioningFinalReview | null;
  invitation_failures: { user_id: string; display_name: string | null }[];
  cancellation_disposition: ProjectProvisioningCancellationDisposition | null;
  revision: number;
  created_at: string;
  updated_at: string;
  setup_started_at: string | null;
  completed_at: string | null;
  cancelled_at: string | null;
}

/**
 * Opaque because the backend publishes transfer labels, next actions, and every
 * `can_*` decision. Web code must not reconstruct the cross-space state machine.
 */
declare const OPAQUE_PROJECT_TRANSFER_PHASE: unique symbol;
export type ProjectTransferPhase = {
  readonly [OPAQUE_PROJECT_TRANSFER_PHASE]: "ProjectTransferPhase";
};

declare const OPAQUE_PROJECT_TRANSFER_PROOF_STATE: unique symbol;
export type ProjectTransferProofState = {
  readonly [OPAQUE_PROJECT_TRANSFER_PROOF_STATE]: "ProjectTransferProofState";
};

export interface ProjectTransferRepositorySource {
  alias: string;
  repository: GitHubRepositoryRef | null;
  source_commit?: string;
}

export interface ProjectTransferSourceConfiguration {
  source_rcp_version: string;
  source_schema_generation: number;
  supported_archive_codecs: string[];
  repositories: ProjectTransferRepositorySource[];
  state_repository: string;
  project_truth_scope: string[];
  default_run_truth_scope: string[];
  source_manifest_sha256: string;
  record_schema_version: number;
}

export interface ProjectTransferRepositoryBinding {
  alias: string;
  repository: GitHubRepositoryRef;
}

export interface ProjectTransferResolvedPath {
  repository_alias: string;
  machine_id: string;
  path: string;
}

export interface ProjectTransferLinkReceipt {
  source_request_id: string;
  target_request_id: string;
  project_id: string;
  source_space_id: string;
  target_space_id: string;
  source_configuration_sha256: string;
  target_repositories: ProjectTransferRepositoryBinding[];
  accepted_schema_generation: number;
  accepted_archive_codec: string;
  source_release_proof_sha256: string;
  target_activation_proof_sha256: string;
  created_at: string;
}

export interface ProjectTransferTargetAdmissionReceipt {
  source_request_id: string;
  target_request_id: string;
  project_id: string;
  source_space_id: string;
  target_space_id: string;
  admitted_by: AuthorizedHuman;
  source_configuration_sha256: string;
  target_preparation_revision: number;
  target_preparation_sha256: string;
  resolved_paths: ProjectTransferResolvedPath[];
  accepted_schema_generation: number;
  accepted_archive_codec: string;
  source_release_proof_sha256: string;
  target_activation_proof_sha256: string;
  created_at: string;
}

export interface ProjectTransferSourceReleaseReceipt {
  source_request_id: string;
  target_request_id: string;
  project_id: string;
  source_space_id: string;
  target_space_id: string;
  released_by: AuthorizedHuman;
  source_configuration_sha256: string;
  target_admission_sha256: string;
  target_preparation_revision: number;
  target_preparation_sha256: string;
  source_head: GraphHeadRef;
  accepted_schema_generation: number;
  accepted_archive_codec: string;
  source_release_proof_sha256: string;
  target_activation_proof_sha256: string;
  created_at: string;
}

export interface ProjectTransferResponse {
  request_id: string;
  side: "source" | "target";
  phase: ProjectTransferPhase;
  linked_request_id: string | null;
  project_id: string;
  source_space_id: string;
  target_space_id: string;
  initiated_by: AuthorizedHuman;
  source_configuration: ProjectTransferSourceConfiguration;
  source_configuration_sha256: string;
  accepted_schema_generation: number | null;
  accepted_archive_codec: string | null;
  source_release_proof_sha256: string;
  target_activation_proof_sha256: string | null;
  link_receipt: ProjectTransferLinkReceipt | null;
  proof_state: ProjectTransferProofState;
  proof_acknowledgement_sha256: string | null;
  target_admission_receipt: ProjectTransferTargetAdmissionReceipt | null;
  source_release_receipt: ProjectTransferSourceReleaseReceipt | null;
  source_fence_head: GraphHeadRef | null;
  archive_sha256: string | null;
  archive_size_bytes: number | null;
  restore_resume_phase: ProjectTransferPhase | null;
  restore_diagnostic: string | null;
  revision: number;
  created_at: string;
  updated_at: string;
  phase_label: string;
  next_action: string | null;
  can_link: boolean;
  can_run_setup: boolean;
  can_review: boolean;
  can_admit: boolean;
  can_accept_admission: boolean;
  can_release: boolean;
  can_accept_release: boolean;
  can_relay: boolean;
  can_restore_reentry: boolean;
  can_complete: boolean;
  finished: boolean;
}

export interface ProjectTransferSourceBoundaryResponse {
  source_configuration: ProjectTransferSourceConfiguration;
  source_configuration_sha256: string;
  source_head: GraphHeadRef;
}

export interface ProjectTransferProjection {
  request_id: string;
  side: "source" | "target";
  phase: ProjectTransferPhase;
  phase_label: string | null;
  next_action: string | null;
  linked_request_id: string | null;
  project_id: string;
  source_space_id: string;
  target_space_id: string;
  source_configuration: ProjectTransferSourceConfiguration;
  source_configuration_sha256: string;
  accepted_schema_generation: number | null;
  accepted_archive_codec: string | null;
  source_release_proof_sha256: string;
  target_activation_proof_sha256: string | null;
  archive_sha256: string | null;
  archive_size_bytes: number | null;
  can_link: boolean;
  can_run_setup: boolean;
  can_review: boolean;
  can_admit: boolean;
  can_accept_admission: boolean;
  can_release: boolean;
  can_accept_release: boolean;
  can_relay: boolean;
  can_restore_reentry: boolean;
  can_complete: boolean;
  finished: boolean;
  revision: number;
}

export type ProjectTransferIncomingProvisioningProjection = ProjectProvisioningResponse & {
  kind: "incoming_transfer";
  final_review_digest: string | null;
};

export interface TargetProviderModelProjection {
  id: string;
  label: string;
  reasoning: string[];
  default_reasoning: string;
}

export interface TargetProviderRuntimeProjection {
  id: string;
  label: string;
}

export interface TargetProviderSetupProjection {
  provider: string;
  label: string;
  installed: boolean;
  authenticated: boolean;
  version: string | null;
  reason: string | null;
  binary_path: string | null;
  path_state: string;
  models: TargetProviderModelProjection[];
  runtimes: TargetProviderRuntimeProjection[];
  default_runtime: string;
}

export interface ProjectTransferBundle {
  source: ProjectTransferProjection;
  target: ProjectTransferProjection;
  incoming_provisioning: ProjectTransferIncomingProvisioningProjection;
  target_provider_setup: TargetProviderSetupProjection[];
  include_local_commits?: boolean;
  can_advance: boolean;
  advance_label: string | null;
  can_manual_relay: boolean;
  finished: boolean;
}

export interface SpaceUser {
  user_id: string;
  display_name: string | null;
  identity_kind: "local_owner" | "team_member";
  created_at: string;
  updated_at: string;
  removal_started_at: string | null;
  removed_at: string | null;
}

export interface SpaceUserSummary {
  user_id: string;
  display_name: string | null;
}

export interface IdentityResponse {
  space_id: string;
  space_kind: "personal" | "team";
  space_name: string | null;
  user: SpaceUser;
}

export interface TeamEnrollmentResponse {
  identity: IdentityResponse;
  token: string;
}

export interface TeamInvitation {
  invitation_id: string;
  created_by: string;
  created_at: string;
  expires_at: string;
  consumed_at: string | null;
  consumed_by: string | null;
  failed_attempts: number;
  locked_at: string | null;
  revoked_at: string | null;
  status: TeamInvitationStatus;
  status_label: string;
  can_revoke: boolean;
}

export type TeamInvitationStatus = string & { readonly __brand: "TeamInvitationStatus" };

export interface TeamInvitationIssue {
  invitation: TeamInvitation;
  code: string;
  space_name: string;
}

export interface TeamSession {
  session_id: string;
  label: string;
  created_at: string;
  last_seen_at: string;
  expires_at: string;
  is_current: boolean;
  can_revoke: boolean;
}

export interface TeamDevicePairing {
  pairing_id: string;
  code: string;
  expires_at: string;
  connect_url: string | null;
}

export type TeamDevicePairingState = "waiting" | "consumed" | "expired" | "revoked" | "locked";

export interface TeamDevicePairingStatus {
  pairing_id: string;
  expires_at: string;
  status: TeamDevicePairingState;
}

export type PhoneAccessStatus =
  "operator" | "off" | "signing_in" | "needs_token" | "ready" | "unreachable";

export interface PhoneAccess {
  status: PhoneAccessStatus;
  login_url: string | null;
  address: string | null;
}

export interface PhoneAccessInvite {
  invite_url: string;
}

export interface SourceRef {
  machine: string;
  truth_repository: string;
  source: string;
  session_id: string;
  record_uuid: string;
  timestamp: string;
  excerpt: string;
}

export interface GraphNode {
  id: string;
  type: "research_question" | "hypothesis" | "decision" | "experiment" | "evidence" | "blocker";
  title: string;
  extension_type?: string | null;
  extension_fields: Record<string, string | number | boolean | string[]>;
  standing: Standing;
  created_rev: number;
  updated_rev: number;
  source_refs: SourceRef[];
  status?: string;
  question?: string;
  statement?: string;
  scope?: string;
  objective?: string;
  observation?: string;
  description?: string;
  current_summary?: string;
  next_action?: string | null;
  current_summary_stale?: boolean;
  next_action_stale?: boolean;
  blocker_type?: string;
  validity?: string;
  origin?: "internal_run" | "external_publication" | "external_instance" | "analytic" | "unknown";
  role?: "result" | "diagnostic";
  legacy_strength?: "diagnostic" | "preliminary" | "supporting" | "confirmatory" | null;
  attempts?: ExperimentAttempt[];
  invocation_ceiling?: number;
  proxies?: ExperimentProxy[];
  limitations?: string[];
  completion_criteria?: string[];
  draft_touched?: boolean;
  [key: string]: unknown;
}

/** Human-entered node fields; preview supplies materialized defaults and revisions. */
export type NewNode = Pick<
  GraphNode,
  | "id"
  | "type"
  | "title"
  | "extension_type"
  | "extension_fields"
  | "question"
  | "statement"
  | "objective"
  | "observation"
  | "description"
  | "origin"
>;

export type ExtensionFieldValue = string | number | boolean | string[];

/** One measurable stand-in an Experiment uses for the quantity it cares about. */
export interface ExperimentProxy {
  stands_for: string;
  measure: string;
}

export type EdgeExpectation = "matched" | "diverged" | "no_expectation";

export interface ExperimentAttempt {
  id: string;
  sequence: number;
  purpose: string;
  attempt_kind: "external_run" | "proposal_only";
  decision_bundle: ExperimentDecisionPin[];
  debug?: ExperimentAttemptDebug | null;
  status: string;
  outcome?: string | null;
  failure_reason?: string | null;
  job_refs: string[];
}

export interface ExperimentDecisionPin {
  decision_id: string;
  decision_revision: number;
  selected_option: string;
}

export interface ExperimentAttemptDebug {
  mechanical_fault: string;
  change: string;
  predicted_effect: string;
}

export interface DecisionDrift {
  decision_id: string;
  pinned_option: string;
  pinned_revision: number;
  current_option: string | null;
  current_status: string | null;
}

export interface ExperimentSessionBinding {
  fast?: boolean;
  provider: string | null;
  model: string | null;
  reasoning: string | null;
  run_on: string | null;
  run_truth_scope: string[] | null;
  native_session_bound: boolean;
  diagnostic: string | null;
}

export interface ExperimentOperationalState {
  task_active: boolean;
  detached_work_active: boolean;
  watcher_degraded: boolean;
  watcher_completion_pending: boolean;
  watcher_delivery_diagnostic: string | null;
  episode_exited: boolean;
  episode_live: boolean;
  stop_requested: boolean;
  stop_settled: boolean;
  chat_id: string | null;
  current_operation_id: string | null;
  current_status: AgentTaskStatus | null;
  current_queued: boolean;
  current_active: boolean;
  current_awaiting_human: boolean;
  current_phase: string | null;
  current_status_message: string | null;
  current_failure_kind: AgentFailureKind | null;
  current_last_activity_at: string | null;
  current_invocation: number | null;
  session: ExperimentSessionBinding;
}

export type ExperimentLoopHealth =
  | "starting"
  | "agent_active"
  | "waiting_on_watchers"
  | "completion_pending"
  | "degraded"
  | "stopping"
  | "wrapping_up"
  | "failed"
  | "human_stopped"
  | "paused_at_limit"
  | "needs_action"
  | "completed";
export type ExperimentRecommendedStep =
  | "wait"
  | "resume"
  | "retry"
  | "reauthenticate_provider"
  | "keep_loop"
  | "start_episode"
  | "stop_and_restart"
  | "resolve_requirements"
  | "open_report"
  | "review"
  | "none";
export type ExperimentRunSection = "running" | "actionable" | "completed";
export type ExperimentTaskControlKind = "resume" | "retry";

export type RunPhase = "needs_you" | "running" | "ended";
export type RunSection = "running" | "ended";
export type RunTone =
  "running" | "waiting" | "degraded" | "stopping" | "stopped" | "actionable" | "completed";
export type RunRecommendation = EpisodeRecommendationKind | ExperimentRecommendedStep;
export type RunActionKind =
  "stop" | "pause" | "resume" | "retry" | "continue" | "open_report" | "start";

/** One control a run offers now, with the exact record it acts on. */
export interface RunAction {
  kind: RunActionKind;
  /** The episode Stop, Continue, or a turn control acts on. */
  episode_id: string | null;
  /** The turn Pause, Resume, or Retry acts on. */
  operation_id: string | null;
  /** The episode whose report Open report shows. */
  report_episode_id: string | null;
  /** The Experiment a new episode starts on. */
  node_id: string | null;
  /** On `continue`: the open Blockers a member's override would carry it past. */
  override_blockers?: RunBlocker[];
}

export interface RunBlocker {
  node_id: string;
  title: string;
}

/** The server-decided display of one run; every surface renders it as published. */
export interface RunPresentation {
  phase: RunPhase;
  title: string;
  /** The state in a few words, for a badge. */
  label: string;
  /** The label with the turns used. */
  state_line: string;
  tone: RunTone;
  /** Where the pane lists the run. */
  section: RunSection;
  needs_you: boolean;
  recommendation: RunRecommendation;
  actions: RunAction[];
}

export interface ExperimentControlState {
  ready: boolean;
  reasons: string[];
  blocker_ids: string[];
  ready_with_override: boolean;
  graph_reasons: string[];
  isolated_start_reasons: string[];
  invocations_used: number;
  invocation_ceiling: number;
  invocations_remaining: number;
  episode_id: string | null;
  episode: Episode | null;
  paused: boolean;
  active: boolean;
  governing_decisions: ExperimentDecisionPin[];
  decision_drift: DecisionDrift[];
  operational: ExperimentOperationalState;
  health: ExperimentLoopHealth;
  recommendation: ExperimentRecommendedStep;
  run_section: ExperimentRunSection;
  live: boolean;
  can_start: boolean;
  can_stop: boolean;
  stop_pending: boolean;
  task_control: ExperimentTaskControlKind | null;
  can_switch_provider: boolean;
  can_open_report: boolean;
  report_episode_id: string | null;
  report_is_current: boolean;
  node_closed: boolean;
  /** The run as this Experiment shows it; `episode.presentation` is the same value. Null before a run. */
  presentation: RunPresentation | null;
}

export interface ExperimentLoopIndexEntry {
  project_id: string;
  project_name: string;
  project_reachable: boolean | null;
  graph_target: GraphTargetRef;
  graph_head: GraphHeadRef | null;
  parent_episode_id: string | null;
  parent_watching: boolean;
  node: GraphNode;
  control: ExperimentControlState;
  episode: Episode;
}

export interface UnavailableExperimentLoop {
  project_id: string;
  project_name: string;
  graph_target: GraphTargetRef;
  control_node_id: string;
  episode_id: string;
  detail: string;
}

export interface ExperimentLoopIndex {
  entries: ExperimentLoopIndexEntry[];
  unavailable: UnavailableExperimentLoop[];
}

export type SpaceRunSection = "actionable" | "running" | "completed";
export type SpaceRunMode = "experiment_loop" | "auto_research";
export type SpaceRunHealthTone = RunTone;

/** A space-level episode summary whose lifecycle placement is decided by the backend. */
export interface SpaceRunIndexEntry extends Pick<
  EpisodeLoopMetadata,
  "started_by" | "auto_research_parent_episode_id" | "checkout"
> {
  episode_id: string;
  project_id: string;
  project_name: string;
  project_reachable: boolean | null;
  mode: SpaceRunMode;
  title: string;
  graph_target: GraphTargetRef;
  /** The target's display name, resolved by the server across projects. */
  graph_branch_name: string;
  parent_episode_id: string | null;
  experiment_id: string | null;
  started_at: string;
  last_activity_at: string;
  health_label: string;
  health_tone: SpaceRunHealthTone;
  run_section: SpaceRunSection;
  archived: boolean;
  can_archive: boolean;
  authorized_by: AuthorizedHuman | null;
}

export interface WatcherContinuation {
  provider: string;
  model: string | null;
  reasoning: string | null;
  run_on: string;
  run_truth_scope: string[] | null;
  patch_kind: "work" | "experiment_loop";
  control_node_id: string | null;
  control_revision: number | null;
  control_episode_id: string | null;
  control_invocation: number | null;
  control_invocation_ceiling: number | null;
  control_decision_bundle: Record<string, unknown>[];
  control_completion_criteria: string[];
  workflow_ids: string[];
  skill_ids: string[];
  invoked_workflow_ids: string[];
  invoked_skill_ids: string[];
  resolved_skill_packages: SkillReference[];
}

export type GraphCondition =
  { node_id: string; status_in: string[] } | { node_id: string; proposal_resolved: true };

interface WatcherDeliveryRecord {
  watcher_id: string;
  project_id: string;
  origin_operation_id: string;
  origin_task_kind: "node_chat" | "project_chat" | "auto_research";
  chat_id: string;
  node_id: string | null;
  episode_id: string | null;
  graph_target: GraphTargetRef;
  machine_id: string;
  continuation: WatcherContinuation;
  status: "active" | "degraded" | "completed" | "stopped";
  created_at: string;
  completed_at: string | null;
  notified: boolean;
  notification_operation_id: string | null;
  stopped_by: "human" | "loop" | "agent" | null;
  stop_reason: string | null;
  stopped_at: string | null;
  stop_operation_id: string | null;
  can_stop_watching: boolean;
  wakes_chat: boolean;
  delivery_label: string;
  expected_hours?: number | null;
  check_in_at?: number[];
  checked_in_through?: number;
}

export interface ExternalWatcherRecord extends WatcherDeliveryRecord {
  check_command: string;
  log_path: string;
  cwd: string;
  purpose: string | null;
  cancel_command: string | null;
  cancel_requested_by: string | null;
  cancel_requested_by_name?: string | null;
  cancel_requested_at: string | null;
  cancel_error: string | null;
  can_cancel: boolean;
  last_checked_at: string | null;
  last_exit_code: number | null;
  last_error: string | null;
  next_check_at: string | null;
  consecutive_error_count: number;
  group_id: string | null;
  group_label: string | null;
}

export interface GraphWatcherRecord extends WatcherDeliveryRecord {
  condition: GraphCondition;
  armed_revision: number | null;
  last_evaluated_at: string | null;
  status: "active" | "completed" | "stopped";
}

export type WatcherRecord = ExternalWatcherRecord | GraphWatcherRecord;

export interface NewEdge {
  id: string;
  source: string;
  target: string;
  relation: string;
  explanation: string;
  assessment?: EvidenceAssessment | null;
  expectation?: EdgeExpectation | null;
}

export interface Edge extends NewEdge {
  layer: "epistemic" | "action" | "seam" | "meta";
}

export interface GraphEditOptions {
  node_prefixes: Record<BaseNodeType, string>;
  relations: Array<{
    name: string;
    assessment_required_for: Array<{ source_type: string; target_type: string }>;
    accepts_expectation: boolean;
    /** Base node types the relation may start and end at. */
    source_types: string[];
    target_types: string[];
    /** Both endpoints must share one type (meta relations). */
    same_type: boolean;
  }>;
}

export interface EvidenceAssessment {
  relevance: "direct" | "indirect" | "contextual";
  weight: "limited" | "moderate" | "strong";
  scope?: string | null;
  qualifications: string[];
}

export type BaseNodeType = GraphNode["type"];
export type OntologyLayer = "epistemic" | "action";
export type OntologyFieldKind = "text" | "number" | "boolean" | "text_list";

export interface OntologyTypeDefinition {
  name: string;
  definition: string;
  base_type: BaseNodeType;
  layer: OntologyLayer;
  deprecated: boolean;
}

export interface OntologyFieldDefinition {
  owner_type: string;
  name: string;
  definition: string;
  kind: OntologyFieldKind;
  required: boolean;
  agent_writable: boolean;
  deprecated: boolean;
}

export interface OntologyRelationDefinition {
  name: string;
  definition: string;
  source_types: string[];
  target_types: string[];
  layer: OntologyLayer;
  deprecated: boolean;
}

export interface OntologyState {
  types: OntologyTypeDefinition[];
  fields: OntologyFieldDefinition[];
  relations: OntologyRelationDefinition[];
}

export interface BeliefTransition {
  hypothesis_id: string;
  from_status: string;
  to_status: string;
  revision: number;
  cause:
    | { kind: "evidence_edge" | "decision" | "proposal_resolution"; ref_id: string }
    | { kind: "human_edit" };
}

export interface ReplayFailure {
  revision: number;
  created_at: string;
  code: string;
  message: string;
}

export interface ProposalCard {
  situation_cold: string;
  why_human_now: string;
  consequences: string;
  decision_needed: string;
}

export interface ProposalContentChangeOperation {
  op: "update_nodes";
  intent: "content_change";
  nodes: [{ id: string; changes: Record<string, unknown> }];
}

export interface ProposalStatusChangeOperation {
  op: "update_nodes";
  intent: "status_change";
  nodes: [
    {
      id: string;
      changes: { status: string };
      cause: { kind: "evidence_edge"; ref_id: string } | { kind: "human_edit" };
    },
  ];
}

export interface ProposalStandingChangeOperation {
  op: "set_standing";
  intent: "standing_change";
  node_id: string;
  standing: "asserted" | "accepted" | "contested";
}

export interface ProposalRemovalOperation {
  op: "remove_nodes";
  intent: "removal";
  node_ids: [string];
}

export interface ProposalSupersedeOperation {
  op: "supersede_nodes";
  intent: "supersede";
  nodes: [{ id: string; superseded_by: string; explanation?: string }];
}

export interface ProposalMergeOperation {
  op: "merge_nodes";
  intent: "merge";
  merges: [{ duplicate: string; canonical: string; explanation?: string }];
}

export interface ProposalCreateProtectedRelationOperation {
  op: "create_edges";
  intent: "protected_relation_change";
  edges: [
    {
      id?: string | null;
      source: string;
      target: string;
      relation: string;
      explanation?: string;
    },
  ];
}

export interface ProposalRemoveProtectedRelationOperation {
  op: "remove_edges";
  intent: "protected_relation_change";
  edge_ids: [string];
}

export type CanonicalProposalOperation =
  | ProposalContentChangeOperation
  | ProposalStatusChangeOperation
  | ProposalStandingChangeOperation
  | ProposalRemovalOperation
  | ProposalSupersedeOperation
  | ProposalMergeOperation
  | ProposalCreateProtectedRelationOperation
  | ProposalRemoveProtectedRelationOperation;

interface ProposalRecord {
  id: string;
  title: string;
  card: ProposalCard;
  related_node_ids: string[];
  related_edge_ids: string[];
  related_config_keys: string[];
  base_rev: number;
  status: "pending" | "approved" | "rejected" | "withdrawn";
  created_by?: "agent" | "human";
  created_by_operation_id?: string | null;
  raised_rev: number;
  resolved_rev: number | null;
  resolved_by?: "agent" | "human" | null;
  resolved_by_operation_id?: string | null;
  resolution_reason?: string | null;
  rejection_reason?: string | null;
}

export interface CanonicalProposal extends ProposalRecord {
  semantics: "canonical";
  ops: [CanonicalProposalOperation, ...CanonicalProposalOperation[]];
}

export interface LegacyProposal extends ProposalRecord {
  semantics: "legacy";
  ops: unknown[];
}

export type Proposal = CanonicalProposal | LegacyProposal;

export interface ProposalSemantics {
  operation: CanonicalProposalOperation | null;
  resourceKeys: string[];
}

export function decodeProposal(raw: Proposal): Proposal {
  const payload = raw as Proposal & { semantics?: unknown; ops?: unknown };
  const rawOps = Array.isArray(payload.ops) ? payload.ops : [];
  const operations = rawOps.map(decodeCanonicalProposalOperation);
  const canonical =
    operations.length > 0 &&
    operations.every((operation) => operation !== null) &&
    (operations.length === 1 || isSameNodeReviewBundle(operations as CanonicalProposalOperation[]));
  const common = {
    ...payload,
    related_node_ids: stringList(payload.related_node_ids),
    related_edge_ids: stringList(payload.related_edge_ids),
    related_config_keys: stringList(payload.related_config_keys),
    raised_rev: Number.isInteger(payload.raised_rev) ? payload.raised_rev : 0,
    resolved_rev: Number.isInteger(payload.resolved_rev) ? payload.resolved_rev : null,
  };
  return canonical
    ? {
        ...common,
        semantics: "canonical",
        ops: operations as [CanonicalProposalOperation, ...CanonicalProposalOperation[]],
      }
    : { ...common, semantics: "legacy", ops: rawOps };
}

function isSameNodeReviewBundle(operations: CanonicalProposalOperation[]): boolean {
  if (operations.length > 3) return false;
  const ids = operations.map((operation) =>
    operation.op === "set_standing"
      ? operation.node_id
      : operation.op === "update_nodes"
        ? operation.nodes[0].id
        : null,
  );
  return (
    ids.every((id) => id !== null && id === ids[0]) &&
    new Set(operations.map((operation) => operation.intent)).size === operations.length
  );
}

export function decodeGraphState(graph: GraphState): GraphState {
  return {
    ...graph,
    proposals: Object.fromEntries(
      Object.entries(graph.proposals).map(([proposalId, proposal]) => [
        proposalId,
        decodeProposal(proposal),
      ]),
    ),
  };
}

export function decodeGraphAttentionProjection(
  value: unknown,
  graph: GraphState,
): GraphAttentionProjection {
  const keys = [
    "pending_proposal_ids",
    "decisions_awaiting_choice_ids",
    "open_blocker_ids",
    "proposal_actions",
    "stale_proposal_ids",
    "refreshable_proposal_ids",
    "stale_edge_ids",
    "decision_prior_choices",
  ];
  if (!isPlainRecord(value) || !hasExactKeys(value, keys)) {
    throw new Error("Project attention projection is missing or malformed.");
  }
  const readIds = (
    field:
      | "pending_proposal_ids"
      | "decisions_awaiting_choice_ids"
      | "open_blocker_ids"
      | "stale_proposal_ids"
      | "refreshable_proposal_ids"
      | "stale_edge_ids",
  ): string[] => {
    const raw = value[field];
    if (!Array.isArray(raw) || raw.some((item) => !isNonEmptyString(item))) {
      throw new Error(`Project attention projection has invalid ${field}.`);
    }
    const ids = raw as string[];
    if (new Set(ids).size !== ids.length) {
      throw new Error(`Project attention projection has duplicate ${field}.`);
    }
    return [...ids];
  };
  const pendingProposalIds = readIds("pending_proposal_ids");
  const rawActions = value.proposal_actions;
  if (!isPlainRecord(rawActions)) {
    throw new Error("Project attention projection has invalid proposal_actions.");
  }
  if (
    Object.keys(rawActions).length !== pendingProposalIds.length ||
    pendingProposalIds.some((proposalId) => !Object.hasOwn(rawActions, proposalId))
  ) {
    throw new Error("Project attention Proposal actions do not match pending membership.");
  }
  const proposalActions: Record<string, ProposalActionLine[]> = {};
  for (const proposalId of pendingProposalIds) {
    const lines = rawActions[proposalId];
    if (
      !Array.isArray(lines) ||
      lines.length === 0 ||
      lines.some(
        (line) =>
          !isPlainRecord(line) ||
          !hasOnlyKeys(line, ["label", "text", "before"], ["text"]) ||
          !isNonEmptyString(line.text) ||
          (Object.hasOwn(line, "label") && line.label !== null && !isNonEmptyString(line.label)) ||
          (Object.hasOwn(line, "before") && line.before !== null && !isNonEmptyString(line.before)),
      )
    ) {
      throw new Error(`Project attention projection has invalid action for ${proposalId}.`);
    }
    proposalActions[proposalId] = lines as ProposalActionLine[];
  }
  const rawPriorChoices = value.decision_prior_choices;
  if (
    !isPlainRecord(rawPriorChoices) ||
    Object.values(rawPriorChoices).some((choice) => !isNonEmptyString(choice))
  ) {
    throw new Error("Project attention projection has invalid decision_prior_choices.");
  }
  const attention: GraphAttentionProjection = {
    pending_proposal_ids: pendingProposalIds,
    decisions_awaiting_choice_ids: readIds("decisions_awaiting_choice_ids"),
    open_blocker_ids: readIds("open_blocker_ids"),
    proposal_actions: proposalActions,
    stale_proposal_ids: readIds("stale_proposal_ids"),
    refreshable_proposal_ids: readIds("refreshable_proposal_ids"),
    stale_edge_ids: readIds("stale_edge_ids"),
    decision_prior_choices: { ...(rawPriorChoices as Record<string, string>) },
  };
  if (
    attention.stale_proposal_ids.some((id) => !pendingProposalIds.includes(id)) ||
    attention.refreshable_proposal_ids.some((id) => !attention.stale_proposal_ids.includes(id))
  ) {
    throw new Error("Project attention marks a Proposal stale that is not pending.");
  }
  for (const proposalId of attention.pending_proposal_ids) {
    if (!graph.proposals[proposalId]) {
      throw new Error(`Project attention references missing Proposal ${proposalId}.`);
    }
  }
  for (const edgeId of attention.stale_edge_ids) {
    if (!graph.edges[edgeId]) {
      throw new Error(`Project attention references missing edge ${edgeId}.`);
    }
  }
  for (const decisionId of attention.decisions_awaiting_choice_ids) {
    if (graph.nodes[decisionId]?.type !== "decision") {
      throw new Error(`Project attention member ${decisionId} is not a Decision.`);
    }
  }
  for (const blockerId of attention.open_blocker_ids) {
    if (graph.nodes[blockerId]?.type !== "blocker") {
      throw new Error(`Project attention member ${blockerId} is not a Blocker.`);
    }
  }
  for (const decisionId of Object.keys(attention.decision_prior_choices)) {
    if (graph.nodes[decisionId]?.type !== "decision") {
      throw new Error(`Project attention prior choice ${decisionId} is not a Decision.`);
    }
  }
  return attention;
}

export function decodeProjectSnapshot(snapshot: ProjectSnapshot): ProjectSnapshot {
  const graph = decodeGraphState(snapshot.graph);
  return {
    ...snapshot,
    graph,
    attention: decodeGraphAttentionProjection(
      (snapshot as ProjectSnapshot & { attention?: unknown }).attention,
      graph,
    ),
  };
}

export function decodeProjectTransitionResponse(
  response: ProjectTransitionResponse,
): ProjectTransitionResponse {
  const graph = decodeGraphState(response.graph);
  return {
    ...response,
    graph,
    attention: decodeGraphAttentionProjection(
      (response as ProjectTransitionResponse & { attention?: unknown }).attention,
      graph,
    ),
  };
}

export function proposalSemantics(proposal: Proposal): ProposalSemantics {
  const decoded = proposal.semantics ? proposal : decodeProposal(proposal);
  const operation = decoded.semantics === "canonical" ? decoded.ops[0] : null;
  return {
    operation,
    resourceKeys: proposalResourceKeys(decoded, operation),
  };
}

function proposalResourceKeys(
  proposal: Proposal,
  operation: CanonicalProposalOperation | null,
): string[] {
  if (!operation) {
    return [
      ...proposal.related_node_ids.map((nodeId) => `node:${nodeId}`),
      ...proposal.related_edge_ids.map((edgeId) => `edge:${edgeId}`),
      ...proposal.related_config_keys.map((configKey) => `config:${configKey}`),
    ].sort();
  }

  let resourceKeys: string[];
  switch (operation.op) {
    case "set_standing":
      resourceKeys = [`node:${operation.node_id}`];
      break;
    case "update_nodes":
      resourceKeys = [`node:${operation.nodes[0].id}`];
      break;
    case "remove_nodes":
      resourceKeys = [
        `node:${operation.node_ids[0]}`,
        ...proposal.related_edge_ids.map((edgeId) => `edge:${edgeId}`),
      ];
      break;
    case "supersede_nodes": {
      const item = operation.nodes[0];
      resourceKeys = [`node:${item.id}`, `edge:${item.id}::supersedes::${item.superseded_by}`];
      break;
    }
    case "merge_nodes": {
      const item = operation.merges[0];
      resourceKeys = [
        `node:${item.duplicate}`,
        `edge:${item.duplicate}::duplicate_of::${item.canonical}`,
      ];
      break;
    }
    case "create_edges": {
      const edge = operation.edges[0];
      resourceKeys = [`edge:${edge.id ?? `${edge.source}::${edge.relation}::${edge.target}`}`];
      break;
    }
    case "remove_edges":
      resourceKeys = [`edge:${operation.edge_ids[0]}`];
      break;
  }
  return [...new Set(resourceKeys)].sort();
}

function decodeCanonicalProposalOperation(raw: unknown): CanonicalProposalOperation | null {
  if (!isPlainRecord(raw)) return null;
  if (raw.op === "update_nodes" && raw.intent === "content_change") {
    const update = oneRecord(raw.nodes);
    if (
      !hasExactKeys(raw, ["op", "intent", "nodes"]) ||
      !update ||
      !hasExactKeys(update, ["id", "changes"]) ||
      !isNonEmptyString(update.id) ||
      !isPlainRecord(update.changes) ||
      Object.keys(update.changes).length === 0
    )
      return null;
    return raw as unknown as ProposalContentChangeOperation;
  }
  if (raw.op === "update_nodes" && raw.intent === "status_change") {
    const update = oneRecord(raw.nodes);
    const changes = update && isPlainRecord(update.changes) ? update.changes : null;
    const cause = update && isPlainRecord(update.cause) ? update.cause : null;
    if (
      !hasExactKeys(raw, ["op", "intent", "nodes"]) ||
      !update ||
      !hasExactKeys(update, ["id", "changes", "cause"]) ||
      !isNonEmptyString(update.id) ||
      !changes ||
      !hasExactKeys(changes, ["status"]) ||
      !isNonEmptyString(changes.status) ||
      !cause ||
      !(
        (cause.kind === "evidence_edge" &&
          hasExactKeys(cause, ["kind", "ref_id"]) &&
          isNonEmptyString(cause.ref_id)) ||
        (cause.kind === "human_edit" && hasExactKeys(cause, ["kind"]))
      )
    )
      return null;
    return raw as unknown as ProposalStatusChangeOperation;
  }
  if (raw.op === "set_standing" && raw.intent === "standing_change") {
    return hasExactKeys(raw, ["op", "intent", "node_id", "standing"]) &&
      isNonEmptyString(raw.node_id) &&
      ["asserted", "accepted", "contested"].includes(raw.standing as string)
      ? (raw as unknown as ProposalStandingChangeOperation)
      : null;
  }
  if (raw.op === "remove_nodes" && raw.intent === "removal") {
    return hasExactKeys(raw, ["op", "intent", "node_ids"]) && oneString(raw.node_ids)
      ? (raw as unknown as ProposalRemovalOperation)
      : null;
  }
  if (raw.op === "supersede_nodes" && raw.intent === "supersede") {
    const item = oneRecord(raw.nodes);
    if (
      !hasExactKeys(raw, ["op", "intent", "nodes"]) ||
      !item ||
      !hasOnlyKeys(item, ["id", "superseded_by", "explanation"], ["id", "superseded_by"]) ||
      !isNonEmptyString(item.id) ||
      !isNonEmptyString(item.superseded_by) ||
      (item.explanation !== undefined && typeof item.explanation !== "string")
    )
      return null;
    return raw as unknown as ProposalSupersedeOperation;
  }
  if (raw.op === "merge_nodes" && raw.intent === "merge") {
    const item = oneRecord(raw.merges);
    if (
      !hasExactKeys(raw, ["op", "intent", "merges"]) ||
      !item ||
      !hasOnlyKeys(item, ["duplicate", "canonical", "explanation"], ["duplicate", "canonical"]) ||
      !isNonEmptyString(item.duplicate) ||
      !isNonEmptyString(item.canonical) ||
      (item.explanation !== undefined && typeof item.explanation !== "string")
    )
      return null;
    return raw as unknown as ProposalMergeOperation;
  }
  if (raw.op === "create_edges" && raw.intent === "protected_relation_change") {
    const edge = oneRecord(raw.edges);
    if (
      !hasExactKeys(raw, ["op", "intent", "edges"]) ||
      !edge ||
      !hasOnlyKeys(
        edge,
        ["id", "source", "target", "relation", "explanation"],
        ["source", "target", "relation"],
      ) ||
      !isNonEmptyString(edge.source) ||
      !isNonEmptyString(edge.target) ||
      !isNonEmptyString(edge.relation) ||
      (edge.id !== undefined && edge.id !== null && !isNonEmptyString(edge.id)) ||
      (edge.explanation !== undefined && typeof edge.explanation !== "string")
    )
      return null;
    return raw as unknown as ProposalCreateProtectedRelationOperation;
  }
  if (raw.op === "remove_edges" && raw.intent === "protected_relation_change") {
    return hasExactKeys(raw, ["op", "intent", "edge_ids"]) && oneString(raw.edge_ids)
      ? (raw as unknown as ProposalRemoveProtectedRelationOperation)
      : null;
  }
  return null;
}

function oneRecord(value: unknown): Record<string, unknown> | null {
  return Array.isArray(value) && value.length === 1 && isPlainRecord(value[0]) ? value[0] : null;
}

function oneString(value: unknown): string | null {
  return Array.isArray(value) && value.length === 1 && isNonEmptyString(value[0]) ? value[0] : null;
}

function hasExactKeys(value: Record<string, unknown>, keys: string[]): boolean {
  return hasOnlyKeys(value, keys, keys);
}

function hasOnlyKeys(
  value: Record<string, unknown>,
  allowedKeys: string[],
  requiredKeys: string[],
): boolean {
  const allowed = new Set(allowedKeys);
  return (
    requiredKeys.every((key) => key in value) && Object.keys(value).every((key) => allowed.has(key))
  );
}

function stringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.length > 0;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export interface Ambiguity {
  id: string;
  question: string;
  why_it_matters: string;
  related_node_ids: string[];
  status: string;
}

export interface GraphState {
  revision: number;
  nodes: Record<string, GraphNode>;
  edges: Record<string, Edge>;
  proposals: Record<string, Proposal>;
  ambiguities: Record<string, Ambiguity>;
  glossary: Record<string, GlossaryTerm>;
  ontology: OntologyState;
  validation_messages: ValidationMessage[];
  belief_transitions: BeliefTransition[];
  replay_status: "complete" | "degraded";
  replay_failure?: ReplayFailure | null;
}

export interface GlossaryTerm {
  term: string;
  plain_definition: string;
  where_defined?: string | null;
}

export interface ValidationMessage {
  level: "flag" | "reject";
  code: string;
  message: string;
  patch_revision?: number | null;
  related_node_ids: string[];
  related_edge_ids: string[];
  operation_index?: number | null;
  rule_id?: string | null;
  cause_chain?: TransitionCauseRef[];
  failed_invariant?: string | null;
}

export type GraphTargetRef =
  { kind: "main"; branch_id?: null } | { kind: "branch"; branch_id: string };

export interface GraphHeadRef {
  target: GraphTargetRef;
  revision: number;
  transition_id: string | null;
}

export interface BranchMergeProvenance {
  schema_generation: 1;
  merge_id: string;
  branch_id: string;
  /** Absent for a human-owned fork's merge. */
  episode_id: string | null;
  branch_base_head: GraphHeadRef;
  branch_head: GraphHeadRef;
  rebased_main_head: GraphHeadRef;
  merge_task_id: string;
}

export interface BranchMergeReceipt {
  schema_generation: 1;
  outcome: "committed" | "no_change";
  provenance: BranchMergeProvenance;
  result_main_head: GraphHeadRef;
  authorized_by: AuthorizedHuman;
  created_at: string;
}

/** The two independent isolation toggles a Run offers. */
export interface EpisodeIsolationChoice {
  graph_isolation: boolean;
  code_worktree: boolean;
  /** A new branch's name; blank or omitted takes the date fallback. */
  branch_name?: string | null;
  /** The code worktree's one repository, when the launch picked among several. */
  worktree_repository?: string | null;
}

export interface MergeEpisodeBody {
  request_id?: string;
  target_branch?: string | null;
  history_mode?: "merge" | "squash";
  remove_worktree?: boolean;
  delete_code_branch?: boolean;
  archive_graph_branch?: boolean;
  keep_branch_open?: boolean;
  confirm_unfinished_jobs?: boolean;
}

/** A job that may still write an episode worktree; Merge pauses on it. */
export interface EpisodeUnfinishedJob {
  kind: "compute_job" | "watcher";
  id: string;
  status: string;
  execution_host: string;
  command: string | null;
  log_path: string | null;
}

export interface EpisodeMergeAttempt {
  attempt_id: string;
  authorized_by: AuthorizedHuman;
  phase:
    "pre_merge" | "landing" | "agent_merging" | "verified" | "graph_committed" | "cleanup" | "done";
  code_by_agent: boolean;
  conflict_files: string[];
  unfinished_jobs?: EpisodeUnfinishedJob[];
  worktree_kept?: boolean;
  source_commit: string | null;
  target_branch: string | null;
  target_commit: string | null;
  tree: string | null;
  landed_commit: string | null;
  squash_commit: string | null;
  commit_timestamp: string | null;
  expected_shared_branch: string | null;
  graph_head: GraphHeadRef | null;
  history_mode: "merge" | "squash";
  remove_worktree: boolean;
  delete_code_branch: boolean;
  archive_graph_branch: boolean;
  keep_branch_open: boolean;
  confirm_discard: boolean;
  cleanup_completed: string[];
  error: string | null;
  graph_task_id: string | null;
}

export interface EpisodeIsolationState {
  owner_episode_id: string;
  status: "creating" | "ready" | "merging" | "removing" | "removed";
  merge_reservation: string | null;
  merge_attempt: EpisodeMergeAttempt | null;
  delivered_source_commit: string | null;
  delivered_target_branch: string | null;
  squash_commit: string | null;
  graph_archived: boolean;
}

export interface CleanupEpisodeBody {
  remove_worktree?: boolean;
  delete_code_branch?: boolean;
  archive_graph_branch?: boolean;
  confirm_discard?: boolean;
}

/** One changed field on a branch, projected from the merge plan. */
export interface MergeDiffPath {
  entity: "node" | "edge" | "proposal" | "ambiguity" | "glossary" | "global";
  id: string;
  field_path: string; // Field name, or "$" for whole-entity presence.
  base: unknown;
  branch: unknown;
  main: unknown;
  delivered: boolean;
  conflict: boolean;
  needs_agent: boolean;
  needs_proposal: boolean;
}

export interface MergePreview {
  delivered_baseline: GraphHeadRef | null;
  graph: { direct: number; conflicts: number; reviews: number; paths: MergeDiffPath[] };
  code: {
    repo_alias: string;
    source_branch: string;
    target_branch: string;
    commits_ahead: number;
    leftover_files: string[];
    status: "clean" | "conflict" | "already_merged" | "target_dirty" | "target_missing";
    conflict_files: string[];
  } | null;
  needs_agent: boolean;
}

export interface GraphBranchSummary {
  branch_id: string;
  episode_id: string | null;
  base_head: GraphHeadRef;
  parent_head: GraphHeadRef | null;
  head: GraphHeadRef;
  merge_eligible: boolean;
  merge_blocked_reason: string | null;
  /** The newest member of the branch's episode chain; `episode_id` is the chain root. */
  current_episode_id: string | null;
  merge_state: "unmerged" | "running" | "merged" | "needs_action" | "failed";
  latest_successful_merge: BranchMergeReceipt | null;
  active_merge_task_id: string | null;
  merge_diagnostic: string | null;
}

/** Project-wide graph inventory; branch ownership remains the chain root. */
export type GraphRef =
  | (GraphBranchSummary & {
      kind: "branch";
      archived: boolean;
      /** The chain root's mode: who made the branch. */
      mode: EpisodeMode | null;
      /** The one display name: stored, or the date fallback the backend computed. */
      name: string;
      /** An agent task on this branch is active. */
      running: boolean;
      /** Open Decisions or blockers on the branch, or an unanswered agent question. */
      needs_you: boolean;
      /** Root episode creation time, for newest-first ordering. */
      created_at: string;
    })
  | {
      kind: "main";
      name: "main";
      running: false;
      needs_you: false;
      created_at: null;
      branch_id: null;
      episode_id: null;
      current_episode_id: null;
      base_head: null;
      head: GraphHeadRef;
      merge_eligible: false;
      merge_blocked_reason: null;
      merge_state: null;
      latest_successful_merge: null;
      active_merge_task_id: null;
      merge_diagnostic: null;
      archived: false;
    };

export type TransitionCauseRef =
  | { kind: "action"; action_index: number; event_id?: null }
  | { kind: "event"; action_index?: null; event_id: string };

export interface GuidanceFieldValidity {
  status: "empty" | "current" | "stale";
  invalidated_by_event_id?: string | null;
}

export interface ExperimentGuidanceValidity {
  current_summary: GuidanceFieldValidity;
  next_action: GuidanceFieldValidity;
}

export interface ProjectTransitionResponse {
  head: GraphHeadRef;
  graph: GraphState;
  attention: GraphAttentionProjection;
  primary_question: GraphNode | null;
  counts: ProjectCounts;
  experiment_control: Record<string, ExperimentControlState>;
  guidance_validity: Record<string, ExperimentGuidanceValidity>;
  ruleset_tag: string;
  transition_id: string | null;
  canonical: boolean;
  base_head?: GraphHeadRef | null;
}

export interface GraphAttentionProjection {
  pending_proposal_ids: string[];
  decisions_awaiting_choice_ids: string[];
  open_blocker_ids: string[];
  proposal_actions: Record<string, ProposalActionLine[]>;
  /** Pending Proposals the Sync gate would withdraw: their dependencies moved. */
  stale_proposal_ids: string[];
  /** The stale ones ordinary Work can re-file; a form it cannot file offers Reject alone. */
  refreshable_proposal_ids: string[];
  /** Outcome-to-belief edges judged before their Evidence last moved. */
  stale_edge_ids: string[];
  /** Decision id -> the choice it records, when its options no longer offer it. */
  decision_prior_choices: Record<string, string>;
}

export interface ProposalActionLine {
  label?: string | null;
  text: string;
  /** A field change's current value; `text` is then the proposed value. */
  before?: string | null;
}

export interface ProjectCounts {
  pending_proposals: number;
  decisions_awaiting_choice: number;
  open_blockers: number;
  asserted: number;
  accepted: number;
  contested: number;
}

export type GraphMutationAvailability =
  { available: true; reason: null } | { available: false; reason: string };

export interface RevisionedTransitionGraph {
  revision: number;
}

export interface ProjectTransitionProjection<Graph extends RevisionedTransitionGraph, Control> {
  head: GraphHeadRef;
  graph: Graph;
  attention: GraphAttentionProjection;
  primary_question: GraphNode | null;
  counts: ProjectCounts;
  experiment_control: Control;
  ruleset_tag: string | null;
  transition_id: string | null;
  canonical: boolean;
  base_head?: GraphHeadRef | null;
}

export interface TransitionTrigger {
  operation: string;
  node_types: string[];
  node_fields: string[];
  relations: string[];
}

export interface TransitionTriggerManifest {
  ruleset_tag: string;
  triggers: TransitionTrigger[];
}

export interface TransitionPreviewResponse {
  projection: ProjectTransitionResponse;
  transition: {
    transition_id: string;
    pre_head: GraphHeadRef;
    ruleset_tag: string;
  };
}

export interface Repository {
  alias: string;
  machine: string;
  path: string;
  /** Team projects only, from the effective repository inventory. */
  source?: "github" | "server_only";
  github_identity?: string | null;
  can_connect?: boolean;
}

export interface Machine {
  machine_id: string;
  /** A read-only projection of the space machine card's compute settings. */
  compute: MachineComputeConfig | null;
  // Absent from a project cached by a version before split readiness.
  compute_probes?: Record<ComputeRoute, ComputeBackendProbe | null>;
  /** False while a repository or agent profile uses this machine. */
  removable: boolean;
}

export type ComputeRoute = "scheduler" | "helper";

export type ComputeContainment = "mirrored" | "cooperative";

export interface MachineComputeConfig {
  job_manager: "slurm" | null;
  jobs_root: string;
}

export interface ComputeBackendProbe {
  machine_id: string;
  backend_id: string;
  state: ComputeProbeState;
  ready: boolean;
  diagnostic: string;
  required_action: string | null;
  containment: ComputeContainment;
  cgroup_isolated: boolean | null;
  status_label: string;
  status_tone: "ready" | "error";
}

declare const OPAQUE_COMPUTE_PROBE_STATE: unique symbol;
export type ComputeProbeState = {
  readonly [OPAQUE_COMPUTE_PROBE_STATE]: "ComputeProbeState";
};

/** Whether an agent on card `machine_id` reaches project machine `compute_id` (a card id). */
export interface ComputeConnectionProbe {
  compute_id: string;
  machine_id: string;
  state: ComputeProbeState;
  reachable: boolean;
  diagnostic: string;
  required_action: string | null;
  status_label: string;
  status_tone: "ready" | "error";
}

export interface AgentPermissions {
  read_graph: boolean;
  read_research_md: boolean;
  read_repositories: "none" | "run_scope" | "project_scope";
  read_conversations: "none" | "run_scope";
  write_graph_patch: boolean;
  write_project_files: boolean;
}

/**
 * A provider id. The backend registry in `src/rcp/providers/` is the only
 * place providers are enumerated; the frontend never hardcodes one, and reads
 * ids, labels, models, and reasoning efforts out of `provider_readiness`.
 */
export type ProviderId = string;

/** One model a provider accepts, with the reasoning efforts that model supports. */
export interface ModelChoice {
  fast?: boolean;
  id: string;
  label: string;
  reasoning: string[];
  default_reasoning: string;
}

export interface ProviderRuntimeChoice {
  id: string;
  label: string;
}

export interface AgentProfile {
  fast?: boolean;
  provider: ProviderId;
  runtime: string;
  /** The manifest value; empty when the profile names no model. */
  model: string;
  /**
   * The model the backend runs for this profile: `model`, or the head of the
   * provider's catalog on the base machine when `model` is empty and that catalog
   * is known. Exported, never derived here, and refreshed with readiness.
   */
  effective_model: string;
  reasoning: string;
  permissions: AgentPermissions;
  /**
   * Whether a turn on this profile can ask for a Work-like capability, and so
   * whether a Work-like launch precondition applies to it. Exported, never
   * derived here.
   */
  work_like_capable: boolean;
}

export interface AgentRunConfig {
  fast: boolean;
  provider: ProviderId;
  model: string;
  reasoning: string;
  run_on: string;
}

export interface AgentProfileSettings extends Omit<AgentRunConfig, "run_on"> {
  runtime: string;
}

export interface AgentTaskReceipt {
  receipt_id: number;
  operation_id: string;
  created_at: string;
  tier: "summary" | "diagnostic" | "trace";
  category: string;
  payload: Record<string, unknown>;
}

export interface AgentTaskContract {
  operation_id: string;
  role: string;
  created_at: string;
  sha256: string;
  content: string;
}

export interface AgentTaskRequest {
  fast?: boolean;
  /** Compact the resumed native session before this turn's message. */
  compact_first?: boolean;
  code_worktree?: boolean;
  graph_isolation?: boolean;
  isolation_owner_episode_id?: string | null;
  worktree?: boolean;
  worktree_integration?: WorktreeIntegrationOption["id"] | null;
  provider?: ProviderId | null;
  model?: string | null;
  reasoning?: string | null;
  run_on?: string | null;
  run_truth_scope?: string[] | null;
  chat_scope?: "node" | "project";
  node_id?: string | null;
  message?: string | null;
  chat_id?: string | null;
  attachment_set_id?: string | null;
  attachment_client_id?: string | null;
  attachments?: ChatAttachmentDescriptor[];
  references?: ProjectReferenceSelector[];
  session_id?: string | null;
  mode?: ConversationMode;
  /** Set by a chat's first turn; a Paper chat always runs Work. */
  focus?: "paper" | null;
  artifact_context?: ArtifactContextRequest | null;
  /** Shared comment threads the turn carries; the server renders their text. */
  comment_thread_ids?: string[];
  /** What the member wrote with those threads, set by the server for the bubble. */
  sent_comments?: ChatSentComments | null;
  trigger?: TaskTrigger;
  patch_kind?: GraphPatchKind;
  control_node_id?: string | null;
  control_revision?: number | null;
  control_decision_bundle?: ExperimentDecisionPin[];
  control_completion_criteria?: string[];
  watcher_ids?: string[];
  /** Set on a turn that episode mail or a Bulletin mention woke. */
  chat_wake?: { kind: MailboxWake } | null;
  workflow_ids?: string[] | null;
  skill_ids?: string[] | null;
  invoked_workflow_ids?: string[];
  invoked_skill_ids?: string[];
  invoked_provider_skill_names?: string[];
  resolved_provider_skills?: ProviderSkillReference[];
  resolved_skill_packages?: SkillReference[] | null;
  [key: string]: unknown;
}

export interface ConversationWorktreeBinding {
  project_id: string;
  chat_scope: "node" | "project";
  node_id: string | null;
  repository_alias: string;
  machine_id: string;
  shared_path: string;
  worktree_path: string;
  git_common_dir: string;
  branch: string;
  starting_branch: string;
  starting_commit: string;
  chat_id: string;
  status: { readonly __conversationWorktreeStatus: unique symbol };
}

export interface WorktreeIntegrationOption {
  id: "pull_request" | "starting_branch" | "default_branch";
  label: string;
  target_branch: string | null;
  enabled: boolean;
  reason: string | null;
}

export interface ConversationWorktreeState {
  show_chooser: boolean;
  can_choose: boolean;
  unavailable_reason: string | null;
  binding: ConversationWorktreeBinding | null;
  integration_options: WorktreeIntegrationOption[];
  can_remove: boolean;
  remove_reason: string | null;
  ahead_count: number | null;
  remote_branch_exists: boolean | null;
  remote_branch_evidence: string | null;
  dirty_worktree: string[];
}

export type SkillKind = "skill" | "workflow";

export interface SkillReference {
  id: string;
  kind: SkillKind;
  version: string;
}

export interface SkillCatalogEntry extends SkillReference {
  label: string;
  description: string;
  dependencies: SkillReference[];
}

export interface SkillPackageDetail extends SkillCatalogEntry {
  body: string;
}

export interface SkillDefaults {
  workflow_ids: string[];
  skill_ids: string[];
}

export interface ProviderSkill {
  name: string;
  label: string;
  description: string;
  scope?: string | null;
  path?: string | null;
  enabled: boolean;
}

export interface ProviderSkillInventory {
  provider: ProviderId;
  machine_id: string;
  configured_binary?: string | null;
  resolved_binary?: string | null;
  provider_version?: string | null;
  inventory_hash?: string | null;
  refreshed_at?: string | null;
  command: string[];
  protocol?: "jsonrpc" | "jsonl" | null;
  status: "refreshing" | "fresh" | "stale" | "unavailable";
  stale: boolean;
  diagnostic?: string | null;
  skills: ProviderSkill[];
}

export interface ProviderSkillReference {
  provider: ProviderId;
  machine: string;
  provider_version: string;
  inventory_hash: string;
  name: string;
  label: string;
  description: string;
  stale: boolean;
}

export interface GraphUpdateResult {
  /** "unavailable": Apply could not reach canonical state; the rules never judged it. */
  status: "none" | "applied" | "rejected" | "unavailable";
  applied_revision: number | null;
  change_summary: string[];
  proposal_ids: string[];
  validation_messages: string[];
  correction_rounds: number;
  repairable: boolean;
  commit_status?: "absent" | "present" | "unknown" | null;
}

/** Repair reruns the agent on a rejected Patch; Apply again re-applies a retained one. */
export type GraphUpdateRecovery = "repair" | "apply_again";

export interface RevisionSummary {
  from_revision: number;
  to_revision: number;
  kind: "seed" | "refresh" | "chat" | "work" | "experiment_loop" | "approval" | "identity";
  author: "agent" | "human" | null;
  producer: "agent" | "human" | "system";
  authorized_by: AuthorizedHuman | null;
  via_agent?: ViaAgent | null;
  profile: "ordinary" | "orchestrator" | null;
  task_id: string | null;
  episode_id: string | null;
  episode: HistoryEpisodeDecoration | null;
  created_at: string;
  sentences: string[];
}

export interface HistoryEpisodeDecoration {
  mode: EpisodeMode;
  state_label: string;
  ending: EpisodeEnding | null;
  wrapup_state: EpisodeWrapupState;
  report: EpisodeReportSummary | null;
}

export type TurnOutcomeStatus = "done" | "partial" | "could_not" | "not_stated";

export interface TurnOutcome {
  status: TurnOutcomeStatus;
  reason: string | null;
}

export interface AgentTaskResult {
  turn_outcome?: TurnOutcome;
  messages?: string[];
  artifacts?: AgentArtifactDescriptor[];
  artifact_omissions?: ArtifactOmissions;
  artifact_edit_outcomes?: ArtifactEditOutcome[];
  graph_update?: GraphUpdateResult;
  graph_updates?: GraphUpdateResult[];
  /** A retired Paper coach turn, rendered as text when its Paper migrated. */
  transcript?: string;
  [key: string]: unknown;
}

export const ARTIFACT_VIEWS = [
  "html",
  "image",
  "video",
  "markdown",
  "text",
  "pdf",
  "file",
] as const;
export type ArtifactView = (typeof ARTIFACT_VIEWS)[number];

/** What a turn did to one artifact of its session: a new version, or why not. */
export interface ArtifactEditOutcome {
  status: "published" | "unchanged" | "failed" | "forked";
  artifact_id: string;
  version_id?: string | null;
  separate_artifact_id?: string | null;
  reason?: "missing" | "type_changed" | "too_large" | "unverified" | null;
}

export interface ArtifactOmissions {
  count_limit?: number;
  file_size_limit?: number;
  total_size_limit?: number;
  empty?: number;
  invalid_or_unavailable?: number;
  discovery_failed: boolean;
}

export type AgentArtifactMediaType =
  | "text/html"
  | "image/png"
  | "image/jpeg"
  | "image/gif"
  | "image/webp"
  | "image/svg+xml"
  | "video/mp4"
  | "video/quicktime"
  | "video/webm"
  | "text/markdown"
  | "text/plain"
  | "text/csv"
  | "application/json"
  | "application/pdf"
  | "application/octet-stream";

export interface AgentArtifactDescriptor {
  artifact_id: string;
  /** The tracked file name, which inline embeds match on. */
  name: string;
  /** The one name every surface shows; absent on cards from before it existed. */
  display_name?: string;
  media_type: AgentArtifactMediaType;
  view: ArtifactView;
  size_bytes?: number | null;
  kept_filename?: string | null;
  kept_at?: string | null;
  available: boolean;
  unavailable_reason: string | null;
  can_open: boolean;
  can_download: boolean;
  can_keep: boolean;
  can_discuss: boolean;
  /** The `turns/` folder holding this artifact's tracked file: its turn's, or its episode's for a report. */
  turn_folder?: string | null;
  /** A fork's source: the tracked file its turn edited and cites, before that file moved. */
  forked_from?: { turn_folder: string; name: string } | null;
}

export interface ResearchViewPin {
  artifact_id: string;
  title: string;
  position: number;
}

export interface ResearchViewPins {
  pins: ResearchViewPin[];
}

/** `GET /api/projects/{project_id}/artifacts/{artifact_id}/state`: the in-app
 *  viewer's RCP chrome. Every `can_*` is an offer; the endpoint still decides. */
export interface ArtifactViewerState {
  pin_branch_id: string | null;
  /** Display name of the default graph target; "main" for main. */
  pin_branch_name: string;
  can_pin: boolean;
  pinned_branch_ids: string[];
  artifact_id: string;
  name: string;
  media_type: AgentArtifactMediaType;
  view: ArtifactView;
  /** "episode_ending" is a report. */
  supplier: "turn" | "episode_ending";
  current_version: string;
  /** 1 for the original, counting retained versions in order. */
  version_number: number;
  /** Retained versions, oldest first. */
  versions: { version_id: string; created_at: string }[];
  can_undo: boolean;
  /** Null for a static artifact; "finished" once a final snapshot is saved. */
  live: "live" | "finished" | null;
  /** The operation of an admitted edit that has not published yet. */
  editing_operation_id: string | null;
  edit_failure?: string | null;
  can_comment: boolean;
  /** Why Send is unavailable right now, such as a session held by another launch. */
  comment_unavailable_reason: string | null;
  /** A chat that takes no human turns cannot resume the origin; Send starts a new session. */
  fresh_session_required: boolean;
  /** App hash of the thread the reply goes to, or null when it cannot be opened. */
  thread_href: string | null;
  /** Same-origin viewer shell for the current version; null for PDF and download-only. */
  viewer_url: string | null;
  download_url: string;
  /** The saved file name with its extension; `name` may be a title without one. */
  download_name: string;
  can_keep: boolean;
  can_delete: boolean;
  expires_at: string | null;
}

/** One entry of `GET /api/projects/{project_id}/episodes/{episode_id}/artifacts`:
 *  the report and every artifact its turns and worker turns produced. */
export interface RunArtifactEntry {
  /** Whether this member may delete it now; a hold or a live edit refuses. */
  can_delete?: boolean;
  /** Not yet saved to Artifacts: a turn's file or a report waiting for Save. */
  can_keep?: boolean;
  artifact_id: string;
  name: string;
  /** The saved file name with its extension. */
  download_name: string;
  media_type: AgentArtifactMediaType;
  view: ArtifactView;
  supplier: "turn" | "episode_ending";
  origin_operation_id: string | null;
  /** Set for an Auto-research worker's artifact. */
  worker_label: string | null;
  created_at: string;
}

export type ArtifactSelection =
  | {
      kind: "text";
      text: string;
      surrounding_text: string;
      comment: string;
    }
  | {
      kind: "box";
      rect: { x: number; y: number; width: number; height: number };
      viewport: { width: number; height: number };
      /** The HTML elements the box covers; empty for an image, absent from an older viewer. */
      elements?: ArtifactBoxElement[];
      /** Sampled text from a viewer before elements were named. */
      labels?: string;
      comment: string;
    }
  | {
      kind: "element";
      path: string;
      label: string;
      text: string;
      comment: string;
    };

export interface ArtifactBoxElement {
  path: string;
  label: string;
  text: string;
  /** Where the box lies within this element, when the box sits inside it. */
  region?: { x: number; y: number; width: number; height: number };
}

export interface ArtifactContextRequest {
  source?: "task" | "episode_report";
  operation_id: string;
  artifact_id: string;
  episode_id?: string | null;
  /** The origin cannot resume; the edit explicitly starts a new provider session. */
  fresh_session?: boolean;
  /** The version the selections were drawn on; admission refuses a newer one. */
  base_version?: string | null;
  selections: ArtifactSelection[];
}

export interface AgentCompaction {
  trigger: "auto" | "manual" | "";
  before_tokens: number | null;
  after_tokens: number | null;
}

export interface AgentSubagent {
  id: string;
  kind: string;
  label: string;
  state: "running" | "completed" | "failed";
  tokens: number | null;
}

/** A running turn's context, compactions and subagents, as its provider reports them. */
/** A finished assistant message the agent acted after; only a task's detail carries them. */
export interface AgentTurnMessage {
  text: string;
  at: string;
}

export interface AgentStatus {
  fast_mode_state?: "on" | "off" | null;
  fast_mode_disabled_reason?: string | null;
  context_tokens: number | null;
  context_window: number | null;
  autocompact_tokens: number | null;
  compacting: boolean;
  compactions: AgentCompaction[];
  subagents: AgentSubagent[];
  messages: AgentTurnMessage[];
}

export interface AgentTask {
  /** Answer delivery identity for task-only transcript reconstruction. */
  question_id?: string | null;
  artifact_comments?: ChatArtifactComments | null;
  /** Local command feedback; never sent to the backend. */
  action_error?: string;
  action_error_action?: "pause" | "resume" | "retry" | "stop";
  action_pending?: "pause" | "resume" | "retry" | "stop";
  operation_id: string;
  project_id: string;
  kind: AgentTaskKind;
  status: AgentTaskStatus;
  request: AgentTaskRequest;
  created_at: string;
  updated_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  status_message: string;
  error?: string | null;
  /** Why this turn failed, when that changes what recovery offers. Sealed, so
   *  a view cannot branch on it: the backend exports the decision. */
  failure_kind?: AgentFailureKind | null;
  /** Set when the provider succeeded without honouring part of the launch.
   *  Authored by the backend; render it verbatim. */
  degradation?: string | null;
  applied_revision?: number | null;
  result?: AgentTaskResult | null;
  attempt: number;
  parent_operation_id?: string | null;
  episode_id?: string | null;
  runtime_id: string;
  runtime_label: string;
  provider_label: string;
  native_session_id?: string | null;
  /** What the provider reported live about this turn; display only. */
  agent_status?: AgentStatus | null;
  /** Current chat binding resolved by the server, independent of this historical turn. */
  current_chat_session_id?: string | null;
  /** Latest recorded session decision for this turn, absent on older servers. */
  chat_session_resolution?: {
    outcome: "continued" | "fresh" | "forking" | "refused";
    reason_code: string | null;
  } | null;
  history_only: boolean;
  stage_machine_id?: string | null;
  stage_root?: string | null;
  graph_target: GraphTargetRef;
  estimate_seconds: number;
  estimate_samples: number;
  phase: string;
  last_activity_at?: string | null;
  authorized_by?: AuthorizedHuman | null;
  /** Set when the member's own agent thread ran this; absent from older servers. */
  via_agent?: ViaAgent | null;
  /** Whether the runtime holding this turn's session can compact it before a message. */
  can_compact_first?: boolean;
  elapsed_seconds: number;
  progress: number;
  can_pause: boolean;
  can_resume: boolean;
  can_retry: boolean;
  /** Set when this turn failed on a provider usage limit; absent from older servers. */
  limit_reset?: LimitReset | null;
  /** The latest usage windows of the sign-in this turn ran on; null before any reading. */
  provider_limits?: ProviderLimitReading | null;
  /** The backend's decision that this task's unavailable graph update may be applied again. */
  can_apply_again?: boolean;
  /** Whether a new chat may branch from this finished turn. */
  can_branch?: boolean;
  steer_visible: boolean;
  can_steer: boolean;
  steer_unavailable_reason: string | null;
  steer_turn_id: string | null;
  /** Bumped by each queued steer and each final steer receipt; a change means new chat history. */
  steer_revision?: number;
  //: What sending into this running attempt does, worded by the runtime that
  //: owns the behaviour: Codex app-server injects into the turn, Claude
  //: stream-json queues a follow-up turn. The composer renders this verbatim.
  steer_action_label: string;
  active: boolean;
  queued: boolean;
  pausing: boolean;
  awaiting_human: boolean;
  paused: boolean;
  failed: boolean;
  settled: boolean;
  finished: boolean;
  status_label: string;
  events?: AgentTaskEvent[];
  debug_receipts?: AgentTaskReceipt[];
  contracts?: AgentTaskContract[];
  /** What a running Work turn has staged so far; display only. */
  pending_change?: PendingChange | null;
}

export interface PendingChange {
  nodes: { type: string; title: string; action: "create" | "change"; chooses: boolean }[];
  decisions: number;
  proposals: number;
}

export interface ProviderLimitWindow {
  label: string;
  /** Fraction of the window used, 0 to 1. */
  used: number;
  resets_at: string | null;
}

export interface ProviderLimitReading {
  provider_label: string;
  windows: ProviderLimitWindow[];
  observed_at: string;
}

/** When a usage-limited turn's limit ends, and whether RCP will resume it then. */
export interface LimitReset {
  resets_at: string;
  /** No source named a time; the reset is RCP's guess. */
  estimated: boolean;
  state: "waiting" | "stopped";
  /** Why a stopped turn will not resume by itself. */
  reason: string | null;
}

export interface EpisodeTask extends AgentTask {
  browser_status?: BrowserTurnStatus | null;
  role: "orchestrator" | "worker" | "wake";
  depth: number;
}

export type EpisodeHealth =
  | "starting"
  | "active"
  | "recovering"
  | "needs_action"
  | "stopping"
  | "wrapping_up"
  | "completed"
  | "stopped"
  | "failed";
export type EpisodeBlockedReason =
  "sign_in" | "reauthorize" | "repeated_failure" | "report_stalled";
export type EpisodeRecommendationKind =
  "continue" | "wait" | "resume" | "retry" | "reauthorize" | "open_report" | "review" | "none";
export type EpisodeTaskControlKind = "pause" | "resume" | "retry";
export type EpisodeRunSection = "actionable" | "running" | "completed";
export type EpisodeMode = "auto_research" | "experiment_loop";

/**
 * Opaque on purpose. Episode lifecycle is decided by the server and reaches the
 * client already decided, as `health`, `recommendation`, `live`, and `can_*`. A
 * comparison against a status literal does not compile, so no surface can reach
 * its own conclusion about a lifecycle the backend owns.
 */
declare const OPAQUE_EPISODE_STATUS: unique symbol;
export type EpisodeStatus = { readonly [OPAQUE_EPISODE_STATUS]: "EpisodeStatus" };

export type EpisodeEnding = "completed" | "exhausted" | "stopped" | "failed" | "human_pause";

export type EpisodeWrapupState =
  "not_started" | "pending" | "running" | "ready" | "failed" | "skipped" | "legacy_unavailable";

export interface EpisodeBudgetMeter {
  invocation_ceiling: number;
  invocations_used: number;
  invocations_remaining: number;
  observed_input_tokens: number;
  observed_generated_tokens: number;
}

export interface EpisodeReportSummary {
  report_id: string;
  ending: EpisodeEnding;
  created_at: string;
}

export interface EpisodeChainMember {
  episode_id: string;
  created_at: string;
  status: EpisodeStatus;
  ending: EpisodeEnding | null;
  invocation_ceiling: number;
  invocations_used: number;
  report: EpisodeReportSummary | null;
}

export interface AutoResearchRecoverySummary {
  purpose: "task";
  status: "pending" | "admitted" | "exhausted" | "blocked";
  retry_mode: "exact" | "clean" | "blocked";
  /** Which failure blocked it; a dead login and a spent allowance both block. */
  failure_kind: string;
  operation_id: string | null;
  attempts: number;
  max_attempts: number;
  next_attempt_at: string | null;
}

export interface EpisodeStarter {
  kind: "human" | "auto_research" | "chat" | "unknown";
  human: AuthorizedHuman | null;
  auto_research_episode_id: string | null;
  /** For `chat`: the conversation whose Work turn started it, on the episode's target. */
  chat_id?: string | null;
  chat_name?: string | null;
  /** For `chat`: the Work turn that raised the plan card, and that conversation's graph. */
  operation_id?: string | null;
  graph_target?: GraphTargetRef | null;
}

export interface LoopCheckout {
  kind: "shared" | "worktree";
  available: boolean;
  machine_id: string | null;
  repository_paths: string[];
  repository_alias: string | null;
  isolation_owner_episode_id: string | null;
}

export interface EpisodeLoopMetadata {
  started_by: EpisodeStarter;
  auto_research_parent_episode_id: string | null;
  stop_initiated_by: string | null;
  stop_settled_at: string | null;
  checkout: LoopCheckout;
}

export interface LoopStarter {
  kind: EpisodeStarter["kind"];
  id?: string | null;
  display_name: string | null;
}

/** Compact identity shared by every overlap consumer. */
export interface LoopStatusRow {
  node_id: string;
  episode_id: string;
  graph_target: GraphTargetRef;
  state: "live" | "stopped" | "completed" | "unavailable";
  started_by: LoopStarter;
  checkout: Pick<LoopCheckout, "kind" | "machine_id" | "repository_paths">;
}

export interface LoopOverlap {
  rows: LoopStatusRow[];
  omitted: number;
}

export interface ExperimentStartResponse extends AgentTask {
  live_elsewhere: LoopOverlap;
}

export interface Episode extends EpisodeLoopMetadata {
  /** Exact accepted merge task, even when a later attempt is now current. */
  accepted_merge_task?: AgentTask | null;
  can_merge: boolean;
  bulletin_enabled: boolean;
  browser_requested: boolean;
  code_worktree: boolean;
  graph_isolation: boolean;
  isolation_owner_episode_id: string | null;
  isolation_state: EpisodeIsolationState | null;
  episode_id: string;
  project_id: string;
  mode: EpisodeMode;
  control_node_id: string | null;
  graph_target: GraphTargetRef;
  graph_base_head: GraphHeadRef | null;
  graph_branch: GraphBranchSummary | null;
  root_operation_id: string | null;
  current_operation_id: string | null;
  current_orchestrator_task_id: string | null;
  current_control_task_id: string | null;
  recovery: AutoResearchRecoverySummary | null;
  status: EpisodeStatus;
  starting_instruction: string | null;
  budget: EpisodeBudgetMeter;
  authorized_by: AuthorizedHuman | null;
  via_agent?: ViaAgent | null;
  stop_requested_at: string | null;
  ending: EpisodeEnding | null;
  ending_diagnostic: string | null;
  wrapup_state: EpisodeWrapupState;
  wrapup_error: string | null;
  created_at: string;
  updated_at: string;
  ended_at: string | null;
  tasks: EpisodeTask[];
  report: EpisodeReportSummary | null;
  archived: boolean;
  can_archive: boolean;
  can_stop: boolean;
  /** The ended episode this one added turns to, and the one that added turns to this one. */
  continues_episode_id: string | null;
  continued_by_episode_id: string | null;
  can_continue: boolean;
  /** Every chain member oldest first, ending with this episode; a lone episode is its own chain. */
  chain: EpisodeChainMember[];
  can_message: boolean;
  message_requires_continuation: boolean;
  message_refusal?: { code: string; detail: string } | null;
  live: boolean;
  health: EpisodeHealth;
  blocked_reason: EpisodeBlockedReason | null;
  recommendation: EpisodeRecommendationKind;
  task_control: EpisodeTaskControlKind | null;
  run_section: EpisodeRunSection;
  /** An Experiment's control and a chat's dock publish it refined by the Experiment's rules. */
  presentation: RunPresentation;
}

export interface EpisodeTimelineMember {
  episode_id: string;
  started_at: string;
  ended_at: string | null;
  continues_episode_id: string | null;
}

export interface EpisodeTimelineLinks {
  task_id: string | null;
  episode_id: string | null;
  control_node_id: string | null;
  watcher_id: string | null;
}

export interface EpisodeTimelineActor {
  graph_target?: GraphTargetRef | null;
  actor_id: string;
  kind: "human" | "orchestrator" | "worker" | "experiment" | "agent" | "watcher";
  label: string;
  subtitle: string | null;
  row_key: string;
  owner_episode_id: string;
  started_at: string | null;
  ended_at: string | null;
  outcome: string | null;
  started_by_span_id: string | null;
  links: EpisodeTimelineLinks;
}

export interface EpisodeTimelineSpan {
  span_id: string;
  actor_id: string;
  kind: "turn" | "attempt" | "report";
  started_at: string;
  finished_at: string | null;
  status: string;
  attempt: number | null;
  invocation_number: number | null;
  headline: string | null;
  error: string | null;
  cause: string | null;
  task_id: string;
  owner_episode_id: string;
}

export interface EpisodeTimelineHandoff {
  item_id: string;
  kind: "assignment" | "goal";
  from_span_id: string;
  to_actor_id: string;
  at: string;
  preview: string;
  text_ref: string;
}

export interface EpisodeTimelineMessage {
  item_id: string;
  from_actor_id: string | null;
  to_actor_id: string | null;
  sent_at: string;
  sent_span_id: string | null;
  delivered_at: string | null;
  delivered_span_id: string | null;
  disposition: "wake" | "harvested" | "cleared" | "failed_attempt" | "undelivered" | "unknown";
  preview: string;
  text_ref: string;
}

export interface EpisodeTimelineSignal {
  item_id: string;
  kind: "notice" | "watcher";
  source_actor_id: string | null;
  source_row_key: string;
  event: string;
  recorded_at: string;
  landed_at: string | null;
  landed_span_id: string | null;
  landing: "woke" | "harvested" | "acknowledged" | null;
  armed_span_id: string | null;
  armed_at: string | null;
  state: string | null;
  payload: Record<string, unknown>;
}

export interface EpisodeTimelineMark {
  item_id: string;
  actor_id: string;
  kind: "started" | "stop_requested" | "stopped";
  at: string;
  by_span_id: string | null;
}

export interface EpisodeTimelineResponse {
  episode_id: string;
  mode: "auto_research" | "experiment_loop";
  generated_at: string;
  truncated: boolean;
  members: EpisodeTimelineMember[];
  actors: EpisodeTimelineActor[];
  spans: EpisodeTimelineSpan[];
  handoffs: EpisodeTimelineHandoff[];
  messages: EpisodeTimelineMessage[];
  signals: EpisodeTimelineSignal[];
  marks: EpisodeTimelineMark[];
}

export interface EpisodeTimelineText {
  text_ref: string;
  kind: "assignment" | "goal" | "message";
  owner_episode_id: string;
  body: string;
  sha256: string;
}

export interface EpisodeMessage {
  message_id: string;
  episode_id: string;
  sender_role: "human" | "orchestrator" | "worker";
  sender_task_id: string | null;
  authorized_by: AuthorizedHuman | null;
  recipient_task_id: string;
  control_node_id: string | null;
  body: string;
  created_at: string;
  delivered_at: string | null;
  delivery_operation_id: string | null;
}

export interface StartEpisodeRequest {
  bulletin_enabled?: boolean;
  browser_requested?: boolean;
  mode: "auto_research";
  code_worktree?: boolean | null;
  /** The code worktree's one repository; naming it turns the worktree on. */
  worktree_repository?: string | null;
  graph_isolation?: true;
  invocation_ceiling: number;
  starting_instruction?: string | null;
  /** The new branch's name; blank or omitted takes the date fallback. */
  branch_name?: string | null;
  /** The orchestrator's agent; omitted, the Settings orchestrator profile. */
  provider?: ProviderId;
  model?: string | null;
  reasoning?: string;
}

export interface AgentUsageRecord {
  usage_id: string;
  project_id: string;
  operation_id: string;
  task_kind: AgentTaskKind;
  provider: string;
  model?: string | null;
  provider_profile: string;
  provider_event_type: string;
  dedupe_key: string;
  counted: boolean;
  count_reason: "counted" | "duplicate" | "invalid";
  created_at: string;
  processed_input_tokens: number;
  generated_tokens: number;
  cached_input_tokens: number;
  cache_creation_input_tokens: number;
  cache_write_input_tokens: number;
  reasoning_output_tokens: number;
  reported_input_tokens?: number | null;
  reported_output_tokens?: number | null;
  reported_total_tokens?: number | null;
  provider_fields: Record<string, unknown>;
}

export interface AgentUsageCell {
  task_kind: AgentTaskKind;
  provider: string;
  processed_input_tokens: number;
  generated_tokens: number;
  cached_input_tokens: number;
  counted_records: number;
}

export interface AgentUsageMetric {
  total_tokens: number;
  cached_tokens: number;
  cache_share: number;
  block_percent: number;
  block_tokens: number;
  cells: AgentUsageCell[];
}

export interface AgentUsageSnapshot {
  project_id: string;
  input_processed: AgentUsageMetric;
  generated: AgentUsageMetric;
  counted_records: number;
  excluded_records: number;
  records: AgentUsageRecord[];
}

export type StartAgentTask = (
  kind: StartableAgentTaskKind,
  request: AgentTaskRequest,
) => Promise<AgentTask>;

export interface ChatOrigin {
  fast?: boolean;
  source_chat_id: string;
  source_operation_id: string;
  source_graph_target: GraphTargetRef;
  source_title: string;
  provider: string;
  model: string | null;
  reasoning: string | null;
  run_on: string;
  /** False once restore detached the fork: its next message starts a fresh session. */
  pending: boolean;
}

/** The provider, model, effort, and machine of a chat's newest turn, and when it started. */
export interface ChatAgentSetup {
  fast?: boolean;
  provider: string;
  model: string | null;
  reasoning: string | null;
  run_on: string | null;
  selected_at: string;
}

export interface ChatSummary {
  origin?: ChatOrigin | null;
  agent_setup?: ChatAgentSetup | null;
  conversation_kind: "chat" | "episode" | "auto_research_child" | "auto_research" | "consolidation";
  graph_title: string;
  orchestrator_episode_id: string | null;
  human_turn_refusal?: { code: string; detail: string } | null;
  chat_id: string;
  graph_target: GraphTargetRef;
  kind: "node_chat" | "project_chat";
  node_id: string | null;
  title: string;
  updated_at: string;
  message_count: number;
  last_message_preview: string;
  /** "paper" for a Coach chat, fixed by its first turn. */
  focus?: "paper" | null;
  /** The server's one state; null for an Auto-research orchestrator. */
  chat_state?: ChatState | null;
}

/** Needs you only for a member action, Working while a turn runs, Waiting on a live watcher. */
export type ChatState = "needs_you" | "working" | "waiting" | "done";

/** Per-project display choices: archived chats and human-given names. */
export interface ChatDisplay {
  archived: string[];
  titles: Record<string, string>;
  /** Newest pin first. */
  pinned: string[];
}

/** The viewer's read markers; a chat without one is read through `baseline`. */
export interface ChatReads {
  baseline: string;
  reads: Record<string, string>;
  /** Each unarchived chat's newest finished turn, however old. */
  latest_finished: Record<string, string>;
  /** Archived chats never count as unread, even from a loaded turn. */
  archived: string[];
}

export interface ChatSummaryPage {
  items: ChatSummary[];
  total: number;
  offset: number;
  limit: number;
}

export interface SteerReceipt {
  attempt: number;
  turn_id: string;
  status: SteerReceiptStatus;
  label: string;
  reason: string | null;
}

export interface SteerRequest {
  message_id: string;
  attempt: number;
  expected_turn_id: string;
  message: string;
  /** Shared comment threads the steer carries. */
  comment_thread_ids?: string[];
}

/** What one numbered artifact comment was drawn on, in the order the message numbers them. */
export interface ChatArtifactQuote {
  kind: "whole" | "text" | "box" | "element" | "pdf";
  /** The selected text or the boxed elements' names; empty for an area of an image. */
  quote: string;
  comment: string;
}

/** A comment send as the member wrote it: their message and each thread's quote and words. */
export interface ChatSentComments {
  message: string;
  quotes: readonly Pick<ChatArtifactQuote, "quote" | "comment">[];
}

export interface ChatArtifactComments {
  artifact_id: string;
  /** Null once the artifact is gone. */
  name: string | null;
  quotes: ChatArtifactQuote[];
}

export interface ChatMessage {
  fast?: boolean;
  /** The question this member delivery answers; approval cards show its outcome in place. */
  question_id?: string | null;
  turn_outcome: TurnOutcome | null;
  browser_status?: BrowserTurnStatus | null;
  /** The turn's live agent status, joined by the chat route; display only. */
  agent_status?: AgentStatus | null;
  /** The artifact comments a human turn carries, joined by the chat route; display only. */
  artifact_comments?: ChatArtifactComments | null;
  /** What the member wrote with a comment send; the text holds what the agent got. */
  sent_comments?: ChatSentComments | null;
  message_id: string;
  steering?: SteerReceipt | null;
  queued?: boolean;
  queued_turn?: { queue_id: string; turn_id: string } | null;
  operation_id?: string | null;
  role: "user" | "assistant";
  text: string;
  timestamp: string;
  /** When the message happened, joined by the transcript readers; display only. */
  shown_at?: string | null;
  native_session_id: string | null;
  provider: string | null;
  model: string | null;
  reasoning: string | null;
  execution_machine: string | null;
  applied_revision: number | null;
  mode: ConversationMode | null;
  graph_update: GraphUpdateResult | null;
  trigger: ChatTrigger;
  attachments: ChatAttachmentDescriptor[];
  /** Where a member message came from; absent means the composer. */
  source?: ChatMessageSource | null;
  /** The member who sent mail, when `source` is `mail`. */
  sender_name?: string | null;
  /** The started episode's pause, ending, or failed turn, when `source` is `episode`. */
  episode?: ChatEpisodeNotice | null;
  /** The mailbox that woke this turn; RCP wrote the text, not a member. */
  mailbox_wake?: MailboxWake | null;
}

export type MailboxWake = "episode_mail" | "bulletin_mention";

export type ChatMessageSource = "voice" | "handoff" | "slack" | "mail" | "episode";

export interface ChatEpisodeNotice {
  episode_id: string;
  title: string;
  link: string;
  kind: "pause" | "ending" | "failure";
  ending: EpisodeEnding | null;
}

export interface ChatAttachmentDescriptor {
  attachment_id: string;
  name: string;
  media_type: string;
  size: number;
  expires_at: string;
  /** Set when RCP copied this file from a project reference rather than an upload. */
  reference?: ProjectReferenceSource | null;
}

/** A human's pointer to project data; the server copies it into the turn. */
export type ProjectReferenceSelector =
  | { kind: "artifact"; artifact_id: string }
  | { kind: "node"; node_id: string; branch_id: string | null }
  | { kind: "paper"; file_id?: string | null };

/** What a retained reference copy was taken from, frozen at admission. */
export interface ProjectReferenceSource {
  kind: ProjectReferenceSelector["kind"];
  source_id: string;
  path?: string | null;
  version: string | null;
  graph_head: GraphHeadRef | null;
}

export interface ChatTranscript extends ChatSummary {
  messages: ChatMessage[];
  /** A windowed read left earlier messages unread. */
  older?: boolean;
}

export interface AgentTaskEvent {
  event_id: number;
  operation_id: string;
  created_at: string;
  level: "info" | "warning" | "error";
  message: string;
  event_kind: "message" | "command";
  command_id: string | null;
  episode_id: string | null;
  command_verb: string | null;
  command_phase: "start" | "exit" | null;
  idempotency_key: string | null;
  payload: Record<string, unknown> | null;
}

export interface ProviderReadiness {
  provider: ProviderId;
  label: string;
  installed: boolean;
  authenticated: boolean;
  binary_path: string | null;
  path_state: "resolved" | "missing" | "denied" | "unconfigured" | "unreachable";
  version?: string | null;
  reason?: string | null;
  /** Why the backend's last automatic update of this CLI failed; the old version stays in use. */
  update_warning?: string | null;
  updated_from?: string | null;
  /** An in-app update of this CLI is running; absent from older servers. */
  updating?: boolean;
  /** A newer published version a machine card offers to install; absent elsewhere. */
  update_available?: string | null;
  /** Whether Work-like launches can run here. Null means it was not checked. */
  work_like_available?: boolean | null;
  work_like_reason?: string | null;
  models: ModelChoice[];
  runtimes: ProviderRuntimeChoice[];
  /** The runtime an omitted manifest value resolves to. Never derive this. */
  default_runtime: string;
}

export interface PaperFile {
  file_id: string;
  path: string;
  kind: "text" | "binary" | "unsupported";
  format: string;
  size: number;
  sha256: string;
}

export interface PaperTree {
  max_doc_bytes: number;
  revision: number;
  files: PaperFile[];
}

export interface GraphChangeSource {
  revision: number;
  producer: "human" | "agent" | "system";
  summary: string;
  task_id: string | null;
  episode_id: string | null;
}

export interface GraphBranchChanges {
  branch_id: string;
  base_head: GraphHeadRef;
  head: GraphHeadRef;
  nodes: Array<{
    node_id: string;
    change: "created" | "updated" | "removed";
    before: GraphNode | null;
    after: GraphNode | null;
    history: GraphChangeSource[];
  }>;
  edges: Array<{
    edge_id: string;
    change: "created" | "updated" | "removed";
    before: Edge | null;
    after: Edge | null;
    history: GraphChangeSource[];
  }>;
  changed_node_ids: string[];
  context_node_ids: string[];
}

export interface ProjectSnapshot {
  id: string;
  graph_target: GraphTargetRef;
  graph_head: GraphHeadRef;
  graph_changes: GraphBranchChanges | null;
  home_space_id: string | null;
  name: string;
  revision: number;
  snapshot_freshness: "fresh" | "reconciling" | "stale";
  last_remote_sync_at: string | null;
  /** Digests of settings and Experiment lifecycle; a change means a teammate acted. */
  settings_signal?: string;
  experiment_signal?: string;
  state_repository: string;
  canonical_state: {
    remote: boolean;
    reachable: boolean;
    location: string;
    last_synced_at?: string | null;
    error?: string | null;
  };
  run_on: string;
  project_truth_scope: string[];
  default_run_truth_scope: string[];
  default_auto_research_invocation_ceiling: number;
  repositories: Repository[];
  machines: Machine[];
  primary_question?: GraphNode | null;
  last_refresh_at?: string | null;
  experiment_control: Record<string, ExperimentControlState>;
  attention: GraphAttentionProjection;
  counts: ProjectCounts;
  graph_mutation: GraphMutationAvailability;
  graph: GraphState;
  paper_coach: {
    default_provider: ProviderId;
    default_model: string;
    default_reasoning: string;
  };
  agent_profiles: Record<AgentExecutionProfile, AgentProfile>;
  skill_catalog: SkillCatalogEntry[];
  skill_defaults: SkillDefaults;
  provider_skill_inventories: Record<
    string,
    Partial<Record<ProviderId, ProviderSkillInventory | null>>
  >;
  provider_logins?: ProjectLoginNotice[];
  provider_readiness: Record<string, Record<ProviderId, ProviderReadiness>>;
  providers: Record<ProviderId, ProviderReadiness>;
  cache_metrics: ProjectCacheMetrics;
  validation_messages: ValidationMessage[];
}

export interface CacheMetric {
  bytes: number;
  count: number;
  limits: {
    max_bytes: number;
    max_count: number;
    ttl_seconds: number;
  };
  oldest_accessed_at?: string | null;
  reclaimable_bytes: number;
  reclaimable_count: number;
}

export interface ProjectCacheMetrics {
  remote_sources: CacheMetric;
  session_slices: CacheMetric;
}

/** Clearing rebuilds the project page instead of deleting it; it doubles as the offline copy. */
export interface ProjectCacheClearResult extends ProjectCacheMetrics {
  project_page_rebuilt: boolean;
}

export interface AllProjectCacheClearResult extends ProjectCacheMetrics {
  project_pages_not_rebuilt: string[];
}

export interface ProjectCard {
  id: string;
  home_space_id: string | null;
  name: string;
  locator: string;
  state_machine_id: string;
  state_path: string;
  remote: boolean;
  last_opened_at?: string | null;
  revision?: number | null;
  primary_question?: string | null;
  attention_count: number;
  /** Rendered "Since you last looked" lines for the viewer; 0 without a mark. */
  digest_count: number;
  last_refresh_at?: string | null;
  reachable?: boolean | null;
  error?: string | null;
  can_delete: boolean;
  delete_unavailable_reason: string | null;
  delete_confirmation: string;
  /** The project group holding this project, or null when ungrouped. */
  group_id: string | null;
}

/** A space-local container of related projects (`GET /api/project-groups`). */
export interface ProjectGroup {
  id: string;
  name: string;
  created_at: string;
}

/** What confirming Delete will stop, rendered verbatim by the confirm dialog. */
export interface ProjectDeletionPreview {
  stops: { summary: string; items: string[] }[];
  blocked_reason: string | null;
  /** Sent back with Delete, which refuses if the work to stop has changed. */
  stop_token: string;
}

export interface ProjectDeletionResult {
  project_id: string;
  /** In-flight work Delete tried to stop and could not confirm stopped. */
  unstopped: string[];
}

export interface ProjectMember {
  user_id: string;
  display_name: string | null;
  seated_at: string;
}

export interface ProjectInvitation {
  invitation_id: string;
  project_id: string;
  project_name: string;
  space_name: string | null;
  invited_by: string;
  invited_by_name: string | null;
  created_at: string;
}

export interface SetupRepository {
  alias: string;
  location: "local" | "ssh";
  path: string;
  host: string;
}

export interface SetupExecution {
  location: "local" | "ssh";
  host: string;
}

export type HiddenReadReason =
  | "wrapper_unavailable"
  | "userns_blocked"
  | "provider_native_tools_uncovered"
  | "browser_unwrapped_macos"
  | "deploy_key_agent_unconfirmed"
  | "ssh_key_agent_unconfirmed"
  | "credential_compatibility_exception"
  | "hidden_folder_conflict";

export interface HiddenReadStatus {
  readonly status: "enforced" | "unhidden";
  readonly reasons: readonly HiddenReadReason[];
}

/** One program a machine lacks; optional ones carry their feature and fallback. */
export interface MissingProgram {
  readonly name: string;
  readonly purpose: string;
  readonly required: boolean;
  readonly feature: string;
  readonly fallback: string;
}

/** A machine checked against the backend's dependency registry. */
export interface DependencyStatus {
  readonly outcome: "ready" | "missing" | "unsupported" | "not_checked";
  readonly platform: string | null;
  readonly distribution: string | null;
  readonly tested: boolean;
  readonly missing: readonly MissingProgram[];
  readonly install_command: string | null;
  readonly install_notes: readonly string[];
  readonly reason: string | null;
  readonly checked_at: string;
}

export interface HiddenReadKeyEvidence {
  readonly path: string;
  readonly kind: "deploy_key" | "ssh_identity";
  /** OpenSSH SHA256 fingerprint of the decoded public-key blob. */
  readonly public_key_fingerprint: string | null;
  /** Identity listing and bounded signing check both passed on the launch host. */
  readonly agent_confirmed: boolean;
  readonly visibility: "hidden" | "readable";
}

export interface HiddenReadScope {
  readonly schema_generation: 1;
  readonly machine_id: string;
  readonly os_account: string;
  /** Canonical execution-account home; locates the staged tool wrapper. */
  readonly account_home: string | null;
  readonly hidden_directories: readonly string[];
  readonly hidden_files: readonly string[];
  readonly hidden_globs: readonly string[];
  readonly env_deny_list: readonly string[];
  readonly enforcement: HiddenReadStatus;
  readonly key_evidence: readonly HiddenReadKeyEvidence[];
  readonly fingerprint: string;
}

/** Computed Settings output; not a writable machine setting. */
export interface MachineHiddenReadProjection {
  readonly default_paths: readonly string[];
  readonly user_folders: readonly string[];
  readonly readiness: HiddenReadStatus | null;
}

/** One execution account in the space, shared by every project that uses it. */
export interface SpaceMachine {
  machine_id: string;
  name: string;
  /** Empty for the machine RCP itself runs on. */
  host: string;
  os_account: string;
  writable_paths: string[];
  hidden_folders: string[];
  /** Provider id to its auto-compact setting on this machine; absent keeps the CLI's default. */
  provider_autocompact: Record<string, string>;
  /** Provider id to shell timeout in minutes; absent keeps the provider default. */
  provider_shell_timeout: Record<string, string>;
  /** The providers whose auto-compact setting this card offers. */
  autocompact_providers: AutocompactProvider[];
  shell_timeout_providers: ShellTimeoutProvider[];
  hidden_read: MachineHiddenReadProjection;
  projects: SpaceMachineProject[];
  /** Null when the server could not tell. */
  in_use: boolean | null;
  deletable: boolean;
  /** Null until the background probe detects it. */
  job_manager: "slurm" | "none" | null;
  /** Empty uses the default. */
  jobs_root: string;
  /** Non-secret guidance every agent receives about this machine. */
  access_hint: string;
  /** The recorded executable per provider. */
  provider_paths: Partial<Record<ProviderId, string>>;
  /** The provider rows this card renders, in order, with each one's declared models. */
  providers: { provider: ProviderId; label: string; models: ModelChoice[] }[];
  /** Cached readiness only; a provider may be missing. */
  provider_readiness: Partial<Record<ProviderId, ProviderReadiness>>;
  compute_probes: { scheduler: ComputeBackendProbe | null; helper: ComputeBackendProbe | null };
  /** Some project's agents run here, so this is where its helper jobs launch. */
  agents_run_here: boolean;
  /** One reach row per machine that reaches this one. */
  reach: { from: string; probe: ComputeConnectionProbe | null }[];
}

export interface AutocompactProvider {
  provider: string;
  label: string;
  /** What the field accepts, as shown beside it. */
  hint: string;
}

export interface ShellTimeoutProvider {
  provider: string;
  label: string;
  default_minutes: number;
}

export interface SpaceMachineProject {
  project_id: string;
  project_name: string;
}

export interface AddProjectMachineRequest {
  machine_id: string;
}

export interface SpaceMachineCreateRequest {
  name: string;
  host: string;
  os_account: string;
}

/** Why a team server's SSH login to a machine failed (the create and edit routes' 422 code). */
export type MachineLoginFailureCode =
  "authentication_failed" | "host_key_unknown" | "host_key_changed" | "unreachable";

export interface SpaceMachineUpdateRequest {
  name?: string;
  host?: string;
  os_account?: string;
  writable_paths?: string[];
  hidden_folders?: string[];
  provider_autocompact?: Record<string, string>;
  provider_shell_timeout?: Record<string, string>;
  job_manager?: "slurm" | "none";
  jobs_root?: string;
  access_hint?: string;
  /** An empty path removes that provider's path. */
  provider_paths?: Partial<Record<ProviderId, string>>;
}

export interface MachineDirectoryRequest {
  /** Null opens the account's home folder. */
  path: string | null;
  filter?: string;
  offset?: number;
}

export interface MachineDirectoryEntry {
  name: string;
  path: string;
  /** RCP's own data: it stays read-only and cannot be granted. */
  protected: boolean;
}

export interface MachineDirectoryListing {
  path: string;
  parent: string | null;
  entries: MachineDirectoryEntry[];
  total: number;
  next_offset: number | null;
}

export interface SetupAgentProfile {
  fast?: boolean;
  provider: ProviderId;
  runtime: string;
  model: string;
  reasoning: string;
  location: "local" | "ssh";
  host: string;
}

export type SetupAgents = Record<AgentExecutionProfile, SetupAgentProfile>;

export type ExistingResearchAction =
  "open_existing" | "open_degraded_read_only" | "archive_and_create";

export interface ProjectSetupRequest {
  name: string;
  repositories: SetupRepository[];
  state_repository: string;
  default_auto_research_invocation_ceiling: number;
  execution: SetupExecution;
  agents: SetupAgents;
  confirmed: boolean;
  existing_research_action?: ExistingResearchAction | null;
  existing_research_token?: string | null;
}

export interface ProjectSettingsRequest {
  default_auto_research_invocation_ceiling: number;
  agent_profiles: Record<AgentExecutionProfile, AgentProfileSettings>;
  skill_defaults: SkillDefaults;
}

export interface SetupCheck {
  label: string;
  status: "pass" | "warn" | "fail";
  detail: string;
}

export interface ExistingResearchPreview {
  project_name: string;
  canonical_location: string;
  retained_revision_count: number;
  replay_status: "complete" | "degraded";
  coherent_revision: number;
  archive_token: string;
  replay_failure?: {
    revision: number | null;
    code: string;
    message: string;
  } | null;
}

export type SetupAvailableAction = "create" | ExistingResearchAction;

export interface SetupPreview {
  checks: SetupCheck[];
  can_create: boolean;
  action: "create" | "connect";
  canonical_location: string;
  existing_project_name?: string | null;
  existing_research?: ExistingResearchPreview | null;
  available_actions: SetupAvailableAction[];
  manifest_preview: string;
  remote_write: boolean;
  providers: Record<ProviderId, ProviderReadiness>;
  agent_readiness: Record<AgentExecutionProfile, ProviderReadiness>;
}

export interface ProjectArtifact {
  id: string;
  name: string;
  kind: "artifact" | "report";
  created_at: string;
  path: string | null;
  operation_id: string | null;
  artifact_id: string | null;
  episode_id: string | null;
  episode_mode: EpisodeMode | null;
  source_chat_href: string | null;
  source_node_id: string | null;
  authorized_by: AuthorizedHuman | null;
  viewer_url: string | null;
  view: ArtifactView;
  available: boolean;
  can_download: boolean;
  download_url: string | null;
  /** The saved file name with its extension; `name` may be a title without one. */
  download_name?: string | null;
  can_open: boolean;
  unavailable_reason: string | null;
  /** The owning branch, resolved by the server; null is main. */
  graph_branch_id: string | null;
  graph_branch_name: string;
  graph_branch_archived: boolean;
  can_delete: boolean;
}

/**
 * A project notice row. `login_id` is null when the viewer's setting needs their
 * own sign-in and they have none yet.
 */
export type ProjectLoginNotice = Omit<ProviderLoginState, "login_id"> & { login_id: string | null };

/**
 * One login: a provider sign-in on one machine, keyed `(provider, machine_id, login_id)`.
 * `login_id` "" is the machine sign-in. `detail` and `source` are null on another
 * member's own login.
 */
export interface ProviderLoginState {
  provider: string;
  label?: string;
  machine_id: string;
  login_id: string;
  kind: "shared" | "own";
  /** Set on own logins. */
  owner_user_id: string | null;
  owner_display_name: string | null;
  /** Null for the machine sign-in. */
  added_by_display_name: string | null;
  added_at: string | null;
  /** The member who last finished a sign-in here; null after sign-out or when signed in outside RCP. */
  signed_in_by_display_name: string | null;
  /** Set only while the usage-limit mark is active. */
  limited_at: string | null;
  /** Set while the login is being removed. */
  draining_since: string | null;
  /** Work still bound to a draining login; 0 otherwise. */
  bound_running: number;
  state: "signed_in" | "signed_out";
  generation: number;
  detail: string | null;
  source: string | null;
  changed_at: string;
  changed_by: string | null;
}

/** The order a member's work tries their own and shared sign-ins. */
export type ProviderLoginSettingValue = "own_then_shared" | "shared_then_own";

/** The caller's effective setting for one `(provider, machine_id)`. */
export interface ProviderLoginSetting {
  provider: string;
  machine_id: string;
  setting: ProviderLoginSettingValue;
  changed_at: string | null;
  /** False for the built-in default. */
  stored: boolean;
}

export interface ProviderLoginSettings {
  settings: ProviderLoginSetting[];
  /** Other current members of the space. */
  other_member_count: number;
}

/** What the UI may know about a stored credential: never the token. */
export interface ProviderCredentialSummary {
  pasted_at: string;
  pasted_by: string;
  verified_at: string | null;
  estimated_expiry_at: string | null;
}

/** One device-code sign-in as it runs. */
export interface ProviderSignInStatus {
  attempt_id: string;
  /** The login this attempt signs in. */
  login_id: string;
  provider: string;
  machine_id: string;
  state: "pending" | "succeeded" | "failed";
  /** Present only for the member who started the attempt. */
  user_code: string | null;
  verification_url: string | null;
  awaiting_code: boolean;
  detail: string | null;
  started_at: string;
  started_by: string;
  started_by_display_name: string | null;
  finished_at: string | null;
  resumed: ProviderResumeSummary | null;
}

/** One login every project on this server may launch on, as Settings lists it. */
export interface ProviderLoginAccount extends ProviderLoginState {
  label: string;
  /** Some visible project's agents launch on, or have work parked on, this account. */
  agent_used: boolean;
  sign_in_methods: string[];
  /** False when the CLI's own login applies; RCP only says how to run it. */
  managed: boolean;
  login_command: string;
  token_instructions: string | null;
  machines: string[];
  token: ProviderCredentialSummary | null;
  sign_in: ProviderSignInStatus | null;
  /** When the active usage limit ends; absent from older servers. */
  limit_resets_at?: string | null;
  limit_reset_estimated?: boolean;
}

/** Coarse count of episode, queued-task, and watcher inputs checked after sign-in. */
export interface ProviderResumeSummary {
  checked: number;
}

export type ServiceConnectionKind = "openai_compatible" | "gemini";
export type ServiceConnectionPreset = "openai" | "groq" | "custom";
export type ServiceConnectionPurpose = "transcription" | "voice";

/** One member's own transcription service connection; the key never leaves the backend. */
export interface ServiceConnection {
  id: string;
  kind: ServiceConnectionKind;
  preset: ServiceConnectionPreset | null;
  label: string;
  base_url: string | null;
  model: string;
  /** Full MIME strings with codecs that passed the connect check. */
  formats: string[];
  verified_at: string | null;
  /** At most one connection, an OpenAI preset one, has `voice`. */
  purposes: ServiceConnectionPurpose[];
}

/** The acting member's dictation choice, `"system"` (macOS) or a connection id. */
export interface ServiceConnections {
  dictation: string;
  connections: ServiceConnection[];
}

export interface ServiceConnectionCreateRequest {
  kind: ServiceConnectionKind;
  preset: ServiceConnectionPreset | null;
  /** Accepted only for the custom preset; the backend owns preset URLs. */
  base_url: string | null;
  model: string;
  key: string;
  purposes: ServiceConnectionPurpose[];
  /** The voice agent's models; sent only for an OpenAI key. */
  delegation_model?: string;
  live_model?: string;
}

/** A saved connection's uses and models; RCP rechecks only what changed. */
export interface ServiceConnectionUpdate {
  /** Omitted keeps the stored uses. */
  purposes?: ServiceConnectionPurpose[];
  model?: string;
  delegation_model?: string;
  live_model?: string;
}

/** Where a service lives and its key, before anything is saved. */
export type ServiceAddress = Pick<
  ServiceConnectionCreateRequest,
  "kind" | "preset" | "base_url" | "key"
>;

/** The provider's current model ids, picked by name for each use. */
export interface ServiceModels {
  transcription: string[];
  delegation: string[];
  live: string[];
}

export interface TranscriptionResult {
  text: string;
}

/** The acting member's voice settings; a restore falls back to the defaults. */
export interface VoiceSettings {
  delegation_model: string;
  confirm: "tap" | "none";
  /** The live voice model the member talks to. */
  live_model: string;
  /** Minutes of silence after which an open session ends. */
  idle_minutes: number;
}

/** The page enforces these; the backend owns their values. */
export interface VoiceLimits {
  idle_seconds: number;
  hard_cap_seconds: number;
  confirm_timeout_seconds: number;
  commentary_max_chars: number;
}

export interface VoiceSessionResponse {
  sdp_answer: string;
  limits: VoiceLimits;
  /** True when the thread's tail was cut to fit the session's input bounds. */
  input_truncated: boolean;
}

export interface TerminalWorkTurn {
  operation_id: string;
  title: string;
}

export interface TerminalRepository {
  probe_state:
    | "pending"
    | "reachable"
    | "incapable"
    | "unreachable"
    | "authentication_failed"
    | "host_key_failed"
    | null;
  os_name: string | null;
  repository_id: string;
  machine_id: string;
  backend_id: string | null;
  backend_name: string | null;
  containment: "mirrored" | "cooperative" | null;
  reason: string;
  path: string;
  eligible: boolean;
  unavailable_reason: string | null;
  running_work: TerminalWorkTurn[];
}

export interface TerminalSession {
  session_id: string;
  containment: "mirrored" | "cooperative";
  protection_notice: string | null;
  repository_id: string;
  /** The chat whose worktree the shell is on; null is the shared checkout. */
  worktree_chat: string | null;
  path: string;
  state: "live" | "idle";
  running_work: TerminalWorkTurn[];
}

export interface UpdateNotice {
  space: "team" | "personal";
  status: "update_available" | "current" | "pinned" | "unchecked" | "failed" | "off" | "unknown";
  current_version: string | null;
  latest_version: string | null;
  checked_at: string | null;
  last_success_at: string | null;
  failure_reason: string | null;
  companion_ready: boolean;
  download_url: string | null;
  source_checkout: boolean;
  source_at_release: boolean;
  update_command: string | null;
}

export type MachinePowerInstallProblem =
  "not_installed" | "partial" | "other_account" | "foreign_file";
export type MachinePowerDemandReason = "episode" | "task" | "runtime" | "retry";
export type MachinePowerLatch = "thermal" | "cleanup_failure";
export type MachinePowerReleaseCause =
  | "demand_gone"
  | "battery_floor"
  | "thermal"
  | "reading_failed"
  | "watchdog_lost"
  | "heartbeat_stale"
  | "disabled"
  | "shutdown";
export type MachinePowerCleanupKind = "clear_failed" | "sleep_failed";

export interface MachinePowerStatus {
  supported: boolean;
  installed: boolean;
  install_problem: MachinePowerInstallProblem | null;
  idle_hold: { enabled: boolean; active: boolean };
  lid_mode: { enabled: boolean; active: boolean };
  demand: boolean;
  demand_reasons: MachinePowerDemandReason[];
  latched: MachinePowerLatch | null;
  last_release: { cause: MachinePowerReleaseCause; at: string } | null;
  cleanup_failure: { kind: MachinePowerCleanupKind; command: string } | null;
  external_owner: boolean;
}

export interface AgentQuestion {
  agent_waiting: boolean;
  /** "turns": answering continues the ended episode; "ending": it is still settling. */
  answer_continues: "turns" | "ending" | null;
  capability: string;
  question_id: string;
  owner_kind: "chat" | "episode";
  owner_id: string;
  operation_id: string;
  question: string;
  /** Background shown folded under the question: the parent's when it gave any, else the asker's. */
  details: string | null;
  /** The child's own question, set only when the parent reworded it. */
  asked_question: string | null;
  /** The asker's details, set only when the parent's replaced them. */
  asked_details: string | null;
  held_by: "human" | "parent";
  held_at: string | null;
  /** `rcp`: the time bound handed it over without the agent's review. */
  handed_by: "parent" | "rcp" | null;
  answered_by: "human" | "parent" | null;
  can_send_back: boolean;
  choices: string[];
  multiple: boolean;
  state: "pending" | "parked" | "answered" | "dismissed";
  answer: string | null;
  chosen_choices: string[];
  resolved_by: AuthorizedHuman | null;
  resolved_at: string | null;
  withdrawn_readonly: boolean;
  /** The child question this relays; answering that one withdraws this copy. */
  can_answer: boolean;
  created_at: string;
  /** Set on an approval card's question; its outcome is the answer. */
  card?: ApprovalCard | null;
}

export interface AnswerQuestionRequest {
  answer: string;
  choices: string[];
  invocation_ceiling?: number;
  request_id?: string;
}

export interface ConsolidationSchedule {
  authorization_id: string;
  local_time: string;
  timezone: string;
  authorized_by: { user_id: string; display_name: string | null };
  authorized_at: string;
  expires_at: string;
  expired: boolean;
  next_due_at: string;
  last_run_at: string | null;
  last_outcome: "succeeded" | "failed" | "skipped" | null;
}

export interface ConsolidationInboxItem {
  run_id: string;
  graph_target: GraphTargetRef;
  graph_branch_name: string;
  kind: "report" | "failure";
  occurrence_date: string;
  created_at: string;
  operation_id: string | null;
  chat_id: string | null;
  report: { artifact_id: string; title: string } | null;
  applied_revisions: Array<{ revision: number; summary: string }>;
  revisions_verified: boolean;
  proposals_created: number;
  error: { code: string; message: string } | null;
  state: "open" | "kept" | "dismissed";
}

export interface ConsolidationNight {
  occurrence_date: string;
  outcome: "succeeded" | "failed" | "skipped" | "running";
}

export type EvidenceFlagKind =
  "overclaim" | "underclaim" | "no_source" | "unverified" | "consolidation_added";

export interface EvidenceFlag {
  flag_id: string;
  target: string;
  run_id: string | null;
  occurrence_date: string | null;
  evidence_id: string;
  evidence_revision: number;
  kind: EvidenceFlagKind;
  finding: string;
  source: string | null;
  state: "open" | "addressing" | "dismissed";
  chat_id: string | null;
  created_at: string;
}

export interface ConsolidationView {
  evidence_flags: EvidenceFlag[];
  can_write: boolean;
  schedule: ConsolidationSchedule | null;
  inbox: ConsolidationInboxItem[];
  /** The newest occurrences, oldest first. */
  recent_nights: ConsolidationNight[];
}

export interface ProjectDigestMark {
  seq: number;
  marked_at: string;
}

export interface ProjectDigestNeedsYou {
  /** `auto_research` is one whole run, named by its branch; its children are never listed. */
  kind: "proposal" | "decision" | "question" | "episode" | "auto_research";
  item_id: string;
  title: string;
  target: string;
  deep_link: string | null;
  created_at: string;
}

export interface ProjectDigestChange {
  source_key: string;
  source_kind:
    | "consolidation"
    | "episode"
    | "member"
    | "ingestion"
    | "chat"
    | "agent"
    | "system"
    | "unattributed";
  label: string;
  edits: number;
  node_ids: string[];
  deep_link: string | null;
}

export interface ProjectDigestReport {
  kind: "consolidation_report" | "episode_report";
  item_id: string;
  title: string;
  report_artifact_id: string | null;
  deep_link: string | null;
  created_at: string;
}

/** `GET /api/projects/{id}/digest[?branch_id=]`: the open target's events after the viewer's mark, up to `cursor`. */
export interface ProjectDigest {
  cursor: number;
  mark: ProjectDigestMark | null;
  /** `main` or `branch:{id}`. */
  target: string;
  needs_you: ProjectDigestNeedsYou[];
  changed: ProjectDigestChange[];
  reports: ProjectDigestReport[];
  changed_node_ids: string[];
  count: number;
}

export interface ChatBrowserPreference {
  browser_requested: boolean;
}

export interface BrowserTurnStatus {
  status: "not_requested" | "granted" | "unavailable" | "lost";
  reason_code: string | null;
  detail: string | null;
}

export interface MachineBrowserReadiness {
  status: string;
  detail: string | null;
  apt_command: string | null;
  admin_command: string | null;
}

/** "Member, via Pip": the member's own agent thread that acted for them. */
export interface ViaAgent {
  thread_id: string;
  name: string;
}

export type AgentThreadKind = "space" | "project";

export type AgentThreadLiveState =
  "idle" | "queued" | "running" | "paused" | "needs_you" | "failed" | "closed";

/** One of the member's private agent threads; the Space thread lists first. */
export interface AgentThread {
  archived: boolean;
  thread_id: string;
  kind: AgentThreadKind;
  /** The place's fixed original thread; every other thread of the place is a branch. */
  is_default: boolean;
  project_id: string | null;
  project_name: string | null;
  agent_name: string;
  unread: boolean;
  /** The newest turn's finish; marking read through it clears `unread`. */
  last_finished_at: string | null;
  last_activity_at: string | null;
  live_state: AgentThreadLiveState;
  chat_state: ChatState;
  /** The thread's newest visible task, running or settled. */
  latest_operation_id: string | null;
  browser_requested: boolean;
  /** The member's agent pick, which every turn of the thread runs; null until one is made. */
  agent: (Omit<AgentRunConfig, "fast"> & { fast?: boolean }) | null;
  /** What this kind's agent can do, one line per capability of its granted verbs. */
  capabilities: string[];
}

export interface AgentThreadList {
  threads: AgentThread[];
}

/** A turn sent to a thread; the timezone is the browser's IANA name. */
export interface AgentThreadTurnRequest {
  fast?: boolean;
  references?: ProjectReferenceSelector[];
  attachment_set_id?: string;
  attachment_client_id?: string;
  /** Shared comment threads the turn carries. */
  comment_thread_ids?: string[];
  /** A project thread only: the turn's worktree and its one repository. */
  worktree?: boolean;
  run_truth_scope?: string[];
  worktree_integration?: WorktreeIntegrationOption["id"];
  compact_first?: boolean;
  message: string;
  provider?: ProviderId;
  model?: string;
  reasoning?: string;
  timezone: string;
  invoked_workflow_ids?: string[];
  invoked_skill_ids?: string[];
  /** A project thread only; a Space offers no provider-native skills. */
  invoked_provider_skill_names?: string[];
}

export interface QueuedSend {
  operation_id: string | null;
  queue_id: string;
  turn_id?: string;
}

export type SentMessageWait = "files" | "skills" | "agent" | "earlier";

/** One waiting item of a project thread, in the order it became ready. */
export type AgentThreadQueueItem =
  | {
      kind: "handoff";
      handoff_id: string;
      message: string;
      source_agent_name: string;
      ready_at: string;
    }
  | {
      kind: "message";
      queue_id: string;
      /** The task it starts as. */
      turn_id?: string;
      message: string;
      created_at: string;
      /** Sent rather than queued: it joins the running turn once that turn takes it. */
      sent?: boolean;
      /** The key it was sent under. */
      request_id?: string;
      /** Why a sent message waits out the running turn. */
      waits_for?: SentMessageWait | null;
      /** Set once the queued turn can never start; Dismiss deletes it. */
      refusal_reason: string | null;
      attachment_count?: number;
      /** The comment threads the message carries; Edit docks them at the composer again. */
      comment_thread_ids?: string[];
    }
  | {
      kind: "mail";
      message_id: string;
      sender_name: string;
      message: string;
      created_at: string;
      refusal_reason: "resume_to_deliver" | "add_turns_to_deliver" | null;
    };

/** `GET /api/agent-threads/{thread_id}/queue`. */
export interface AgentThreadQueue {
  items: AgentThreadQueueItem[];
}

export type AgentScheduleState = "active" | "paused" | "cancelled" | "disabled" | "done";

export interface AgentSchedule {
  schedule_id: string;
  /** Exactly one of `cron`, `every_minutes` and `at_local` is set. */
  cron?: string | null;
  every_minutes?: number | null;
  /** `YYYY-MM-DDTHH:MM` in `timezone`. */
  at_local?: string | null;
  /** A repeat's local start and last fire time; null is unbounded. */
  start_local?: string | null;
  until_local?: string | null;
  /** Fires left before a `--count` repeat is done; null is unbounded. */
  fires_left?: number | null;
  timezone: string;
  note: string;
  state: AgentScheduleState;
  disabled_reason?: "restore" | "access_lost" | "unschedulable" | null;
  next_fire_at?: string | null;
  last_fired_at?: string | null;
  /** First due fire still waiting for its wake. */
  pending_since?: string | null;
  /** Why the waiting wake has not started yet; it retries each minute. */
  deferred_reason?: string | null;
}

export interface AgentScheduleList {
  schedules: AgentSchedule[];
}

export interface AgentThreadVoiceEntry {
  entry_id: string;
  speaker: "member" | "agent";
  text: string;
  at: string;
}

export interface AgentThreadMemory {
  shared_index?: string | null;
  truncated: boolean;
}

/** A protected act the agent asks the member to approve, by `kind`. */
export type ApprovalCardAction =
  | {
      kind: "proposal";
      project_id: string;
      proposal_id: string;
      decision: "approved" | "rejected";
      reason?: string | null;
      /** The graph branch the Proposal is pending on; absent or null for main. */
      branch_id?: string | null;
    }
  | { kind: "truth_scope"; project_id: string; alias: string; writable: boolean }
  | {
      kind: "experiment_start";
      project_id: string;
      node_id: string;
      /** The graph branch the Experiment is on; absent or null for main. */
      branch_id?: string | null;
      goal: string;
      invocation_ceiling: number;
      provider?: ProviderId | null;
      model?: string | null;
      reasoning?: string | null;
      fast?: boolean;
      run_truth_scope?: string[] | null;
    }
  | {
      kind: "auto_research";
      project_id: string;
      invocation_ceiling: number;
      starting_instruction?: string | null;
      code_worktree?: boolean | null;
      worktree_repository?: string | null;
      branch_name?: string | null;
      provider?: ProviderId | null;
      model?: string | null;
      reasoning?: string | null;
      fast?: boolean;
    }
  | { kind: "merge_branch"; project_id: string; branch_id: string }
  | {
      kind: "merge_episode";
      project_id: string;
      episode_id: string;
      target_branch?: string | null;
      history_mode: "merge" | "squash";
      remove_worktree: boolean;
      delete_code_branch: boolean;
      archive_graph_branch: boolean;
      keep_branch_open: boolean;
      confirm_unfinished_jobs: boolean;
    };

export type ApprovalCardKind = ApprovalCardAction["kind"];

export interface ApprovalCard {
  kind: ApprovalCardKind;
  action: ApprovalCardAction;
  /** The live facts read when the card was made; shown under See details. */
  pinned: Record<string, unknown>;
  pinned_sha256: string;
  expires_at: string;
  /**
   * The server's card state, in this precedence: expired, then a Run in this chat's `running_here`
   * (its turn is queued or running) or `ran_here`, then running (claimed for Start, or
   * settled by it), then parked, then pending.
   */
  state: ApprovalCardState;
  /** The settled outcome, once a tap or expiry resolved the card. */
  result?: Pick<ApprovalCardResult, "outcome" | "reason" | "rejected"> | null;
  /** Plan cards only: the episode Start created; null until it starts. */
  started_episode_id?: string | null;
  /** Plan cards only: the newest episode of that run after its continuations. */
  current_episode_id?: string | null;
  /** When a member parked the plan; a parked card never expires. */
  shelved_at?: string | null;
  /** The last in-place revision, by the agent's later request or a member's Save or Park. */
  revised_at?: string | null;
  revised_by?: ApprovalCardReviser | null;
  /** The agent turn that last revised the plan; the card renders in that turn. */
  revised_operation_id?: string | null;
  /** The member turn a Run in this chat sent to this chat. */
  run_here_operation_id?: string | null;
}

export type ApprovalCardState =
  "pending" | "parked" | "running" | "expired" | "running_here" | "ran_here";

export interface ApprovalCardReviser {
  kind: "agent" | "member";
  /** The member's display name, or the chat's title for an agent when it has one. */
  name: string | null;
  user_id?: string;
}

export interface ExperimentStartOverrides {
  fast?: boolean;
  kind: "experiment_start";
  goal: string;
  invocation_ceiling: number;
  provider?: ProviderId | null;
  model?: string | null;
  reasoning?: string | null;
  /** The node `updated_rev` the card showed; a moved node answers `plan_changed`. */
  node_rev: number;
}

export interface AutoResearchStartOverrides {
  fast?: boolean;
  kind: "auto_research";
  starting_instruction: string;
  invocation_ceiling: number;
  branch_name: string | null;
  code_worktree: boolean;
  worktree_repository: string | null;
  provider?: ProviderId | null;
  model?: string | null;
  reasoning?: string | null;
}

export type ApprovalCardDecisionKind =
  "approve" | "decline" | "park" | "unpark" | "save" | "run_here";

export interface ApprovalCardDecision {
  /**
   * `park`, `unpark` and `save` are plan card decisions and write the member's `start` fields into
   * the card; `run_here` is an Experiment plan card's and requires `start`.
   */
  decision: ApprovalCardDecisionKind;
  /** The hash the member saw; a card revised since answers `409 plan_revised`. */
  pinned_sha256: string;
  start?: ExperimentStartOverrides | AutoResearchStartOverrides;
}

export interface ApprovalCardResult {
  outcome: "approved" | "declined" | "stale" | "failed" | "expired" | "run_here";
  result?: unknown;
  reason?: string | null;
  /** Set on a declined approve-Proposal card: whether its Proposal was then rejected. */
  rejected?: boolean;
}

/** A Park, Unpark or Save reply: the card stays open under the hash the saving tab adopts. */
export interface ApprovalCardRevision {
  outcome: "parked" | "unparked" | "saved";
  pinned_sha256: string;
}

/** A pending Proposal that a turn of the member's own project thread raised, drawn live. */
export interface ProposalCardView {
  project_id: string;
  project_name: string;
  /** The graph whose pending Proposal this is; one Proposal id can draw a card on several. */
  graph_target: GraphTargetRef;
  /** The branch's display name; null on main. */
  branch_name: string | null;
  /** The chat whose turn raised it; null when no member chat did. */
  thread_id: string | null;
  /** That chat's title, when the viewer can open it. */
  chat_title: string | null;
  /** Parked for later: it stays pending, out of Needs you counts. */
  parked: boolean;
  /** The first attempt of the raising turn. */
  turn_id: string;
  turn_created_at: string;
  proposal: Proposal;
  stale: boolean;
  refreshable: boolean;
  /** The chat whose refresh turn for this Proposal is queued or running. */
  refreshing_chat_id: string | null;
  /** The lines for every change other than `decision`. */
  changes: ProposalActionLine[];
  /** The Decision choice the Proposal records, as it reads once approved. */
  decision?: DecisionBallotView | null;
}

export interface DecisionBallotView {
  node_id: string;
  node_title: string;
  question: string;
  options: string[];
  selected_option: string | null;
  rationale: string | null;
  consequences: string[];
}

export type AskedApprovalCardView = AgentQuestion & {
  project_name: string;
  /** The asking chat's title; set on the project list. */
  chat_title?: string | null;
};

/** `GET /api/projects/{project_id}/cards`: the Inbox's cards, the union of every chat dock
 * the member can see plus Proposals no member chat raised, parked ones included, newest first. */
export interface ProjectCardList {
  proposal_cards: ProposalCardView[];
  asked_cards: AskedApprovalCardView[];
  questions: RelayedQuestion[];
}

/** `POST /api/projects/{project_id}/proposals/{proposal_id}/park`. */
export interface ProposalParkRequest {
  parked: boolean;
  /** The card's branch; null on main. */
  branch_id: string | null;
}

export type RelayedQuestion = AgentQuestion & {
  project_id: string;
  project_name: string;
  /** The episode, chat or thread that asked. */
  source_label: string | null;
};

/** A run a chat lists, with the open questions its chain asked. */
export interface DockEpisode {
  episode: Episode;
  title: string;
  /** `chat`: this chat started it. `node`: it started from this node chat's node page. */
  source: "chat" | "node";
  /** The app hash that opens the episode on Runs. */
  link: string;
  questions: RelayedQuestion[];
}

/** `GET /api/agent-threads/cards`: open cards, each list newest first. */
export interface AgentCardList {
  /** Always null: ended runs stay listed, bounded by count. */
  next_expiry_at: string | null;
  proposal_cards: ProposalCardView[];
  asked_cards: AskedApprovalCardView[];
  questions?: RelayedQuestion[];
  /** The named chat's runs, newest first: every open one and the newest ended ones. */
  episodes?: DockEpisode[];
  /** A shared or node chat's read: the Experiment episode its own agent runs. */
  run?: Episode | null;
}

export type RunningRowKind = "experiment_loop" | "auto_research" | "thread";

/** One run or project agent of the member's, as the Space thread's Running list shows it. */
export interface RunningRow {
  kind: RunningRowKind;
  id: string;
  project_id: string;
  project_name: string;
  title: string;
  needs_you: boolean;
  label: string;
  /** A run's health tone; null for a thread. */
  tone?: RunTone | null;
  watching: number;
  at: string | null;
  /** The app hash that opens the run or thread. */
  link: string;
}

/** `GET /api/agent-threads/running`: needs-you rows first; counts are taken before the cut. */
export interface RunningList {
  rows: RunningRow[];
  needs: number;
  total: number;
}

export interface ProposalCardDecisionResult {
  proposal_id: string;
  status: "approved" | "rejected";
}

/** An item a team share link can name. */
export type ShareLinkKind = "artifact" | "node" | "paper" | "comment" | "chat" | "reply";

/** `POST /api/projects/{p}/share-links`. `graph_target` is `main` or `branch:<id>`. */
export interface CreateShareLinkRequest {
  kind: ShareLinkKind;
  item_id: string;
  graph_target: string;
}

/** The copyable `https://<access_url>/open#l=<token>` link. */
export interface ShareLinkResponse {
  url: string;
}

/** `POST /api/share-links/resolve`. The token stays out of request paths. */
export interface ResolveShareLinkRequest {
  token: string;
}

/** `link` is the generic `#/projects/<p>/targets/<t>/<kind>/<id>` hash with a bare branch id. */
export interface ResolvedShareLink {
  project_id: string;
  project_name: string;
  kind: ShareLinkKind;
  title: string | null;
  link: string;
}
