import type {
  EffectiveProviderModelEntry,
  EffectiveProviderModels,
  EffectiveProviderSummary,
  ModelOption,
  ModelProvider,
} from "./api";
import type { DraftRouteValue } from "./modelRoutingUx";

export function modelProviderReason(
  context: EffectiveProviderSummary | null | undefined,
  providerBlock: EffectiveProviderModels | null | undefined,
): string | null {
  if (!context) return "missing_active_credential";
  if (providerBlock?.executable === false) {
    return providerBlock.reason_code ?? "task_auth_mode_unsupported";
  }
  return providerBlock?.reason_code ?? null;
}

export function optionReason(
  entry: EffectiveProviderModelEntry,
  providerReason: string | null,
): string | null {
  if (providerReason) return providerReason;
  if (!entry.eligible) return entry.reason_code ?? "task_capability_missing";
  if (entry.visible_to_credential === false && entry.status !== "route") {
    return "model_not_visible";
  }
  return null;
}

export function compatEntries(
  provider: ModelProvider,
  row: Pick<DraftRouteValue, "model">,
  modelsByProvider: Record<ModelProvider, ModelOption[]>,
): EffectiveProviderModelEntry[] {
  const entries: EffectiveProviderModelEntry[] = (modelsByProvider[provider] ?? []).map((model) => {
    return {
      id: model.id,
      label: model.label,
      status: "advanced",
      visible_to_credential: null,
      eligible: true,
      reason_code: null,
      thinking_mode: "none",
      effort_options: model.effort_options,
    };
  });
  if (row.model && !entries.some((entry) => entry.id === row.model)) {
    entries.push({
      id: row.model,
      label: row.model,
      status: "route",
      visible_to_credential: null,
      eligible: false,
      reason_code: "model_not_in_registry",
      thinking_mode: "none",
      effort_options: undefined,
    });
  }
  return entries;
}
