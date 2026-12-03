import { providerModels, type AgentConfigSource } from "../core/AgentConfigControls";
import type { AgentRunConfig } from "../core/types";

function shownModel(
  source: AgentConfigSource | null,
  config: AgentRunConfig,
  effectiveModel: string,
) {
  if (!source) return undefined;
  return providerModels(source, config.run_on, config.provider).find(
    (model) => model.id === (config.model || effectiveModel),
  );
}

function modelTakesFast(
  source: AgentConfigSource | null,
  config: AgentRunConfig,
  effectiveModel: string,
): boolean {
  return Boolean(shownModel(source, config, effectiveModel)?.fast);
}

/** The config a chat sends: Fast stays the member's pick unless the catalog says the model lacks it. */
export function runnableConfig(
  source: AgentConfigSource | null,
  config: AgentRunConfig,
  effectiveModel: string,
): AgentRunConfig {
  const model = shownModel(source, config, effectiveModel);
  return config.fast && model && !model.fast ? { ...config, fast: false } : config;
}

/** The header menu's Fast switch, offered only while the shown model supports it. */
export function FastToggle({
  source,
  config,
  effectiveModel,
  disabled,
  pick,
}: {
  source: AgentConfigSource | null;
  config: AgentRunConfig;
  effectiveModel: string;
  disabled: boolean;
  pick: (next: AgentRunConfig) => void;
}) {
  if (!modelTakesFast(source, config, effectiveModel)) return null;
  return (
    <div className="chat-fast-control">
      <div className="browser-consent">
        <label className="browser-consent-switch">
          <input
            type="checkbox"
            role="switch"
            data-fast-mode={config.fast ? "on" : "off"}
            checked={config.fast}
            disabled={disabled}
            onChange={(event) => pick({ ...config, fast: event.target.checked })}
          />{" "}
          Fast
        </label>
      </div>
    </div>
  );
}
