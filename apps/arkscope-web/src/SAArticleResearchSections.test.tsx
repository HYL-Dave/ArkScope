/** @vitest-environment jsdom */
import React, { act } from "react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SAArticleResearchSections as Component } from "./SAArticleResearchSections";
import type { ResearchTarget, SAHumanAction, SAResearchOptions, SAResearchPage, SAResearchRow, SAResearchSection } from "./api";

const api = vi.hoisted(() => ({ getSAArticleResearch: vi.fn(), startSAArticleReview: vi.fn(),
  preflightSAArticleReview: vi.fn(), refreshFinancials: vi.fn(), getSAArticleReviewCapabilities: vi.fn(),
  getSAArticleReviewEvidence: vi.fn(), getSAArticleReviewAsset: vi.fn(),
  previewSAArticleRelationship: vi.fn(), decideSAArticleRelationship: vi.fn() }));
vi.mock("./api", async importOriginal => ({ ...await importOriginal<typeof import("./api")>(), ...api }));

const TARGET: ResearchTarget = { level: "stock", target_key: "CANONICAL-A", identity_id: "CANONICAL-A", period_id: "period-A" };
const SNAPSHOT = "c".repeat(64);
const BACKGROUND_TARGET = { ...TARGET, period_id: null };
function row(overrides: Partial<SAResearchRow> = {}): SAResearchRow {
  return {
    relation_id: "stock-77", article_id: "article-recap", title: "Recap: plant capacity <img src=https://remote.invalid/pixel>",
    article_type: "Recap", article_kinds: ["recap"], published_at: "2026-10-02", precision: "date",
    target: TARGET, relationship: "substantive_update", scope: "period", reason: "Capacity improved for A.",
    keypoints: ["Margins rose by 4%.", "Orders cover two years."], source: "llm", human_protected: true,
    source_version_sha256: "d".repeat(64), evidence_ref: { tool: "get_sa_article_review_evidence", decision_id: "decision-A" },
    source_ref: { tool: "get_sa_article_detail", article_id: "article-recap" }, link_id: 77, role: "update",
    ...overrides,
  };
}
function page(section: SAResearchSection, rows: SAResearchPage["rows"], overrides: Partial<SAResearchPage> = {}): SAResearchPage {
  return { status: "ok", target: TARGET, section, rows, snapshot_id: SNAPSHOT,
    sections: { stock_analysis: { count: 1, source_ref: { target: TARGET } },
      recent_background: { count: 1, source_ref: { target: TARGET } }, incidental: { count: 2, source_ref: { target: TARGET } } },
    pagination: { offset: 0, limit: 5, total: rows?.length ?? 0, next_offset: null }, ...overrides };
}
const fixtures: Record<SAResearchSection, SAResearchRow[]> = {
  stock_analysis: [row()],
  recent_background: [row({ relation_id: "background-A", article_id: "background-article", title: "Weekly allocation context",
    published_at: "2026-10-18T12:30:00Z", precision: "timestamp", target: BACKGROUND_TARGET, relationship: "background",
    scope: "identity", reason: "Allocation context, not a new stock thesis.", keypoints: ["Portfolio weighting changed."], link_id: undefined })],
  incidental: [row({ relation_id: "incidental-A", title: "Passing mention only", relationship: "incidental",
    published_at: null, precision: "unknown", link_id: undefined, human_protected: false })],
};

let host: HTMLDivElement;
let root: ReturnType<typeof createRoot>;
async function flush() { await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); }); }
async function mount(target = TARGET) {
  await act(async () => root.render(<Component target={target} />));
  await flush();
}
async function click(element: Element) { expect(element).toBeTruthy(); await act(async () => { element.dispatchEvent(new MouseEvent("click", { bubbles: true })); }); await flush(); }
function button(label: string, scope: ParentNode = host) {
  const match = Array.from(scope.querySelectorAll<HTMLButtonElement>("button")).find(el => el.textContent === label || el.getAttribute("aria-label") === label);
  expect(match, label).toBeTruthy(); return match!;
}
function section(name: SAResearchSection) { return host.querySelector<HTMLElement>(`[data-research-section="${name}"]`)!; }
async function input(element: HTMLInputElement, value: string) {
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(element, value); element.dispatchEvent(new Event("input", { bubbles: true })); });
  await flush();
}
async function submit(form: HTMLFormElement) { await act(async () => { form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })); }); await flush(); }

