import { createRoot } from "react-dom/client";
import { PanelRight } from "lucide-react";
import { ResourceRuntime } from "./resourceRuntime";
import { AgentHeader } from "../../src/chat/AgentHeader";
import { AgentStatusStrip } from "../../src/chat/AgentStatusStrip";
import { RunChip } from "../../src/chat/agentViewPieces";
import type { Episode, GraphNode } from "../../src/core/types";
import { episode as base } from "./campaigns.mjs";
import "../../src/styles.css";

const handoff = [
  "Compare four steering directions on all 62 LIBERO tasks: RUA, code, math, and random.",
  "Use the same base policy and the same α sweep (0.5, 1, 2, 4) for each direction, 3 seeds per task.",
  "Report success rate per suite (Spatial, Object, Goal, Long) with 95% CIs, and flag every task where random matches or beats RUA.",
  "Save per-task CSVs and one summary table under results/steering/.",
  "Stop after the sweep; do not tune α further.",
].join("\n");

const presentation = {
  ...base.presentation,
  title: "exp/steering",
  label: "Running",
  state_line: "Running · turn 3 of 4",
  tone: "running",
};

const experiment = {
  ...base,
  episode_id: "experiment",
  mode: "experiment_loop",
  control_node_id: "exp/steering",
  starting_instruction: handoff,
  started_by: {
    kind: "chat",
    human: null,
    auto_research_episode_id: null,
    chat_id: "work-chat",
    chat_name: "Ada",
    operation_id: "work-turn",
    graph_target: { kind: "main", branch_id: null },
  },
  presentation,
} as unknown as Episode;

const chain = {
  ...base,
  episode_id: "chain",
  graph_target: { kind: "branch", branch_id: "chain-branch" },
  starting_instruction: "Find which steering direction transfers across suites.",
  started_by: { kind: "human", human: null, auto_research_episode_id: null },
  presentation: { ...presentation, title: "Auto-research" },
} as unknown as Episode;

const nodes = {
  "exp/steering": { id: "exp/steering", title: "Steering direction comparison" },
} as unknown as Record<string, GraphNode>;

const tasks = [
  {
    operation_id: "turn",
    active: true,
    finished: false,
    native_session_id: null,
    runtime_id: null,
    runtime_label: "Claude stream JSON",
    parent_operation_id: null,
    request: { provider: "claude", model: "opus", session_id: null },
    agent_status: {
      context_tokens: 156_000,
      context_window: 1_000_000,
      autocompact_tokens: null,
      compacting: false,
      compactions: [],
      subagents: [],
    },
  },
];

const opened: string[] = [];
(globalThis as { openedNodes?: string[] }).openedNodes = opened;

function Header({ id, title, episode }: { id: string; title: string; episode: Episode }) {
  return (
    <section id={id} className="mock-chat">
      <AgentHeader
        title={<strong>{title}</strong>}
        chips={
          <>
            <RunChip episode={episode} nodes={nodes} onOpenNode={(node) => opened.push(node)} />
            <AgentStatusStrip tasks={tasks as never} />
            <button className="agent-pane-button" type="button" aria-label="Tasks and artifacts">
              <PanelRight size={12} /> 3
            </button>
          </>
        }
        menu={null}
      />
    </section>
  );
}

createRoot(document.getElementById("root")!).render(
  <ResourceRuntime>
    <style>{`.mock-chat { background: var(--paper); margin-bottom: 340px; }`}</style>
    <Header id="experiment-chat" title="Compare steering directions" episode={experiment} />
    <Header id="chain-chat" title="Auto-research: steering" episode={chain} />
  </ResourceRuntime>,
);
