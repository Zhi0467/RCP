import { CornerUpLeft } from "lucide-react";
import { agentThreadHash } from "../agents/agentThreadModel";
import { useAgentLinks } from "../agents/spaceAgentLinks";
import { projectViewHash } from "../core/graphTarget";
import type { ChatOrigin } from "../core/types";
import "./chatOrigin.css";

/** The first transcript line of a branched chat: a link back to the turn it came from. */
export function ChatOriginLink({
  projectId,
  origin,
}: {
  /** Null for a Space thread, whose source is another Space thread. */
  projectId: string | null;
  origin: ChatOrigin;
}) {
  const links = useAgentLinks();
  return (
    <a
      className="chat-origin-link"
      href={
        projectId
          ? links.chat(
              origin.source_chat_id,
              projectViewHash(projectId, origin.source_graph_target, "chats", {
                chatId: origin.source_chat_id,
                turnId: origin.source_operation_id,
              }),
              origin.source_operation_id,
            )
          : agentThreadHash(origin.source_chat_id, origin.source_operation_id)
      }
    >
      <CornerUpLeft size={12} aria-hidden="true" />
      {origin.source_title}
    </a>
  );
}
