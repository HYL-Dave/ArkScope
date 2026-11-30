/** @vitest-environment jsdom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { SAReviewEvidencePage } from "./api";
const api = vi.hoisted(() => ({ getSAArticleReviewEvidence: vi.fn(), getSAArticleReviewAsset: vi.fn() }));
vi.mock("./api", async original => ({ ...await original<typeof import("./api")>(), ...api }));
import { SAReviewEvidence } from "./SAReviewEvidence";
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let host: HTMLDivElement, root: ReturnType<typeof createRoot>;
const digest = "a".repeat(64);
beforeEach(async () => {
  vi.clearAllMocks(); await i18n.changeLanguage("en");
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  Object.defineProperty(URL, "createObjectURL", { value: vi.fn(() => "blob:retained-only"), configurable: true });
  Object.defineProperty(URL, "revokeObjectURL", { value: vi.fn(), configurable: true });
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });
async function click(label: string) {
  const button = [...host.querySelectorAll<HTMLButtonElement>("button")].find(node => (node.getAttribute("aria-label") ?? node.textContent)?.trim() === label);
  expect(button, label).toBeTruthy(); await act(async () => button!.click());
}
it("reads the whole retained paragraph, then local pixels from the same snapshot", async () => {
  api.getSAArticleReviewEvidence.mockImplementation(async (_id, page) => ({status:"ok", snapshot_id:"frozen-evidence",
    pagination:{offset:page.offset, limit:1, total:2, next_offset:page.offset === 0 ? 1 : null},
    rows:page.offset === 0 ? [{kind:"paragraph",article_id:"a1",text:"Original beginning" + "字".repeat(2000) + "Original continuation"}]
      : [{kind:"image",article_id:"a1",decoded_pixel_sha256:digest,width:240,height:120,url:"https://must-not-fetch.invalid/image.png"}]}));
  api.getSAArticleReviewAsset.mockResolvedValue(new Blob(["synthetic raster"], { type: "image/png" }));
  await act(async () => root.render(<SAReviewEvidence decisionId="decision" />));
  expect(host.textContent).toContain("Original beginning");
  expect(host.querySelector('[aria-label="Next text segment"]')).toBeNull();
  expect(host.textContent).toContain("Original continuation");
  expect(host.querySelector('[aria-label="Next page"]')).toBeNull();
  expect(api.getSAArticleReviewEvidence.mock.lastCall?.[1]).toMatchObject({ offset: 1, full: true, snapshot_id: "frozen-evidence" });
  expect(api.getSAArticleReviewAsset).toHaveBeenCalledExactlyOnceWith(digest, "decision");
  expect(host.querySelector("img")?.getAttribute("src")).toBe("blob:retained-only");
  await act(async () => root.render(null)); expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:retained-only");
});
it("missing retained pixels remain a visible gap, never a URL fallback", async () => {
  api.getSAArticleReviewEvidence.mockResolvedValue({ status: "ok", rows: [{ kind: "image", article_id: "a1", decoded_pixel_sha256: digest, width: 1, height: 1, url: "https://outside.invalid/a.png" }] });
  api.getSAArticleReviewAsset.mockRejectedValue(new Error("missing"));
  await act(async () => root.render(<SAReviewEvidence decisionId="decision" />));
  expect(host.querySelector("img")).toBeNull(); expect(host.textContent).toContain("Retained image unavailable");
});

const answerLocales = [
  { language: "en", title: "Model answer", unable: "Model unable to judge", missing: "No judgment provided",
    articles: "Articles", target: "Research target", stock: "Stock", reason: "Reason", missingEvidence: "Missing evidence",
    reasonCode: "Reason code", code: "Key evidence missing", noWrite: "No relationship will be written",
    smaller: "Smaller page", nextText: "Next text segment", previousText: "Previous text segment", next: "Next page", previous: "Previous page",
    original: "Original paragraph", chart: "Original chart", needsEvidence: "Needs evidence" },
  { language: "zh-Hant", title: "模型回應", unable: "模型無法判斷", missing: "未提供判斷",
    articles: "文章", target: "研究對象", stock: "個股", reason: "理由", missingEvidence: "缺少的依據",
    reasonCode: "原因代碼", code: "缺少關鍵依據", noWrite: "不會寫入關聯",
    smaller: "縮小頁面", nextText: "下一段文字", previousText: "上一段文字", next: "下一頁", previous: "上一頁",
    original: "原文段落", chart: "原始圖表", needsEvidence: "需要依據" },
] as const;
const answerTarget = { level: "stock" as const, target_key: "POWL", identity_id: "canonical", period_id: "period" };
it.each(answerLocales)("shows complete Unicode answers without attributing them to original sources ($language)", async locale => {
  await i18n.changeLanguage(locale.language);
  const strings = ["文".repeat(2200) + "末", "𠀀".repeat(1900) + "終"];
  api.getSAArticleReviewEvidence.mockImplementation(async (_id, page) => ({status:"ok",snapshot_id:"frozen",
    pagination:{total:2,limit:1,offset:page.offset,next_offset:page.offset ? null : 1},
    rows:[{kind:"target_answer", article_id:"a1", target:answerTarget, decision_status:"unable_to_judge",
      field:page.offset ? "missing_evidence":"reason",text:strings[page.offset]}]}));
  await act(async () => root.render(<SAReviewEvidence decisionId="answer-decision"/>));
  for (const [i, value] of strings.entries()) {
    expect(host.querySelector("h4")?.textContent).toBe(locale.title);
    expect(host.querySelectorAll(".sa-review-answer-text")[i]?.textContent).toBe(value);
    expect(host.querySelector("blockquote,cite,figure,img")).toBeNull();
  }
  expect(host.textContent).toContain(locale.noWrite);
  expect(api.getSAArticleReviewAsset).not.toHaveBeenCalled();
});
it.each(answerLocales)("boundedAnswersMissingStatusHasNoInventedCauseOrOriginalCitation ($language)", async locale => {
  await i18n.changeLanguage(locale.language);
  const page: SAReviewEvidencePage = { status: "ok", snapshot_id: "missing-answer",
    pagination: { offset: 0, limit: 1, total: 1, next_offset: null }, rows: [{ kind: "target_answer", article_id: "article-silent",
      target: answerTarget, decision_status: "not_answered", reason_code: null, field: null, text: null }] };
  api.getSAArticleReviewEvidence.mockResolvedValue(page);
  await act(async () => root.render(<SAReviewEvidence decisionId="silent-decision" />));
  expect(host.querySelector("h4")?.textContent).toBe(locale.title);
  expect(host.querySelector("strong")?.textContent).toBe(locale.missing);
  expect(host.textContent).toContain(`${locale.articles}: article-silent`);
  expect(host.textContent).toContain(`${locale.target}: ${locale.stock} / POWL / canonical / period`);
  expect(host.textContent).toContain(locale.noWrite);
  for (const invented of [locale.unable, locale.reasonCode, locale.missingEvidence, locale.needsEvidence, locale.original, locale.chart, "null"])
    expect(host.textContent).not.toContain(invented);
  expect(host.querySelector("h5, blockquote, cite, figure, img, .sa-review-answer-text, .sa-review-original")).toBeNull();
  expect(host.querySelector(`button[aria-label="${locale.nextText}"]`)).toBeNull();
  expect(api.getSAArticleReviewAsset).not.toHaveBeenCalled();
});

const gapLocales = [
  { language: "en", gap: "Evidence gap", assessment: "Model gap assessment", system: "System", model: "Model",
    required: "Assessment required", exempt: "No item assessment required", target: "Research target", event: "Holding events",
    non_material: "Non-material", material: "Material", unresolved: "Unresolved", nextText: "Next text segment" },
  { language: "zh-Hant", gap: "證據缺口", assessment: "模型缺口評估", system: "系統", model: "模型",
    required: "需要逐項評估", exempt: "不需逐項評估", target: "研究對象", event: "持股事件",
    non_material: "不影響此結論", material: "影響此結論", unresolved: "影響未定", nextText: "下一段文字" },
] as const;
it.each(gapLocales.flatMap(locale => (["system", "model"] as const).map(origin => ({ ...locale, origin }))))(
  "partialEvidenceGapKeepsOriginAndNeverLooksLikeOriginalText ($language $origin)", async locale => {
    await i18n.changeLanguage(locale.language);
    api.getSAArticleReviewEvidence.mockResolvedValue({ status: "ok", rows: [{ kind: "dossier_gap", article_id: "partial-article",
      gap_id: digest, dossier_sha256: "b".repeat(64), gap_index: 0, origin: locale.origin,
      assessment_required: locale.origin === "model", validator_notice: locale.origin === "system",
      evidence_mode: "incomplete_evidence", text: "Retained limitation, not an original source quote." }] });
    await act(async () => root.render(<SAReviewEvidence decisionId="partial-decision" />));
    expect(host.querySelector("h4")?.textContent).toBe(locale.gap);
    expect(host.textContent).toContain(locale[locale.origin]);
    expect(host.textContent).toContain(locale.origin === "model" ? locale.required : locale.exempt);
    expect(host.textContent).toContain(digest);
    expect(host.textContent).toContain("partial-article");
    expect(host.querySelector("blockquote, cite, .sa-review-original, figure, img")).toBeNull();
    expect(api.getSAArticleReviewAsset).not.toHaveBeenCalled();
  });
it.each(gapLocales.flatMap(locale => (["non_material", "material", "unresolved"] as const).flatMap(impact =>
  (["target", "event"] as const).map(selector => ({ ...locale, impact, selector })))))(
  "partialGapAssessmentKeepsConclusionImpactAndTextPaging ($language $impact $selector)", async locale => {
    await i18n.changeLanguage(locale.language);
    api.getSAArticleReviewEvidence.mockImplementation(async (_id, page) => ({ status: "ok", snapshot_id: "partial-snapshot",
      pagination: { offset: 0, limit: 1, total: 1, next_offset: null },
      rows: [{ kind: "gap_assessment", article_id: "partial-article", gap_id: digest,
        target_key: locale.selector === "target" ? "research-scope" : null,
        event_id: locale.selector === "event" ? "c".repeat(64) : null, impact: locale.impact,
        text: "Assessment beginning. Assessment continuation." }] }));
    await act(async () => root.render(<SAReviewEvidence decisionId="partial-decision" />));
    expect(host.querySelector("h4")?.textContent).toBe(locale.assessment);
    expect(host.querySelector("strong")?.textContent).toBe(locale[locale.impact]);
    expect(host.textContent).toContain(`${locale[locale.selector]}: ${locale.selector === "target" ? "research-scope" : "c".repeat(64)}`);
    expect(host.textContent).toContain(digest);
    expect(host.querySelector(".sa-review-answer-text")?.textContent).toBe("Assessment beginning. Assessment continuation.");
    expect(host.querySelector("blockquote, cite, .sa-review-original, figure, img")).toBeNull();
    expect(host.querySelector(`button[aria-label="${locale.nextText}"]`)).toBeNull();
    expect(api.getSAArticleReviewAsset).not.toHaveBeenCalled();
  });
