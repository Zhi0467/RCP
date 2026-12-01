import { useState } from "react";
import { createRoot } from "react-dom/client";
import { AgentConfigControls } from "../../src/core/AgentConfigControls";
import type { AgentRunConfig } from "../../src/core/types";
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
function Fixture() {
  const [value, setValue] = useState<AgentRunConfig>({
    provider: "codex",
    model: "supported",
    reasoning: "low",
    run_on: "local",
  });
  return (
    <main style={{ padding: 12 }}>
      <AgentConfigControls
        project={{
          provider_readiness: {},
          registry: [{ provider: "codex", label: "Codex", models }],
        }}
        value={value}
        onChange={setValue}
        compact
      />
      <output style={{ overflowWrap: "anywhere" }}>{JSON.stringify(value)}</output>
    </main>
  );
}
createRoot(document.getElementById("root")!).render(<Fixture />);
