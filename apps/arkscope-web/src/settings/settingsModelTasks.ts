export function isSettingsModelTaskVisible(task: string): boolean {
  return ["card_synthesis", "card_translation", "ai_research", "lifecycle_investigation", "sa_article_classification", "sa_review_summary"].includes(task);
}
