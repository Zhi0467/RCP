import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { answerQuestion, dismissQuestion, sendBackQuestion } from "../core/api";
import { askedLabel } from "../agents/agentThreadModel";
import { MarkdownAnswer } from "../core/chatMarkdown";
import {
  canSubmitQuestion,
  questionIsOpen,
  questionNeedsHuman,
  toggleQuestionChoice,
} from "./questions";
import type { AgentQuestion } from "../core/types";

/** When a card was asked, at the end of its header. */
export function AskedTime({ at }: { at: string }) {
  if (Number.isNaN(Date.parse(at))) return null;
  return (
    <time className="card-asked" dateTime={at}>
      {askedLabel(at, new Date())}
    </time>
  );
}

type QuestionDraft = { text: string; choices: string[]; turns: string };

/** Unsent answers by question, so a card that unmounts keeps its draft. */
const drafts = new Map<string, QuestionDraft>();

/** The error of an answer that left its list at the tap and came back refused. */
const rolledBack = new Map<string, string>();

export type QuestionAction = "answer" | "dismiss" | "send-back";

export function QuestionCard({
  question: served,
  apiBase,
  onResolved,
  onSettle,
  onRollback,
  continueChat = false,
  origin,
}: {
  question: AgentQuestion;
  apiBase: string;
  onResolved: () => void;
  /** The tap, before the server answers: the list may take the card away at once. */
  onSettle?: (action: QuestionAction) => void;
  /** The server refused what `onSettle` predicted. */
  onRollback?: () => void;
  continueChat?: boolean;
  /** Where a relayed question came from, after its state. */
  origin?: ReactNode;
}) {
  const labelId = useId();
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<{ from: AgentQuestion; shown: Partial<AgentQuestion> } | null>(
    null,
  );
  const question = sent && (busy || sent.from === served) ? { ...served, ...sent.shown } : served;
  const draft = drafts.get(question.question_id);
  const [text, setText] = useState(draft?.text ?? "");
  const [choices, setChoices] = useState<string[]>(draft?.choices ?? []);
  const [error, setError] = useState<string | null>(
    () => rolledBack.get(served.question_id) ?? null,
  );
  useEffect(() => {
    rolledBack.delete(served.question_id);
  });
  const [turns, setTurns] = useState(draft?.turns ?? "3");
  useEffect(() => {
    drafts.set(question.question_id, { text, choices, turns });
  }, [question.question_id, text, choices, turns]);
  // A retry reuses its request id while the turns asked are unchanged.
  const continuation = useRef<{ turns: number; id: string } | null>(null);
  const open = questionNeedsHuman(question);
  const withAgent =
    questionIsOpen(question) && !question.withdrawn_readonly && question.held_by === "parent";
  // The ended episode's last open card carries the turns its answer adds.
  const addsTurns = question.answer_continues === "turns";
  const parsedTurns = Number(turns);
  const turnsValid = Number.isSafeInteger(parsedTurns) && parsedTurns >= 1;
  const answerBlocked = question.answer_continues === "ending" || (addsTurns && !turnsValid);
  const submitBlocked = busy || answerBlocked || !canSubmitQuestion(question, text, choices);
  const disabled = busy || !question.can_answer;
  async function resolve(action: QuestionAction, selection = choices) {
    if (
      busy ||
      (action === "answer" && (answerBlocked || !canSubmitQuestion(question, text, selection)))
    )
      return;
    setBusy(true);
    setError(null);
    setSent({
      from: served,
      shown:
        action === "answer"
          ? { state: "answered", answer: text || null, chosen_choices: selection }
          : action === "dismiss"
            ? { state: "dismissed" }
            : { held_by: "parent" },
    });
    onSettle?.(action);
    try {
      if (action === "answer") {
        if (addsTurns && continuation.current?.turns !== parsedTurns)
          continuation.current = { turns: parsedTurns, id: crypto.randomUUID() };
        await answerQuestion(apiBase, question.question_id, {
          answer: text,
          choices: selection,
          ...(addsTurns && continuation.current
            ? {
                invocation_ceiling: continuation.current.turns,
                request_id: continuation.current.id,
              }
            : {}),
        });
      } else if (action === "dismiss") await dismissQuestion(apiBase, question.question_id);
      else await sendBackQuestion(apiBase, question.question_id);
      drafts.delete(question.question_id);
      rolledBack.delete(question.question_id);
      onResolved();
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setSent(null);
      setError(message);
      if (onRollback) {
        rolledBack.set(question.question_id, message);
        onRollback();
      }
    } finally {
      setBusy(false);
    }
  }
  return (
    <section
      className="question-card"
      tabIndex={-1}
      aria-labelledby={labelId}
      data-question-id={question.question_id}
      data-agent-waiting={open && question.agent_waiting}
      data-needs-you={open || undefined}
      data-question-state={
        question.withdrawn_readonly ? "ended" : withAgent ? "with-agent" : question.state
      }
    >
      <header className="question-header">
        <span className="question-state">
          {question.withdrawn_readonly
            ? "Episode ended"
            : open
              ? question.agent_waiting
                ? "Agent is waiting"
                : "Needs you"
              : withAgent
                ? "With the agent"
                : question.state === "answered"
                  ? "Answered"
                  : "Dismissed"}
        </span>
        {origin}
        <AskedTime at={question.created_at} />
        {open && question.can_send_back && (
          <button
            className="question-dismiss"
            type="button"
            title="Return this to the agent that started the run"
            disabled={busy}
            onClick={() => void resolve("send-back")}
          >
            Send back
          </button>
        )}
        {open && (
          <button
            className="question-dismiss"
            type="button"
            disabled={busy}
            onClick={() => void resolve("dismiss")}
          >
            Dismiss
          </button>
        )}
      </header>
      <div id={labelId} className="question-text chat-markdown">
        <MarkdownAnswer text={question.question} />
      </div>
      {question.handed_by === "rcp" && (
        <span
          className="question-unreviewed"
          title="The agent did not answer in time, so RCP handed this to you"
        >
          Not reviewed by the agent
        </span>
      )}
      {(question.details || question.asked_question) && (
        <details className="question-more">
          <summary>Details</summary>
          <div className="question-more-body">
            {question.details && (
              <div className="chat-markdown">
                <MarkdownAnswer text={question.details} />
              </div>
            )}
            {question.asked_question && (
              <div className="question-asked">
                <span className="question-asked-label">Original question</span>
                <div className="chat-markdown">
                  <MarkdownAnswer text={question.asked_question} />
                </div>
                {question.asked_details && (
                  <div className="chat-markdown">
                    <MarkdownAnswer text={question.asked_details} />
                  </div>
                )}
              </div>
            )}
          </div>
        </details>
      )}
      {open ? (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void resolve("answer");
          }}
        >
          {question.choices.length > 0 && (
            <div className="question-choices">
              {question.choices.map((choice, index) => (
                <button
                  key={choice}
                  className="question-choice"
                  type="button"
                  disabled={disabled || (!question.multiple && answerBlocked)}
                  aria-pressed={question.multiple ? choices.includes(choice) : undefined}
                  onClick={() =>
                    question.multiple
                      ? setChoices(toggleQuestionChoice(choices, choice))
                      : void resolve("answer", [choice])
                  }
                >
                  <span className="question-choice-key" aria-hidden="true">
                    {choiceKey(index)}
                  </span>
                  <span>{choice}</span>
                </button>
              ))}
            </div>
          )}
          <div className="question-actions">
            <textarea
              aria-label="Question answer"
              rows={1}
              value={text}
              disabled={disabled}
              onChange={(event) => setText(event.target.value)}
              onKeyDown={(event) => {
                if (
                  event.key !== "Enter" ||
                  !(event.metaKey || event.ctrlKey) ||
                  event.nativeEvent.isComposing
                )
                  return;
                event.preventDefault();
                if (!submitBlocked) void resolve("answer");
              }}
            />
            {addsTurns && (
              <label className="question-turns">
                Add turns
                <input
                  type="number"
                  min={1}
                  step={1}
                  aria-label="Turns this answer adds"
                  value={turns}
                  disabled={disabled}
                  onChange={(event) => setTurns(event.target.value)}
                />
              </label>
            )}
            <button className="button primary compact" type="submit" disabled={submitBlocked}>
              {continueChat
                ? question.capability === "discuss"
                  ? "Answer and continue Discuss"
                  : "Answer and continue"
                : "Answer"}
            </button>
          </div>
        </form>
      ) : (
        <>
          {question.chosen_choices.length > 0 && (
            <ul>
              {question.chosen_choices.map((choice) => (
                <li key={choice}>{choice}</li>
              ))}
            </ul>
          )}
          {question.answer && <p className="question-answer">{question.answer}</p>}
          {(question.answered_by === "parent" || question.resolved_by) && (
            <span>
              {question.answered_by === "parent" ? "The agent" : question.resolved_by?.display_name}
              {question.resolved_at && (
                <>
                  {" "}
                  ·{" "}
                  <time dateTime={question.resolved_at}>
                    {new Date(question.resolved_at).toLocaleString()}
                  </time>
                </>
              )}
            </span>
          )}
        </>
      )}
      {error && <div role="alert">{error}</div>}
    </section>
  );
}

/** A, B, … Z, then 27, 28, …: a key the reader can name aloud. */
function choiceKey(index: number): string {
  return index < 26 ? String.fromCharCode(65 + index) : String(index + 1);
}
