/** @vitest-environment jsdom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
const api = vi.hoisted(() => ({ getSAArticleReviewCapabilities: vi.fn(), previewSAArticleRelationship: vi.fn(), decideSAArticleRelationship: vi.fn() }));
vi.mock("./api", async original => ({ ...await original<typeof import("./api")>(), ...api }));
import { SARelationshipCorrection } from "./SARelationshipCorrection";
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let host: HTMLDivElement, root: ReturnType<typeof createRoot>;
const target = { level: "stock" as const, target_key: "CLS", identity_id: "canonical", period_id: "period" };
const before = { stock_links: [{ link_id: 12, role: "update" }], background_relations: [], focus_overrides: [] };
beforeEach(async () => {
  vi.clearAllMocks(); await i18n.changeLanguage("en");
  api.getSAArticleReviewCapabilities.mockResolvedValue({ actor: "operator", can_write: true, can_spend: false, target: "copy" });
  api.previewSAArticleRelationship.mockImplementation(async action => ({ action: { ...action, role: action.selected_stock_link_ids.length ? "update" : null }, before }));
  api.decideSAArticleRelationship.mockResolvedValue({ status: "applied" });
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });
async function reason(value: string) { await act(async () => { const field = host.querySelector("textarea")!; Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(field, value); field.dispatchEvent(new Event("input", { bubbles: true })); }); }
async function click(label: string) { const button = [...host.querySelectorAll("button")].find(value => value.textContent === label)!; await act(async () => button.click()); }
it("humanFocusDecisionIsSeparateAndPreservesExactBeforeImages", async () => {
  await act(async () => root.render(<SARelationshipCorrection target={target} articleId="article" stockLinkId={12} />));
  expect(api.decideSAArticleRelationship).not.toHaveBeenCalled();
  await reason("Reviewed original evidence"); await click("Preview correction");
  expect(api.previewSAArticleRelationship.mock.calls[0][0]).toMatchObject({ actor: "operator", kind: "set_focus", focus_slot: "entry_main", target, article_id: "article" });
  expect(host.textContent).toContain('"link_id": 12');
  expect(api.decideSAArticleRelationship).not.toHaveBeenCalled();
  await click("Apply correction");
  expect(api.decideSAArticleRelationship.mock.calls[0][1]).toEqual(before);
  expect(api.decideSAArticleRelationship.mock.calls[0][0]).toMatchObject({ role: "update", selected_stock_link_ids: [12] });
  expect(host.textContent).toContain("Correction recorded");
});
it("changingTheFocusSlotInvalidatesConfirmationAndKeepsOtherSlotsUntouched", async () => {
  await act(async () => root.render(<SARelationshipCorrection target={target} articleId="article" stockLinkId={12} />));
  await reason("Review latest analysis independently"); await click("Preview correction");
  expect(host.textContent).toContain("Apply correction");
  await act(async () => {
    const field = host.querySelectorAll("select")[1];
    field.value = "latest_analysis"; field.dispatchEvent(new Event("change", { bubbles: true }));
  });
  expect(host.textContent).not.toContain("Apply correction");
  expect(api.decideSAArticleRelationship).not.toHaveBeenCalled();
  await click("Preview correction"); await click("Apply correction");
  expect(api.decideSAArticleRelationship.mock.calls[0][0]).toMatchObject({ focus_slot: "latest_analysis" });
  expect(api.decideSAArticleRelationship.mock.calls[0][1]).toEqual(before);
});
it("changedReasonInvalidatesPreviewAndLostApplyReusesKey", async () => {
  await act(async () => root.render(<SARelationshipCorrection target={target} articleId="article" backgroundRelationId="relation" decisionId="model-decision" />));
  await reason("First reason"); await click("Preview correction"); await reason("Changed reason");
  expect(host.textContent).not.toContain("Apply correction"); await click("Preview correction");
  api.decideSAArticleRelationship.mockRejectedValueOnce(new Error("lost"));
  await click("Apply correction"); await click("Apply correction");
  expect(api.decideSAArticleRelationship.mock.calls[1]).toEqual(api.decideSAArticleRelationship.mock.calls[0]);
  expect(api.decideSAArticleRelationship.mock.calls[0][0]).toMatchObject({ kind: "correct_background", tier: "background", selected_background_relation_ids: ["relation"], selected_decision_ids: ["model-decision"] });
});
