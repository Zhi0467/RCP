import { ArtifactViewer } from "../../src/artifacts/ArtifactViewer";
import { useLayoutEffect, useState } from "react";
import { activateProject, ResourceRuntime } from "./resourceRuntime";
import { createRoot } from "react-dom/client";
import { ChatsWorkspace } from "../../src/chat/ChatsWorkspace";
import { useAgentCards } from "../../src/agents/useAgentCards";
import { ProjectCardInbox } from "../../src/graph/ProjectCardInbox";
import { ProjectLanding } from "../../src/projects/ProjectLanding";
import { buildGlossaryIndex } from "../../src/graph/glossary";
import type { AgentThread, ProjectSnapshot } from "../../src/core/types";
import type { VoiceAgent } from "../../src/voice/useVoiceAgent";
import { officialSkills } from "./officialSkills.mjs";
import "../../src/styles.css";

declare global {
  interface Window {
    voiceOpened: string[];
    openedChats: string[];
    requestAddTeamSpace: () => void;
  }
}
window.voiceOpened = [];

// The page's voice session, reduced to what a thread's mic reads and calls.
const voice = {
  phase: "idle",
  thread: null,
  open: async (thread: AgentThread) => {
    window.voiceOpened.push(thread.thread_id);
  },
  end: () => {},
} as unknown as VoiceAgent;

const identity = {
  space_id: "space",
  space_kind: new URLSearchParams(location.search).has("personal") ? "personal" : "team",
  space_name: "Team space",
  user: {
    user_id: new URLSearchParams(location.search).get("member") ?? "alex",
    display_name: "Alex",
    identity_kind: "team_member",
    created_at: "2026-10-01T00:00:00Z",
    updated_at: "2026-10-01T00:00:00Z",
  },
};

function Space() {
  const [addTeamSpaceRequested, setAddTeamSpaceRequested] = useState(false);
  window.requestAddTeamSpace = () => setAddTeamSpaceRequested(true);
  return (
    <ProjectLanding
      palette="light"
      projects={[]}
      groups={[]}
      onGroupsChanged={async () => {}}
      groupFiling={null}
      onGroupFilingTaken={() => {}}
      invitations={[]}
      onAnswerInvitation={async () => {}}
      spaceRuns={[]}
      onOpen={() => {}}
      onOpenExperiment={() => {}}
      onArchiveEpisode={async () => {}}
      onCreate={() => {}}
      projectCreation={{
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
      }}
      onDelete={async () => ({ deleted: true, unstopped: [] })}
      openProjectTabs={[]}
      onActivateProjectTab={() => {}}
      onCloseProjectTab={() => {}}
      identity={identity as never}
      identityError={null}
      onRequestIdentityName={() => {}}
      onOpenSpaceSettings={() => {}}
      voice={voice}
      addTeamSpaceRequested={addTeamSpaceRequested}
      onAddTeamSpaceTaken={() => setAddTeamSpaceRequested(false)}
    />
  );
}

const profile = { provider: "claude", model: "opus", reasoning: "high", run_on: "local" };
const project = {
  id: "p1",
  name: "Sparse attention",
  agent_profiles: { node_chat: profile, project_chat: profile },
  provider_readiness: {},
  repositories: [{ alias: "sa", machine: "local", path: "/repo/sa" }],
  project_truth_scope: [],
  machines: [],
  ...officialSkills,
} as unknown as ProjectSnapshot;

const moss: AgentThread = {
  thread_id: "moss",
  kind: "project",
  is_default: true,
  project_id: "p1",
  project_name: "Sparse attention",
  agent_name: "Moss",
  unread: false,
  last_finished_at: null,
  last_activity_at: new Date().toISOString(),
  live_state: "needs_you",
  chat_state: "needs_you",
  browser_requested: true,
  agent: null,
};

const mossBranch: AgentThread = {
  ...moss,
  thread_id: "moss-lr",
  is_default: false,
  agent_name: "LR ablation",
  live_state: "idle",
  chat_state: "done",
};

function Project() {
  useLayoutEffect(() => activateProject(project.id), []);
  const withBranches = new URLSearchParams(location.search).has("branches");
  const [threads, setThreads] = useState<AgentThread[]>(withBranches ? [moss, mossBranch] : [moss]);
  const [selected, setSelected] = useState("moss");
  const team = ["Ablate head count at 16k", "Kernel profile for block size 64"].map((title) => ({
    chatId: title,
    title,
    kind: "project_chat" as const,
    nodeId: null,
    tasks: [],
    updatedAt: new Date().toISOString(),
    conversationKind: "chat" as const,
  }));
  const summaries = withBranches
    ? [
        ...team,
        {
          ...team[0],
          chatId: mossBranch.thread_id,
          title: mossBranch.agent_name,
          graphTarget: { kind: "branch" as const, branch_id: "b-lr" },
          graphTitle: "ablation-lr",
        },
      ]
    : team;
  const [original, ...branches] = threads;
  return (
    <main style={{ height: "100vh" }}>
      <ChatsWorkspace
        project={project}
        actorId="alex"
        conversations={summaries}
        selectedChatId={selected}
        board={false}
        onBoardChange={() => {}}
        nodes={{}}
        graphTarget={{ kind: "main" }}
        glossaryIndex={buildGlossaryIndex({})}
        tasks={[]}
        watchers={[]}
        graphChangesDisabled={false}
        unreadChatIds={new Set()}
        chatTranscripts={new Map()}
        onSelect={setSelected}
        onStartTask={async () => {}}
        onResumeTask={() => {}}
        onRetryTask={() => {}}
        onRefreshTask={async () => {
          throw new Error("No task in this fixture");
        }}
        onInspectTask={() => {}}
        onOpenInbox={() => {}}
        onRepairGraphUpdate={async () => {}}
        onNewSession={() => {}}
        onRemoveDraft={() => {}}
        ownThread={{
          thread: original,
          branches,
          revision: null,
          voice,
          onThreadChanged: (changed) =>
            setThreads((current) =>
              current.map((item) => (item.thread_id === changed.thread_id ? changed : item)),
            ),
          reload: async () => undefined,
        }}
      />
    </main>
  );
}

window.openedChats = [];

/** The project Inbox's card list as the app's attention page lays it out. */
function Inbox() {
  useLayoutEffect(() => activateProject(project.id), []);
  const cards = useAgentCards({ inboxProjectId: project.id }, null);
  return (
    <div className="attention-page">
      <div className="attention-main">
        <ProjectCardInbox
          projectId={project.id}
          cards={cards}
          actorId="alex"
          glossaryIndex={buildGlossaryIndex({})}
          onOpenChat={(chatId) => window.openedChats.push(chatId)}
        />
      </div>
    </div>
  );
}

const params = new URLSearchParams(location.search);
const view = params.get("view");
createRoot(document.getElementById("root")!).render(
  <ResourceRuntime>
    {view === "inbox" ? (
      params.has("chat") ? (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 390px), 1fr))",
            gridAutoRows: "minmax(0, 1fr)",
            height: "100vh",
          }}
        >
          <div style={{ overflow: "auto" }}>
            <Inbox />
          </div>
          <Project />
        </div>
      ) : (
        <Inbox />
      )
    ) : view === "project" ? (
      <Project />
    ) : (
      <Space />
    )}
    <ArtifactViewer />
  </ResourceRuntime>,
);
