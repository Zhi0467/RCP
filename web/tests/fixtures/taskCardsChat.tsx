import { activateProject, ResourceRuntime, store } from "./resourceRuntime";
import { useLayoutEffect } from "react";
import { createRoot } from "react-dom/client";
import { AgentChatView } from "../../src/chat/AgentChatView";
import { ArtifactViewer } from "../../src/artifacts/ArtifactViewer";
import { humanDraftStorageKey } from "../../src/graph/humanDraft";
import { NODE_ID, taskNode, taskProject, taskHistory, longTaskHistory } from "./taskCardsApi.mjs";
import "../../src/styles.css";

const search = new URLSearchParams(location.search);
const long = search.has("long");
const opensInPlace = search.has("open");
const fixtureWindow = window as unknown as { openedNodes: string[]; refreshAll: () => void };
fixtureWindow.openedNodes = [];
fixtureWindow.refreshAll = () => {
  for (const id of (store as unknown as { states: Map<string, unknown> }).states.keys())
    store.invalidate(id);
};
(window as unknown as { stagedKey: string | null }).stagedKey = humanDraftStorageKey(
  "alex",
  taskProject.id,
);

function Fixture() {
  useLayoutEffect(() => activateProject(taskProject.id), []);
  return (
    <main style={{ height: "100vh" }}>
      <AgentChatView
        graphTarget={{ kind: "main" }}
        project={taskProject as never}
        actorId="alex"
        tasks={[]}
        historyMessages={(long ? longTaskHistory : taskHistory) as never}
        conversationTitle="Alice"
        chatId="chat"
        presentation="workspace"
        onStartTask={async () => {
          throw new Error("No turn in this fixture");
        }}
        onInspectTask={() => undefined}
        onOpenInbox={() => undefined}
        onRepairGraphUpdate={async () => undefined}
        nodes={opensInPlace ? { [NODE_ID]: taskNode() as never } : undefined}
        onOpenNode={opensInPlace ? (nodeId) => fixtureWindow.openedNodes.push(nodeId) : undefined}
        onNewSession={() => undefined}
        onClose={() => undefined}
        onResumeTask={() => undefined}
        onRetryTask={() => undefined}
        onRefreshTask={async () => {
          throw new Error("No turn in this fixture");
        }}
      />
    </main>
  );
}

createRoot(document.getElementById("root")!).render(
  <ResourceRuntime>
    <Fixture />
    <ArtifactViewer />
  </ResourceRuntime>,
);
