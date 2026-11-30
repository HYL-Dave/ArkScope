import type { EffectiveProviderModelEntry } from "./api";
import { optionReason } from "./modelPicker";
import { modelReasonLabel, type ModelCommonT } from "./modelRoutingUx";

export function ModelPickerOptions({ entries, providerReason, t }: {
  entries: EffectiveProviderModelEntry[];
  providerReason: string | null;
  t: ModelCommonT;
}) {
  return entries.map((entry) => {
    const reason = optionReason(entry, providerReason);
    return (
      <option key={entry.id} value={entry.id} disabled={!!reason}>
        {reason ? t(($) => $.models.blockedOption, { model: entry.label, reason: modelReasonLabel(reason, t) }) : entry.label}
      </option>
    );
  });
}
