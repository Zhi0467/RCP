// The one timer that keeps open project tabs current.
//
// Each beat sends one batched watermark request for every open project: the active
// project, or else the one a Space view holds, is due every beat, hidden projects every
// third beat, and any whose `valid_until` has passed. While anything watches the
// member's agent threads or their read marks, each beat also carries `agent_threads`,
// even with no project open. Only one request is in flight; the next beat is scheduled
// after it settles. Failures back off 3, 6, 12, 30 s while every tab keeps its last good
// data. The scheduler never names a resource; owners register profiles with the store.

import {
  retryBackoffMs,
  RESOURCE_STALE_AFTER_FAILURES,
  type ObservationTicket,
  type ResourceStore,
  type ResourceWatermark,
} from "./resourceStore";

export const REFRESH_BEAT_MS = 1000;
/** The beat while the open chat has a live turn or a tapped run awaits its read, so settling shows sooner. */
export const LIVE_REFRESH_BEAT_MS = 300;
export const HIDDEN_PROJECT_BEAT_EVERY = 3;
// A browser-side attempt budget that also counts time queued behind the
// browser's per-origin connection limit; the server answers from counters.
export const WATERMARK_REQUEST_TIMEOUT_MS = 15_000;

export interface OpenProject {
  projectId: string;
  currentRef: string;
}

export interface ProjectSyncHealth {
  last_completed_at: string | null;
  status: "ok" | "syncing" | "error" | "local";
  error: string | null;
}

export interface WatermarkRequest {
  client_id: string;
  open: {
    project_id: string;
    current_ref: string;
    resources: ReturnType<ResourceStore["requests"]>;
  }[];
  due: string[];
  activated?: string;
  /** Asks for the caller's own agent-thread version, which needs no project. */
  agent_threads?: boolean;
  /** Asks for the version of the member's open approval cards, which needs no project. */
  agent_cards?: boolean;
}

export interface WatermarkResponse {
  epoch: string;
  as_of: string;
  projects: {
    requested_id: string;
    project_id: string;
    resources: (ResourceWatermark & { valid_until: string | null })[];
    sync: ProjectSyncHealth;
  }[];
  unavailable: string[];
  /** Set when the request asked for it; null otherwise. `reads` moves only with read markers. */
  agent_threads?: { version: string; reads?: string } | null;
  /** Set when the request asked for it; null otherwise. */
  agent_cards?: { version: string } | null;
}

export interface RefreshHealth {
  /** The latest watermark request failed. */
  failing: boolean;
  sync: ReadonlyMap<string, ProjectSyncHealth>;
}

export interface RefreshClock {
  now(): number;
  setTimeout(callback: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
}

export interface RefreshVisibility {
  isHidden(): boolean;
  listen(callback: () => void): () => void;
}

export interface RefreshSchedulerOptions {
  store: ResourceStore;
  clientId: string;
  openProjects(): readonly OpenProject[];
  activeProjectId(): string | null;
  send(request: WatermarkRequest, signal: AbortSignal): Promise<WatermarkResponse>;
  /** A requested project the member can no longer read. */
  onLostAccess(projectId: string): void;
  clock?: RefreshClock;
  visibility?: RefreshVisibility;
}

const defaultClock: RefreshClock = {
  now: () => Date.now(),
  setTimeout: (callback, ms) => setTimeout(callback, ms),
  clearTimeout: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
};

const documentVisibility: RefreshVisibility = {
  isHidden: () => typeof document !== "undefined" && document.visibilityState === "hidden",
  listen: (callback) => {
    if (typeof document === "undefined") return () => {};
    document.addEventListener("visibilitychange", callback);
    return () => document.removeEventListener("visibilitychange", callback);
  },
};

export class RefreshScheduler {
  private readonly options: RefreshSchedulerOptions;
  private readonly clock: RefreshClock;
  private readonly visibility: RefreshVisibility;
  private readonly listeners = new Set<() => void>();
  private readonly agentThreadWatchers = new Set<
    (version: string | null, observation: ObservationTicket) => void
  >();
  private readonly agentCardWatchers = new Map<
    (version: string | null) => void,
    string | null | undefined
  >();
  private readonly agentThreadReadWatchers = new Map<
    (reads: string | null) => void,
    string | null | undefined
  >();
  private readonly heldProjects: OpenProject[] = [];
  private liveHolds = 0;
  private timer: unknown = null;
  private retryTimer: unknown = null;
  private inFlight: AbortController | null = null;
  private beat = 0;
  private failures = 0;
  private activated: string | null = null;
  private readonly validUntil = new Map<string, number>();
  private stopVisibility: (() => void) | null = null;
  private health: RefreshHealth = { failing: false, sync: new Map() };

  constructor(options: RefreshSchedulerOptions) {
    this.options = options;
    this.clock = options.clock ?? defaultClock;
    this.visibility = options.visibility ?? documentVisibility;
    options.store.attachScheduler(() => this.now());
  }

