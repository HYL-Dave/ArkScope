// Shared model metadata helpers that remain independent of selection precedence.
import type {
  CredentialAuthType,
  EffortOption,
  ExplicitResearchEffort,
  ModelCatalog,
  ModelLifecycleFact,
  ModelProvider,
  ModelTask,
  ProviderCredential,
} from "./api";

const TASK_ROUTE_EFFORT_IDS = ["low", "medium", "high", "xhigh", "max"] as const;

export type TaskRouteBlockerReason = "model_required" | "model_retired" | "model_not_in_registry" | "effort_required";

export function isTaskRouteEffort(value: string): value is ExplicitResearchEffort {
  return (TASK_ROUTE_EFFORT_IDS as readonly string[]).includes(value);
}

export function taskRouteModelStatus(
  catalog: ModelCatalog,
  provider: ModelProvider,
  model: string,
): "current" | "retired" | "unknown" {
  const fact = lifecycleFacts(catalog).find((entry) => entry.id === model && entry.provider === provider);
  if (fact) return fact.task_route_status;
  if (catalog.current_model_ids) {
    return catalog.current_model_ids.includes(model) && inferredProvider(model) === provider ? "current" : "unknown";
  }
  const option = catalog.models.find((entry) => entry.id === model && entry.provider === provider);
  return option?.task_route_status ?? (option ? "current" : "unknown");
}

function inferredProvider(model: string): ModelProvider | null {
  const normalized = model.trim().toLowerCase();
  if (normalized.startsWith("claude-")) return "anthropic";
  if (normalized.startsWith("gpt-") || normalized.startsWith("o")) return "openai";
  return null;
}

function lifecycleFacts(catalog: ModelCatalog): ModelLifecycleFact[] {
  if (catalog.model_lifecycle?.length) return catalog.model_lifecycle;

  const models = new Map(catalog.models.map((model) => [model.id.toLowerCase(), model]));
  const facts = new Map<string, ModelLifecycleFact>();
  const append = (id: string, status: "current" | "retired") => {
    const option = models.get(id.toLowerCase());
    const provider = option?.provider ?? inferredProvider(id);
    if (!provider) return;
    facts.set(id.toLowerCase(), {
      id,
      provider,
      task_route_status: option?.task_route_status ?? status,
      aliases: option?.aliases ?? [],
    });
  };
  for (const id of catalog.current_model_ids ?? []) append(id, "current");
  for (const id of catalog.retired_model_ids ?? []) append(id, "retired");
  for (const option of catalog.models) {
    if (option.task_route_status) append(option.id, option.task_route_status);
  }
  return [...facts.values()];
}

const DATED_MODEL_VARIANT = /^-[12][0-9]{3}(?:[0-9]{4}|(?:-[a-z0-9][a-z0-9-]*)?)$/;
const MODEL_VARIANT_CHARS = /^-[a-z0-9][a-z0-9-]*$/;

function matchesReviewedVariant(canonicalId: string, query: string): boolean {
  if (!query.startsWith(canonicalId)) return false;
  const suffix = query.slice(canonicalId.length);
  if (!suffix) return true;
  if (!suffix.startsWith("-") || suffix.length === 1) return false;
  if (!MODEL_VARIANT_CHARS.test(suffix)) return false;
  if (suffix[1] >= "0" && suffix[1] <= "9") return DATED_MODEL_VARIANT.test(suffix);
  return true;
}

export function matchModelLifecycle(
  catalog: ModelCatalog,
  model: string,
): ModelLifecycleFact | null {
  const query = model.trim().toLowerCase();
  if (!query) return null;
  const facts = lifecycleFacts(catalog);
  const exact = facts.find((fact) => (
    fact.id.toLowerCase() === query
    || (fact.aliases ?? []).some((alias) => alias.toLowerCase() === query)
  ));
  if (exact) return exact;
  return [...facts]
    .sort((left, right) => right.id.length - left.id.length)
    .find((fact) => (
      matchesReviewedVariant(fact.id.toLowerCase(), query)
      || (fact.task_route_status === "retired" && (fact.aliases ?? []).some((alias) => (
        query.startsWith(alias.toLowerCase()) && DATED_MODEL_VARIANT.test(query.slice(alias.length))
      )))
    )) ?? null;
}

export function activeCredential(creds: ProviderCredential[] | undefined): ProviderCredential | null {
  return creds?.find((c) => c.active) ?? null;
}

// A live note when a selected effort will NOT actually apply. null = fine.
export function effortNote(
  provider: ModelProvider,
  authMode: CredentialAuthType | null,
  effort: string,
): string | null {
  void provider;
  void authMode;
  void effort;
  return null;
}

export function effortOptionsForModel(
  catalog: ModelCatalog,
  provider: ModelProvider,
  model: string,
  effectiveEffortIds?: string[],
): EffortOption[] {
  if (taskRouteModelStatus(catalog, provider, model) !== "current") return [];
  const providerOptions = catalog.effort_options[provider] ?? [];
  const lifecycle = matchModelLifecycle(catalog, model);
  if (lifecycle && lifecycle.provider !== provider) return [];
  const modelOption = lifecycle
    ? catalog.models.find((item) => item.id.toLowerCase() === lifecycle.id.toLowerCase())
    : undefined;
  const supported = effectiveEffortIds !== undefined
    ? effectiveEffortIds
    : lifecycle
      ? modelOption?.effort_options ?? []
      : undefined;
  const providerIds = new Set(providerOptions.map((item) => item.id));
  const allowed = supported === undefined
    ? providerIds
    : new Set(supported);
  const taskRouteOrder = catalog.task_route_effort_order === undefined
    ? TASK_ROUTE_EFFORT_IDS
    : catalog.task_route_effort_order.filter(isTaskRouteEffort);
  return taskRouteOrder
    .filter((id) => providerIds.has(id) && allowed.has(id))
    .map((id) => providerOptions.find((item) => item.id === id)!)
    .filter(Boolean);
}

export function taskRouteBlocker(
  catalog: ModelCatalog,
  route: Pick<{ provider: ModelProvider; model: string; effort: string }, "provider" | "model" | "effort">,
  task: ModelTask,
): TaskRouteBlockerReason | null {
  if (!route.model.trim()) return "model_required";
  const status = taskRouteModelStatus(catalog, route.provider, route.model);
  if (status === "retired") return "model_retired";
  if (status !== "current") return "model_not_in_registry";
  const effort = route.effort.trim();
  const effectiveEffortIds = catalog.effective?.tasks?.[task]?.providers?.[route.provider]?.models
    ?.find((item) => item.id === route.model)?.effort_options;
  const supported = effortOptionsForModel(
    catalog,
    route.provider,
    route.model,
    effectiveEffortIds,
  )
    .some((option) => option.id === effort);
  return supported ? null : "effort_required";
}
