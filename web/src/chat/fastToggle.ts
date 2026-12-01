import { providerModels, type AgentConfigSource } from "../core/AgentConfigControls";
import type { AgentRunConfig } from "../core/types";
import type { OverflowMenuItem } from "../ui/OverflowMenu";

function modelTakesFast(
  source: AgentConfigSource | null,
  config: AgentRunConfig,
  effectiveModel: string,
): boolean {
  return Boolean(
    source &&
    providerModels(source, config.run_on, config.provider).find(
      (model) => model.id === (config.model || effectiveModel),
    )?.fast,
  );
}

/** The config a chat sends: Fast only while the shown model supports it. */
export function runnableConfig(
  source: AgentConfigSource | null,
  config: AgentRunConfig,
  effectiveModel: string,
): AgentRunConfig {
  return config.fast && !modelTakesFast(source, config, effectiveModel)
    ? { ...config, fast: false }
    : config;
}

/** The header menu's Fast row, offered only while the shown model supports it. */
export function fastToggleItem(
  source: AgentConfigSource | null,
  config: AgentRunConfig,
  effectiveModel: string,
  disabled: boolean,
  pick: (next: AgentRunConfig) => void,
): OverflowMenuItem | null {
  if (!modelTakesFast(source, config, effectiveModel)) return null;
  return {
    label: "Fast",
    checked: config.fast,
    data: { "data-fast-mode": config.fast ? "on" : "off" },
    disabled,
    onSelect: () => pick({ ...config, fast: !config.fast }),
  };
}
