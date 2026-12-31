import { LoaderCircle, TriangleAlert } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AgentHeader } from "../chat/AgentHeader";
import { chatResourceProfile, chatsResourceKey, chatsResourceProfile } from "../chat/chatResources";
import {
  conversationAgentStatus,
  groupChatConversations,
  retryRefillsComposer,
} from "../chat/chatWorkspace";
import { ConversationView } from "../chat/ConversationView";
import type { SendOrchestratorMessage } from "../chat/OrchestratorComposer";
import { sendEpisodeMessage } from "../core/api";
import { errorMessage } from "../core/errors";
import { resourceKeyId } from "../core/resourceStore";
import type { AgentTask, Episode, GraphTargetRef, WatcherRecord } from "../core/types";
import { useRefreshRuntime, useResource } from "../core/useResource";
import { useEpisodeActions } from "../experiments/episodeActions";
import { episodesProfile, watchersProfile } from "../experiments/episodeResources";
import { buildGlossaryIndex } from "../graph/glossary";
import { projectGraphMutationsDisabled } from "../graph/graphAuthority";
import { graphProfile } from "../graph/graphResources";
import {
  markShownChatRead,
  recoverGraphUpdate,
  refreshProjectTask,
  restoreProjectChat,
  startProjectTask,
  stopProjectWatcher,
} from "./projectTaskActions";
import { selectTasks, taskProgressProfile, taskStatusProfile } from "./taskResources";
import type { OpenRun } from "./useOpenRun";

const NO_WATCHERS: WatcherRecord[] = [];
const NO_UNREAD: ReadonlySet<string> = new Set();

function RunPlaceholder({
  leading,
  title,
  failure,
}: {
  leading: ReactNode;
  title: string;
  failure: string | null;
}) {
  return (
    <section className="chat-dock workspace" aria-label={title || "Run"}>
      <AgentHeader leading={leading} title={<strong>{title}</strong>} chips={null} menu={null} />
      {failure ? (
        <p className="agent-list-error" role="alert">
          <TriangleAlert size={14} /> {failure}
        </p>
      ) : (
        <p className="agent-rail-loading" role="status">
          <LoaderCircle className="spin" size={16} />
        </p>
      )}
    </section>
  );
}

/** A run's own conversation, or any other project chat, on the Space's Agent page. */
export function AgentRunView({
  run,
  actorId,
  leading,
}: {
  run: OpenRun;
  actorId: string | null;
  leading: ReactNode;
}) {
  if (!run.chat)
    return (
      <RunPlaceholder
        leading={leading}
        title=""
        failure={run.error ? `This run could not be opened: ${errorMessage(run.error)}` : null}
      />
    );
  return (
    <RunConversation
      projectId={run.route.projectId}
      chatId={run.chat.chatId}
      target={run.chat.target}
      episode={run.episode}
      actorId={actorId}
      leading={leading}
    />
  );
}