beforeEach(async () => {
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  await i18n.changeLanguage("en");
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  vi.clearAllMocks();
  api.getSAArticleResearch.mockReset().mockImplementation((_target: ResearchTarget, options: SAResearchOptions) => Promise.resolve(page(options.section, fixtures[options.section])));
  api.getSAArticleReviewCapabilities.mockResolvedValue({ actor: "fixture-reviewer", can_write: true, can_spend: false, target: "copy" });
  api.getSAArticleReviewEvidence.mockResolvedValue({ status: "ok", snapshot_id: SNAPSHOT,
    pagination: { offset: 0, limit: 1, total: 1, next_offset: null }, rows: [{ kind: "paragraph", article_id: "article-recap",
      paragraph_id: "p1", text: "Retained original paragraph <script>literal</script>",
      text_pagination: { offset: 0, limit: 1000, total: 52, next_offset: null } }] });
  api.previewSAArticleRelationship.mockImplementation((action: SAHumanAction) => Promise.resolve({
    action: { ...action, selected_decision_ids: [...action.selected_decision_ids, "retained-human-correction"] },
    before: { stock_links: [], background_relations: [{ relation_id: "background-A", tier: "background" }], focus_overrides: [] },
  }));
  api.decideSAArticleRelationship.mockResolvedValue({ status: "ok" });
});
afterEach(() => { act(() => root.unmount()); host.remove(); });

