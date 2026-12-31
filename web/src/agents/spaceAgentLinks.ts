import { createContext, useContext } from "react";
import { agentThreadHash, spaceChatLink, spaceRunLink } from "./agentThreadModel";

/** The threads the Space's Agent page lists; null inside a project, whose links stay there. */
export const SpaceAgentPageContext = createContext<ReadonlySet<string> | null>(null);

/** Where an agent's links lead: the Space's Agent page keeps runs and chats on itself. */
export function useAgentLinks() {
  const threads = useContext(SpaceAgentPageContext);
  return {
    inSpace: threads !== null,
    run: (link: string) => (threads ? spaceRunLink(link) : link),
    chat: (chatId: string, link: string, turnId?: string) =>
      !threads ? link : threads.has(chatId) ? agentThreadHash(chatId, turnId) : spaceChatLink(link),
  };
}
