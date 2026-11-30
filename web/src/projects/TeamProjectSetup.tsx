import {
  ArrowLeft,
  ArrowRight,
  Bot,
  Check,
  ChevronDown,
  ExternalLink,
  FolderGit2,
  LoaderCircle,
  Play,
  Plus,
  Server,
  ShieldCheck,
  Trash2,
  TriangleAlert,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { CopyButton, copiedOr } from "../core/CopyButton";
import { EXPERIMENT_BOARD_POLL_DELAY_MS } from "./useProjectTabs";
import {
  api,
  cancelProjectProvisioningRequest,
  completeProjectProvisioningRequest,
  createTeamProjectProvisioning,
  loadProjectProvisioningRequest,
  loadProjectProvisioningRequests,
  loadSpaceMachines,
  startProjectProvisioningSetup,
} from "../core/api";
import {
  modelChange,
  modelOptions,
  providerChange,
  providerOptions,
  readinessFor,
  reasoningOptions,
  runtimeOptions,
} from "./providers";
import {
  agentCliRows,
  buildTeamProvisioningRequest,
  defaultRepositoryName,
  githubRepositoryName,
  invalidProjectProvisioningHash,
  listedSetupRequests,
  machineCardName,
  projectProvisioningHash,
  projectProvisioningRequestId,
  provisioningPollReplaces,
  routeGroupId,
  stateRepositoryAfterRename,
  withDefaultRepositoryName,
  type AgentCliRow,
  type AgentCliTone,
} from "./projectSetupModel";
import { OperatorActionPanel } from "./OperatorActionPanel";
import { NewMachineForm } from "./MachineCard";
import { AddMachineTile, MachineTile } from "./MachineTile";
import { machineHostLabel } from "./spaceMachines";
import type {
  AgentExecutionProfile,
  IdentityResponse,
  ProjectProvisioningCreateRequest,
  ProjectProvisioningDeployKeyGrant,
  ProjectProvisioningResponse,
  ProviderReadiness,
  SetupAgentProfile,
  SetupAgents,
  SpaceMachine,
  SpaceUserSummary,
} from "../core/types";

interface Props {
  intentChooser: ReactNode;
  onCancel: () => void;
  onCreated: (projectId: string) => void;
}

interface TeamMachinePick {
  machine_id: string;
  central_root: string;
}

interface TeamRepositoryDraft {
  id: number;
  alias: string;
  /** A typed name stays; otherwise the name follows the GitHub URL, else the project name. */
  nameEdited: boolean;
  source: string;
  machine_id: string;
}

const steps = [
  ["01", "Project"],
  ["02", "Machines & repositories"],
  ["03", "Agent roles"],
  ["04", "Server setup"],
] as const;

const agentProfiles: Array<{ id: AgentExecutionProfile; label: string }> = [
  { id: "node_chat", label: "Node chat" },
  { id: "project_chat", label: "Project chat" },
  { id: "paper_coach", label: "Paper chat" },
  { id: "orchestrator", label: "Auto-research orchestrator" },
];

let repositorySequence = 1;

const defaultProfile = (model = ""): SetupAgentProfile => ({
  provider: "",
  runtime: "",
  model,
  reasoning: "medium",
  location: "local",
  host: "",
});

export function TeamProjectSetup({ intentChooser, onCancel, onCreated }: Props) {
  const initialHash = typeof window === "undefined" ? "#/projects/new" : window.location.hash;
  const invalidResumeLink = invalidProjectProvisioningHash(initialHash);
  const [step, setStep] = useState(0);
  const [name, setName] = useState("");
  const [spaceMachines, setSpaceMachines] = useState<SpaceMachine[]>([]);
  const [machines, setMachines] = useState<TeamMachinePick[]>([]);
  const [creatingMachine, setCreatingMachine] = useState(false);
  const [repositories, setRepositories] = useState<TeamRepositoryDraft[]>([
    {
      id: repositorySequence,
      alias: "research",
      nameEdited: false,
      source: "",
      machine_id: "",
    },
  ]);
  const [stateRepository, setStateRepository] = useState("research");
  const [agents, setAgents] = useState<SetupAgents>({
    node_chat: defaultProfile(),
    project_chat: defaultProfile(),
    paper_coach: defaultProfile("gpt-5.6-luna"),
    orchestrator: defaultProfile(),
  });
  const [defaultAutoResearchInvocationCeiling, setDefaultAutoResearchInvocationCeiling] =
    useState(10);
  const [providers, setProviders] = useState<ProviderReadiness[]>([]);
  const [request, setRequest] = useState<ProjectProvisioningResponse | null>(null);
  const [savedRequests, setSavedRequests] = useState<ProjectProvisioningResponse[]>([]);
  const listedRequests = listedSetupRequests(savedRequests);
  const [busy, setBusy] = useState<string | null>(null);
  const [unopenedProject, setUnopenedProject] = useState<string | null>(null);
  const [resumeRouteActive, setResumeRouteActive] = useState(
    () => projectProvisioningRequestId(initialHash) !== null,
  );
  const [resumeLoading, setResumeLoading] = useState(
    () => projectProvisioningRequestId(initialHash) !== null,
  );
  const [error, setError] = useState<string | null>(() =>
    invalidResumeLink
      ? "This project setup link has an invalid provisioning request identity."
      : null,
  );

  useEffect(() => {
    let stopped = false;
    void api<ProviderReadiness[]>("/api/providers")
      .then((known) => {
        if (stopped) return;
        setProviders(known);
        const fallback = known[0]?.provider;
        if (!fallback) return;
        setAgents(
          (current) =>
            Object.fromEntries(
              Object.entries(current).map(([surface, profile]) => [
                surface,
                known.some((item) => item.provider === profile.provider)
                  ? profile
                  : {
                      ...profile,
                      provider: fallback,
                      runtime: readinessFor(known, fallback)?.default_runtime ?? "",
                    },
              ]),
            ) as SetupAgents,
        );
      })
      .catch((caught) => {
        if (!stopped) setError(caught instanceof Error ? caught.message : String(caught));
      });
    return () => {
      stopped = true;
    };
  }, []);

  useEffect(() => {
    let stopped = false;
    void loadSpaceMachines()
      .then((cards) => {
        if (stopped) return;
        setSpaceMachines(cards);
        const server = cards.find((card) => card.host === "");
        if (!server) return;
        setMachines((current) =>
          current.length ? current : [{ machine_id: server.machine_id, central_root: "" }],
        );
        setRepositories((current) =>
          current.map((item) =>
            item.machine_id ? item : { ...item, machine_id: server.machine_id },
          ),
        );
      })
      .catch((caught) => {
        if (!stopped) setError(caught instanceof Error ? caught.message : String(caught));
      });
    return () => {
      stopped = true;
    };
  }, []);

  useEffect(() => {
    let stopped = false;
    const hash = typeof window === "undefined" ? "#/projects/new" : window.location.hash;
    if (invalidProjectProvisioningHash(hash)) {
      return () => {
        stopped = true;
      };
    }
    const requestId = projectProvisioningRequestId(hash);
    const pending = requestId
      ? loadProjectProvisioningRequest(requestId).then((loaded) => {
          if (!stopped) {
            setRequest(loaded);
            setStep(3);
          }
        })
      : loadProjectProvisioningRequests().then((loaded) => {
          if (!stopped) setSavedRequests(loaded);
        });
    void pending
      .catch((caught) => {
        if (!stopped) setError(caught instanceof Error ? caught.message : String(caught));
      })
      .finally(() => {
        if (!stopped) setResumeLoading(false);
      });
    return () => {
      stopped = true;
    };
  }, []);

  // While the request waits on the server, follow it here instead of asking
  // the human to refresh after each terminal step.
  const watchedRequestId = request?.can_run_setup ? request.request_id : null;
  const watchedRequest = useRef(request);
  watchedRequest.current = request;
  const setupClicks = useRef(0);
  useEffect(() => {
    if (watchedRequestId === null) return;
    let active = true;
    let timer = 0;
    let failures = 0;
    const poll = async () => {
      try {
        const clicks = setupClicks.current;
        const next = await loadProjectProvisioningRequest(watchedRequestId);
        if (failures >= 3 && active) setError(null);
        failures = 0;
        if (
          active &&
          provisioningPollReplaces(watchedRequest.current, next, clicks === setupClicks.current)
        ) {
          setCurrentRequest(next);
        }
      } catch (caught) {
        // Keep polling, but say so once a few checks in a row have failed,
        // since the page has no other way to notice progress.
        failures += 1;
        if (failures === 3 && active) {
          setError(
            `Cannot reach the server to check setup (${caught instanceof Error ? caught.message : String(caught)}). Still retrying.`,
          );
        }
      } finally {
        if (active) timer = window.setTimeout(() => void poll(), EXPERIMENT_BOARD_POLL_DELAY_MS);
      }
    };
    timer = window.setTimeout(() => void poll(), EXPERIMENT_BOARD_POLL_DELAY_MS);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [watchedRequestId]);

  const canonicalMachine = useMemo(() => {
    const repository = repositories.find((item) => item.alias === stateRepository);
    return repository?.machine_id ?? machines[0]?.machine_id ?? "";
  }, [machines, repositories, stateRepository]);

  const cardFor = (machineId: string) =>
    spaceMachines.find((card) => card.machine_id === machineId);

  const pickMachine = (machineId: string) => {
    setMachines((current) =>
      current.some((item) => item.machine_id === machineId)
        ? current
        : [...current, { machine_id: machineId, central_root: "" }],
    );
    setRepositories((current) =>
      current.map((item) => (item.machine_id ? item : { ...item, machine_id: machineId })),
    );
    setError(null);
  };

  const unpickMachine = (machineId: string) => {
    const remaining = machines.filter((item) => item.machine_id !== machineId);
    setMachines(remaining);
    setRepositories((current) =>
      current.map((item) =>
        item.machine_id === machineId
          ? { ...item, machine_id: remaining[0]?.machine_id ?? "" }
          : item,
      ),
    );
  };

  const nameRepository = (
    drafts: TeamRepositoryDraft[],
    repository: TeamRepositoryDraft,
    projectName: string,
  ) =>
    withDefaultRepositoryName(drafts, repository.id, [
      githubRepositoryName(repository.source),
      projectName,
    ]);

  const commitRepositories = (next: TeamRepositoryDraft[]) => {
    setStateRepository((selected) => stateRepositoryAfterRename(repositories, next, selected));
    setRepositories(next);
    setError(null);
  };

  const updateRepository = (id: number, patch: Partial<TeamRepositoryDraft>) => {
    const next = repositories.map((item) => (item.id === id ? { ...item, ...patch } : item));
    const updated = next.find((item) => item.id === id);
    commitRepositories(
      patch.source !== undefined && updated ? nameRepository(next, updated, name) : next,
    );
  };

  const updateAgent = (profile: AgentExecutionProfile, patch: Partial<SetupAgentProfile>) => {
    setAgents((current) => ({ ...current, [profile]: { ...current[profile], ...patch } }));
    setError(null);
  };

  const validate = (targetStep: number): string | null => {
    if (!name.trim()) return "Give this shared project a name.";
    if (targetStep < 1) return null;
    const machineIds = machines.map((machine) => machine.machine_id);
    const repositoryAliases = repositories.map((repository) => repository.alias.trim());
    if (machineIds.length === 0) return "Pick at least one machine.";
    if (repositoryAliases.some((alias) => !/^[a-z][a-z0-9-]{0,47}$/.test(alias))) {
      return "Repository names must use lowercase letters, numbers, or hyphens.";
    }
    if (new Set(repositoryAliases).size !== repositoryAliases.length) {
      return "Each repository needs a unique name.";
    }
    if (
      machines.some(
        (machine) =>
          machine.central_root.trim() &&
          (!machine.central_root.trim().startsWith("/") || machine.central_root.trim() === "/"),
      )
    ) {
      return "An explicit SSH central root must be a specific absolute path.";
    }
    if (repositories.some((repository) => !machineIds.includes(repository.machine_id))) {
      return "Every repository must name one picked machine.";
    }
    if (!repositoryAliases.includes(stateRepository)) {
      return "Choose a canonical state repository.";
    }
    if (targetStep < 2) return null;
    if (
      !Number.isSafeInteger(defaultAutoResearchInvocationCeiling) ||
      defaultAutoResearchInvocationCeiling < 1
    ) {
      return "Set the default auto-research ceiling to at least 1 operational invocation.";
    }
    if (agentProfiles.some(({ id }) => !agents[id].provider || !agents[id].runtime)) {
      return "Choose an available provider and runtime for every agent role.";
    }
    return null;
  };

  const provisioningBody = (): ProjectProvisioningCreateRequest =>
    buildTeamProvisioningRequest({
      name,
      stateRepository,
      defaultAutoResearchInvocationCeiling,
      machines: machines.map(({ machine_id, central_root }) => ({
        machine_id,
        central_root: cardFor(machine_id)?.host && central_root.trim() ? central_root.trim() : null,
      })),
      repositories: repositories.map(({ id: _id, nameEdited: _nameEdited, ...repository }) => ({
        ...repository,
        alias: repository.alias.trim(),
        source: repository.source.trim() || null,
      })),
      providerChecks: agentProfiles.map(({ id }) => ({
        profile: id,
        provider: agents[id].provider,
        runtime_id: agents[id].runtime,
        model: agents[id].model,
        reasoning: agents[id].reasoning,
        machine_id: canonicalMachine,
      })),
    });

  const setCurrentRequest = (next: ProjectProvisioningResponse) => {
    setRequest(next);
    setSavedRequests((current) => [
      next,
      ...current.filter((item) => item.request_id !== next.request_id),
    ]);
    setStep(3);
    if (typeof window !== "undefined") {
      window.history.replaceState(
        null,
        "",
        `${window.location.pathname}${window.location.search}${projectProvisioningHash(next.request_id, routeGroupId(window.location.hash))}`,
      );
    }
  };

  const advance = async () => {
    const problem = validate(step);
    if (problem) {
      setError(problem);
      return;
    }
    if (step < 2) {
      setStep((current) => current + 1);
      setError(null);
      return;
    }
    setBusy("create-request");
    setError(null);
    try {
      setCurrentRequest(await createTeamProjectProvisioning(provisioningBody()));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(null);
    }
  };

  const cancelRequest = async () => {
    if (!request) return;
    setBusy("cancel");
    setError(null);
    try {
      setCurrentRequest(await cancelProjectProvisioningRequest(request.request_id));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(null);
    }
  };

  const completeRequest = async (inviteUserIds: string[]) => {
    if (!request?.final_review) return;
    setBusy("complete");
    setError(null);
    try {
      const completed = await completeProjectProvisioningRequest(
        request.request_id,
        request.final_review.digest,
        inviteUserIds,
      );
      setCurrentRequest(completed);
      if (completed.invitation_failures.length > 0) {
        setUnopenedProject(completed.proposed_project_id);
        setError(
          `Not invited: ${completed.invitation_failures
            .map((failure) => failure.display_name ?? failure.user_id)
            .join(", ")}`,
        );
        return;
      }
      onCreated(completed.proposed_project_id);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(null);
    }
  };

  const startSetup = async () => {
    if (!request) return;
    setBusy("setup");
    setError(null);
    setupClicks.current += 1;
    try {
      setCurrentRequest(await startProjectProvisioningSetup(request.request_id));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setupClicks.current += 1;
      setBusy(null);
    }
  };

  const goBack = () => {
    if (step === 0) {
      onCancel();
      return;
    }
    if (step === 3 && request) {
      setRequest(null);
      setResumeRouteActive(false);
      setStep(0);
      window.history.replaceState(
        null,
        "",
        `${window.location.pathname}${window.location.search}#/projects/new`,
      );
      return;
    }
    setStep((current) => current - 1);
    setError(null);
  };

  const createModeAvailable = projectProvisioningCreateModeAvailable(
    resumeLoading,
    resumeRouteActive,
    invalidResumeLink,
  );

  return (
    <main className="setup-layout">
      <nav className="setup-steps" aria-label="Project setup progress">
        <span className="eyebrow">Configuration route</span>
        {steps.map(([number, label], index) => (
          <button
            className={
              index === step
                ? "setup-step active"
                : index < step
                  ? "setup-step complete"
                  : "setup-step"
            }
            disabled={index > step || (step === 3 && Boolean(request))}
            aria-current={index === step ? "step" : undefined}
            key={number}
            onClick={() => {
              if (index < step && !request) setStep(index);
            }}
          >
            <span>{index < step ? <Check size={14} /> : number}</span>
            <strong>{label}</strong>
          </button>
        ))}
      </nav>

      <section className="setup-sheet">
        {resumeLoading && (
          <div className="setup-section setup-resume-loading" role="status">
            <LoaderCircle className="spin" size={20} />
            <strong>Loading the existing setup request</strong>
          </div>
        )}

        {createModeAvailable && step === 0 && (
          <div className="setup-section">
            {intentChooser}
            <SectionHeading
              eyebrow="Shared project"
              title="Name the project and its first repository."
            />
            <label className="setup-field">
              <span>Project name</span>
              <input
                autoFocus
                value={name}
                onChange={(event) => {
                  const projectName = event.target.value;
                  setName(projectName);
                  commitRepositories(
                    repositories.reduce(
                      (drafts, repository) => nameRepository(drafts, repository, projectName),
                      repositories,
                    ),
                  );
                }}
                placeholder="Continual RL Plasticity"
              />
            </label>
            <label className="setup-field">
              <span>GitHub URL (optional)</span>
              <input
                value={repositories[0].source}
                onChange={(event) =>
                  updateRepository(repositories[0].id, { source: event.target.value })
                }
                placeholder="https://github.com/lab/research.git"
              />
            </label>
            {!repositories[0].source.trim() && <p>Server only · Its code is not backed up.</p>}
            <p>
              New repositories start on main with an empty “Start RCP project” commit by RCP. For an
              empty GitHub repository, setup pushes it after you add the deploy key.
            </p>
            {listedRequests.length > 0 && (
              <div className="provisioning-resume-list">
                <strong>Existing setup requests</strong>
                {listedRequests.map((saved) => (
                  <button
                    type="button"
                    key={saved.request_id}
                    onClick={() => setCurrentRequest(saved)}
                  >
                    <span>{saved.name ?? saved.proposed_project_id}</span>
                    <strong>{saved.status_label}</strong>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {!resumeLoading && !invalidResumeLink && step === 1 && (
          <div className="setup-section">
            <SectionHeading
              eyebrow="Team-owned execution"
              title="Place every central checkout on its exact machine account."
            />
            {creatingMachine ? (
              <NewMachineForm
                accountRequired
                onCancel={() => setCreatingMachine(false)}
                onCreated={(machine) => {
                  setSpaceMachines((current) => [...current, machine]);
                  pickMachine(machine.machine_id);
                  setCreatingMachine(false);
                }}
              />
            ) : (
              <div className="machine-tiles" role="group" aria-label="Space machines">
                {spaceMachines.map((machine) => {
                  const picked = machines.some((item) => item.machine_id === machine.machine_id);
                  return (
                    <MachineTile
                      key={machine.machine_id}
                      machineId={machine.machine_id}
                      name={machine.name}
                      hostLabel={machineHostLabel(machine.host, "team")}
                      account={machine.os_account}
                      selected={picked}
                      onSelect={() =>
                        picked ? unpickMachine(machine.machine_id) : pickMachine(machine.machine_id)
                      }
                    />
                  );
                })}
                <AddMachineTile label="New machine" onSelect={() => setCreatingMachine(true)} />
              </div>
            )}
            {machines.some((machine) => cardFor(machine.machine_id)?.host) && (
              <div className="team-machine-fields">
                {machines
                  .filter((machine) => cardFor(machine.machine_id)?.host)
                  .map((machine) => (
                    <label className="wide" key={machine.machine_id}>
                      {machineCardName(spaceMachines, machine.machine_id)} central root (optional)
                      <input
                        value={machine.central_root}
                        onChange={(event) => {
                          const central_root = event.target.value;
                          setMachines((current) =>
                            current.map((item) =>
                              item.machine_id === machine.machine_id
                                ? { ...item, central_root }
                                : item,
                            ),
                          );
                          setError(null);
                        }}
                        placeholder="Defaults under the verified account home"
                      />
                    </label>
                  ))}
              </div>
            )}

            <div className="repository-stack team-repository-stack">
              {repositories.map((repository) => (
                <TeamRepositoryEditor
                  key={repository.id}
                  repository={repository}
                  machines={machines.map(({ machine_id }) => ({
                    machine_id,
                    name: machineCardName(spaceMachines, machine_id),
                  }))}
                  canonical={repository.alias === stateRepository}
                  only={repositories.length === 1}
                  onCanonical={() => setStateRepository(repository.alias)}
                  onChange={(patch) => updateRepository(repository.id, patch)}
                  onRemove={() => {
                    let remaining = repositories.filter((item) => item.id !== repository.id);
                    // A lone repository shows no name field, so its name is derived again.
                    if (remaining.length === 1) {
                      const lone = { ...remaining[0], nameEdited: false };
                      remaining = nameRepository([lone], lone, name);
                    }
                    setRepositories(remaining);
                    if (remaining.length === 1) setStateRepository(remaining[0].alias);
                    else if (repository.alias === stateRepository)
                      setStateRepository(remaining[0]?.alias ?? "");
                  }}
                />
              ))}
            </div>
            <button
              className="add-repository"
              type="button"
              onClick={() => {
                repositorySequence += 1;
                setRepositories((current) => [
                  ...current,
                  {
                    id: repositorySequence,
                    alias: defaultRepositoryName(
                      [name],
                      current.map((item) => item.alias.trim()),
                    ),
                    nameEdited: false,
                    source: "",
                    machine_id: machines[0]?.machine_id ?? "",
                  },
                ]);
              }}
            >
              <Plus size={16} /> <strong>Add repository</strong>
            </button>
          </div>
        )}

        {!resumeLoading && !invalidResumeLink && step === 2 && (
          <div className="setup-section">
            <SectionHeading
              eyebrow="Agent roles"
              title="Use provider authentication already present on each machine account."
            />
            <label className="agent-auto-research-default">
              <span>Default auto-research ceiling</span>
              <input
                type="number"
                min={1}
                step={1}
                value={defaultAutoResearchInvocationCeiling}
                onChange={(event) =>
                  setDefaultAutoResearchInvocationCeiling(Number(event.target.value))
                }
              />
            </label>
            <div className="agent-role-stack">
              {agentProfiles.map(({ id, label }) => {
                const profile = agents[id];
                const readiness = readinessFor(providers, profile.provider);
                const models = readiness?.models ?? [];
                const runtimes = runtimeOptions(readiness, profile.runtime);
                return (
                  <article className="agent-role-card" key={id}>
                    <header>
                      <strong>{label}</strong>
                      <span className="tag">
                        {id === "paper_coach"
                          ? "edits the Paper"
                          : id === "orchestrator"
                            ? "auto-research"
                            : "graph patch only"}
                      </span>
                    </header>
                    <div className="agent-role-fields">
                      <label>
                        Provider
                        <select
                          value={profile.provider}
                          onChange={(event) => {
                            const next = readinessFor(providers, event.target.value);
                            updateAgent(id, {
                              ...providerChange(
                                next?.models ?? [],
                                event.target.value,
                                profile.reasoning,
                              ),
                              ...(next ? { runtime: next.default_runtime } : {}),
                            });
                          }}
                        >
                          {providerOptions(providers, profile.provider).map((option) => (
                            <option key={option.id} value={option.id}>
                              {option.label}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Runtime
                        <select
                          value={profile.runtime}
                          disabled={runtimes.length < 2}
                          onChange={(event) => updateAgent(id, { runtime: event.target.value })}
                        >
                          {runtimes.map((option) => (
                            <option key={option.id} value={option.id}>
                              {option.label}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Model
                        <select
                          value={profile.model}
                          onChange={(event) =>
                            updateAgent(
                              id,
                              modelChange(models, event.target.value, profile.reasoning),
                            )
                          }
                        >
                          {!profile.model && <option value="" disabled />}
                          {modelOptions(models, profile.model).map((option) => (
                            <option key={option.id} value={option.id}>
                              {option.label}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Reasoning
                        <select
                          value={profile.reasoning}
                          onChange={(event) => updateAgent(id, { reasoning: event.target.value })}
                        >
                          {reasoningOptions(models, profile.model, profile.reasoning).map(
                            (option) => (
                              <option key={option.id} value={option.id}>
                                {option.label}
                              </option>
                            ),
                          )}
                        </select>
                      </label>
                    </div>
                  </article>
                );
              })}
            </div>
          </div>
        )}

        {!resumeLoading && !invalidResumeLink && step === 3 && request && (
          <ProvisioningStatus
            request={request}
            spaceMachines={spaceMachines}
            busy={busy}
            onSetup={() => void startSetup()}
            onCancel={() => void cancelRequest()}
            onComplete={(inviteUserIds) => void completeRequest(inviteUserIds)}
          />
        )}

        {error && (
          <div className="setup-error" role="alert">
            <TriangleAlert size={16} />
            <span>{error}</span>
            {unopenedProject && (
              <button
                className="button primary tiny"
                type="button"
                onClick={() => onCreated(unopenedProject)}
              >
                Open project
              </button>
            )}
          </div>
        )}
        {!resumeLoading && !invalidResumeLink && (
          <footer className="setup-actions">
            <button
              className="button secondary"
              type="button"
              disabled={busy !== null}
              onClick={goBack}
            >
              <ArrowLeft size={16} /> Back
            </button>
            {step < 3 && createModeAvailable && (
              <button
                className="button primary"
                type="button"
                disabled={busy !== null}
                onClick={() => void advance()}
              >
                {busy === "create-request" ? (
                  <LoaderCircle className="spin" size={16} />
                ) : step === 2 ? (
                  <ShieldCheck size={16} />
                ) : null}
                {busy === "create-request"
                  ? "Creating request"
                  : step === 2
                    ? "Create setup request"
                    : "Continue"}
                {!busy && step < 2 && <ArrowRight size={16} />}
              </button>
            )}
          </footer>
        )}
      </section>

      {!resumeLoading && !request && !invalidResumeLink && (
        <aside className="boundary-ledger">
          <span className="eyebrow">Team boundary</span>
          <h2>What this setup means</h2>
          <LedgerItem
            number="A"
            label="Canonical state"
            value={stateRepository || "Not selected"}
          />
          <LedgerItem
            number="B"
            label="Central checkout owner"
            value={
              canonicalMachine ? machineCardName(spaceMachines, canonicalMachine) : "Not selected"
            }
          />
          <LedgerItem
            number="C"
            label="Repository identity"
            value={repositories
              .map(
                (repository) => `${repository.alias}: ${repository.source.trim() || "Server only"}`,
              )
              .join(" · ")}
          />
          <LedgerItem
            number="D"
            label="Provider authentication"
            value="Existing auth on each execution account"
          />
        </aside>
      )}
    </main>
  );
}

function TeamRepositoryEditor({
  repository,
  machines,
  canonical,
  only,
  onCanonical,
  onChange,
  onRemove,
}: {
  repository: TeamRepositoryDraft;
  machines: Array<{ machine_id: string; name: string }>;
  canonical: boolean;
  only: boolean;
  onCanonical: () => void;
  onChange: (patch: Partial<TeamRepositoryDraft>) => void;
  onRemove: () => void;
}) {
  return (
    <article className={canonical ? "repository-editor canonical" : "repository-editor"}>
      <header>
        <span className="repository-number">
          <FolderGit2 size={16} />
        </span>
        <strong>{repository.alias || "Unnamed repository"}</strong>
        {canonical && <span className="repository-state">Canonical state</span>}
        {!only && (
          <button
            className="icon-button compact"
            type="button"
            aria-label={`Remove ${repository.alias}`}
            onClick={onRemove}
          >
            <Trash2 size={14} />
          </button>
        )}
      </header>
      <div className="team-repository-fields">
        {!only && (
          <label>
            Name
            <input
              value={repository.alias}
              onChange={(event) => onChange({ alias: event.target.value, nameEdited: true })}
            />
          </label>
        )}
        <label className="wide">
          GitHub URL (optional)
          <input
            value={repository.source}
            onChange={(event) => onChange({ source: event.target.value })}
            placeholder="git@github.com:lab/research.git"
          />
        </label>
        <label>
          Central machine
          <select
            value={repository.machine_id}
            onChange={(event) => onChange({ machine_id: event.target.value })}
          >
            {!repository.machine_id && <option value="" disabled />}
            {machines.map((machine) => (
              <option key={machine.machine_id} value={machine.machine_id}>
                {machine.name}
              </option>
            ))}
          </select>
        </label>
      </div>
      {!repository.source.trim() && <p>Server only · Its code is not backed up.</p>}
      <footer>
        <label className="radio-control">
          <input
            type="radio"
            name="team-canonical-repository"
            checked={canonical}
            onChange={onCanonical}
          />
          <span>Canonical state</span>
        </label>
      </footer>
    </article>
  );
}

/** One line naming who the project is for and what the ledger above proved. */
export function finalReviewSummary(request: ProjectProvisioningResponse): string {
  const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
  const { machines_total, repositories_total } = request.readiness;
  const clis = new Set(
    request.provider_checks.map((check) => `${check.machine_id}/${check.provider}`),
  ).size;
  const owner =
    request.final_review?.authorized_by.display_name ?? request.authorized_by.display_name;
  return (
    `Prepared for ${owner}: ${count(machines_total, "machine", "machines")}, ` +
    `${count(repositories_total, "repository", "repositories")}, and ` +
    `${count(clis, "agent CLI", "agent CLIs")}, all checked above.`
  );
}

export function gitWriteFact(writeVerified: boolean): string {
  return writeVerified ? "Git write verified" : "Git write not verified";
}

export function projectProvisioningCreateModeAvailable(
  resumeLoading: boolean,
  resumeRouteActive: boolean,
  invalidResumeLink: boolean,
): boolean {
  return !resumeLoading && !resumeRouteActive && !invalidResumeLink;
}

function DeployKeyGrant({ grant }: { grant: ProjectProvisioningDeployKeyGrant }) {
  return (
    <div className="provisioning-grant" title={grant.fingerprint ?? undefined}>
      <div className="provisioning-grant-actions">
        <a
          className="button primary tiny"
          href={grant.add_url}
          target="_blank"
          rel="noreferrer"
          title="Needs a repository admin"
        >
          <ExternalLink size={12} /> Add on GitHub
        </a>
        <span className="provisioning-grant-requirement">Allow write access</span>
      </div>
      {(
        [
          ["Copy title", grant.title],
          ["Copy key", grant.key],
        ] as const
      ).map(([label, value]) => (
        <div className="provisioning-grant-field" key={label}>
          <code>{value}</code>
          <CopyButton className="button secondary tiny" text={value}>
            {copiedOr(label)}
          </CopyButton>
        </div>
      ))}
    </div>
  );
}

function InvitePicker({
  selected,
  onChange,
}: {
  selected: string[];
  onChange: (next: string[]) => void;
}) {
  const [candidates, setCandidates] = useState<SpaceUserSummary[]>([]);
  useEffect(() => {
    let stopped = false;
    void Promise.all([
      api<SpaceUserSummary[]>("/api/space/users"),
      api<IdentityResponse>("/api/identity"),
    ])
      .then(([users, identity]) => {
        if (!stopped) setCandidates(users.filter((user) => user.user_id !== identity.user.user_id));
      })
      .catch(() => {
        if (!stopped) setCandidates([]);
      });
    return () => {
      stopped = true;
    };
  }, []);
  if (candidates.length === 0) return null;
  const nameOf = (userId: string) =>
    candidates.find((user) => user.user_id === userId)?.display_name ?? userId;
  return (
    <div className="provisioning-invite">
      <select
        aria-label="Invite members"
        value=""
        onChange={(event) => {
          if (event.target.value) onChange([...selected, event.target.value]);
        }}
      >
        <option value="">Invite…</option>
        {candidates
          .filter((user) => !selected.includes(user.user_id))
          .map((user) => (
            <option key={user.user_id} value={user.user_id}>
              {user.display_name}
            </option>
          ))}
      </select>
      {selected.map((userId) => (
        <button
          key={userId}
          className="provisioning-invitee"
          type="button"
          aria-label={`Remove ${nameOf(userId)}`}
          onClick={() => onChange(selected.filter((item) => item !== userId))}
        >
          {nameOf(userId)} <X size={12} />
        </button>
      ))}
    </div>
  );
}

type CheckMark = "ready" | "needs" | "failed" | "checking" | "waiting";

export function checkMark(
  item: { ready: boolean; diagnostic?: string | null },
  setupRunning: boolean,
): CheckMark {
  if (item.ready) return "ready";
  if (item.diagnostic) return "failed";
  return setupRunning ? "checking" : "waiting";
}

export function provisioningTone(
  request: Pick<
    ProjectProvisioningResponse,
    "can_review" | "diagnostic" | "setup_running" | "operator_action"
  >,
): "ready" | "failed" | "running" | "action" | "waiting" {
  if (request.can_review) return "ready";
  if (request.setup_running) return "running";
  if (request.diagnostic) return "failed";
  return request.operator_action ? "action" : "waiting";
}

function CheckRow({
  mark,
  icon,
  name,
  state,
  title,
  children,
}: {
  mark: CheckMark;
  icon: ReactNode;
  name: ReactNode;
  state: string;
  title?: string;
  children?: ReactNode;
}) {
  return (
    <div className="provisioning-check" title={title}>
      <span className={`provisioning-mark ${mark}`} />
      <span className="provisioning-check-name">
        {icon}
        {name}
      </span>
      <span className={`provisioning-check-state ${mark}`}>{state}</span>
      {children}
    </div>
  );
}

const CLI_MARKS: Record<AgentCliTone, CheckMark> = {
  ready: "ready",
  needs: "needs",
  failed: "failed",
  checking: "checking",
  waiting: "waiting",
};

function AgentCliFold({ rows }: { rows: AgentCliRow[] }) {
  const ready = rows.filter((row) => row.tone === "ready").length;
  const needsAction = rows.some((row) => row.tone === "needs" || row.tone === "failed");
  const [open, setOpen] = useState(needsAction);
  useEffect(() => {
    if (needsAction) setOpen(true);
  }, [needsAction]);
  const tone: AgentCliTone =
    ready === rows.length
      ? "ready"
      : (rows.find((row) => row.tone !== "ready" && row.tone !== "waiting")?.tone ?? "waiting");
  return (
    <details
      className="provisioning-check provisioning-cli-fold"
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>
        <span className={`provisioning-mark ${CLI_MARKS[tone]}`} />
        <span className="provisioning-check-name">
          <Bot size={14} aria-hidden />
          <span className="provisioning-cli-names">{rows.map((row) => row.label).join(" · ")}</span>
        </span>
        <span className={`provisioning-check-state ${CLI_MARKS[tone]}`}>
          {ready === rows.length ? "Ready" : `${ready}/${rows.length} ready`}
          <ChevronDown size={14} aria-hidden />
        </span>
      </summary>
      <div className="provisioning-cli-rows">
        {rows.map((row) => (
          <div key={row.key} className="provisioning-cli-row" title={row.detail ?? undefined}>
            <span className={`provisioning-mark ${CLI_MARKS[row.tone]}`} />
            <span>
              {row.label}
              {row.version && <code>{row.version}</code>}
            </span>
            <span className={`provisioning-check-state ${CLI_MARKS[row.tone]}`}>{row.state}</span>
          </div>
        ))}
      </div>
    </details>
  );
}

export function ProvisioningStatus({
  request,
  spaceMachines = [],
  busy,
  onSetup,
  onCancel,
  onComplete,
}: {
  request: ProjectProvisioningResponse;
  spaceMachines?: SpaceMachine[];
  busy: string | null;
  onSetup: () => void;
  onCancel: () => void;
  onComplete: (inviteUserIds: string[]) => void;
}) {
  const [invitees, setInvitees] = useState<string[]>([]);
  const grantPending = request.repositories.some((repository) => repository.deploy_key_grant);
  return (
    <div className="setup-section provisioning-status">
      <SectionHeading
        eyebrow={request.target_project_id ? "Repository setup" : "Adding your RCP project"}
        title={request.name ?? "Shared project setup"}
      />
      <div
        className={`provisioning-state ${provisioningTone(request)}`}
        role="status"
        title={request.next_action ?? undefined}
      >
        <span className="provisioning-state-dot" />
        <strong>{request.operator_action?.title ?? request.status_label}</strong>
      </div>
      {request.diagnostic && (
        <div className="setup-error" role="alert">
          <TriangleAlert size={16} />
          <span>{request.diagnostic}</span>
        </div>
      )}

      {(request.can_start_setup || request.can_cancel) && (
        <div className="provisioning-controls">
          {request.can_start_setup && (
            <button
              className="button primary provisioning-setup-button"
              type="button"
              disabled={busy !== null || request.setup_running}
              onClick={onSetup}
            >
              {busy === "setup" || request.setup_running ? (
                <LoaderCircle className="spin" size={16} />
              ) : (
                <Play size={16} />
              )}
              {request.setup_started_at === null || request.setup_running
                ? "Set up"
                : "Resume setup"}
            </button>
          )}
          {request.can_cancel && (
            <button
              className="button secondary"
              type="button"
              disabled={busy !== null}
              onClick={onCancel}
            >
              Cancel request
            </button>
          )}
        </div>
      )}

      {request.operator_action && !grantPending && (
        <OperatorActionPanel step={request.operator_action} resumesInPage />
      )}

      <section className="provisioning-checklist" aria-label="Setup checks">
        {request.machines.map((machine) => {
          const card = spaceMachines.find((item) => item.machine_id === machine.machine_id);
          return (
            <CheckRow
              key={machine.machine_id}
              mark={checkMark(machine, request.setup_running)}
              icon={<Server size={14} aria-hidden />}
              name={card?.name ?? machine.machine_id}
              state={machine.status_label}
              title={[
                card && machineHostLabel(card.host, "team"),
                card?.os_account,
                machine.resolved_central_root ?? machine.intended_central_root,
              ]
                .filter(Boolean)
                .join("\n")}
            />
          );
        })}
        {request.repositories.map((repository) => (
          <CheckRow
            key={repository.alias}
            mark={
              repository.deploy_key_grant ? "needs" : checkMark(repository, request.setup_running)
            }
            icon={<FolderGit2 size={14} aria-hidden />}
            name={repository.repository?.identity ?? repository.alias}
            state={repository.deploy_key_grant ? "Needs deploy key" : repository.status_label}
            title={[
              repository.repository && repository.alias,
              request.kind === "add_repository" &&
                (repository.count_as_project_truth
                  ? "Counts as project truth"
                  : "Outside project truth"),
              repository.source_kind !== "server_only" && gitWriteFact(repository.write_verified),
              repository.resolved_path ?? repository.intended_path,
            ]
              .filter(Boolean)
              .join("\n")}
          >
            {repository.source_kind === "server_only" && (
              <p className="provisioning-check-note">Server only. Its code is not backed up.</p>
            )}
            {repository.deploy_key_grant && <DeployKeyGrant grant={repository.deploy_key_grant} />}
            {repository.diagnostic && (
              <p className="provisioning-check-diagnostic">{repository.diagnostic}</p>
            )}
            {request.cancelled_at !== null &&
              request.cancellation_disposition === "prepared_state_preserved" &&
              repository.deploy_key_label &&
              repository.settings_url && (
                <p className="provisioning-check-diagnostic">
                  <a href={repository.settings_url} target="_blank" rel="noreferrer">
                    Remove deploy key
                  </a>{" "}
                  <code>{repository.deploy_key_label}</code>
                </p>
              )}
          </CheckRow>
        ))}
        {request.provider_checks.length > 0 && (
          <AgentCliFold
            rows={agentCliRows(
              request.provider_checks,
              (machineId) => machineCardName(spaceMachines, machineId),
              request.setup_running,
            )}
          />
        )}
      </section>

      {request.final_review && (
        <section className="provisioning-final-review">
          <h2>Final review</h2>
          <p>{finalReviewSummary(request)}</p>
          {request.can_review && request.kind === "create_team_project" && (
            <InvitePicker selected={invitees} onChange={setInvitees} />
          )}
          {request.can_review && (
            <button
              className="button primary"
              type="button"
              disabled={busy !== null}
              onClick={() => onComplete(invitees)}
            >
              {busy === "complete" ? (
                <LoaderCircle className="spin" size={14} />
              ) : (
                <Check size={14} />
              )}{" "}
              {request.kind === "add_repository" || request.kind === "connect_repository"
                ? "Confirm repository"
                : "Confirm and create project"}
            </button>
          )}
        </section>
      )}
    </div>
  );
}

function SectionHeading({ eyebrow, title }: { eyebrow: string; title: string }) {
  return (
    <header className="setup-section-heading">
      <span className="eyebrow">{eyebrow}</span>
      <h1>{title}</h1>
    </header>
  );
}

function LedgerItem({ number, label, value }: { number: string; label: string; value: string }) {
  return (
    <div className="ledger-item">
      <span>{number}</span>
      <div>
        <small>{label}</small>
        <strong>{value}</strong>
      </div>
    </div>
  );
}
