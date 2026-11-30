import { describe, expect, it } from "vitest";

import type {
  EffectiveProviderModelEntry,
  EffectiveProviderModels,
  EffectiveProviderSummary,
  ModelOption,
} from "./api";
import {
  compatEntries,
  modelProviderReason,
  optionReason,
} from "./modelPicker";

const entry = (
  id: string,
  over: Partial<EffectiveProviderModelEntry> = {},
): EffectiveProviderModelEntry => ({
  id,
  label: id,
  status: "visible",
  visible_to_credential: true,
  eligible: true,
  reason_code: null,
  thinking_mode: "none",
  effort_options: ["low", "high"],
  ...over,
});

const context: EffectiveProviderSummary = {
  credential_id: "local:7",
  auth_mode: "chatgpt_oauth",
  label: "ChatGPT Plus",
};

const providerBlock = (
  over: Partial<EffectiveProviderModels> = {},
): EffectiveProviderModels => ({
  executable: true,
  reason_code: null,
  models: [],
  cache_state: "ok",
  discovered_at: "2026-07-18T00:00:00Z",
  ...over,
});

describe("shared model picker authority", () => {
  it("allows admitted SDK candidates without marking them account-visible", () => {
    const allowed = entry("claude-haiku-5-5", { status: "sdk_candidate", visible_to_credential: null });
    expect(optionReason(allowed, null)).toBeNull();
    expect(allowed.visible_to_credential).toBeNull();
    expect(optionReason({ ...allowed, eligible: false, reason_code: "model_auth_unverified" }, null))
      .toBe("model_auth_unverified");
  });
  it("applies the provider veto before model capability", () => {
    const blocked = entry("gpt-6-luna", {
      eligible: false,
      reason_code: "task_capability_missing",
    });
    expect(optionReason(blocked, "task_auth_mode_unsupported"))
      .toBe("task_auth_mode_unsupported");
  });

  it("classifies an ineligible model as task_capability_missing", () => {
    expect(optionReason(entry("gpt-6-luna", { eligible: false }), null))
      .toBe("task_capability_missing");
  });

  it("classifies a cache-ok invisible model as model_not_visible", () => {
    expect(optionReason(entry("gpt-6-luna", { visible_to_credential: false }), null))
      .toBe("model_not_visible");
  });

  it("preserves names from an older catalog and blocks an unknown saved model", () => {
    const seed: ModelOption = {
      id: "gpt-6-luna",
      provider: "openai",
      label: "Catalog label · original spelling",
      quality: "balanced",
      speed: "fast",
      cost_tier: "low",
      supports_structured_output: true,
      supports_tool_calling: true,
      recommended_for: [],
      source_url: "",
      verified_at: "",
      notes: "",
    };
    const compatibility = compatEntries(
      "openai",
      { model: "gpt-custom" },
      { openai: [seed], anthropic: [] },
    );
    expect(compatibility.map(({ id, label, eligible }) => ({ id, label, eligible }))).toEqual([
      { id: seed.id, label: seed.label, eligible: true },
      { id: "gpt-custom", label: "gpt-custom", eligible: false },
    ]);
    expect(optionReason(compatibility[1], null)).toBe("model_not_in_registry");
  });

  it("turns a missing active credential into one provider veto for every entry", () => {
    const reason = modelProviderReason(null, providerBlock({ reason_code: "task_auth_mode_unsupported" }));
    expect(reason).toBe("missing_active_credential");
    expect([entry("a"), entry("b", { eligible: false })].map(item => optionReason(item, reason)))
      .toEqual(["missing_active_credential", "missing_active_credential"]);
  });

  it("preserves an explicit provider refusal even for an eligible model", () => {
    const reason = modelProviderReason(context, providerBlock({ executable: false, reason_code: "task_auth_mode_unsupported" }));
    expect(optionReason(entry("gpt-6-luna"), reason)).toBe("task_auth_mode_unsupported");
  });
});
