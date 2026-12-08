import { ChevronDown, MessageSquare } from "lucide-react";
import { useState, type MouseEvent, type ReactNode } from "react";
import {
  AgentCardsUnavailable,
  askedChatCard,
  ChatCardView,
  proposalChatCard,
  relayedChatCards,
  type ChatCard,
} from "../agents/ApprovalCardStack";
import { needsYouCardCount, unsettleAgentCard, type useAgentCards } from "../agents/useAgentCards";
import { EpisodePlanDraftProvider } from "../agents/EpisodePlanCard";
import { isParkedPlan } from "../agents/planCards";
import { TaskCard } from "../agents/TaskCard";
import { QuestionCard } from "../chat/QuestionCard";
import { MAIN_GRAPH, projectViewHash } from "../core/graphTarget";
import { BranchTag } from "../core/BranchTag";
import type { AgentQuestion, GraphTargetRef, ProposalCardView } from "../core/types";
import type { GlossaryIndex } from "./glossary";
import { SmoothHeight } from "../ui/SmoothHeight";
import "./projectCardInbox.css";

type InboxCards = ReturnType<typeof useAgentCards>;

interface InboxItem {
  card: ChatCard;
  parked: boolean;
  chat: { id: string; title: string } | null;
  /** A branch card's graph; main cards and other kinds leave it out. */
  branch: { target: GraphTargetRef; name: string | null } | null;
}

function chatOf(question: AgentQuestion & { chat_title?: string | null }) {
  return question.owner_kind === "chat" && question.chat_title
    ? { id: question.owner_id, title: question.chat_title }
    : null;
}

function proposalChat(view: ProposalCardView) {
  return view.thread_id && view.chat_title ? { id: view.thread_id, title: view.chat_title } : null;
}

/** Every card the project's Inbox lists, newest first. */
function inboxItems(cards: InboxCards): InboxItem[] {
  const items: InboxItem[] = [
    ...cards.proposals.map((view) => ({
      card: proposalChatCard(view, false, null),
      parked: view.parked,
      chat: proposalChat(view),
      branch:
        view.graph_target.kind === "branch"
          ? { target: view.graph_target, name: view.branch_name }
          : null,
    })),
    ...cards.asked.map((question) => ({
      card: askedChatCard(question, null),
      parked: false,
      chat: chatOf(question),
      branch: null,
    })),
    ...relayedChatCards(cards.plans, [], cards.questions).map((card) => ({
      card,
      parked: card.kind === "plan" && isParkedPlan(card.question),
      chat:
        card.kind === "question"
          ? chatOf({ ...card.question, chat_title: card.question.source_label })
          : card.kind === "plan"
            ? chatOf(card.question)
            : null,
      branch: null,
    })),
  ];
  const time = (item: InboxItem) => Date.parse(item.card.at) || 0;
  return items.sort((a, b) => time(b) - time(a));
}

function ChatSource({
  projectId,
  chat,
  target,
  onOpenChat,
}: {
  projectId: string;
  chat: { id: string; title: string };
  target: GraphTargetRef;
  onOpenChat: (chatId: string) => void;
}) {
  return (
    <a
      className="inbox-card-source"
      href={projectViewHash(projectId, target, "chats", { chatId: chat.id })}
      onClick={(event: MouseEvent) => {
        if (target.kind !== "main") return;
        event.preventDefault();
        onOpenChat(chat.id);
      }}
    >
      <MessageSquare size={13} aria-hidden="true" />
      <span>{chat.title}</span>
    </a>
  );
}

/**
 * The project's Needs you list: the same Proposal, plan and question cards every chat
 * shows, newest first, each under the chat it came from. Parked cards fold away below.
 */
export function ProjectCardInbox({
  projectId,
  cards,
  actorId,
  glossaryIndex,
  onOpenChat,
}: {
  projectId: string;
  cards: InboxCards;
  actorId: string | null;
  glossaryIndex: GlossaryIndex;
  onOpenChat: (chatId: string) => void;
}) {
  const [parkedOpen, setParkedOpen] = useState(false);
  const items = inboxItems(cards);
  const open = items.filter((item) => !item.parked);
  const parked = items.filter((item) => item.parked);
  const changed = () => cards.refetch();
  const renderPlanCard = (question: AgentQuestion) => (
    <TaskCard
      question={question}
      run={null}
      actorId={actorId}
      glossaryIndex={glossaryIndex}
      onChanged={changed}
    />
  );
  const render = (item: InboxItem): ReactNode => (
    <div className="inbox-card" key={item.card.key}>
      {(item.chat || item.branch) && (
        <div className="inbox-card-from">
          {item.chat && (
            <ChatSource
              projectId={projectId}
              chat={item.chat}
              target={item.branch?.target ?? MAIN_GRAPH}
              onOpenChat={onOpenChat}
            />
          )}
          {item.branch && (
            <BranchTag
              refs={null}
              target={item.branch.target}
              name={item.branch.name ?? undefined}
            />
          )}
        </div>
      )}
      {item.card.kind === "question" ? (
        <QuestionCard
          question={item.card.question}
          apiBase={`/api/projects/${encodeURIComponent(item.card.question.project_id)}`}
          onSettle={(action) => cards.settle(item.card, action === "answer")}
          onRollback={() => unsettleAgentCard(item.card.key)}
          onResolved={() => void changed()}
        />
      ) : (
        <ChatCardView
          card={item.card}
          onSettled={cards.settle}
          onChanged={changed}
          renderPlanCard={renderPlanCard}
        />
      )}
    </div>
  );
  if (cards.unavailable) return <AgentCardsUnavailable />;
  if (items.length === 0) return null;
  return (
    <EpisodePlanDraftProvider questionIds={cards.plans.map((question) => question.question_id)}>
      {open.length > 0 && (
        <section className="inbox-cards" aria-label="Needs you">
          <header className="rail-heading">
            <h2>Needs you</h2>
            <span className="count-badge">{needsYouCardCount(cards)}</span>
          </header>
          {open.map(render)}
        </section>
      )}
      {parked.length > 0 && (
        <SmoothHeight>
          <section className="inbox-cards parked" aria-label="Parked">
            <header className="rail-heading">
              <h2>
                <button
                  type="button"
                  className="inbox-fold"
                  aria-expanded={parkedOpen}
                  onClick={() => setParkedOpen(!parkedOpen)}
                >
                  <ChevronDown size={16} aria-hidden="true" />
                  Parked
                </button>
              </h2>
              <span className="count-badge">{parked.length}</span>
            </header>
            {parkedOpen && parked.map(render)}
          </section>
        </SmoothHeight>
      )}
    </EpisodePlanDraftProvider>
  );
}