function RunConversation({
  projectId,
  chatId,
  target,
  episode,
  actorId,
  leading,
}: {
  projectId: string;
  chatId: string | null;
  target: GraphTargetRef;
  episode: Episode | null;
  actorId: string | null;
  leading: ReactNode;
}) {
  const { store, scheduler } = useRefreshRuntime();
  const apiBase = `/api/projects/${encodeURIComponent(projectId)}`;
  const owner = "space-run:conversation";
  const graph = useResource(owner, graphProfile(projectId, target), undefined, true);
  const chats = useResource(owner, chatsResourceProfile(projectId, apiBase), undefined, true);
  const status = useResource(owner, taskStatusProfile(projectId), undefined, true);
  const progress = useResource(owner, taskProgressProfile(projectId), undefined, true);
  const watchers = useResource(owner, watchersProfile(projectId, target), undefined, true);
  const summary = chats.value?.summaries.find((item) => item.chat_id === chatId);
  const transcript = useResource(
    owner,
    chatId && summary?.message_count
      ? chatResourceProfile(projectId, target, chatId, apiBase)
      : null,
    undefined,
    true,
  );
  const title = episode?.presentation.title ?? summary?.title ?? "";
  const project = graph.value ?? null;
  const reads = chats.value?.reads ?? null;
  const tasks = useMemo(
    () => selectTasks(status.value, progress.value),
    [status.value, progress.value],
  );
  const nodes = project?.graph.nodes;
  const conversation = useMemo(() => {
    if (!chats.value || !status.value || !nodes) return null;
    const nodeTitles = Object.fromEntries(
      Object.values(nodes).map((node) => [node.id, node.title]),
    );
    return (
      groupChatConversations(chats.value.summaries, tasks, nodeTitles, title, [], target).find(
        (item) => item.chatId === chatId,
      ) ?? null
    );
  }, [chats.value, status.value, nodes, tasks, title, target, chatId]);
  const glossaryIndex = useMemo(
    () => buildGlossaryIndex(project?.graph.glossary ?? {}),
    [project?.graph.glossary],
  );
  const [notice, setNotice] = useState<string | null>(null);
  const [composerRetry, setComposerRetry] = useState<AgentTask | null>(null);
  const [episodeAction, setEpisodeAction] = useState<string | null>(null);
  const episodeActions = useEpisodeActions(projectId);
  const refusedReads = useRef(new Set<string>());
  useEffect(() => {
    if (!chatId || !reads) return;
    markShownChatRead(store, projectId, chatId, tasks, reads, refusedReads.current).catch(
      (failure: unknown) => setNotice(`Chat could not be marked read: ${errorMessage(failure)}`),
    );
  }, [store, projectId, chatId, tasks, reads]);

  if (!project || !conversation) {
    const failed = graph.error ?? chats.error ?? status.error;
    const loaded = project && chats.value && status.value;
    return (
      <RunPlaceholder
        leading={leading}
        title={title}
        failure={
          failed
            ? `This run could not be opened: ${errorMessage(failed)}`
            : loaded
              ? episode
                ? "This run has no conversation yet."
                : "This chat is not in the project."
              : null
        }
      />
    );
  }
  const report = (action: Promise<unknown>) =>
    void action.then(
      () => setNotice(null),
      (failure: unknown) => setNotice(errorMessage(failure)),
    );
  /** A refused control already shows its reason on its own turn. */
  const operate = (task: AgentTask, action: "resume" | "retry") =>
    void episodeActions.operateTask(task, action).catch(() => undefined);
  const messageOrchestrator: SendOrchestratorMessage = async (
    episodeId,
    body,
    turns,
    requestId,
  ) => {
    if (episodeAction) return;
    setEpisodeAction(`message:${episodeId}`);
    try {
      await sendEpisodeMessage(apiBase, episodeId, body, turns, requestId);
      store.invalidate(resourceKeyId(episodesProfile(projectId).key));
      scheduler.now();
    } finally {
      setEpisodeAction(null);
    }
  };
  return (
    <>
      <ConversationView
        project={project}
        actorId={actorId}
        conversation={conversation}
        graphTarget={target}
        nodes={project.graph.nodes}
        glossaryIndex={glossaryIndex}
        title={<strong>{title}</strong>}
        headerState={conversationAgentStatus(conversation, NO_UNREAD).state}
        tasks={tasks}
        watchers={watchers.value ?? NO_WATCHERS}
        history={transcript.value?.messages}
        archived={reads?.archived.includes(conversation.chatId) ?? false}
        reloadThreads={() => store.refresh(resourceKeyId(chatsResourceKey(projectId)))}
        onRestore={() => report(restoreProjectChat(store, projectId, conversation.chatId))}
        episode={episode?.mode === "auto_research" ? episode : null}
        episodeAction={episodeAction}
        onSendOrchestratorMessage={messageOrchestrator}
        graphChangesDisabled={projectGraphMutationsDisabled(project)}
        onStartTask={(kind, request, requestId, chatTarget = target) =>
          startProjectTask(
            store,
            projectId,
            kind,
            request,
            requestId ?? crypto.randomUUID(),
            chatTarget,
          )
        }
        onResumeTask={(task) => operate(task, "resume")}
        onRetryTask={(task) =>
          retryRefillsComposer(task) ? setComposerRetry(task) : operate(task, "retry")
        }
        composerRetry={composerRetry}
        onComposerRetryTaken={() => setComposerRetry(null)}
        onRefreshTask={(operationId) => refreshProjectTask(store, projectId, operationId)}
        onRepairGraphUpdate={async (operationId, action = "repair") => {
          await recoverGraphUpdate(store, projectId, operationId, action);
          scheduler.now();
        }}
        onStopWatcher={(watcherId) =>
          report(stopProjectWatcher(store, projectId, target, watcherId))
        }
        leading={leading}
      />
      {notice && (
        <button className="toast error" type="button" onClick={() => setNotice(null)}>
          {notice}
        </button>
      )}
    </>
  );
}
