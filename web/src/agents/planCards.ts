import type { AgentQuestion, ApprovalCard, ApprovalCardAction } from "../core/types";

export type AutoResearchAction = Extract<ApprovalCardAction, { kind: "auto_research" }>;
export type ExperimentStartAction = Extract<ApprovalCardAction, { kind: "experiment_start" }>;
export type PlanAction = ExperimentStartAction | AutoResearchAction;

export function planCardAction(card: ApprovalCard | null | undefined): PlanAction | null {
  return card?.action.kind === "experiment_start" || card?.action.kind === "auto_research"
    ? card.action
    : null;
}

/** Parked, not yet settled: the card's task view shows it in its one-line parked form. */
export function isParkedPlan(question: AgentQuestion): boolean {
  return question.card?.state === "parked" && !question.card.result;
}

/** Plan cards render in their turn's line; every other card keeps its usual place. */
export function isPlanCardQuestion(question: AgentQuestion): boolean {
  return planCardAction(question.card) !== null;
}
