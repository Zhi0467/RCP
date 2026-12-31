import { useMemo, type ReactNode } from "react";
import { useAgentLinks } from "../agents/spaceAgentLinks";
import { graphTargetKey, MAIN_GRAPH, projectViewHash, sameGraphTarget } from "../core/graphTarget";
import type {
  AgentTask,
  ChatMessage,
  Episode,
  GraphNode,
  GraphTargetRef,
  GraphUpdateRecovery,
  ProjectSnapshot,
  WatcherRecord,
} from "../core/types";
import { useResource } from "../core/useResource";
import { watchersProfile } from "../experiments/episodeResources";
import { buildGlossaryIndex, type GlossaryIndex } from "../graph/glossary";
import { AgentChatView } from "./AgentChatView";
import type { ChatHeaderAction } from "./ChatHeaderMenu";
import {
  orchestratorCanUnlock,
  orchestratorChatTurns,
  type ChatConversation,
  type StartConversationTask,
} from "./chatWorkspace";
import { OrchestratorComposer, type SendOrchestratorMessage } from "./OrchestratorComposer";

const NO_NODES: Record<string, GraphNode> = {};
const NO_WATCHERS: WatcherRecord[] = [];
const NO_GLOSSARY = buildGlossaryIndex({});

interface Props {
  project: ProjectSnapshot;
  actorId: string | null;
  conversation: ChatConversation;
  /** The graph `nodes`, `glossaryIndex` and `watchers` were read from. */
  graphTarget: GraphTargetRef;
  nodes: Record<string, GraphNode>;
  glossaryIndex: GlossaryIndex;
  title: ReactNode;
  headerActions?: readonly ChatHeaderAction[];
  headerState?: string;
  tasks: AgentTask[];
  watchers: WatcherRecord[];
  history?: ChatMessage[];
  archived: boolean;
  /** Reloads the list a branched chat must be on before it opens. */
  reloadThreads?: () => Promise<unknown>;
  onRestore: () => void;
  /** The run the conversation belongs to, which an orchestrator's composer messages. */
  episode: Episode | null;
  episodeAction: string | null;
  onSendOrchestratorMessage?: SendOrchestratorMessage;
  graphChangesDisabled: boolean;
  onStartTask: StartConversationTask;
  onResumeTask: (task: AgentTask) => void;
  onRetryTask: (task: AgentTask) => void;
  composerRetry: AgentTask | null;
  onComposerRetryTaken: () => void;
  onRefreshTask: (taskId: string) => Promise<AgentTask>;
  onInspectTask?: (taskId: string) => void;
  onOpenInbox?: () => void;
  onRepairGraphUpdate: (taskId: string, action?: GraphUpdateRecovery) => Promise<void>;
  onOpenNode?: (nodeId: string) => void;
  onStopWatcher?: (watcherId: string) => void;
  onNewSession?: () => void;
  leading?: ReactNode;
}

/**
 * One project conversation as Agents and the Space's Agent page both show it: an
 * orchestrator with its own composer, or any other chat on its own graph. The view's
 * nodes and watchers cover its own graph, so an orchestrator listed from another graph
 * takes no nodes and reads its branch's watchers. While its chain runs its turns are the
 * orchestrator's; once it ends it takes ordinary chat turns on the chain's branch.
 */
export function ConversationView({
  conversation,
  graphTarget,
  nodes,
  glossaryIndex,
  title,
  tasks,
  watchers,
  history,
  episode,
  episodeAction,
  onSendOrchestratorMessage,
  onStartTask,
  onNewSession,
  ...view
}: Props) {
  const links = useAgentLinks();
  const projectId = view.project.id;
  const ownTarget = conversation.graphTarget ?? MAIN_GRAPH;
  const offGraph = !sameGraphTarget(ownTarget, graphTarget);
  const orchestrator = conversation.conversationKind === "auto_research";
  const offGraphWatchers = useResource(
    `${projectId}:orchestrator-watcher-view`,
    orchestrator && offGraph
      ? watchersProfile(projectId, ownTarget, { ownTargetOnly: true })
      : null,
  );
  const orchestratorTurns = useMemo(
    () => (orchestrator ? orchestratorChatTurns(conversation, history ?? []) : null),
    [orchestrator, conversation, history],
  );
  const runId = conversation.orchestratorEpisodeId;
  const orchestratorHref =
    links.inSpace && runId
      ? links.run(
          `#/projects/${encodeURIComponent(projectId)}/targets/${encodeURIComponent(graphTargetKey(ownTarget))}/episode/${encodeURIComponent(runId)}`,
        )
      : projectViewHash(
          projectId,
          ownTarget,
          "execution",
          runId ? { autoResearchEpisodeId: runId } : {},
        );
  const refusal = conversation.humanTurnRefusal;
  const shared = {
    ...view,
    chatId: conversation.chatId,
    presentation: "workspace" as const,
    agentSetup: conversation.agentSetup,
    onClose: () => undefined,
  };
  if (orchestratorTurns)
    return (
      <AgentChatView
        key={conversation.chatId}
        {...shared}
        graphTarget={ownTarget}
        node={null}
        nodes={offGraph ? NO_NODES : nodes}
        glossaryIndex={offGraph ? NO_GLOSSARY : glossaryIndex}
        header={title}
        tasks={orchestratorTurns.tasks}
        historyMessages={orchestratorTurns.history}
        watchers={offGraph ? (offGraphWatchers.value ?? NO_WATCHERS) : watchers}
        readOnly={!episode || Boolean(refusal)}
        questionEpisodeId={episode?.episode_id}
        runEpisode={episode}
        readOnlyNotice={
          episode && refusal && onSendOrchestratorMessage ? (
            <OrchestratorComposer
              episode={episode}
              busyAction={episodeAction}
              onSendMessage={onSendOrchestratorMessage}
            />
          ) : undefined
        }
        onStartTask={(kind, request, requestId) => onStartTask(kind, request, requestId, ownTarget)}
        onNewSession={onNewSession && (() => undefined)}
      />
    );
  if (offGraph) return null;
  const child = conversation.conversationKind === "auto_research_child";
  return (
    <AgentChatView
      key={conversation.chatId}
      {...shared}
      graphTarget={graphTarget}
      node={conversation.nodeId ? (nodes[conversation.nodeId] ?? null) : null}
      nodes={nodes}
      glossaryIndex={glossaryIndex}
      conversationTitle={conversation.kind === "node_chat" ? conversation.title : undefined}
      header={
        <>
          {title}
          {child && (
            <a className="button compact conversation-header-orchestrator" href={orchestratorHref}>
              Orchestrator
            </a>
          )}
        </>
      }
      tasks={tasks}
      watchers={watchers}
      historyMessages={history}
      origin={conversation.origin}
      readOnly={Boolean(refusal)}
      allowArtifactComments={child}
      readOnlyNotice={
        refusal ? (
          <div className="chat-composer" role="status">
            <p>{refusal.detail}</p>
            {orchestratorCanUnlock(refusal) && (
              <a className="button compact" href={orchestratorHref}>
                Message orchestrator
              </a>
            )}
          </div>
        ) : undefined
      }
      onStartTask={onStartTask}
      onNewSession={onNewSession}
    />
  );
}
