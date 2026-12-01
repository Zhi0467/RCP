import { useState } from "react";
import { createRoot } from "react-dom/client";
import { AgentConfigChip, AgentConfigControls } from "../../src/core/AgentConfigControls";
import { FastToggle } from "../../src/chat/fastToggle";
import type { AgentRunConfig } from "../../src/core/types";
import { OverflowMenu } from "../../src/ui/OverflowMenu";
import "../../src/styles.css";

const models = [
  {
    id: "supported",
    label: "Supported",
    reasoning: ["low", "high"],
    default_reasoning: "low",
    fast: true,
  },
  { id: "standard", label: "Standard", reasoning: ["low"], default_reasoning: "low", fast: false },
];
const source = {
  provider_readiness: {},
  registry: [{ provider: "codex", label: "Codex", models }],
};
function Fixture() {
  const [value, setValue] = useState<AgentRunConfig>({
    provider: "codex",
    model: "supported",
    reasoning: "low",
    fast: false,
    run_on: "local",
  });
  return (
    <main style={{ padding: 12 }}>
      <AgentConfigChip
        project={source}
        value={value}
        open={false}
        label="Chat agent"
        onToggle={() => {}}
      />
      <OverflowMenu label="Chat menu" items={[]}>
        <FastToggle
          source={source}
          config={value}
          effectiveModel=""
          disabled={false}
          pick={setValue}
        />
      </OverflowMenu>
      <AgentConfigControls project={source} value={value} onChange={setValue} compact />
      <output style={{ overflowWrap: "anywhere" }}>{JSON.stringify(value)}</output>
    </main>
  );
}
createRoot(document.getElementById("root")!).render(<Fixture />);
