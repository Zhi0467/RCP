import { providerModels, type AgentConfigSource } from "../core/AgentConfigControls";
import type { AgentRunConfig } from "../core/types";
import type { OverflowMenuItem } from "../ui/OverflowMenu";

/** The header menu's Fast row, offered only while the shown model supports it. */
export function fastToggleItem(
  source: AgentConfigSource | null,
  config: AgentRunConfig,
  effectiveModel: string,
  disabled: boolean,
  pick: (next: AgentRunConfig) => void,
): OverflowMenuItem | null {
  const supported =
    source &&
    providerModels(source, config.run_on, config.provider).find(
      (model) => model.id === (config.model || effectiveModel),
    )?.fast;
  if (!supported) return null;
  const on = Boolean(config.fast);
  return {
    label: "Fast",
    checked: on,
    data: { "data-fast-mode": on ? "on" : "off" },
    disabled,
    onSelect: () => pick({ ...config, fast: !on }),
  };
}