describe("stored research sections", () => {
  it.each(["current", "closed"])("keeps action mains separate from analysis for %s periods", async state => {
    api.getSAArticleResearch.mockImplementation((_target: ResearchTarget, options: SAResearchOptions) => Promise.resolve(
      page(options.section, fixtures[options.section], options.section !== "stock_analysis" ? {} : {
        focus_contract_version: 2, focus_periods: [{ period_id: "period-A", state,
          focus_basis: state === "closed" ? "exit_main" : "entry_main", articles: {
            entry_main: null, latest_analysis: { article_id: "analysis-id", title: "New analysis <img src=x> " + "Full title ".repeat(20) + "TITLE-END" },
            exit_main: { article_id: "exit-id", title: "Exit explanation" },
          } }],
      })));
    await mount();
    const fields = section("stock_analysis").querySelector("dl")!;
    expect([...fields.querySelectorAll("dt")].map(el => el.textContent)).toEqual([
      "Entry main article", "Latest analysis", ...(state === "closed" ? ["Exit main article"] : []),
    ]);
    expect(fields.querySelector("dd")!.textContent).toBe("Not selected");
    expect(fields.textContent).toContain("New analysis <img src=x> " + "Full title ".repeat(20) + "TITLE-ENDanalysis-id");
    expect(fields.textContent).not.toContain("...");
    expect(fields.querySelector("img")).toBeNull();
    expect(fields.textContent!.includes("Exit explanation")).toBe(state === "closed");
    expect(api.previewSAArticleRelationship).not.toHaveBeenCalled();
  });
  it("quarantinesUnavailableRowsWithoutHidingPeersOrOfferingEvidenceAndCorrections", async () => {
    const stale = { status: "unavailable" as const, reason_code: "source_version_mismatch" as const,
      relation_id: "stale-row", article_id: "stale-article", title: "Stale background binding", published_at: "2026-10-21" };
    api.getSAArticleResearch.mockImplementation((_target: ResearchTarget, options: SAResearchOptions) => Promise.resolve(
      page(options.section, options.section === "recent_background" ? [stale, ...fixtures.recent_background] : fixtures[options.section])));
    await mount();
    const articles = section("recent_background").querySelectorAll("article");
    expect(articles).toHaveLength(2);
    expect(articles[0].textContent).toContain("Stale background binding");
    expect(articles[0].textContent).toContain("stale-row");
    expect(articles[0].textContent).toContain("Source version mismatch");
    expect(articles[0].querySelectorAll("button")).toHaveLength(0);
    expect(articles[1].textContent).toContain("Weekly allocation context");
    expect(button("View retained evidence", articles[1])).toBeTruthy();
    expect(section("stock_analysis").querySelectorAll("article")).toHaveLength(1);
    expect(api.getSAArticleReviewEvidence).not.toHaveBeenCalled();
    expect(api.previewSAArticleRelationship).not.toHaveBeenCalled();
  });
  it("keeps equal desktop columns and a mobile navigator to both expanded primary sections", async () => {
    await mount();
    const primary = host.querySelector(".sa-research-primary")!;
    expect(primary).toBeTruthy();
    expect(primary.querySelectorAll(":scope > [data-research-section]")).toHaveLength(2);
    const nav = host.querySelector('nav[aria-label="Research sections"]')!;
    expect(nav).toBeTruthy();
    const jumps = Array.from(nav.querySelectorAll<HTMLButtonElement>("button"));
    expect(jumps.map(jump => jump.textContent)).toEqual(["Recent background", "Stock analysis"]);
    for (const jump of jumps) {
      const panel = document.getElementById(jump.getAttribute("aria-controls")!)!;
      expect(panel).toBeTruthy();
      expect(panel.hidden).toBe(false);
      expect(panel.closest("details")).toBeNull();
      panel.scrollIntoView = vi.fn();
      await click(jump);
      expect(panel.scrollIntoView).toHaveBeenCalledWith({ block: "start" });
      expect(panel.hidden).toBe(false);
    }
    expect(primary.contains(host.querySelector(".sa-research-incidental"))).toBe(false);
    const css = readFileSync(resolve(import.meta.dirname, "SAArticleResearchSections.css"), "utf8");
    expect(css).toMatch(/\.sa-research-primary\s*\{[^}]*display:\s*grid;[^}]*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)/);
    expect(css).toMatch(/@media[^}]+\.sa-research-primary\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/);
    expect(css).toMatch(/\.sa-research-section-nav\s*\{[^}]*display:\s*none/);
    expect(css).toMatch(/\.sa-research-section-nav\s*\{[^}]*display:\s*flex/);
  });

  it("keeps stock and background equally expanded, ordered by dates, with literal source text", async () => {
    await mount();
    expect(Array.from(host.querySelectorAll("[data-research-section]")).slice(0, 2).map(el => el.getAttribute("data-research-section")))
      .toEqual(["recent_background", "stock_analysis"]);
    for (const name of ["stock_analysis", "recent_background"] as const) {
      expect(section(name).closest("details")).toBeNull();
      expect(section(name).querySelector("h3")).toBeTruthy();
      expect(section(name).querySelector("time")?.dateTime).toBe(fixtures[name][0]!.published_at);
      expect(section(name).textContent).toContain(fixtures[name][0]!.reason);
    }
    expect(section("stock_analysis").textContent).toContain("Model classification");
    expect(section("stock_analysis").textContent).toContain("Human protected");
    expect(section("stock_analysis").textContent).toContain("Holding period");
    expect(section("recent_background").textContent).toContain("Stock identity");
    expect(section("recent_background").textContent).not.toContain("period-A");
    expect(host.querySelector("img, iframe, script")).toBeNull();
    expect(host.textContent).toContain("<img src=https://remote.invalid/pixel>");
    expect(api.startSAArticleReview).not.toHaveBeenCalled();
    expect(api.preflightSAArticleReview).not.toHaveBeenCalled();
    expect(api.refreshFinancials).not.toHaveBeenCalled();
  });

  it("keeps incidental collapsed and lazy, then searches and pages within the same snapshot", async () => {
    await mount();
    expect(api.getSAArticleResearch).toHaveBeenCalledTimes(2);
    expect(host.textContent).not.toContain("Passing mention only");
    await click(button("Incidental mentions"));
    expect(section("incidental").textContent).toContain("Publication date unknown");
    expect(section("incidental").querySelector("time")).toBeNull();
    const panel = section("incidental");
    api.getSAArticleResearch.mockResolvedValueOnce(page("incidental", fixtures.incidental, {
      pagination: { offset: 0, limit: 5, total: 9, next_offset: 5 },
    }));
    await input(panel.querySelector('[aria-label="Search articles"]')!, "capacity");
    await input(panel.querySelector('[aria-label="Published from"]')!, "2026-01-01");
    await submit(panel.querySelector("form")!);
    expect(api.getSAArticleResearch).toHaveBeenLastCalledWith(TARGET, {
      section: "incidental", q: "capacity", published_from: "2026-01-01", offset: 0, limit: 5,
    });
    await click(button("Next page", panel));
    expect(api.getSAArticleResearch).toHaveBeenLastCalledWith(TARGET, {
      section: "incidental", q: "capacity", published_from: "2026-01-01", offset: 5, limit: 5, snapshot_id: SNAPSHOT,
    });
    expect(section("stock_analysis").textContent).not.toContain("Passing mention only");
  });

  it("recovers a too-large page with a smaller limit without losing offset or snapshot", async () => {
    api.getSAArticleResearch.mockImplementation((_target: ResearchTarget, options: SAResearchOptions) => Promise.resolve(
      options.section === "stock_analysis" ? page("stock_analysis", fixtures.stock_analysis, { pagination: { offset: 0, limit: 5, total: 10, next_offset: 5 } })
        : page(options.section, fixtures[options.section]),
    ));
    await mount();
    api.getSAArticleResearch.mockResolvedValueOnce({ status: "unavailable", snapshot_id: SNAPSHOT,
      error_code: "sa_article_research_page_too_large", required_action: "retry_same_snapshot_with_smaller_page" });
    await click(button("Next page", section("stock_analysis")));
    expect(section("stock_analysis").textContent).toContain("This page exceeds the read limit.");
    await click(button("Read a smaller page", section("stock_analysis")));
    expect(api.getSAArticleResearch).toHaveBeenLastCalledWith(TARGET,
      { section: "stock_analysis", offset: 5, limit: 2, snapshot_id: SNAPSHOT });
  });

  it("refreshes a stale snapshot from page zero and hides raw failures", async () => {
    await mount();
    api.getSAArticleResearch.mockResolvedValueOnce({ status: "unavailable", error_code: "sa_article_research_snapshot_changed" });
    await click(button("Refresh section", section("stock_analysis")));
    expect(section("stock_analysis").textContent).toContain("Stored research changed.");
    api.getSAArticleResearch.mockRejectedValueOnce(new Error("Authorization secret=/private/DB"));
    await click(button("Refresh section", section("stock_analysis")));
    expect(api.getSAArticleResearch).toHaveBeenLastCalledWith(TARGET, { section: "stock_analysis", offset: 0, limit: 5 });
    expect(section("stock_analysis").textContent).toContain("Stored research is unavailable.");
    expect(host.textContent).not.toContain("secret");
  });

  it("lets the same Recap be substantive for A and background for B without carrying A into B", async () => {
    await mount();
    const targetB: ResearchTarget = { level: "stock", target_key: "CANONICAL-B", identity_id: "CANONICAL-B", period_id: null };
    api.getSAArticleResearch.mockImplementation((target: ResearchTarget, options: SAResearchOptions) => Promise.resolve(page(options.section,
      options.section === "recent_background" ? [row({ relation_id: "background-B", target, relationship: "background", scope: "identity", link_id: undefined })] : [])));
    await act(async () => root.render(<Component target={targetB} />));
    await flush();
    expect(section("stock_analysis").textContent).not.toContain("Recap: plant capacity");
    expect(section("recent_background").textContent).toContain("Recap: plant capacity");
    expect(section("recent_background").textContent).toContain("CANONICAL-B");
    expect(host.textContent).not.toContain("CANONICAL-A");
  });

  it("opens retained evidence only on demand without requesting a remote image", async () => {
    await mount();
    expect(api.getSAArticleReviewEvidence).not.toHaveBeenCalled();
    await click(button("View retained evidence", section("stock_analysis")));
    expect(api.getSAArticleReviewEvidence).toHaveBeenCalledWith("decision-A", expect.objectContaining({ offset: 0, full:true }));
    const reader = document.querySelector('.sa-review-detail[role="dialog"]')!;
    expect(reader.textContent).toContain("Retained original paragraph <script>literal</script>");
    expect(reader.querySelector("script, img")).toBeNull();
    expect(api.getSAArticleReviewAsset).not.toHaveBeenCalled();
    expect(api.startSAArticleReview).not.toHaveBeenCalled();
  });

  it("previews and confirms background revocation with the row's identity scope, then refreshes stored reads", async () => {
    await mount();
    await click(button("Correct relationship", section("recent_background")));
    expect(api.previewSAArticleRelationship).not.toHaveBeenCalled();
    expect(api.decideSAArticleRelationship).not.toHaveBeenCalled();
    const correction = document.querySelector(".sa-review-detail .sa-review-correction")!;
    await act(async () => {
      const select = correction.querySelector("select")!;
      select.value = "revoke_background"; select.dispatchEvent(new Event("change", { bubbles: true }));
      const reason = correction.querySelector("textarea")!;
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(reason, "Wrong allocation context");
      reason.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await click(button("Preview correction", correction));
    const expectedAction = { kind: "revoke_background", target: BACKGROUND_TARGET, article_id: "background-article",
      selected_background_relation_ids: ["background-A"], selected_stock_link_ids: [], selected_decision_ids: ["decision-A"], reason: "Wrong allocation context" };
    expect(api.previewSAArticleRelationship).toHaveBeenCalledWith(expect.objectContaining(expectedAction), expect.any(String));
    expect(api.decideSAArticleRelationship).not.toHaveBeenCalled();
    await click(button("Apply correction", correction));
    expect(api.decideSAArticleRelationship).toHaveBeenCalledWith(expect.objectContaining({ ...expectedAction,
      selected_decision_ids: ["decision-A", "retained-human-correction"] }),
      { stock_links: [], background_relations: [{ relation_id: "background-A", tier: "background" }], focus_overrides: [] }, expect.any(String));
    expect(document.querySelector(".sa-review-detail .sa-review-correction")).toBeNull();
    expect(api.getSAArticleResearch).toHaveBeenCalledTimes(4);
    expect(api.startSAArticleReview).not.toHaveBeenCalled();
  });

  it("drops late responses after a target change and never replaces the selected target", async () => {
    let resolveOld!: (page: SAResearchPage) => void;
    api.getSAArticleResearch.mockImplementation((target: ResearchTarget, options: SAResearchOptions) => {
      if (target === TARGET && options.section === "stock_analysis") return new Promise<SAResearchPage>(resolve => { resolveOld = resolve; });
      return Promise.resolve(page(options.section, []));
    });
    await mount();
    const targetB: ResearchTarget = { level: "market", target_key: "US", identity_id: null, period_id: null };
    await act(async () => root.render(<Component target={targetB} />));
    await act(async () => resolveOld(page("stock_analysis", [row({ title: "Late private A result" })])));
    expect(host.textContent).not.toContain("Late private A result");
    expect(api.getSAArticleResearch).toHaveBeenLastCalledWith(targetB, expect.objectContaining({ section: "recent_background" }));
  });

  it("keeps an irreducible row-size failure explicit instead of pretending it is empty", async () => {
    await mount();
    api.getSAArticleResearch.mockResolvedValueOnce({ status: "unavailable", snapshot_id: SNAPSHOT,
      error_code: "sa_article_research_page_too_large", required_action: "retry_same_snapshot_with_smaller_page" });
    await act(async () => {
      const size = section("stock_analysis").querySelector<HTMLSelectElement>('[aria-label="Articles per page"]')!;
      size.value = "1"; size.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(section("stock_analysis").textContent).toContain("This article exceeds the read limit. Its evidence has not been omitted.");
    expect(section("stock_analysis").textContent).not.toContain("No stored articles.");
    expect(section("stock_analysis").textContent).not.toContain("Read a smaller page");
  });
});
