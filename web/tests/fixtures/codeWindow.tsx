import { ResourceRuntime } from "./resourceRuntime";
import { createRoot } from "react-dom/client";
import { ArtifactViewer } from "../../src/artifacts/ArtifactViewer";
import { AgentChatView } from "../../src/chat/AgentChatView";
import { EvidenceFlagInbox } from "../../src/projects/EvidenceFlagInbox";
import { evidenceFlagRows } from "../../src/projects/evidenceFlags";
import type { EvidenceFlag, ProjectSnapshot } from "../../src/core/types";
import "../../src/styles.css";

const profile = {
  provider: "codex",
  model: "",
  reasoning: "medium",
  run_on: "local",
  permissions: {},
};
const project = {
  id: "project",
  name: "Project",
  agent_profiles: { node_chat: profile, project_chat: profile },
  provider_readiness: {
    local: {
      codex: {
        provider: "codex",
        label: "Codex",
        installed: true,
        authenticated: true,
        models: [],
      },
    },
  },
  repositories: [{ alias: "repo", machine: "local", path: "/repo" }],
  project_truth_scope: ["repo"],
  state_repository: "repo",
  machines: [{ alias: "local", host: null }],
} as unknown as ProjectSnapshot;

const reply = [
  "I changed [the chat's copy](/trees/chat/src/train.py:40),",
  "not [the shared copy](/repo/src/train.py:40).",
  "See [the plot](/repo/plot.svg), [the data](/repo/data.bin) and [the log](/repo/big.log:9000).",
].join(" ");

const flag = {
  flag_id: "flag",
  evidence_id: "e1",
  target: "main",
  state: "open",
  kind: "unverified",
  source: "repo/src/train.py:12",
  chat_id: null,
  finding: "The rate was not checked.",
  occurrence_date: "2026-01-01",
  created_at: "2026-01-01T00:00:00Z",
} as unknown as EvidenceFlag;

createRoot(document.getElementById("root")!).render(
  <ResourceRuntime>
    <EvidenceFlagInbox
      apiBase="/api/projects/project"
      projectId="project"
      rows={evidenceFlagRows([flag], {}, project.repositories)}
      writesDisabled={false}
      onChanged={() => undefined}
      onOpenNode={() => undefined}
      onOpenChat={() => undefined}
    />
    <AgentChatView
      graphTarget={{ kind: "main" }}
      project={project}
      tasks={[]}
      historyMessages={
        [
          {
            message_id: "answer",
            operation_id: "answer-task",
            role: "assistant",
            text: reply,
            timestamp: "2026-01-01T00:00:00Z",
            native_session_id: null,
            provider: "codex",
            execution_machine: "local",
            mode: "discuss",
            trigger: "human",
          },
        ] as never
      }
      chatId="chat"
      presentation={location.search === "?coach" ? "workspace" : "floating"}
      withoutCode={location.search === "?coach"}
      onStartTask={async () => undefined}
      onInspectTask={() => undefined}
      onOpenInbox={() => undefined}
      onRepairGraphUpdate={async () => undefined}
      onNewSession={() => undefined}
      onClose={() => undefined}
      onResumeTask={() => undefined}
      onRetryTask={() => undefined}
    />
    <ArtifactViewer />
  </ResourceRuntime>,
);
