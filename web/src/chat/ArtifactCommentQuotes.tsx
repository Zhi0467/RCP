import { File, SquareDashed } from "lucide-react";
import type { SentComments } from "../agents/agentTasks";
import type { DockedThread } from "../comments/react/CommentDock";
import type { ChatArtifactComments } from "../core/types";

/** The send the composer makes at Enter, shown before the backend admits it. */
export function sentCommentsAtSend(
  message: string,
  threads: readonly DockedThread[],
): SentComments {
  return {
    message,
    quotes: threads.map((thread) => ({
      quote: thread.quote.split(/\s+/).filter(Boolean).join(" "),
      comment: thread.text,
    })),
  };
}

/** The free text before the numbered comments, or null when the message is not their composition. */
export function artifactCommentLead(text: string, comments: ChatArtifactComments): string | null {
  // Admission composes the turn as any free text, then "Comment N: …" per selection.
  const numbered = comments.quotes
    .map((quote, index) => `Comment ${index + 1}: ${quote.comment.trim()}`)
    .join("\n\n");
  return text.endsWith(numbered) ? text.slice(0, text.length - numbered.length).trim() : null;
}

/** A human turn's artifact comments, each under what it was drawn on. */
export function ArtifactCommentQuotes({
  lead,
  comments,
  onOpen,
}: {
  lead: string;
  comments: ChatArtifactComments;
  onOpen: () => void;
}) {
  return (
    <>
      {comments.name && (
        <button type="button" className="chat-input-reference" onClick={onOpen}>
          <File size={14} aria-hidden="true" />
          <strong>{comments.name}</strong>
        </button>
      )}
      {lead && <span className="agent-chat-view-text">{lead}</span>}
      <details className="chat-artifact-comment-send">
        <summary>
          Sent {comments.quotes.length} comment{" "}
          {comments.quotes.length === 1 ? "thread" : "threads"}
        </summary>
        <ol className="chat-artifact-comments">
          {comments.quotes.map((quote, index) => (
            <li key={index}>
              <blockquote>
                {quote.kind === "box" && <SquareDashed size={12} aria-hidden="true" />}
                {quote.kind === "box" ? quote.quote || "Selected area" : quote.quote}
              </blockquote>
              <span className="agent-chat-view-text">{quote.comment.trim()}</span>
            </li>
          ))}
        </ol>
      </details>
    </>
  );
}

/** A human turn's text-sent comments: each quote on one line, the member's words under it. */
export function SentCommentQuotes({ comments }: { comments: SentComments }) {
  return (
    <>
      {comments.message && <span className="agent-chat-view-text">{comments.message}</span>}
      <ol className="chat-sent-comments">
        {comments.quotes.map((quote, index) => (
          <li key={index}>
            {quote.quote && <blockquote title={quote.quote}>{quote.quote}</blockquote>}
            <span className="agent-chat-view-text">{quote.comment.trim()}</span>
          </li>
        ))}
      </ol>
    </>
  );
}
