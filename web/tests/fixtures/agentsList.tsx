import { ResourceRuntime } from "./resourceRuntime";
import { useState } from "react";
import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import { ChatsWorkspace } from "../../src/chat/ChatsWorkspace";
import { buildGlossaryIndex } from "../../src/graph/glossary";
import type { ChatConversation } from "../../src/chat/chatWorkspace";
import type { AgentTask, ChatTranscript, ProjectSnapshot } from "../../src/core/types";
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
  run_on: "local",
  provider_readiness: {
    local: {
      codex: {
        provider: "codex",
        label: "Codex",
        installed: true,
        authenticated: true,
        models: new URLSearchParams(location.search).has("effortless")
          ? [{ id: "plain", label: "Plain", reasoning: [], default_reasoning: "" }]
          : [],
      },
    },
  },
  repositories: [],
  project_truth_scope: [],
  machines: [{ alias: "local", host: null }],
} as unknown as ProjectSnapshot;

const turn = (chatId: string, provider: string, label: string) =>
  ({
    operation_id: `turn-${chatId}`,
    project_id: "project",
    kind: "project_chat",
    status: chatId === "Working chat" ? "running" : "succeeded",
    active: chatId === "Working chat",
    settled: chatId !== "Working chat",
    finished: chatId !== "Working chat",
    elapsed_seconds: 120,
    request: { chat_id: chatId, provider },
    provider_label: label,
    authorized_by: { space_id: "space", user_id: "ada", display_name: "Ada" },
    created_at: "2026-10-01T00:00:00Z",
    updated_at: "2026-10-01T00:00:00Z",
  }) as unknown as AgentTask;
const conversations: ChatConversation[] = [
  ["Claude chat", "claude", "Claude"],
  ["Codex chat", "codex", "Codex"],
  ["Archived chat", "custom", "Custom agent"],
  ["Working chat", "claude", "Claude"],
].map(([title, provider, label]) => ({
  chatId: title,
  title,
  kind: "project_chat",
  nodeId: null,
  tasks: [turn(title, provider, label)],
  updatedAt: new Date().toISOString(),
  conversationKind: "chat" as const,
}));
if (new URLSearchParams(location.search).has("inventory")) {
  conversations.push({
    chatId: "branch-chat",
    title: "Branch conversation",
    kind: "project_chat",
    nodeId: null,
    tasks: [],
    updatedAt: new Date().toISOString(),
    graphTarget: { kind: "branch", branch_id: "branch-one" },
    conversationKind: "auto_research_child",
    orchestratorEpisodeId: "parent-one",
  });
}
if (new URLSearchParams(location.search).has("stopped")) {
  const settled = (chatId: string, state: Record<string, unknown>) => ({
    chatId,
    title: chatId,
    kind: "project_chat" as const,
    nodeId: null,
    tasks: [{ ...turn(chatId, "codex", "Codex"), ...state } as unknown as AgentTask],
    updatedAt: new Date().toISOString(),
    conversationKind: "chat" as const,
  });
  conversations.push(
    settled("Stopped chat", {
      status: "paused",
      settled: false,
      paused: true,
      can_resume: true,
      status_label: "Paused at checkpoint",
      status_message: "Provider process paused.",
    }),
    settled("Failed chat", {
      status: "failed",
      failed: true,
      can_retry: true,
      status_label: "Failed",
      error: "The provider exited before answering.",
      status_message: "The provider exited before answering.",
    }),
  );
}
const chatTranscripts = new Map<string, ChatTranscript>(
  conversations.map((conversation) => [
    conversation.chatId,
    {
      chat_id: conversation.chatId,
      kind: conversation.kind,
      node_id: null,
      title: conversation.title,
      updated_at: conversation.updatedAt,
      message_count: 0,
      last_message_preview: "",
      messages: conversation.tasks
        .filter((task) => task.failed)
        .map((task) => ({
          message_id: `${task.operation_id}:human`,
          operation_id: task.operation_id,
          role: "user",
          text: "Say hi",
          turn_outcome: null,
        })) as unknown as ChatTranscript["messages"],
    },
  ]),
);

function Fixture() {
  const [selected, setSelected] = useState(
    new URLSearchParams(location.search).get("chat") ?? conversations[0].chatId,
  );
  const [board, setBoard] = useState(new URLSearchParams(location.search).has("board"));
  return (
    <main style={{ height: "100vh" }}>
      <ChatsWorkspace
        project={project}
        conversations={conversations}
        selectedChatId={selected}
        board={board}
        onBoardChange={setBoard}
        nodes={{}}
        graphTarget={{ kind: "main" }}
        glossaryIndex={buildGlossaryIndex({})}
        tasks={conversations.flatMap((conversation) => conversation.tasks)}
        watchers={[]}
        graphChangesDisabled={false}
        unreadChatIds={new Set()}
        chatTranscripts={chatTranscripts}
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
      />
    </main>
  );
}

const root = createRoot(document.getElementById("root")!);
root.render(
  <ResourceRuntime>
    <Fixture />
  </ResourceRuntime>,
);

/** Leaves and reopens Agents, as switching project tabs does. */
export function remountAgents() {
  flushSync(() => root.render(<></>));
  root.render(
    <ResourceRuntime>
      <Fixture />
    </ResourceRuntime>,
  );
}