  start(): void {
    this.stopVisibility = this.visibility.listen(() => {
      if (!this.visibility.isHidden()) this.now();
    });
    this.schedule(0);
  }

  stop(): void {
    this.stopVisibility?.();
    this.stopVisibility = null;
    if (this.timer !== null) this.clock.clearTimeout(this.timer);
    this.timer = null;
    if (this.retryTimer !== null) this.clock.clearTimeout(this.retryTimer);
    this.retryTimer = null;
    this.inFlight?.abort();
    this.inFlight = null;
  }

  /** A tab was activated: validate it now and ask for an immediate remote sync. */
  activate(projectId: string): void {
    this.activated = projectId;
    this.options.store.setActiveProject(projectId);
    this.now();
  }

  /** Runs a beat as soon as no request is in flight. */
  now(): void {
    if (!this.stopVisibility || this.inFlight) return;
    this.schedule(0);
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getHealth = (): RefreshHealth => this.health;

  /** Reports the member's agent-thread version after every beat that carried it. */
  watchAgentThreads = (
    watcher: (version: string | null, observation: ObservationTicket) => void,
  ): (() => void) => {
    this.agentThreadWatchers.add(watcher);
    this.now();
    return () => this.agentThreadWatchers.delete(watcher);
  };

  /** Reports the member's agent-card version whenever it differs from the last one reported. */
  watchAgentCards = (watcher: (version: string | null) => void): (() => void) => {
    this.agentCardWatchers.set(watcher, undefined);
    this.now();
    return () => this.agentCardWatchers.delete(watcher);
  };

  /**
   * Reports the member's read-marker version whenever it differs from the last one
   * reported; it moves the unread marks without moving the agent-thread version.
   */
  watchAgentThreadReads = (watcher: (reads: string | null) => void): (() => void) => {
    this.agentThreadReadWatchers.set(watcher, undefined);
    this.now();
    return () => this.agentThreadReadWatchers.delete(watcher);
  };

  /** Keeps a project current for a view outside its tab until the returned release. */
  holdProject = (project: OpenProject): (() => void) => {
    this.heldProjects.push(project);
    this.now();
    return () => {
      const index = this.heldProjects.indexOf(project);
      if (index >= 0) this.heldProjects.splice(index, 1);
    };
  };

  /** Beats at the live pace until the returned release; holds from several owners stack. */
  quicken = (): (() => void) => {
    this.liveHolds += 1;
    let held = true;
    return () => {
      if (held) this.liveHolds -= 1;
      held = false;
    };
  };

  private beatMs(): number {
    return this.liveHolds > 0 ? LIVE_REFRESH_BEAT_MS : REFRESH_BEAT_MS;
  }

  // Subscribers re-render the whole app shell, so an unchanged beat publishes nothing.
  private setHealth(next: RefreshHealth): void {
    if (next.failing === this.health.failing && sameSync(next.sync, this.health.sync)) return;
    this.health = next;
    for (const listener of this.listeners) listener();
  }

  private schedule(ms: number): void {
    if (this.timer !== null) this.clock.clearTimeout(this.timer);
    this.timer = this.clock.setTimeout(() => {
      this.timer = null;
      void this.run();
    }, ms);
  }

  private due(open: readonly OpenProject[], active: string | null): string[] {
    const hiddenDue = this.beat % HIDDEN_PROJECT_BEAT_EVERY === 0;
    const now = this.clock.now();
    const awaiting = this.options.store.awaitingWatermark();
    return open
      .map((project) => project.projectId)
      .filter(
        (id) =>
          id === active ||
          id === this.activated ||
          awaiting.has(id) ||
          hiddenDue ||
          (this.validUntil.get(id) ?? Number.POSITIVE_INFINITY) <= now,
      );
  }

  /** Entries created after request issuance need another observation immediately. */
  private newlyAwaiting(open: readonly OpenProject[]): boolean {
    const awaiting = this.options.store.awaitingWatermark();
    return open.some((project) => awaiting.has(project.projectId));
  }

  private async run(): Promise<void> {
    if (this.visibility.isHidden()) return;
    const { store } = this.options;
    const open = [...this.options.openProjects()];
    for (const held of this.heldProjects)
      if (!open.some((project) => project.projectId === held.projectId)) open.push(held);
    const agentThreads = this.agentThreadWatchers.size > 0 || this.agentThreadReadWatchers.size > 0;
    const agentCards = this.agentCardWatchers.size > 0;
    if (open.length === 0 && !agentThreads && !agentCards) {
      this.schedule(this.beatMs());
      return;
    }
    const active = this.options.activeProjectId() ?? this.heldProjects.at(-1)?.projectId ?? null;
    store.setActiveProject(active);
    const due = this.due(open, active);
    const activated = this.activated;
    this.activated = null;
    this.beat += 1;
    const request: WatermarkRequest = {
      client_id: this.options.clientId,
      open: open.map((project) => ({
        project_id: project.projectId,
        current_ref: project.currentRef,
        resources: store.requests(project.projectId),
      })),
      due,
      ...(activated ? { activated } : {}),
      ...(agentThreads ? { agent_threads: true } : {}),
      ...(agentCards ? { agent_cards: true } : {}),
    };
    const controller = new AbortController();
    const observations = new Map(
      open.map((project) => [project.projectId, store.beginObservation(project.projectId)]),
    );
    const threadObservation = this.agentThreadWatchers.size > 0 ? store.beginObservation("") : null;
    this.inFlight = controller;
    let activatedDuringFailure = false;
    const timeout = this.clock.setTimeout(() => controller.abort(), WATERMARK_REQUEST_TIMEOUT_MS);
    try {
      const response = await this.options.send(request, controller.signal);
      if (this.inFlight !== controller) return;
      this.failures = 0;
      store.observeEpoch(response.epoch);
      const sync = new Map(this.health.sync);
      // Deadlines are server times; anchor them to local receipt via `as_of`.
      const serverNow = Date.parse(response.as_of);
      const receivedAt = this.clock.now();
      for (const project of response.projects) {
        const observation = observations.get(project.requested_id);
        if (!observation) continue;
        const deadlines = project.resources
          .map((entry) =>
            entry.valid_until ? receivedAt + Date.parse(entry.valid_until) - serverNow : Number.NaN,
          )
          .filter((value) => Number.isFinite(value));
        if (deadlines.length) this.validUntil.set(project.requested_id, Math.min(...deadlines));
        else this.validUntil.delete(project.requested_id);
        store.observe(project.requested_id, project.resources, observation);
        sync.set(project.requested_id, project.sync);
      }
      for (const id of response.unavailable) {
        sync.delete(id);
        this.validUntil.delete(id);
        store.dropProject(id);
        this.options.onLostAccess(id);
      }
      this.setHealth({ failing: false, sync });
      if (threadObservation) {
        const version = response.agent_threads?.version ?? null;
        for (const watcher of [...this.agentThreadWatchers]) watcher(version, threadObservation);
      }
      if (agentCards) reportChanged(this.agentCardWatchers, response.agent_cards?.version ?? null);
      if (agentThreads)
        reportChanged(this.agentThreadReadWatchers, response.agent_threads?.reads ?? null);
    } catch (error) {
      if (this.inFlight !== controller) return;
      this.failures += 1;
      if (!controller.signal.aborted) {
        for (const ticket of observations.values()) store.failObservation(ticket, error);
        if (threadObservation) store.failObservation(threadObservation, error);
      }
      // A newer activation made during the request wins over the retried one,
      // and runs at once instead of waiting out the failure backoff.
      activatedDuringFailure = this.activated !== null;
      if (activated && this.activated === null) this.activated = activated;
      this.setHealth({
        ...this.health,
        failing: this.failures >= RESOURCE_STALE_AFTER_FAILURES,
      });
    } finally {
      this.clock.clearTimeout(timeout);
      if (this.inFlight === controller) {
        this.inFlight = null;
        store.pump();
        const retry = store.nextRetryAt();
        // An activation queued during this request runs at once, not next beat.
        const beatMs = this.failures
          ? activatedDuringFailure
            ? 0
            : retryBackoffMs(this.failures)
          : this.activated || this.newlyAwaiting(open)
            ? 0
            : this.beatMs();
        const untilRetry = retry === null ? null : Math.max(0, retry - this.clock.now());
        if (this.retryTimer !== null) this.clock.clearTimeout(this.retryTimer);
        this.retryTimer = null;
        if (this.failures && untilRetry !== null) {
          // A failing watermark keeps its backoff; payload retries only pump.
          this.retryTimer = this.clock.setTimeout(() => {
            this.retryTimer = null;
            store.pump();
          }, untilRetry);
        }
        this.schedule(this.failures || untilRetry === null ? beatMs : Math.min(beatMs, untilRetry));
      }
    }
  }
}

function reportChanged(
  watchers: Map<(version: string | null) => void, string | null | undefined>,
  version: string | null,
): void {
  for (const [watcher, seen] of [...watchers]) {
    if (seen === version || !watchers.has(watcher)) continue;
    watchers.set(watcher, version);
    watcher(version);
  }
}

function sameSync(
  a: ReadonlyMap<string, ProjectSyncHealth>,
  b: ReadonlyMap<string, ProjectSyncHealth>,
): boolean {
  if (a.size !== b.size) return false;
  for (const [id, health] of a) {
    const other = b.get(id);
    if (
      !other ||
      other.status !== health.status ||
      other.last_completed_at !== health.last_completed_at ||
      other.error !== health.error
    )
      return false;
  }
  return true;
}
