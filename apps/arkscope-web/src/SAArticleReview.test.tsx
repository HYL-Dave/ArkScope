/** @vitest-environment jsdom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { SAReadOptions, SAReviewPage, SAReviewPreflight, SAReviewRow, SAReviewSelection } from "./api";
import { ApiError } from "./api";
import enReviewText from "./i18n/resources/en/saArticleReview";
import zhHantReviewText from "./i18n/resources/zh-Hant/saArticleReview";
const mocks = vi.hoisted(() => Object.fromEntries([
  "getSAArticleReviewCapabilities", "getSAArticleReviewSelection", "getSAArticleReviewBatches",
  "preflightSAArticleReview", "startSAArticleReview", "getSAArticleReview", "cancelSAArticleReview", "stopSAArticleReview",
  "resumeSAArticleReview", "getSAArticleReviewEvidence", "getSAArticleReviewAsset",
  "previewSAArticleRelationship", "decideSAArticleRelationship", "getSAReviewBatchArticle",
  "getSAArticleReviewCompletion", "getSAReviewBatchImage", "saReaderVersions", "saReaderVersion", "previewSAReaderVersion", "confirmSAReaderVersion", "deleteSAReaderVersion",
  "getSAArticleReviewRuntime", "retrySAArticleReviewRuntime", "previewSAArticleReviewCapability",
  "startSAArticleReviewCapability", "getSAArticleReviewCapability",
].map(key => [key, vi.fn()])));
vi.mock("./api", async original => ({ ...await original<typeof import("./api")>(), ...mocks }));
import { SAArticleReview } from "./SAArticleReview";
import { SAReaderVersions } from "./SAReaderVersions";
import { SAArticleFind } from "./SAArticleFind";
import { ArticleLink } from "./SASavedArticle";
import { articleMedia, SAArticleMarkdown } from "./SAArticleMedia";
import articleLayout from "./test/fixtures/saArticleTranslationLayout.json";
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: ReturnType<typeof createRoot>, host: HTMLDivElement;
const target = { level: "stock" as const, target_key: "POWL", identity_id: "canonical", period_id: "period" };
const event = { event_id: "event", symbol: "POWL", target, event_key: { lineage_id: 70, period_id: "period", role: "entry" as const, event_anchor_date: "2026-10-15" } };
const pagination = { offset: 0, limit: 5, total: 1, next_offset: null };
const preview: SAReviewPreflight = {
  transport_retry: { enabled: false, rate: { max_retries: 6, max_wait_seconds: 900 },
    overload: { max_retries: 10, max_wait_seconds: 1800, delays: [5, 10, 20, 40, 80, 120, 180, 240, 300, 360] } },
  status: "ok", preflight_id: "frozen", actor: "operator", created_at: "2026-10-21", expires_at: "2099-10-21",
  article_calls: 3, comparison_calls: 1, total_calls: 4, image_count: 5, reusable_dossiers: 0,
  reusable_comparisons: 0, transfer_article_ids: ["a1", "a2", "a3"], missing_bodies: [], missing_images: ["a1"],
  scope: { mode: "events" }, before_images: [], usage: { input_bytes: 1000, image_bytes: null,
    input_tokens: 4_000_000, output_tokens: 32000, token_assurance: "CONSERVATIVE", call_cost: "unknown" },
  claude_price_basis: null, route: { model: "fixture-model", provider: "openai", effort: "medium", adapter: "openai_api", auth_mode: "api_key", status: "fixture_passed", timeout_s: 120, limits: { max_output_tokens: 8000, max_context_bytes: 32000000 } }, target: "copy",
};
beforeEach(async () => {
  vi.clearAllMocks();
  mocks.saReaderVersions.mockResolvedValue({versions:[]});
  await i18n.changeLanguage("en");
  mocks.getSAArticleReviewRuntime.mockResolvedValue({ state: "ready", reason_code: null,
    can_write: true, can_spend: true, channels: [] });
  mocks.getSAArticleReviewCapabilities.mockResolvedValue({ actor: "operator", can_write: true, can_spend: true, target: "copy" });
  mocks.getSAArticleReviewSelection.mockImplementation(async mode => ({ status: "ok", snapshot_id: "selection", pagination,
    rows: mode === "events" ? [event] : mode === "links" ? [{ link_id: 117, article_id: "a1", title: "Accepted outside queue", target }]
      : mode === "targets" ? [{ target }] : [{ article_id: "a1", title: "Retained article" }] }));
  mocks.getSAArticleReviewBatches.mockResolvedValue({ status: "ok", rows: [], pagination });
  mocks.preflightSAArticleReview.mockResolvedValue(preview);
  mocks.startSAArticleReview.mockResolvedValue({ batch_id: "batch", state: "ready" });
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", batch_id: "batch", snapshot_id: "result", pagination,
    execution: { state: "completed", running: false }, usage: { input_tokens: null, output_tokens: null },
    rows: [{ unit_id: "unit", state: "applied", article_ids: ["a1"], evidence_ref: { decision_id: "decision" } }] });
  mocks.getSAArticleReviewEvidence.mockResolvedValue({ status: "ok", snapshot_id: "e", pagination,
    rows: [{ kind: "paragraph", article_id: "a1", paragraph_id: "p1", text: "Original retained paragraph", text_pagination: pagination }] });
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.useRealTimers(); });
async function render() { await act(async () => root.render(<SAArticleReview onClose={() => {}} />)); }
async function click(label: string, scope: ParentNode = document) {
  const button = [...scope.querySelectorAll<HTMLButtonElement>("button")].find(b => (b.getAttribute("aria-label") ?? b.textContent)?.trim() === label);
  expect(button, label).toBeTruthy(); const enabled = !button!.disabled;
  await act(async () => button!.click());
  if (label === "Start batch" && enabled) {
    const confirm = [...document.querySelectorAll<HTMLButtonElement>("button")].find(b => b.textContent === "Confirm and start");
    if (confirm) await act(async () => confirm.click());
  }
}
async function selectFirst() { await act(async () => document.querySelector<HTMLInputElement>('input[data-review-selection]')!.click()); }
function field(label: string) {
  const element = [...document.querySelectorAll("label")].find(value => value.textContent?.trim() === label)?.querySelector("input");
  expect(element, label).toBeTruthy(); return element!;
}
async function fill(label: string, value: string) {
  const element = field(label);
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(element, value);
    element.dispatchEvent(new Event("input", { bubbles: true }));
  });
}
async function prepare() { await render(); await selectFirst(); await click("Preview batch"); }

it("maps duplicate URLs to their exact saved pixels, and no pixels to an invented marker",async()=>{
  const url="https://example.test/duplicate.jpg", mark="![same](<"+url+">)";
  const body="Long opening\n\n"+mark+"\n\nLater\n\n"+mark;
  const saved="短\n\n![]()\n\n"+mark+"\n\n![]()";
  const media=articleMedia(body,[{url,ref:"a",index:0,width:20,height:10},{url,ref:"b",index:1,width:30,height:15}],vi.fn(async ref=>({png:ref==="a"?"YQ==":"Yg=="})));
  await act(async()=>root.render(<SAArticleMarkdown media={media} translation={saved} imagePositions={[
    [saved.indexOf("![]()"),body.indexOf(mark)],[saved.lastIndexOf("![]()"),body.lastIndexOf(mark)]]}/>));
  expect(host.querySelector(".sa-reader-source-images")).toBeNull();
  const buttons=[...host.querySelectorAll<HTMLButtonElement>("p button")];
  expect(buttons).toHaveLength(2);
  await act(async()=>buttons[1].click());
  expect(document.querySelector("[role=dialog] img")?.getAttribute("src")).toBe("data:image/png;base64,Yg==");
  await click("Close image");
  await act(async()=>buttons[0].click());
  expect(document.querySelector("[role=dialog] img")?.getAttribute("src")).toBe("data:image/png;base64,YQ==");
});

it("places the saved backend translation's figures in their original paragraphs; prose links are original-only",async()=>{
  const url="https://cdn.example.test/q.png?x=A%2FB#v", result=articleLayout.result;
  const media=articleMedia(articleLayout.body,[{url,ref:"first",index:0,width:10,height:20},{url,ref:"second",index:1,width:20,height:10}],
    async ref=>({png:ref==="first"?"YQ==":"Yg=="}));
  await act(async()=>root.render(<><section id="original"><SAArticleMarkdown media={media}/></section>
    <section id="translated"><SAArticleMarkdown media={media} translation={result.text}
      imagePositions={result.image_positions as [number,number][]}/></section></>));
  const original=host.querySelector("#original")!, translated=host.querySelector("#translated")!;
  expect(original.querySelector('a[href="https://example.test/source"]')).not.toBeNull();
  expect(translated.querySelector("a, .sa-reader-source-images, img")).toBeNull();
  const rows=[...translated.querySelectorAll("p")];
  expect(rows.map(p=>p.textContent)).toEqual([articleLayout.translations[0],"View original image",
    articleLayout.translations[1],"No image was retained in this edition.",articleLayout.translations[2],
    "View original image",articleLayout.translations[3]]);
  await click("View original image",rows[5]);
  expect(document.querySelector("[role=dialog] img")?.getAttribute("src")).toBe("data:image/png;base64,Yg==");
});

it("does not invent a source for missing media or silently open a remote image if a local read fails",async()=>{
  const url="https://example.test/photo.png?a=1&b=2#photo";
  const body="[Image reference unavailable: missing photo]\n\n![private](http://127.0.0.1/test)\n\n![stored](<"+url+">)";
  const media=articleMedia(body,[{url,ref:"r",index:1,width:20,height:10}],async()=>{throw Error("unavailable");});
  await act(async()=>root.render(<SAArticleMarkdown media={media}/>));
  expect(host.textContent).toContain("No image was retained in this edition.");
  expect(host.textContent).toContain("The saved image could not be read.");
  expect(host.textContent).not.toContain("missing photo");
  expect([...host.querySelectorAll("a")].map(a=>a.getAttribute("href"))).toEqual([url]);
  expect(host.querySelector("img")).toBeNull();
});

it.each([true,false])("reads saved article images without fetching the publisher or retranslating (legacy missing marker: %s)",async missing=>{
  const local="https://cdn.example.test/photo.jpg?sig=A%2Fb&v=2#photo", remote="https://cdn.example.test/chart.png?x=%2B&copy;=1#chart";
  const body = `Before\n\n[![traffic light](<${local}>)](<https://example.test/site>)\n\nEarnings chart\n\n![chart](<${remote}>)\n\nAfter`;
  mocks.getSAReviewBatchArticle.mockResolvedValue({article_id:"one",title:"Edition",body_markdown:body,body_sha256:"b".repeat(64),images:[{index:0,ref:"r",url:local,width:320,height:160}]});
  mocks.getSAReviewBatchImage.mockResolvedValue({png:"cGl4ZWxz"});
  mocks.saReaderVersions.mockResolvedValue({versions:[{id:"v",created_at:"2026-11-25",route:{model:"model"},status:"completed",parts:1}]});
  mocks.saReaderVersion.mockResolvedValue({id:"v",text:(missing?"Before":`Before\n\n![obsolete alt](<${local}>)`)+
    "\n\n![invented](https://invented.example.test/x)\n\n[wrong](https://invented.example.test/read)\n\nAfter"});
  await act(async()=>root.render(<ArticleLink batch="batch" id="one" title="Open edition"/>));
  await click("Open edition"); await click("Translations");
  const [left,right]=document.querySelector(".sa-reader-parallel")!.children;
  const url="data:image/png;base64,cGl4ZWxz";
  expect(left.querySelector("img")?.getAttribute("src")).toBe(url);
  expect((left.querySelector(".sa-reader-image-box") as HTMLSpanElement).style.aspectRatio).toContain("320");
  expect(left.textContent).not.toContain("traffic light");
  expect(left.querySelector("img")?.alt).toBe("traffic light");
  expect(right.querySelector("img")).toBeNull();
  expect([...right.querySelectorAll("a")].some(a=>a.getAttribute("href")?.includes("invented"))).toBe(false);
  const external=[...right.querySelectorAll("a")].find(a=>a.textContent?.includes("Open source image"));
  expect(external?.getAttribute("href")).toBe(remote);
  expect(document.querySelectorAll("a a, a button, img[src^=http]")).toHaveLength(0);
  await click("View original image",right);
  expect(document.querySelectorAll(`[role=dialog] img[src="${url}"]`)).toHaveLength(2);
  expect(mocks.getSAReviewBatchImage).toHaveBeenCalledTimes(1);
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
  expect(mocks.previewSAReaderVersion).not.toHaveBeenCalled();
});

function datedRow():SAReviewRow {
  return {unit_id:"event", state:"suggested", article_ids:["one","two"],article_titles:["Named company","Weekly recap"],
    event_dates:{symbol:"SYN",company:"Synthetic Co",key:event.event_key,identity_id:"canonical",
      action:"entry",outcome:"exception",nominated:null,can_correct:true,current_link:null,
      latest:{day:"2026-11-04",action:"full_exit",observed_at:"2026-11-05T12:00:00Z",as_of:"2026-11-07T12:00:00Z"}},
    article_dates:[
      {article_id:"one",review_source:"1".repeat(64),title:"Named company",day:"2026-10-15",published_at:"2026-10-15",precision:"date",delta:0,
        kinds:["company_analysis"],assessment:"insufficient",reason:"The company is named, but the product attribution is unclear."},
      {article_id:"two",review_source:"2".repeat(64),title:"Weekly recap",day:"2026-10-16",published_at:"2026-10-16T20:00:00Z",precision:"timestamp",delta:1,
        kinds:["portfolio_review"],assessment:"supported",reason:"A later recap confirms the event, not the original rationale.",
        quotes:["We had added the company."]}]};
}

it.each([["en",enReviewText],["zh-Hant",zhHantReviewText]] as const)("compares original dates, holdings and reasons inline and opens the frozen source (%s)", async (locale,labels)=>{
  await i18n.changeLanguage(locale);
  mocks.getSAArticleReviewBatches.mockResolvedValue({status:"ok",rows:[{batch_id:"batch",state:"completed"}],pagination});
  mocks.getSAArticleReview.mockResolvedValue({status:"ok",rows:[datedRow()],execution:{state:"completed",running:false},pagination});
  mocks.getSAReviewBatchArticle.mockResolvedValue({article_id:"one",title:"Named company",body_markdown:"Original body retained with the batch.",
    body_sha256:"b".repeat(64),published_date:"2026-10-15"});
  await render(); await click(labels.openBatch);
  const dates=document.querySelector(".sa-event-dates")!, list=document.querySelector(".sa-dated-articles")!;
  expect(dates.textContent).toContain(labels.reviewedEvent+"2026-10-15");
  expect(dates.textContent).toContain(labels.latestMembership+"2026-11-04");
  expect(dates.textContent).toContain(labels.portfolioExit);
  expect(list.textContent).toContain(labels.onEventDay);
  expect(list.textContent).toContain("A later recap confirms the event");
  expect(list.querySelector("blockquote")?.textContent).toBe("We had added the company.");
  expect(list.textContent).toContain(labels.kindReview);
  expect(list.textContent).not.toContain(labels.modelMain);
  expect(document.body.textContent).toContain(labels.noChosenMain);
  await click("Named company",list);
  expect(mocks.getSAReviewBatchArticle).toHaveBeenCalledWith("batch","one");
  expect(document.body.textContent).toContain("Original body retained with the batch.");
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
  expect(mocks.previewSAArticleRelationship).not.toHaveBeenCalled();
});

it.each([false,true])("requires a reason and preview before changing the event link, without rerunning (existing link: %s)",async existing=>{
  const row=datedRow(), labels=enReviewText;
  if(existing)row.event_dates!.current_link={article_id:"prior",link_id:41,title:"Prior link"};
  mocks.getSAArticleReviewBatches.mockResolvedValue({status:"ok",rows:[{batch_id:"b",state:"completed"}],pagination});
  mocks.getSAArticleReview.mockResolvedValue({status:"ok",rows:[row],execution:{state:"completed",running:false},pagination});
  mocks.previewSAArticleRelationship.mockImplementation(async action=>({action,before:{stock_links:[],background_relations:[],focus_overrides:[]}}));
  mocks.decideSAArticleRelationship.mockResolvedValue({status:"applied"});
  await render(); await click(labels.openBatch); await click(labels.chooseEventArticle);
  const dialog=document.querySelector('[role="dialog"][aria-label="Relationship correction"]')!;
  expect(dialog.textContent).toContain("2026-10-15");
  expect(dialog.textContent).toContain(existing ? "Prior link" : labels.noEventLink);
  await click(labels.inspect, dialog);
  expect(mocks.previewSAArticleRelationship).not.toHaveBeenCalled();
  await act(async()=>{
    const field=dialog.querySelector("textarea")!;
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,"value")!.set!.call(field,"Compared the dated originals.");
    field.dispatchEvent(new Event("input",{bubbles:true}));
  });
  await click(labels.inspect,dialog);
  expect(mocks.previewSAArticleRelationship.mock.lastCall?.[0]).toMatchObject({kind:existing?"replace_link":"link_event_article",
    event_id:"event",event_anchor_date:"2026-10-15",selected_stock_link_ids:existing?[41]:[],article_id:"one",role:"entry",subtype:"entry",
    review_source:"1".repeat(64)});
  expect(mocks.decideSAArticleRelationship).not.toHaveBeenCalled();
  await click(labels.confirm,dialog);
  expect(mocks.decideSAArticleRelationship).toHaveBeenCalledTimes(1);
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});

it("selects every matching page atomically and previews only the explicitly chosen group", async () => {
  let changes = false;
  const events = Array.from({length:103}, (_,i) => ({...event, event_id:"unit-"+i, event_key:{...event.event_key,lineage_id:i+1}}));
  mocks.getSAArticleReviewSelection.mockImplementation(async (mode, page) => {
    if (mode !== "events") return {status:"ok",rows:[],pagination};
    const offset = page.offset ?? 0, limit=page.limit;
    if (changes && offset >= 20) return {status:"unavailable",error_code:"snapshot_changed"};
    return {status:"ok",snapshot_id:"frozen-set",rows:events.slice(offset,offset+limit),
      pagination:{offset,limit,total:events.length,next_offset:offset+limit < events.length ? offset+limit : null}};
  });
  await render(); await click("Select this page"); changes=true;
  await click("Select all matching (103)");
  expect(document.body.textContent).toContain("Selected: 20");
  changes=false; await click("Select all matching (103)");
  expect(document.body.textContent).toContain("Selected: 103");
  expect(mocks.preflightSAArticleReview).not.toHaveBeenCalled();
  const el = [...document.querySelectorAll("select")].find(s => s.parentElement?.textContent?.startsWith("Group to preview"))!;
  await act(async () => {el.value="1";el.dispatchEvent(new Event("change",{bubbles:true}));});
  await click("Preview batch");
  expect(mocks.preflightSAArticleReview.mock.lastCall?.[0].event_keys.map((k: typeof event.event_key) => k.lineage_id)).toEqual([101,102,103]);
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});

it("takes only the filtered saved articles into a new selection without executing", async () => {
  mocks.getSAArticleReviewBatches.mockResolvedValue({status:"ok",rows:[{batch_id:"stored",state:"completed"}],pagination});
  mocks.getSAArticleReview.mockImplementation(async (_id,page) => ({status:"ok",snapshot_id:"batch-matches",
    issue_counts:{http_401:1},pagination:{...pagination,total:1},execution:{state:"completed",running:false},rows:[{unit_id:"a",
      article_ids:[page.decision_filter === "protected_conflict" ? "protected" : "normal"],state:"suggested"}]}));
  await render(); await click("Open batch");
  const filter = [...document.querySelectorAll("select")].find(s => s.parentElement?.textContent?.startsWith("Judgment"))!;
  await act(async () => {filter.value="protected_conflict";filter.dispatchEvent(new Event("change",{bubbles:true}));});
  const issues = [...document.querySelectorAll("select")].find(s=>s.parentElement?.textContent?.startsWith("Problem type"))!;
  expect(issues.textContent).toContain("HTTP 401 (1)");
  await act(async()=>{issues.value="http_401";issues.dispatchEvent(new Event("change",{bubbles:true}));});
  await click("Select all matching (1)");
  expect(mocks.getSAArticleReview.mock.lastCall?.[1]).toMatchObject({issue_filter:"http_401",decision_filter:"protected_conflict"});
  await click("Use selected articles in a new batch");
  expect(document.body.textContent).toContain("Selected: 1");
  expect(document.querySelector('select[multiple]')).not.toBeNull();
  expect(mocks.preflightSAArticleReview).not.toHaveBeenCalled(); expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});

it("opens cited retained text in place and only translates on confirmed spend", async () => {
  const answer = JSON.stringify({reason:"Comparison rationale. See cite-7. Not a reference: p9.", evidence:["cite-7"], url:"https://example.org/report",
    unsafe:"javascript:alert(1)", embedded:"https://someone:password@example.org/private"});
  mocks.getSAArticleReviewBatches.mockResolvedValue({ status:"ok",rows:[{batch_id:"b",state:"completed"}],pagination });
  mocks.getSAArticleReview.mockResolvedValue({ status:"ok",rows:[{unit_id:"u",completion_ref:{unit_id:"u",round_count:1}}],pagination });
  mocks.getSAArticleReviewCompletion.mockImplementation(async (_b,_u,_r,p) => p.source_ref
    ? {status:"ok",source:{ref:"cite-7",article_id:"sa-1",kind:"paragraph",title:"Frozen article",url:"https://example.org/article",before:"Before ",quote:"Frozen quote",after:" after"}}
    : {status:"ok",snapshot_id:"immutable",reference_ids:["cite-7"],text:answer,completion:{round_count:1}});
  const route={model:"translation-choice",effort:"high",auth_mode:"claude_code_oauth",provider:"anthropic"};
  const version={id:"v1",parts:1,created_at:"2026-11-20",route,text:"合成整段譯文"};
  mocks.previewSAReaderVersion.mockResolvedValue({ticket:"once",route,confirmed_before:false,parts:1});
  mocks.confirmSAReaderVersion.mockResolvedValue(version); mocks.saReaderVersion.mockResolvedValue(version);
  await render(); await click("Open batch"); await click("Answer attempts");
  await click("cite-7");
  let dialog=document.querySelector('[role="dialog"][aria-label="Saved source"]')!;
  expect(dialog.querySelector("mark")?.textContent).toBe("Frozen quote");
  expect(dialog.querySelector("a")?.href).toBe("https://example.org/article");
  expect(document.querySelector('a[href^="javascript:"],a[href*="password"]')).toBeNull();
  expect(dialog.querySelector("blockquote")?.textContent).toBe("Before Frozen quote after");
  expect(Array.from(document.querySelectorAll("button")).some(b=>b.textContent==="p9")).toBe(false);
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
  await click("Translations",dialog);
  await click("Translate full text",dialog);
  expect(document.body.textContent).toContain("translation-choice");
  expect(mocks.previewSAReaderVersion).toHaveBeenCalledWith({kind:"citation",batch:"b",unit:"u",round:0,snapshot_id:"immutable",ref:"cite-7"},"translation");
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
  await click("Confirm model request"); expect(dialog.textContent).toContain("合成整段譯文");
  await click("Close",document.querySelector('[role="dialog"][aria-label="Saved source"]')!);
  await click("Original answer"); expect(document.body.textContent).toContain(answer);
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});

it("shows an increased whole-document translation budget without dispatching before confirmation", async () => {
  const doc={kind:"provider_news" as const,capture_id:"fixture",text_sha256:"0".repeat(64)};
  const route={model:"gpt-6-luna",effort:"high",auth_mode:"chatgpt_oauth",provider:"openai"};
  mocks.previewSAReaderVersion.mockResolvedValue({ticket:"whole",version:"v",route,mode:"translation",choices:{translation:1},
    parts:1,confirmed_before:false,retry_uncertain:false,translation_input_tokens:10004,estimated_output_tokens:20008,
    output_tokens:21032,output_limit_enforced:false});
  const result={id:"v",route,mode:"translation",parts:1,completed_parts:1,status:"completed",created_at:"2026-11-21"};
  mocks.confirmSAReaderVersion.mockResolvedValue(result);mocks.saReaderVersion.mockResolvedValue(result);
  await act(async()=>root.render(<SAReaderVersions doc={doc}>Saved source</SAReaderVersions>));
  await click("Translations"); await click("Translate full text");
  const dialog=document.querySelector<HTMLElement>('[role="dialog"]')!;
  expect(dialog.textContent).toContain("21,032");
  expect(dialog.textContent).toContain("Planned requests: 1");
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
  await click("Confirm model request");
  expect(mocks.confirmSAReaderVersion).toHaveBeenCalledExactlyOnceWith(doc,"translation","whole","translation",false);
});

it("offers a whole translation with the route ceiling and confirms only the selected alternative", async () => {
  const doc={kind:"market_news" as const,capture_id:"fixture",text_sha256:"0".repeat(64)};
  const route={model:"gpt-6-luna",effort:"high",auth_mode:"chatgpt_oauth",provider:"openai"};
  mocks.previewSAReaderVersion.mockResolvedValue({ticket:"choice",version:"v",route,mode:"translation",choices:{translation:2,whole:1},
    parts:2,confirmed_before:false,retry_uncertain:false,translation_input_tokens:7008,estimated_output_tokens:7170,output_tokens:8192,
    whole_input_tokens:7004,whole_estimated_output_tokens:14008,whole_output_tokens:8192,output_limit_enforced:false});
  const result={id:"v",route,mode:"translation",parts:1,completed_parts:0,status:"context_rejected",length_reason:"output",can_split:true,created_at:"2026-11-21"};
  mocks.confirmSAReaderVersion.mockResolvedValue(result);mocks.saReaderVersion.mockResolvedValue(result);
  await act(async()=>root.render(<SAReaderVersions doc={doc}>Saved source</SAReaderVersions>));
  await click("Translations"); await click("Translate full text");
  const dialog=document.querySelector<HTMLElement>('[role="dialog"]')!;
  const options=dialog.querySelectorAll<HTMLInputElement>('input[type="radio"]');
  expect(options[0].checked).toBe(true);
  await act(async()=>options[1].click());
  expect(dialog.textContent).toContain("14,008");
  expect(dialog.textContent).toContain("may be cut short");
  expect(dialog.textContent).toContain("Planned requests: 1");
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
  await click("Confirm model request");
  expect(mocks.confirmSAReaderVersion).toHaveBeenCalledExactlyOnceWith(doc,"translation","choice","whole",false);
  expect(host.textContent).toContain("The provider reached its output limit.");
});

it("preselects a long news summary in sections but spends only on the option explicitly confirmed", async () => {
  const doc={kind:"provider_news" as const,capture_id:"fixture",text_sha256:"0".repeat(64)};
  const route={model:"summary-choice",effort:"low",auth_mode:"chatgpt_oauth",provider:"openai"};
  mocks.previewSAReaderVersion.mockResolvedValue({ticket:"ticket",version:"v",route,mode:"sections",choices:{whole:1,sections:3},
    parts:3,confirmed_before:true,retry_uncertain:false,target_tokens:258000,estimated_tokens:300000});
  const result={id:"v",route,mode:"whole",parts:1,completed_parts:0,status:"context_rejected",created_at:"2026-11-21"};
  mocks.confirmSAReaderVersion.mockResolvedValue(result);mocks.saReaderVersion.mockResolvedValue(result);
  await act(async()=>root.render(<SAReaderVersions doc={doc}>Saved source</SAReaderVersions>));
  await click("Saved summaries"); await click("Generate summary");
  const dialog=document.querySelector<HTMLElement>('[role="dialog"]')!;
  const options=dialog.querySelectorAll<HTMLInputElement>('input[type="radio"]');
  expect(options[0].checked).toBe(true);
  expect(dialog.textContent).toContain("258,000");
  expect(dialog.textContent).toContain("2 section requests + 1 whole-document synthesis");
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
  await act(async()=>options[1].click());
  expect(dialog.textContent).toContain("Planned requests: 1");
  await click("Confirm model request");
  expect(mocks.confirmSAReaderVersion).toHaveBeenCalledExactlyOnceWith(doc,"summary","ticket","whole",false);
  expect(host.textContent).toContain("No alternative request was sent");
  expect(mocks.previewSAReaderVersion).toHaveBeenCalledTimes(1);
});

it.each([
  ["en", "translation", "Translations", "Effort", "Unknown"],
  ["zh-Hant", "summary", "摘要", "推理強度", "未知"],
] as const)("labels each saved version with its recorded effort (%s, %s)", async (language, kind, tab, effortLabel, unknown) => {
  await i18n.changeLanguage(language);
  const doc = {kind: "article" as const, article_id: "fixture", body_sha256: "a".repeat(64)};
  const created = "2099-02-05T12:00:00Z";
  const versions = ["high", "low", undefined].map((effort, index) => ({
    id: `version-${index}`, parts: 1, status: "completed", created_at: created,
    route: {model: "test-model", ...(effort ? {effort} : {})},
  }));
  mocks.saReaderVersions.mockResolvedValue({versions});
  mocks.saReaderVersion.mockResolvedValue({parts: 1, text: "Saved text"});
  await act(async () => root.render(<SAReaderVersions doc={doc} canGenerate={false}>Original</SAReaderVersions>));
  await click(tab);

  const select = host.querySelector("select")!;
  const options = Array.from(select.options);
  expect(options.map(option => option.value)).toEqual(versions.map(row => row.id));
  for (const [index, effort] of ["high", "low", unknown].entries()) {
    expect(options[index].textContent).toContain("test-model");
    expect(options[index].textContent).toContain(`${effortLabel}: ${effort}`);
    expect(options[index].textContent).toContain(new Date(created).toLocaleString());
  }
  await act(async () => { select.value = versions[1].id; select.dispatchEvent(new Event("change", {bubbles: true})); });
  expect(mocks.saReaderVersion).toHaveBeenLastCalledWith(doc, kind, versions[1].id);
  expect(mocks.previewSAReaderVersion).not.toHaveBeenCalled();
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
});

it("dates the saved synthesis and each section from the pinned sources, not from generation or current metadata", async () => {
  const doc={kind:"article" as const,article_id:"one",body_sha256:"0".repeat(64)};
  const origin={basis:"answer" as const,articles:[{id:"a",title:"First article",published:"2025-01-02"},{id:"b",title:"Second article",published:null}]};
  const route={model:"gpt-6-luna",effort:"low",auth_mode:"chatgpt_oauth",provider:"openai"};
  const row={id:"v",route,parts:3,status:"completed",created_at:"2026-11-20T10:00:00Z"};
  mocks.saReaderVersions.mockResolvedValue({versions:[row]});
  mocks.saReaderVersion.mockResolvedValue({...row,origin,text:"Final digest",section_summaries:["Part one","Part two"]});
  await act(async()=>root.render(<SAReaderVersions doc={doc} origin={{basis:"article",articles:[{id:"a",title:"Revised",published:"2025-12-10"}]}}>Original</SAReaderVersions>));
  await click("Saved summaries");
  const output=host.querySelector('section[aria-label="Saved summaries"]')!;
  expect(output).not.toBeNull();
  expect([...output.querySelectorAll("time")].map(node=>node.dateTime)).toEqual(Array(3).fill("2025-01-02"));
  expect(output.textContent).toContain("Second article");
  expect(output.textContent).not.toContain("2025-12-10");
  expect(host.querySelector("option")?.textContent).toContain("Generated");
  expect(mocks.previewSAReaderVersion).not.toHaveBeenCalled();
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
});

it("does not invent the date of a legacy mutable summary", async () => {
  const doc={kind:"market_news" as const,capture_id:"news",text_sha256:"0".repeat(64)};
  const row={id:"old",route:{model:"saved"},parts:1,created_at:"2026-01-01"};
  mocks.saReaderVersions.mockResolvedValue({versions:[row]});
  mocks.saReaderVersion.mockResolvedValue({...row,text:"Older saved summary"});
  await act(async()=>root.render(<SAReaderVersions doc={doc} origin={{basis:"summary_only",articles:[{id:"news",title:"Now",published:"2026-01-07"}]}}>Original</SAReaderVersions>));
  await click("Saved summaries"); const output=host.querySelector('section[aria-label="Saved summaries"]')!;
  expect(output.querySelector("time")).toBeNull();
  expect(output.textContent).toContain("did not retain the original publication date");
});

it("shows a lost translation as unknown rather than loading when the reader is reopened", async () => {
  const doc={kind:"article" as const,article_id:"syn",body_sha256:"0".repeat(64)};
  const row={id:"v",route:{model:"saved"},parts:1,completed_parts:0,status:"outcome_unknown",created_at:"2026-11-24"};
  mocks.saReaderVersions.mockResolvedValue({versions:[row]});
  mocks.saReaderVersion.mockResolvedValue({...row,retained_parts:[]});
  await act(async()=>root.render(<SAReaderVersions doc={doc}>Original</SAReaderVersions>));
  await click("Translations");
  const output=host.querySelector('section[aria-label="Translations"]')!;
  expect(host.textContent).toContain("Saved responses: 0 / 1");
  expect(output.textContent).toContain("No response was saved");
  expect(output.querySelector("time")).toBeNull();
  expect(output.textContent).not.toContain("Request timed out");
  expect(host.textContent).not.toContain("Loading");
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
  expect(mocks.previewSAReaderVersion).not.toHaveBeenCalled();
});

it("reopens a running translation and retrieves its finished text without dispatching again", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-11-24T15:06:30Z"));
  const doc={kind:"article" as const,article_id:"syn",body_sha256:"0".repeat(64)};
  const route={model:"saved",provider:"anthropic",auth_mode:"claude_code_oauth",effort:"high"};
  const row={id:"v",parts:1,route,created_at:"2026-11-24"};
  const finished={...row,status:"completed",completed_parts:1,text:"Saved translation"};
  const running={...row,status:"running",completed_parts:0,attempt:{started_at:"2026-11-24T15:06:26Z",timeout_s:127}};
  let listed=false,done=false,finish!:()=>void;
  mocks.previewSAReaderVersion.mockResolvedValue({ticket:"t",version:"v",route,mode:"translation",choices:{translation:1},parts:1,confirmed_before:true});
  mocks.confirmSAReaderVersion.mockImplementation(()=>new Promise(resolve=>{
    finish=()=>{done=true;resolve(finished);};
  }));
  mocks.saReaderVersions.mockImplementation(async()=>({versions:!listed?[]:[done?finished:running]}));
  mocks.saReaderVersion.mockImplementation(async()=>done?finished:{...running,retained_parts:[]});
  const show=async()=>{await act(async()=>root.render(<SAReaderVersions doc={doc}>Original</SAReaderVersions>));await click("Translations");};
  await show(); await click("Translate full text");
  await act(async()=>root.render(null));
  await show();
  expect(host.querySelector<HTMLButtonElement>(".sa-review-toolbar button")?.disabled).toBe(true);
  listed=true;
  await act(async()=>{await vi.advanceTimersByTimeAsync(610);});
  expect(host.textContent).toContain("Waiting for the current response");
  expect(host.querySelector("time")?.dateTime).toBe(running.attempt.started_at);
  expect(host.textContent).toContain("Waited: 4 s");
  expect(host.textContent).toContain("Request timeout: 127 s");
  expect(host.textContent).not.toContain("Loading");
  mocks.saReaderVersions.mockRejectedValueOnce(new Error("local read failed"));
  await act(async()=>{await vi.advanceTimersByTimeAsync(1100);});
  expect(host.textContent).toContain("Cannot refresh the request status");
  expect(host.textContent).toContain("Waited: 5 s");
  expect(mocks.confirmSAReaderVersion).toHaveBeenCalledTimes(1);
  await act(async()=>{finish();await vi.advanceTimersByTimeAsync(1100);});
  expect(host.textContent).toContain("Saved translation");
  expect(host.querySelector<HTMLButtonElement>(".sa-review-toolbar button")?.disabled).toBe(false);
  expect(mocks.confirmSAReaderVersion).toHaveBeenCalledTimes(1);
  expect(mocks.previewSAReaderVersion).toHaveBeenCalledTimes(1);
});

it("shows a retained failure category and elapsed time but never infers a reason for legacy attempts", async () => {
  const doc={kind:"article" as const,article_id:"syn",body_sha256:"0".repeat(64)};
  const row={id:"v",route:{model:"saved"},parts:1,completed_parts:0,status:"outcome_unknown",created_at:"2026-11-24",
    attempt:{started_at:"2026-11-24T15:06:26Z",timeout_s:127},failure:{category:"connection",elapsed_s:13}};
  mocks.saReaderVersions.mockResolvedValue({versions:[row]});
  mocks.saReaderVersion.mockResolvedValue({...row,retained_parts:[]});
  await act(async()=>root.render(<SAReaderVersions doc={doc}>Original</SAReaderVersions>));
  await click("Translations");
  const output=host.querySelector('section[aria-label="Translations"]')!;
  expect(output.textContent).toContain("Connection interrupted");
  expect(output.textContent).toContain("13 s");
  expect(output.textContent).toContain("No response was saved");
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
});

it.each([
  ["turn_limit",{result_subtype:"error_max_turns"},"Model turn limit reached","error_max_turns"],
  ["rate",{result_subtype:"error_during_execution",http_status:429},"Rate limit reached","HTTP 429"],
  ["cli_process",{sdk_exception:"ProcessError"},"Local model process stopped","ProcessError"],
])("shows the recorded reader failure %s without sending another request", async (category,claude,label,detail) => {
  const doc={kind:"article" as const,article_id:"syn",body_sha256:"0".repeat(64)};
  const row={id:"v",route:{model:"saved"},parts:1,completed_parts:0,status:"outcome_unknown",created_at:"2026-11-24",
    failure:{category,elapsed_s:12,claude}};
  mocks.saReaderVersions.mockResolvedValue({versions:[row]});
  mocks.saReaderVersion.mockResolvedValue({...row,retained_parts:[]});
  await act(async()=>root.render(<SAReaderVersions doc={doc}>Original</SAReaderVersions>));
  await click("Translations");
  const output=host.querySelector('section[aria-label="Translations"]')!;
  expect(output.textContent).toContain(label);
  expect(output.textContent).toContain(detail);
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
});

it("finds literal wording with context locally, including punctuation, without asking a model", async () => {
  await act(async()=>root.render(<SAArticleFind body="Proposed [ADD]? No. Later: [add]? Still a question."/>));
  const input=host.querySelector<HTMLInputElement>("input")!;
  async function find(value:string) {await act(async()=>{
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value")!.set!.call(input,value);
    input.dispatchEvent(new Event("input",{bubbles:true}));
  });}
  await find("[add]?");
  expect(host.querySelector("mark")?.textContent).toBe("[ADD]?");
  await click("Next match"); expect(host.querySelector("mark")?.textContent).toBe("[add]?");
  await find("removed"); expect(host.textContent).toContain("may use different wording");
  expect(mocks.getSAArticleReviewCompletion).not.toHaveBeenCalled();
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
});

it("quotes only smaller translation segments and distinguishes a local login failure from a lost response", async () => {
  const doc={kind:"market_news" as const,capture_id:"local",text_sha256:"0".repeat(64)};
  const route={model:"gpt-6-luna",effort:"low",auth_mode:"chatgpt_oauth",provider:"openai"};
  const row={id:"saved-v",route,mode:"translation",parts:3,completed_parts:1,status:"context_rejected",can_split:true,created_at:"2026-11-21"};
  mocks.saReaderVersions.mockResolvedValue({versions:[row]});
  mocks.saReaderVersion.mockResolvedValue({...row,retained_parts:[["saved"] ]});
  mocks.previewSAReaderVersion.mockResolvedValue({ticket:"once",version:row.id,route,mode:"translation",choices:{translation:3},
    parts:3,confirmed_before:false,retry_uncertain:false,split_part:2,additional_calls:1,output_tokens:16384,output_limit_enforced:false});
  mocks.confirmSAReaderVersion.mockResolvedValue({...row,status:"not_sent",not_sent_reason:"credentials",parts:4});
  await act(async()=>root.render(<SAReaderVersions doc={doc}>Local text</SAReaderVersions>));
  await click("Translations"); await click("Preview smaller sections");
  const dialog=document.querySelector<HTMLElement>('[role="dialog"]')!;
  expect(dialog.textContent).toContain("Split section 2 into two: 1 extra call");
  expect(dialog.textContent).toContain("Planned requests: 3");
  expect(dialog.textContent).toContain("16,384");
  expect(dialog.textContent).toContain("do not accept this request limit");
  expect(mocks.confirmSAReaderVersion).not.toHaveBeenCalled();
  await click("Confirm model request");
  expect(mocks.confirmSAReaderVersion).toHaveBeenCalledExactlyOnceWith(doc,"translation","once","translation",false);
  expect(host.textContent).toContain("Not sent: the selected sign-in");
  expect(host.textContent).not.toContain("may have been sent");
});

it("showsAnUnavailableReviewServiceWithoutSendingAnyModelRequest", async () => {
  mocks.getSAArticleReviewRuntime.mockResolvedValue({ state: "unavailable", reason_code: "review_schema_setup_required",
    can_write: true, can_spend: true, channels: [] });
  mocks.retrySAArticleReviewRuntime.mockResolvedValue({ state: "ready", reason_code: null,
    can_write: true, can_spend: true, channels: [] });
  await render();
  expect(document.body.textContent).toContain("review_schema_setup_required");
  expect(document.body.textContent).toContain("Database conversion required");
  expect(mocks.previewSAArticleReviewCapability).not.toHaveBeenCalled();
  expect(mocks.startSAArticleReviewCapability).not.toHaveBeenCalled();
  await click("Recheck service");
  expect(mocks.retrySAArticleReviewRuntime).toHaveBeenCalledOnce();
  expect(mocks.startSAArticleReviewCapability).not.toHaveBeenCalled();
});

it("requiresAnExplicitCapabilityPreviewAndConfirmationBeforeSpending", async () => {
  const probe = { preview_id: "b".repeat(64), status: "preview", model: "claude-fable-5-2", adapter: "claude",
    effort: "high", initial_calls: 2, max_calls: 6,
    cost_usd: null, reason_code: null, calls_completed: 0, dispatched_calls: 0,
    usage: { input_tokens: null, output_tokens: null, cost_usd: null } };
  mocks.previewSAArticleReviewCapability.mockResolvedValue(probe);
  mocks.startSAArticleReviewCapability.mockResolvedValue({ ...probe, status: "passed", calls_completed: 2,
    usage: { input_tokens: 900, output_tokens: 200, cost_usd: null } });
  await render();
  expect(mocks.previewSAArticleReviewCapability).not.toHaveBeenCalled();
  await click("Preview capability check");
  expect(mocks.startSAArticleReviewCapability).not.toHaveBeenCalled();
  expect(document.body.textContent).toContain("claude-fable-5-2");
  expect(document.body.textContent).toContain("Claude subscription");
  expect(document.body.textContent).toContain("Minimum calls");
  expect(document.body.textContent).not.toContain("Maximum provider turns");
  expect(document.body.textContent).not.toContain("Estimated input token");
  await click("Run capability check");
  expect(mocks.startSAArticleReviewCapability).not.toHaveBeenCalled();
  await click("Confirm quota use");
  expect(mocks.startSAArticleReviewCapability).toHaveBeenCalledOnce();
  expect(mocks.startSAArticleReviewCapability).toHaveBeenCalledWith(expect.objectContaining({ preview_id: probe.preview_id }));
  expect(document.body.textContent).toContain("Capability check passed");
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});

it.each(["en", "zh-Hant"])("explainsDesktopPermissionDenialWithoutSpending %s", async language => {
  await i18n.changeLanguage(language);
  const text = language === "en" ? enReviewText : zhHantReviewText;
  mocks.previewSAArticleReviewCapability.mockRejectedValueOnce(new ApiError("denied", "/preview", 403,
    "review_application_permission_required", null));
  await render();
  await click(text.probePreview);
  const alert = document.querySelector(".sa-review-runtime [role='alert']");
  expect(alert?.textContent).toContain(language === "en" ? "The app has not authorized this operation." : "App 未授權此操作。");
  expect(alert?.textContent).toContain("review_application_permission_required");
  expect(mocks.startSAArticleReviewCapability).not.toHaveBeenCalled();
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});

it("showsPersistedCapabilityDateAndOriginalSdkForTheSelectedRoute", async () => {
  mocks.getSAArticleReviewRuntime.mockResolvedValue({ state: "ready", reason_code: null,
    can_write: true, can_spend: true, channels: [], capability: { status: "passed", reason_code: null,
      model: "gpt-6-luna", adapter: "chatgpt", effort: "low", checked_at: "2026-11-15T12:00:00Z", sdk_version: "3.50.0" } });
  await render();
  expect(document.body.textContent).toContain("Capability check passed");
  expect(document.body.textContent).toContain("ChatGPT subscription");
  expect(document.body.textContent).toContain("2026-11-15");
  expect(document.body.textContent).toContain("3.50.0");
  expect(mocks.startSAArticleReviewCapability).not.toHaveBeenCalled();
});

it.each(["en", "zh-Hant"])("explainsClosedCombinationsWithoutOfferingAnImpossibleProbe %s", async language => {
  mocks.getSAArticleReviewRuntime.mockResolvedValue({ state: "ready", reason_code: null,
    can_write: true, can_spend: true, channels: [], capability: {
      status: "unavailable", reason_code: "review_combination_not_open" } });
  await i18n.changeLanguage(language);
  await render();
  const text = language === "en" ? enReviewText : zhHantReviewText;
  expect(document.body.textContent).toContain(language === "en"
    ? "This channel/model is not open for SA review" : "這個通道／模型尚未開放 SA 審閱");
  expect(document.body.textContent).toContain(text.channelClaude);
  expect(document.body.textContent).toContain(text.channelChatGPT);
  expect(document.body.textContent).not.toContain(text.probeRequired);
  const button = [...document.querySelectorAll<HTMLButtonElement>("button")]
    .find(value => value.textContent === text.probePreview);
  expect(button?.disabled).toBe(true);
});

it.each([false, true])("showsReuseCountsBeforeConfirmingAndExplainsZeroCalls %s", async allReused => {
  mocks.preflightSAArticleReview.mockResolvedValue({ ...preview, reusable_dossiers: 3, reusable_comparisons: 1,
    article_calls: allReused ? 0 : 1, comparison_calls: 0, total_calls: allReused ? 0 : 1 });
  await prepare();
  expect(document.body.textContent).toContain("Readings reused: 3");
  expect(document.body.textContent).toContain("Comparisons reused: 1");
  expect(document.body.textContent?.includes("This batch will not call a model")).toBe(allReused);
  await act(async () => { await i18n.changeLanguage("zh-Hant"); });
  expect(document.body.textContent).toContain("沿用閱讀：3 篇");
  expect(document.body.textContent).toContain("沿用比較：1 項");
  expect(document.body.textContent?.includes("這次不會呼叫模型")).toBe(allReused);
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});

it("doesNotOfferCapabilitySpendingToAReadOnlyCaller", async () => {
  mocks.getSAArticleReviewRuntime.mockResolvedValue({ state: "ready", reason_code: null,
    can_write: false, can_spend: false, channels: [] });
  await render();
  const previewButton = [...document.querySelectorAll<HTMLButtonElement>("button")]
    .find(button => button.textContent === "Preview capability check");
  expect(previewButton?.disabled).toBe(true);
  expect(mocks.previewSAArticleReviewCapability).not.toHaveBeenCalled();
  expect(mocks.startSAArticleReviewCapability).not.toHaveBeenCalled();
});

it("doesNotStartProductArticleReviewWithOnlyOfflineCapabilityEvidence", async () => {
  mocks.getSAArticleReviewCapabilities.mockResolvedValue({ actor: "operator", can_write: true, can_spend: true,
    target: "copy", requires_live_admission: true });
  await prepare();
  await click("Start batch");
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
  expect(document.body.textContent).toContain("Complete the capability check before starting a batch");
});

it.each([["claude", "claude-opus-5-5"], ["claude", "claude-sonnet-5-5"], ["chatgpt", "gpt-6-astra"],
  ["chatgpt", "gpt-6.2-astra"]])("confirms the selected unprobed subscription without a separate probe: %s %s", async (adapter, model) => {
  mocks.getSAArticleReviewCapabilities.mockResolvedValue({actor:"operator", can_write:true, can_spend:true,
    target:"copy", requires_product_route:true});
  mocks.preflightSAArticleReview.mockResolvedValue({...preview, article_calls:4, comparison_calls:1, total_calls:5,
    route:{...preview.route, adapter, model, effort:"high", status:"probe_available", can_confirm_without_probe:true}});
  await prepare();
  expect(document.body.textContent).toContain("5 (article readings: 4; comparisons: 1)");
  expect(document.body.textContent).toContain("Maximum calls including repairs15");
  const open = () => act(async () => [...document.querySelectorAll("button")].find(b => b.textContent === "Start batch")!.click());
  await open();
  let dialog = document.querySelector(".ui-confirm-dialog")!;
  expect(dialog.textContent).toContain(model + " · high");
  expect(dialog.textContent).toContain("Maximum calls including repairs: 15");
  expect(dialog.textContent).toContain(enReviewText.probeOptional);
  await click("Cancel", dialog);
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
  await open();
  dialog = document.querySelector(".ui-confirm-dialog")!;
  await click("Confirm and start", dialog);
  expect(mocks.startSAArticleReview).toHaveBeenCalledTimes(1);
  expect(mocks.startSAArticleReview.mock.calls[0][0]).toMatchObject({preflight_id:"frozen", policy:{allow_unchecked_model:true}});
  expect(mocks.previewSAArticleReviewCapability).not.toHaveBeenCalled();
  expect(mocks.startSAArticleReviewCapability).not.toHaveBeenCalled();
});

it("warnsAboutUnverifiedSdkWithoutBlockingAnOtherwiseAdmittedRoute", async () => {
  mocks.preflightSAArticleReview.mockResolvedValue({ ...preview, route: { ...preview.route,
    sdk_compatibility: { package: "openai", version: "3.51.0", minimum: "3.50.0", status: "unverified",
      evidence_sdk_version: "3.50.0", evidence_status: "fixture_passed" } } });
  await prepare();
  const warning = [...document.querySelectorAll('[role="alert"]')].find(node => node.textContent?.includes("3.51.0"));
  expect(warning?.textContent).toContain("has not been compatibility-tested");
  expect(warning?.textContent).toContain("3.50.0");
  await click("Start batch");
  expect(mocks.startSAArticleReview).toHaveBeenCalledOnce();
});

it("doesNotRepeatTheEvidenceVersionWhenItMatchesTheCurrentSdk", async () => {
  mocks.preflightSAArticleReview.mockResolvedValue({ ...preview, route: { ...preview.route,
    sdk_compatibility: { package: "openai", version: "3.51.0", minimum: "3.50.0", status: "unverified",
      evidence_sdk_version: "3.51.0", evidence_status: "live_passed" } } });
  await prepare();
  const warning = [...document.querySelectorAll('[role="alert"]')].find(node => node.textContent?.includes("3.51.0"));
  expect(warning?.textContent).toContain("It can still run");
  expect(warning?.textContent).not.toContain("Existing evidence uses");
});

it("showsTheCapabilityFailureStageAttemptAndSafeCategory", async () => {
  mocks.previewSAArticleReviewCapability.mockResolvedValue({ preview_id: "c".repeat(64), status: "failed",
    model: "gpt-6-luna", adapter: "chatgpt", effort: "low", initial_calls: 2, max_calls: 6,
    reason_code: "review_probe_schema_failed", failure_stage: "comparison", failure_attempt: 3,
    calls_completed: 4, dispatched_calls: 4, usage: { input_tokens: 200, output_tokens: 100, cost_usd: null } });
  await render(); await click("Preview capability check");
  expect(document.body.textContent).toContain("Comparison; Attempt: 3");
  expect(document.body.textContent).toContain("review_probe_schema_failed");
  expect(mocks.startSAArticleReviewCapability).not.toHaveBeenCalled();
});

it.each(["en", "zh-Hant"])("showsKnownBatchFailureCauseWithoutPretendingTheOutcomeIsKnown %s", async language => {
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", batch_id: "batch", pagination,
    execution: { state: "interrupted", running: false, uncertain_dispatch_count: 1 }, rows: [{ article_id: "a1", dossier_state: "interrupted",
      title: "Interrupted retained article", reason_code: "review_uncertain_dispatch", failure_category: "outcome_unknown",
      failure: { kind: "response_structure", detail: "claude_rate_limit_invalid", cleanup_confirmed: true } }] });
  await prepare(); await click("Start batch");
  await act(async () => { await i18n.changeLanguage(language); });
  const text = language === "en" ? enReviewText : zhHantReviewText;
  await click(text.exceptions);
  const row = document.querySelector(".sa-review-results li");
  expect(row?.textContent).toContain("Interrupted retained article");
  const notice = row?.querySelector(".sa-review-notice");
  expect(notice?.textContent).toContain(text.outcomeUnknown);
  expect(notice?.textContent).toContain("claude_rate_limit_invalid");
  expect(notice?.textContent).toContain(language === "en" ? "Unrecognized provider rate-limit notification" : "無法辨識供應商的額度通知");
  expect(field(text.acknowledge).checked).toBe(false);
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});

it.each(["en", "zh-Hant"])("archivedBatchCanBeReadWithoutWideningItsAuthorization %s", async language => {
  await i18n.changeLanguage(language);
  const text = language === "en" ? enReviewText : zhHantReviewText;
  mocks.getSAArticleReviewBatches.mockResolvedValue({ status: "ok", rows: [{ batch_id: "batch", state: "interrupted" }] });
  mocks.getSAArticleReview.mockImplementation(async (_, { view }) => ({
    status: "ok", view, batch_id: "batch", execution: { state: "interrupted", running: false, read_only: true,
      reason_code: "review_batch_time_limit", uncertain_dispatch_count: 0, scheduler: { queued_articles: 3, queued_comparisons: 5 },
      progress: { readings_saved: 9, readings_total: 12, completed: 0, total: 5 } },
    usage: { unknown_calls: 1 },
    rows: view === "exceptions" ? [] : [{ unit_id: "one", article_ids: ["a1"], state: "not_attempted" }],
    pagination: { ...pagination, total: view === "exceptions" ? 0 : 1 },
  }));
  await render(); await click(text.openBatch); await click(text.exceptions);
  const progress = document.querySelector(".sa-review-progress")!;
  const cause = progress.querySelector('[role="alert"]');
  expect(cause?.textContent).toContain("review_batch_time_limit");
  expect(cause?.textContent).toContain(language === "en" ? "batch time limit" : "整批時間上限");
  expect(progress.textContent).toContain(text.archivedBatch);
  expect(progress.textContent).toContain(language === "en" ? "No individual exceptions" : "沒有個別例外");
  expect([...progress.querySelectorAll("progress")].map(bar => [bar.getAttribute("aria-label"), bar.value, bar.max]))
    .toEqual([[text.readProgress, 9, 12], [text.progress, 0, 5]]);
  expect(progress.querySelector("details.sa-review-diagnostics")?.hasAttribute("open")).toBe(false);
  expect(progress.querySelector('input[type="checkbox"]')).toBeNull();
  expect([...progress.querySelectorAll("button")].filter(b => b.textContent === text.resume && !b.disabled)).toHaveLength(0);
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
  expect(mocks.stopSAArticleReview).not.toHaveBeenCalled();
  expect(mocks.cancelSAArticleReview).not.toHaveBeenCalled();
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});

it("showsCapabilityHttpFailureWithoutHidingEarlierSuccessfulUsage", async () => {
  mocks.previewSAArticleReviewCapability.mockResolvedValue({ preview_id: "c".repeat(64), status: "unknown",
    model: "gpt-6-luna", adapter: "chatgpt", effort: "low", initial_calls: 2, max_calls: 6,
    reason_code: "review_probe_transport_failed", failure_stage: "comparison", failure_attempt: 1,
    failure: { kind: "http", http_status: 401 }, calls_completed: 1, dispatched_calls: 2,
    usage: { input_tokens: 200, output_tokens: 100, cost_usd: null } });
  await render(); await click("Preview capability check");
  const panel = document.querySelector(".sa-review-runtime");
  expect(panel?.textContent).toContain("401");
  expect(panel?.textContent).toContain(enReviewText.transportProvider);
  expect(panel?.textContent).toContain("Comparison; Attempt: 1");
  expect(panel?.textContent).toContain("Input tokens: 200");
  expect(panel?.textContent).toContain("Output tokens: 100");
  expect(mocks.startSAArticleReviewCapability).not.toHaveBeenCalled();
});

it("showsTransportCountsWithoutTreatingUnmeasuredStagesAsZero", async () => {
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", batch_id: "batch", pagination,
    execution: { state: "completed", running: false }, transport: { physical_calls: 7, retries: 6,
      http_429: 7, rate_rejections: 7, wait_seconds: 21, answer_responses: 0, exhausted_units: 1,
      unmeasured_stages: 2 }, rows: [{ unit_id: "unit", state: "failed", article_ids: ["a1"],
        failure_domain: "operational", reason_code: "review_rate_limited" }] });
  await prepare(); await click("Start batch");
  expect(document.body.textContent).toContain("Transport resends");
  expect(document.body.textContent).toContain("Stages without recorded transport statistics: 2");
  expect(document.body.textContent).toContain("Execution issue, not a model judgment error");
  expect(document.body.textContent).toContain("Automatic transport resend limit reached");
  expect(document.body.textContent).toContain("review_rate_limited");
  const metrics = [...document.querySelectorAll("dl div")];
  expect(metrics.find(row => row.querySelector("dt")?.textContent === "Model responses")?.querySelector("dd")?.textContent).toBe("0");
});

it("showsAdditionAndTrimSeparatelyWithoutChangingEventKeys", async () => {
  mocks.getSAArticleReviewSelection.mockResolvedValue({ status: "ok", snapshot_id: "selection", pagination,
    rows: [
      { ...event, event_id: "addition", subtype: "addition", event_key: { ...event.event_key, role: "update" } },
      { ...event, event_id: "trim", subtype: "trim", event_key: { ...event.event_key, role: "update", event_anchor_date: "2026-10-16" } },
    ] });
  await render();
  expect(document.body.textContent).toContain("update / addition");
  expect(document.body.textContent).toContain("update / trim");
  await selectFirst();
  await click("Preview batch");
  expect(mocks.preflightSAArticleReview.mock.calls[0][0].event_keys).toEqual([{ ...event.event_key, role: "update" }]);
});

it.each(["en", "zh-Hant"])("showsImageStorageFailureAndRequiresExplicitResume %s", async language => {
  const text = language === "en" ? enReviewText : zhHantReviewText;
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", batch_id: "batch", pagination,
    execution: { state: "interrupted", running: false, reason_code: "review_publication_deadline" },
    rows: [{ article_id: "a1", title: "Retained article", dossier_state: "preparation_pending",
      failure_domain: "operational", reason_code: "review_publication_deadline" }] });
  await prepare(); await click("Start batch");
  await act(async () => { await i18n.changeLanguage(language); });
  expect(document.body.textContent).toContain(text.imagePublicationDeadline);
  expect([...document.querySelectorAll('[role="alert"]')].some(node =>
    node.textContent?.includes(text.imagePublicationDeadline))).toBe(true);
  expect(document.body.textContent).toContain(text.imagePreparationPending);
  expect(document.body.textContent).toContain("review_publication_deadline");
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
  const resume = [...document.querySelectorAll("button")].find(b => b.textContent === text.resume);
  expect(resume).toBeTruthy();
  expect(resume!.disabled).toBe(false);
});

it.each(["en", "zh-Hant"])("warnsForUnlistedImageStorageFailureOutsideTheCurrentPage %s", async language => {
  const message = language === "en"
    ? "Image storage failed. This batch is interrupted; completed results are retained. Resume explicitly to retry."
    : "圖片存檔失敗，此批次已中斷，已完成結果仍保留。請明確選擇繼續批次以重試。";
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", batch_id: "batch", pagination,
    execution: { state: "interrupted", running: false, reason_code: "review_integrity_failed",
      progress: { completed: 0, total: 1, dependency_pending: 1, transport_pending: 0, preparation_pending: 1 } },
    rows: [] });
  await prepare(); await click("Start batch");
  await act(async () => { await i18n.changeLanguage(language); });
  const alerts = [...document.querySelectorAll('[role="alert"]')];
  expect(alerts.some(node => node.textContent?.includes(message)
    && node.textContent.includes("review_integrity_failed"))).toBe(true);
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});

it("startsOnceAndAutoappliesWithoutRowApproval", async () => {
  await prepare();
  await click("Start batch");
  expect(mocks.startSAArticleReview).toHaveBeenCalledTimes(1);
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy.mode).toBe("auto_eligible");
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy.transport_retry_enabled).toBe(false);
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy.api_concurrency).toBe(4);
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy.max_input_bytes).toBe(384000000);
  const limits = mocks.startSAArticleReview.mock.calls[0][0].policy;
  expect(limits.limits_mode).toBe("per_request");
  for (const key of ["max_time_s", "max_input_tokens", "max_output_tokens"]) expect(limits).not.toHaveProperty(key);
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy).not.toHaveProperty("max_cost_usd");
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy).not.toHaveProperty("allow_unknown_cost");
  expect(mocks.decideSAArticleRelationship).not.toHaveBeenCalled();
  expect(document.body.textContent).toContain("Applied");
});
it("freezesApiConcurrencyInThePreviewAndConfirmation", async () => {
  await prepare();
  const input = field("Concurrent requests");
  expect(input.value).toBe("4"); expect(input.min).toBe("1"); expect(input.max).toBe("12");
  await fill("Concurrent requests", "7");
  await act(async () => [...document.querySelectorAll("button")].find(b => b.textContent === "Start batch")!.click());
  const confirmation = document.querySelector(".ui-confirm-dialog")!;
  expect(confirmation.textContent).toContain("Concurrent requests: 7");
  expect(input.disabled).toBe(true);
  await click("Confirm and start", confirmation);
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy.api_concurrency).toBe(7);
});
it.each(["0", "13", "1.5"])("refusesInvalidConcurrency %s", async value => {
  await prepare(); await fill("Concurrent requests", value); await click("Start batch");
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});
it("blocksAnOversizedStateBeforeStartingOrSpending", async () => {
  mocks.preflightSAArticleReview.mockResolvedValue({ ...preview, execution_state_bound_bytes: 549152,
    execution_capacity: { base_bytes: 500000, per_call_bytes: 4096, limit_bytes: 1048576 } });
  await prepare();
  await fill("Batch call limit", "1000");
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("Execution state upper bound");
  expect([...document.querySelectorAll('[role="alert"]')].map(node => node.textContent).join("\n"))
    .toContain("lower the batch call limit");
  await click("Start batch"); expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});
it.each([
  ["en", 213], ["zh-Hant", 213], ["en", 0], ["zh-Hant", 0],
] as const)("explainsPreflightCapacityIn%sWithMaximum%sWithoutAnyStart", async (language, maximum) => {
  await i18n.changeLanguage(language);
  mocks.preflightSAArticleReview.mockRejectedValueOnce(new ApiError("bounded capacity", "/preflight", 409,
    "review_execution_state_capacity", null, null, { stages: 300, maximum_stages: maximum, limit_bytes: 16777216 }));
  await render(); await selectFirst(); await click(language === "en" ? "Preview batch" : "預覽批次");
  const message = document.querySelector('[role="alert"]')!.textContent!;
  expect(message).toContain("300");
  expect(message).toContain(language === "en" ? `is ${maximum}.` : `上限為 ${maximum} 個階段`);
  expect(message).toContain(language === "en" ? "Split it into smaller batches" : "請分批處理");
  expect(message).toContain(language === "en" ? "lower the batch call limit" : "調低批次呼叫上限");
  expect(message).toContain("review_execution_state_capacity");
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});
it("showsBudgetWaitersAndExplicitAdmissionRetryWithoutAutomaticallyRetrying", async () => {
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", batch_id: "batch", pagination,
    execution: { state: "interrupted", running: false, scheduler: { capacity: 4, in_flight: 1, waiting_for_budget: 3 },
      admission_blocks: ["review_account_auth_rejected", "review_model_access_rejected"],
      admission_retry: { action: "resume", at: "2026-11-12T00:00:00Z", reason_codes: ["review_model_access_rejected"] } }, rows: [] });
  await prepare(); await click("Start batch");
  const metric = [...document.querySelectorAll("dl div")].find(node => node.querySelector("dt")?.textContent === enReviewText.waitingForBudget);
  expect(metric?.querySelector("dd")?.textContent).toBe("3");
  expect(document.body.textContent).toContain(enReviewText.reservationWait);
  expect(document.body.textContent).toContain("Account authentication rejected");
  expect(document.body.textContent).toContain("explicitly start a new batch or resume this one");
  expect(document.body.textContent).toContain("Last explicit admission retry");
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});
it("hidesUnblockedAdmissionCommandWithoutAutomaticallyRetrying", async () => {
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", batch_id: "batch", pagination,
    execution: { state: "completed", running: false, admission_blocks: [],
      admission_retry: { action: "start", at: "2026-11-12T00:00:00Z", reason_codes: [] } }, rows: [] });
  await prepare(); await click("Start batch");
  expect(document.body.textContent).not.toContain("Last explicit admission retry");
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});
it("usesTheSameTraditionalChineseResumeLabelInTheAdmissionHint", () => {
  expect(zhHantReviewText.admissionRetryHint).toContain(zhHantReviewText.resume);
  expect(zhHantReviewText.admissionRetryHint).not.toContain("續跑本批次");
});
it.each(["ready", "completed_with_exceptions"])("doesNotOfferAStaleBlockRetryAfterAcceptedResume %s", async state => {
  let resumed = false;
  mocks.getSAArticleReview.mockImplementation(async () => ({ status: "ok", batch_id: "batch", pagination,
    execution: { state: resumed ? state : "completed_with_exceptions", running: resumed && state === "ready",
      admission_blocks: resumed ? [] : ["review_model_access_rejected"],
      ...(resumed ? { admission_retry: { action: "resume", at: "2026-11-13T00:00:00Z", reason_codes: ["review_model_access_rejected"] } } : {}) },
    rows: resumed && state === "completed_with_exceptions" ? [{ article_id: "a1", title: "Retried article",
      dossier_state: "failed", reason_code: "review_dossier_not_validated" }] : [] }));
  mocks.resumeSAArticleReview.mockImplementationOnce(async () => { resumed = true; return { batch_id: "batch", state }; });
  await prepare(); await click("Start batch");
  await click("Resume batch");
  expect(document.body.textContent).not.toContain(enReviewText.admissionRetryHint);
  expect([...document.querySelectorAll('[role="alert"]')].some(node => node.textContent?.includes("review_model_access_rejected"))).toBe(false);
  expect([...document.querySelectorAll("button")].some(b => b.textContent === "Resume batch")).toBe(false);
  expect(document.body.textContent).toContain("Last explicit admission retry");
  if (state === "completed_with_exceptions") expect(document.querySelector(".sa-review-results")?.textContent).toContain("review_dossier_not_validated");
  expect(mocks.resumeSAArticleReview).toHaveBeenCalledTimes(1);
});
it.each(["review_model_access_rejected", "review_account_auth_rejected"])(
  "offersExplicitResumeForLocallyBlockedCompletedBatch %s", async reason => {
    mocks.getSAArticleReview.mockResolvedValue({ status: "ok", batch_id: "batch", pagination,
      execution: { state: "completed_with_exceptions", running: false, admission_blocks: [reason] },
      usage: { calls: 0 }, rows: [] });
    await prepare(); await click("Start batch");
    const button = [...document.querySelectorAll("button")].find(b => b.textContent === "Resume batch");
    expect(button).toBeTruthy(); expect(button!.disabled).toBe(false);
    expect(document.body.textContent).toContain("explicitly start a new batch or resume this one");
    expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
    await click("Resume batch");
    expect(mocks.resumeSAArticleReview).toHaveBeenCalledTimes(1);
    expect(mocks.resumeSAArticleReview).toHaveBeenCalledWith("batch", expect.any(String), false);
    expect(mocks.resumeSAArticleReview.mock.calls[0][1]).not.toBe(mocks.startSAArticleReview.mock.calls[0][0].request_id);
  });
it.each([
  ["completed_with_exceptions", []], ["completed", ["review_model_access_rejected"]],
] as const)("doesNotAddResumeToOtherFinishedBatches %s", async (state, reasons) => {
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", batch_id: "batch", pagination,
    execution: { state, running: false, admission_blocks: reasons }, rows: [] });
  await prepare(); await click("Start batch");
  expect([...document.querySelectorAll("button")].some(b => b.textContent === "Resume batch")).toBe(false);
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});
it.each(["write", "spend", "recovery"])("blockedBatchResumePreservesThe%sGuard", async guard => {
  mocks.getSAArticleReviewCapabilities.mockResolvedValue({ actor: "operator", target: "copy",
    can_write: guard !== "write", can_spend: guard !== "spend" });
  mocks.getSAArticleReviewBatches.mockResolvedValue({ status: "ok", rows: [{ batch_id: "batch" }], pagination });
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", batch_id: "batch", pagination,
    execution: { state: "completed_with_exceptions", running: false,
      admission_blocks: ["review_model_access_rejected"],
      ...(guard === "recovery" ? { recovery: { status: "manual_intervention", reason: "synthetic" } } : {}) }, rows: [] });
  await render(); await click("Open batch");
  const button = [...document.querySelectorAll("button")].find(b => b.textContent === "Resume batch");
  expect(button).toBeTruthy(); expect(button!.disabled).toBe(true);
  await click("Resume batch");
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});
it("showsParallelProgressAndStopsWithoutCancellingInFlightRequests", async () => {
  let state = "ready";
  mocks.getSAArticleReview.mockImplementation(async () => ({ status: "ok", batch_id: "batch", pagination,
    execution: { state, running: state === "ready", scheduler: { capacity: 4, in_flight: 2,
      queued_articles: 8, queued_comparisons: 10, observed_account_capacity: 2 },
      progress: { completed: 3, total: 14, dependency_pending: 1, transport_pending: 1 } },
    transport: { queue_seconds: 17, inference_seconds: 41, wait_seconds: 5 }, rows: [] }));
  mocks.stopSAArticleReview.mockImplementation(async () => { state = "stopped"; return { batch_id: "batch", state }; });
  await prepare(); await click("Start batch");
  const metric = (name: string) => [...document.querySelectorAll("dl div")].find(row => row.querySelector("dt")?.textContent === name)?.querySelector("dd")?.textContent;
  expect(document.querySelector(".sa-review-progress h3")?.textContent).toBe("Running");
  expect(metric("Active stages")).toBe("2");
  expect(metric("Last observed account capacity")).toBe("2");
  const judgments = document.querySelector<HTMLProgressElement>('progress[aria-label="Completed judgments"]');
  expect([judgments?.value, judgments?.max]).toEqual([3, 14]);
  expect(metric("Admission queue (cumulative seconds)")).toBe("17");
  expect(metric("Inference (cumulative seconds)")).toBe("41");
  await click("Stop after current requests");
  expect(mocks.stopSAArticleReview).toHaveBeenCalledOnce();
  expect(mocks.cancelSAArticleReview).not.toHaveBeenCalled();
  expect(document.body.textContent).toContain("Stopped; results retained");
  expect([...document.querySelectorAll("button")].some(b => b.textContent === "Resume batch" && !b.disabled)).toBe(true);
});
it("requiresExplicitResendOptInAndShowsBothLimitsBeforeConfirmation", async () => {
  await prepare();
  const toggle = field("Automatic transport resend");
  expect(toggle.type).toBe("checkbox"); expect(toggle.checked).toBe(false);
  await act(async () => toggle.click());
  const start = [...document.querySelectorAll("button")].find(value => value.textContent === "Start batch")!;
  await act(async () => start.click());
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
  const confirmation = document.querySelector(".ui-confirm-dialog")!;
  expect(confirmation.textContent).toContain("Automatic transport resend: On");
  expect(confirmation.textContent).toContain("6 / 900 seconds");
  expect(confirmation.textContent).toContain("10 / 1800 seconds");
  expect(confirmation.textContent).toContain("Repair rounds: 2");
  expect(toggle.disabled).toBe(true);
  await click("Confirm and start", confirmation);
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy.transport_retry_enabled).toBe(true);
});
it.each(["claude", "chatgpt"])("subscriptionCannotEnableApiResends %s", async adapter => {
  mocks.preflightSAArticleReview.mockResolvedValue({ ...preview, route: { ...preview.route, adapter } });
  await prepare();
  const toggle = field("Automatic transport resend");
  expect(toggle.checked).toBe(false); expect(toggle.disabled).toBe(true);
  expect(field("Concurrent requests").value).toBe("1");
  expect(field("Concurrent requests").disabled).toBe(true);
  expect(toggle.getAttribute("aria-describedby")).toBe("sa-review-api-only");
  expect(document.body.textContent).toContain("Only available for API channels");
  expect(document.body.textContent).not.toContain("Rate refusal: resends / total wait");
  expect(document.body.textContent).not.toContain("Overload: resends / total wait");
  const start = [...document.querySelectorAll("button")].find(value => value.textContent === "Start batch")!;
  await act(async () => start.click());
  const confirmation = document.querySelector(".ui-confirm-dialog")!;
  expect(confirmation).toBeTruthy();
  expect(confirmation.textContent).not.toContain("6 / 900");
  expect(confirmation.textContent).not.toContain("10 / 1800");
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", batch_id: "batch", pagination,
    transport_retry: { ...preview.transport_retry, available: false }, rows: [],
    execution: { state: "completed", running: false } });
  await click("Confirm and start", confirmation);
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy.transport_retry_enabled).toBe(false);
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy.api_concurrency).toBe(1);
  expect(document.body.textContent).not.toContain("6 / 900");
  expect(document.body.textContent).not.toContain("10 / 1800");
});
it("showsFailureClassesAndPerRetryWaitHistory", async () => {
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", batch_id: "batch", pagination,
    execution: { state: "interrupted", running: false }, rows: [
      { unit_id: "unit", state: "transport_pending", article_ids: ["a1"], failure_category: "overload_rejected",
        transport: { history: [{ category: "overload", http_status: 529, ordinal: 1,
          delay_seconds: 5, waited_seconds: 5, status: "sent" },
          { category: "rate", http_status: 429, ordinal: 1,
            delay_seconds: 10, waited_seconds: 0, status: "stopped", wait_unconfirmed: true }] } },
      { unit_id: "output", state: "failed", failure_category: "output_exhausted" },
      { unit_id: "timeout", state: "interrupted", failure_category: "local_timeout" },
      { unit_id: "provider", state: "interrupted", failure_category: "provider_timeout" },
      { unit_id: "quota", state: "transport_pending", failure_category: "quota_rejected" },
      { unit_id: "cooldown", state: "transport_pending", failure_category: "rate_wait_exhausted" },
      { unit_id: "unknown", state: "interrupted", failure_category: "outcome_unknown" },
    ] });
  await prepare(); await click("Start batch");
  for (const label of ["Awaiting transport action", "Explicit overload refusal", "Output token limit exhausted",
    "Local request timeout", "Provider or gateway timeout", "Quota or billing refusal", "Request outcome unknown",
    "Account rate-cooldown wait allowance exhausted",
    "A longer timeout does not increase the output token allowance.", "Required wait: 5 seconds", "Recorded wait: 5 seconds"]) {
    expect(document.body.textContent).toContain(label);
  }
  expect(document.body.textContent).toContain("does not prove that provider inference has stopped");
  expect(document.body.textContent).toContain("recorded seconds may be incomplete");
});
it("freezesTheSelectedCompletionBoundWithTheBatch", async () => {
  await prepare();
  expect(field("Repair rounds").value).toBe("2");
  await fill("Repair rounds", "1");
  await click("Start batch");
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy.completion).toEqual({ version: "1", max_repairs: 1 });
});
it("rejectsCompletionRoundsAboveTwo", async () => {
  await prepare();
  await fill("Repair rounds", "3");
  await click("Start batch");
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});
it("acceptedLinksRemainSelectableOutsideQueueAndCorrectionIsExplicit", async () => {
  await render(); await click("Accepted links"); await selectFirst();
  expect(document.body.textContent).toContain("Accepted outside queue");
  await click("Preview batch"); await click("Start batch");
  expect(mocks.preflightSAArticleReview.mock.calls[0][0].link_ids).toEqual(["117"]);
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy.correction_enabled).toBe(false);
});
it("doubleClickDoesNotCreateTwoCommands", async () => {
  let finish: ((value: { batch_id: string; state: string }) => void) | undefined;
  mocks.startSAArticleReview.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  await prepare();
  const button = [...document.querySelectorAll("button")].find(value => value.textContent === "Start batch")!;
  await act(async () => { button.click(); button.click(); });
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
  const confirm = [...document.querySelectorAll("button")].find(value => value.textContent === "Confirm and start")!;
  await act(async () => { confirm.click(); confirm.click(); });
  expect(mocks.startSAArticleReview).toHaveBeenCalledTimes(1);
  await act(async () => finish!({ batch_id: "batch", state: "ready" }));
});
it("correctionRequiresSwitchAndSelectedIds", async () => {
  await render(); await click("Accepted links"); await selectFirst();
  await act(async () => document.querySelector<HTMLInputElement>('input[data-review-correction]')!.click());
  await click("Preview batch"); await click("Start batch");
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy).toMatchObject({ correction_enabled: true, selected_link_ids: [117] });
});
it("unknownPairingBlocksStartAndUnknownDollarsAreNotZero", async () => {
  mocks.preflightSAArticleReview.mockResolvedValue({ ...preview, route: { ...preview.route, status: "unknown" } });
  await prepare();
  expect(document.body.textContent).toContain("Unknown");
  await click("Start batch"); expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});
it("lostStartResponseReusesRequestIdAndFrozenPolicy", async () => {
  mocks.startSAArticleReview.mockRejectedValueOnce(new Error("lost reply"));
  await prepare(); await click("Start batch");
  await click("Accepted links");
  expect(document.body.textContent).toContain("Retry Start");
  await click("Retry Start");
  expect(mocks.startSAArticleReview.mock.calls[1][0]).toEqual(mocks.startSAArticleReview.mock.calls[0][0]);
});
it("reopenOnlyReadsStoredProgress", async () => {
  mocks.getSAArticleReviewBatches.mockResolvedValue({ status: "ok", rows: [{ batch_id: "batch", state: "interrupted", created_at: "2026-10-21" }], pagination });
  await render(); await click("Open batch");
  expect(mocks.getSAArticleReview).toHaveBeenCalled();
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled(); expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});
it("exceptionsShowOriginalReferencesAndCommentsGap", async () => {
  await prepare(); await click("Start batch"); await click("Evidence");
  expect(document.body.textContent).toContain("Original retained paragraph");
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", rows: [{ article_id: "a1", title: "Frozen source", comment_gaps: ["comment_scan_missing"], dossier_state: "validated" }], pagination, execution: { state: "completed", running: false } });
  await click("Articles", document.querySelector(".sa-review-progress")!); expect(document.body.textContent).toContain("comment_scan_missing");
});
it.each([["zh-Hant","本次未使用讀者留言","留言擷取不完整"],["en","Reader comments were not used","Comment capture is incomplete"]])(
  "separates unused comments from article evidence and incomplete capture in %s",async(language,unused,incomplete)=>{
    await i18n.changeLanguage(language);
    mocks.getSAArticleReviewBatches.mockResolvedValue({status:"ok",rows:[{batch_id:"b",state:"completed",created_at:"2026-11-24"}],pagination});
    mocks.getSAArticleReview.mockResolvedValue({status:"ok",pagination,execution:{state:"completed",running:false},rows:[
      {article_id:"a",title:"One",dossier_state:"validated",comment_gaps:["comments_not_included"]},
      {article_id:"b",title:"Two",dossier_state:"validated",comment_gaps:["comments_not_included","comment_capture_incomplete"]}]});
    await render();await act(async()=>document.querySelector<HTMLButtonElement>('[data-batch="b"]')!.click());
    const records=[...document.querySelectorAll(".sa-review-results > li")];
    expect(records[0]?.textContent).toContain(unused);
    expect(records[0]?.textContent).not.toContain(incomplete);
    expect(records[1]?.textContent).toContain(incomplete);
    expect(document.body.textContent).not.toMatch(/comments_not_included|comment_capture_incomplete|留言依據缺口|Comment evidence gaps/);
    expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});

it("showsSourceSdkForReusedResultsWithoutNewCalls", async () => {
  mocks.getSAArticleReviewBatches.mockResolvedValue({ status: "ok", rows: [{ batch_id: "batch", state: "completed", created_at: "2026-11-15" }], pagination });
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", pagination,
    execution: { state: "completed", running: false },
    rows: [{ unit_id: "unit", state: "suggested", article_ids: ["a1"],
      reuse: { source_sdk_package: "openai", source_sdk_version: "3.50.0", current_sdk_version: "4.0.0" } }] });
  await render(); await click("Open batch");
  expect(document.body.textContent).toContain("Reused result: openai 3.50.0 (current SDK 4.0.0).");
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});
it("readsRejectedAnswersAndRepairsWithoutDispatchingAgain", async () => {
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", pagination,
    execution: { state: "completed_with_exceptions", running: false },
    rows: [{ unit_id: "unit", state: "failed", article_ids: ["a1"],
      completion_ref: { unit_id: "unit", round_count: 2, stop: "exhausted" } }] });
  mocks.getSAArticleReviewCompletion.mockImplementation(async (_batch, _unit, round, options) => ({
    status: "ok", snapshot_id: `round-${round}`, round, answer_status: "failed", model: "fixture-model",
    completion: { unit_id: "unit", round_count: 2, stop: "exhausted" },
    text: round ? "retained repaired answer" : "<script>untrusted answer</script>" + "字".repeat(1200) + "last segment",
    feedback: { code: "comparison_gap_material", locations: ["gap_assessments"], issues: [
      { kind: "schema", location: "claims.0.text", rule: "minLength", limit: 1 },
      { kind: "gap_judgment", location: "event_gap_assessments", gap_ref: "gap-1",
        rule: "gap_impact_conflicts_with_judgment", impact: "material", judgments: ["supported"],
        allowed_fixes: ["gap_non_material_with_judgment_specific_reason", "assessment_insufficient_or_contradictory"] },
    ] }, correction_count: 0,
    usage: { input_tokens: 20, output_tokens: 10, cost_usd: null },
    text_pagination: null,
  }));
  await prepare(); await click("Start batch"); await click("Answer attempts");
  const reader = document.querySelector('[aria-label="Answer attempts"]')!;
  expect(reader.textContent).toContain("<script>untrusted answer</script>");
  expect(reader.querySelector("script")).toBeNull();
  expect(reader.textContent).toContain("gap_assessments");
  expect(reader.textContent).toContain("Repair rounds exhausted");
  expect(reader.textContent).toContain("Gap impact conflicts with the judgment");
  expect(reader.textContent).toContain("Mark the gap non-material and explain why the judgment is unaffected");
  expect(reader.textContent).toContain("Mark the assessment insufficient or contradictory");
  expect(reader.textContent).toContain("claims.0.text");
  expect(reader.textContent).toContain('"limit": 1');
  expect(reader.textContent).toContain("gap_non_material_with_judgment_specific_reason");
  expect(reader.textContent).toContain("assessment_insufficient_or_contradictory");
  expect(reader.textContent).toContain("Unknown");
  expect(reader.textContent).toContain("字".repeat(1200) + "last segment");
  expect(reader.querySelector('[aria-label="Next text segment"]')).toBeNull();
  await click("Next answer", reader);
  expect(mocks.getSAArticleReviewCompletion.mock.lastCall).toEqual(["batch", "unit", 1,
    { full: true, snapshot_id: undefined }]);
  expect(reader.textContent).toContain("retained repaired answer");
  expect(mocks.startSAArticleReview).toHaveBeenCalledTimes(1);
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});
it("doesNotDisplayStaleAnswerWhenRetainedEvidenceIsUnavailable", async () => {
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", pagination,
    execution: { state: "completed", running: false },
    rows: [{ unit_id: "unit", completion_ref: { unit_id: "unit", round_count: 1, stop: "exhausted" } }] });
  mocks.getSAArticleReviewCompletion.mockResolvedValue({ status: "unavailable", error_code: "evidence_unavailable" });
  await prepare(); await click("Start batch"); await click("Answer attempts");
  expect(document.querySelector('[aria-label="Answer attempts"] [role="alert"]')).toBeTruthy();
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});
it("separatesThisAnswersValidationFromTheCompletedRepairProcess", async () => {
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", pagination,
    execution: { state: "completed", running: false },
    rows: [{ unit_id: "unit", completion_ref: { unit_id: "unit", round_count: 2, stop: "validated" } }] });
  mocks.getSAArticleReviewCompletion.mockResolvedValue({ status: "ok", answer_status: "failed",
    completion: { unit_id: "unit", round_count: 2, stop: "validated" }, text: "Original retained answer" });
  await prepare(); await click("Start batch"); await click("Answer attempts");
  const reader = document.querySelector('[aria-label="Answer attempts"]')!;
  expect(reader.textContent).toContain("This answer's validation: Failed");
  expect(reader.textContent).toContain("Answer process stop reason: Validated");
  expect(reader.querySelector("code")?.textContent).toBe("validated");
  expect(reader.textContent).toContain("Original retained answer");
});
it.each(["refused", "incomplete", "failed"])("showsTerminalMetadataWithoutInventingMissingEvidence: %s", async status => {
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", pagination,
    execution: { state: "completed_with_exceptions", running: false },
    rows: [{ unit_id: "unit", completion_ref: { unit_id: "unit", round_count: 1, stop: "non_content" } }] });
  mocks.getSAArticleReviewCompletion.mockResolvedValue({ status: "ok", answer_status: "failed",
    response_status: status, body_status: "absent", text: null, text_pagination: null,
    completion: { unit_id: "unit", round_count: 1, stop: "non_content" }, model: "fixture-model",
    usage: { input_tokens: 20, output_tokens: 10, cost_usd: 0.001 }, correction_count: 0 });
  await prepare(); await click("Start batch"); await click("Answer attempts");
  const reader = document.querySelector('[aria-label="Answer attempts"]')!;
  expect(reader.querySelector('[role="alert"]')).toBeNull();
  expect(reader.textContent).toContain("No answer text returned");
  expect(reader.textContent).toContain(status);
  expect(reader.textContent).toContain("0.001");
  expect(reader.querySelector("pre")).toBeNull();
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});
it("semanticExceptionsDoNotMasqueradeAsExecutionFailures", async () => {
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", pagination, execution: { state: "completed", running: false },
    rows: ["ambiguous", "needs_evidence", "protected_conflict", "context_only"].map((decision_status, index) => ({
      unit_id: String(index), state: "suggested", decision_status, decision_reasons: ["retained_reason"], article_ids: ["a1"],
    })) });
  await prepare(); await click("Start batch"); await click("Exceptions");
  for (const label of ["Ambiguous", "Needs evidence", "Protected conflict", "Background only", "Suggested", "retained_reason"])
    expect(document.body.textContent).toContain(label);
  expect(mocks.decideSAArticleRelationship).not.toHaveBeenCalled();
});

const undecidedLocales = [
  { language: "en", open: "Open batch", units: "Units", decisions: "Decisions", end: "End batch",
    unable: "Model unable to judge", separator: ": ", missing: "No judgment provided", noWrite: "No relationship will be written",
    list: "Unjudged article-target pairs", articles: "Articles", target: "Research target", stock: "Stock",
    reasonCode: "Reason code", missingEvidence: "Missing evidence", applied: "Applied", willApply: "Will apply", willNotApply: "Will not apply",
    undecidedGroup: "This conflict group contains a peer with no answer or an explicit abstention; the entire group will remain unchanged.",
    partialCount: "Unjudged article-target pairs: 2 of 5 shown", fullCount: "Unjudged article-target pairs: 2 of 2 shown",
    excerpt: "Summary excerpted", reasonExcerpt: "Reason excerpt", missingExcerpt: "Missing evidence excerpt",
    fullAnswers: "Full answers", evidence: "Evidence", close: "Close", smaller: "Smaller page", nextText: "Next text segment",
    noActions: "No decidable relationship actions", needsEvidence: "Needs evidence", unrelated: "Unrelated", unknown: "Unknown",
    codes: { subject_ambiguous: "Subject ambiguous", key_evidence_missing: "Key evidence missing", conflicting_evidence: "Conflicting evidence", other: "Other" } },
  { language: "zh-Hant", open: "開啟批次", units: "判斷單元", decisions: "判斷結果", end: "結束此批",
    unable: "模型無法判斷", separator: "：", missing: "未提供判斷", noWrite: "不會寫入關聯",
    list: "未判斷的文章與對象", articles: "文章", target: "研究對象", stock: "個股",
    reasonCode: "原因代碼", missingEvidence: "缺少的依據", applied: "已套用", willApply: "會套用", willNotApply: "不會套用",
    undecidedGroup: "此衝突組包含未提供判斷或明確表示無法判斷的單元，整組將保持不變。",
    partialCount: "未判斷的文章與對象：顯示 2 / 5 筆", fullCount: "未判斷的文章與對象：顯示 2 / 2 筆",
    excerpt: "摘要已節錄", reasonExcerpt: "理由節錄", missingExcerpt: "缺少的依據節錄",
    fullAnswers: "完整回應", evidence: "依據", close: "關閉", smaller: "縮小頁面", nextText: "下一段文字",
    noActions: "沒有可判定的關聯操作", needsEvidence: "需要依據", unrelated: "無關", unknown: "未知",
    codes: { subject_ambiguous: "主體不明確", key_evidence_missing: "缺少關鍵依據", conflicting_evidence: "依據互相矛盾", other: "其他" } },
] as const;
type UndecidedLocale = typeof undecidedLocales[number];
type UndecidedPair = NonNullable<SAReviewRow["undecided_targets"]>[number];
const abstentions: UndecidedPair[] = [
  { article_id: "article-subject", target, decision_status: "unable_to_judge", reason_code: "subject_ambiguous",
    reason: "The subject is not identifiable.", missing_evidence: null },
  { article_id: "article-filing", target: { ...target, target_key: "AGX", identity_id: "canonical-agx" },
    decision_status: "unable_to_judge", reason_code: "key_evidence_missing", reason: "The referenced filing is absent.", missing_evidence: "The retained filing." },
  { article_id: "article-conflict", target, decision_status: "unable_to_judge", reason_code: "conflicting_evidence",
    reason: "The sources disagree.", missing_evidence: null },
  { article_id: "article-other", target, decision_status: "unable_to_judge", reason_code: "other", reason: null, missing_evidence: null },
  { article_id: "article-no-details", target, decision_status: "unable_to_judge", reason_code: null, reason: null, missing_evidence: null },
];
const silentPair: UndecidedPair = { article_id: "article-silent", target: { ...target, target_key: "ETN", identity_id: "canonical-etn" },
  decision_status: "not_answered", reason_code: null, reason: null, missing_evidence: null };
const mixedPairs: UndecidedPair[] = [
  { article_id: "article-mixed", target: { ...target, period_id: "earlier-period" }, decision_status: "unable_to_judge",
    reason_code: "subject_ambiguous", reason: "The holding period is ambiguous.", missing_evidence: "Dated holdings." },
  { article_id: "article-mixed", target: { ...target, period_id: "later-period" }, decision_status: "not_answered",
    reason_code: null, reason: null, missing_evidence: null },
];
const boundedPairs: UndecidedPair[] = [
  { ...mixedPairs[0], reason: "判".repeat(80), missing_evidence: "據".repeat(80), reason_truncated: true, missing_evidence_truncated: true },
  mixedPairs[1],
];
const mixedReviewRow: SAReviewRow = { unit_id: "mixed", state: "applied", decision_status: "not_answered", article_ids: ["article-mixed"],
  undecided_targets: mixedPairs, relations: [{ article_id: "article-mixed", target: silentPair.target, relationship: "stock_analysis",
    reason: "The operating results directly concern ETN.", keypoints: ["Retained operating evidence"], eligibility: "eligible" }] };
function pairElements(scope: ParentNode, locale: UndecidedLocale) {
  return [...scope.querySelectorAll(`ul[aria-label="${locale.list}"] > li`)];
}
function expectUndecidedPair(element: Element, pair: UndecidedPair, locale: UndecidedLocale) {
  const paragraphs = [...element.querySelectorAll("p")].map(node => node.textContent);
  const primary = pair.decision_status === "not_answered" ? locale.missing
    : pair.reason ? `${locale.unable}${locale.separator}${pair.reason}` : locale.unable;
  expect(element.querySelector("strong")?.textContent).toBe(primary);
  expect(paragraphs).toContain(`${locale.articles}: ${pair.article_id}`);
  expect(paragraphs).toContain(`${locale.target}: ${locale.stock} / ${pair.target.target_key} / ${pair.target.identity_id} / ${pair.target.period_id}`);
  expect(paragraphs).toContain(locale.noWrite);
  if (pair.reason_code) expect(paragraphs).toContain(`${locale.reasonCode}: ${locale.codes[pair.reason_code]} (${pair.reason_code})`);
  else expect(element.textContent).not.toContain(`${locale.reasonCode}:`);
  if (pair.missing_evidence) expect(paragraphs).toContain(`${locale.missingEvidence}: ${pair.missing_evidence}`);
  else expect(element.textContent).not.toContain(`${locale.missingEvidence}:`);
  for (const misleading of [locale.needsEvidence, locale.unrelated, locale.unknown, "needs_evidence", "unrelated", "null"])
    expect(element.textContent).not.toContain(misleading);
  if (pair.decision_status === "unable_to_judge") expect(element.textContent).not.toContain(locale.missing);
  else expect(element.textContent).not.toContain(locale.unable);
}
async function openUndecidedRows(locale: UndecidedLocale, rows: SAReviewRow[]) {
  await i18n.changeLanguage(locale.language);
  mocks.getSAArticleReviewBatches.mockResolvedValue({ status: "ok", pagination, rows: [{ batch_id: "batch", state: "completed" }] });
  mocks.getSAArticleReview.mockImplementation(async (_id: string, options: SAReadOptions & { view: string }): Promise<SAReviewPage> => ({
    status: "ok", batch_id: "batch", pagination: { ...pagination, total: rows.length },
    execution: { state: "completed", running: false, reason_code: null },
    rows: rows.map(({ unit_id, ...row }, index) => ({ ...row, ...(options.view === "decisions" ? { decision_id: `decision-${index}` } : { unit_id }) })),
  }));
  await render(); await click(locale.open);
}
it.each(undecidedLocales)("undecided main rows distinguish explicit abstention from silence in both views ($language)", async locale => {
  await openUndecidedRows(locale, [
    { unit_id: "explicit", state: "suggested", decision_status: "unable_to_judge", article_ids: abstentions.map(pair => pair.article_id), undecided_targets: abstentions },
    { unit_id: "silent", state: "suggested", decision_status: "not_answered", article_ids: [silentPair.article_id], undecided_targets: [silentPair] },
  ]);
  for (const view of [locale.units, locale.decisions]) {
    await click(view, document.querySelector(".sa-review-progress")!);
    const rows = document.querySelectorAll(".sa-review-results > li");
    expect([...rows[0].querySelectorAll(":scope > p")].map(node => node.textContent)).toContain(locale.unable);
    expect([...rows[1].querySelectorAll(":scope > p")].map(node => node.textContent)).toContain(locale.missing);
    const explicit = pairElements(rows[0], locale), silent = pairElements(rows[1], locale);
    expect(explicit).toHaveLength(5); expect(silent).toHaveLength(1);
    abstentions.forEach((pair, index) => expectUndecidedPair(explicit[index], pair, locale));
    expectUndecidedPair(silent[0], silentPair, locale);
  }
});
it.each(undecidedLocales)("undecided mixed main rows keep pair no-write status beside valid applied relations ($language)", async locale => {
  await openUndecidedRows(locale, [mixedReviewRow]);
  for (const view of [locale.units, locale.decisions]) {
    await click(view, document.querySelector(".sa-review-progress")!);
    const row = document.querySelector(".sa-review-results > li")!;
    expect(row.querySelector(".sa-review-toolbar span")?.textContent).toBe(locale.applied);
    expect([...row.querySelectorAll(":scope > p")].map(node => node.textContent)).toContain(locale.missing);
    expect(row.textContent).toContain("article-mixed · ETN · stock_analysis");
    expect(row.textContent).toContain("The operating results directly concern ETN.");
    expect(row.textContent).toContain("Retained operating evidence");
    const pairs = pairElements(row, locale);
    expect(pairs).toHaveLength(2);
    mixedPairs.forEach((pair, index) => expectUndecidedPair(pairs[index], pair, locale));
    expect(pairs[0].textContent).not.toContain("later-period");
    expect(pairs[1].textContent).not.toContain("earlier-period");
    expect(pairs.every(pair => !pair.textContent?.includes(locale.applied))).toBe(true);
  }
});
it.each(undecidedLocales)("undecided optional pair details still leave distinct nonblank summaries ($language)", async locale => {
  await openUndecidedRows(locale, [
    { unit_id: "explicit", state: "suggested", decision_status: "unable_to_judge", article_ids: ["article-explicit"] },
    { unit_id: "silent", state: "suggested", decision_status: "not_answered", article_ids: ["article-silent"] },
  ]);
  const rows = document.querySelectorAll(".sa-review-results > li");
  expect(rows[0].querySelector(":scope > p")?.textContent).toBe(locale.unable);
  expect(rows[1].querySelector(":scope > p")?.textContent).toBe(locale.missing);
});
it.each(undecidedLocales)("boundedSummaryMainRowsShowPairCountsAndFieldExcerpts ($language)", async locale => {
  await openUndecidedRows(locale, [
    { ...mixedReviewRow, undecided_targets: boundedPairs, undecided_count: 5, undecided_truncated: true },
    { ...mixedReviewRow, unit_id: "text-only-excerpt", undecided_targets: boundedPairs, undecided_count: 2, undecided_truncated: true },
  ]);
  for (const view of [locale.units, locale.decisions]) {
    await click(view, document.querySelector(".sa-review-progress")!);
    const rows = document.querySelectorAll(".sa-review-results > li");
    expect(rows[0].textContent).toContain(locale.partialCount);
    expect(rows[1].textContent).toContain(locale.fullCount);
    for (const row of rows) {
      expect(row.textContent).toContain(locale.excerpt);
      const pairs = pairElements(row, locale);
      expect(pairs).toHaveLength(2);
      boundedPairs.forEach((pair, index) => expectUndecidedPair(pairs[index], pair, locale));
      expect(pairs[0].textContent).toContain(locale.reasonExcerpt);
      expect(pairs[0].textContent).toContain(locale.missingExcerpt);
      expect(pairs[1].textContent).not.toContain(locale.reasonExcerpt);
      expect(pairs[1].textContent).not.toContain(locale.missingExcerpt);
    }
  }
});
it("resumeAcknowledgementIsBoundToTheOpenedBatchAndConsumedByResume", async () => {
  mocks.getSAArticleReviewBatches.mockResolvedValue({ status: "ok", snapshot_id: "history", pagination: { ...pagination, total: 2 },
    rows: ["batch-a", "batch-b"].map(batch_id => ({ batch_id, state: "interrupted", created_at: "2026-10-21" })) });
  mocks.getSAArticleReview.mockImplementation(async batch_id => ({ status: "ok", batch_id, snapshot_id: "interrupted", pagination,
    execution: { state: "interrupted", running: false, uncertain_dispatch_count: 1, reason_code: "attempt_uncertain" }, rows: [] }));
  mocks.resumeSAArticleReview.mockResolvedValue({ state: "ready" });
  await render();
  const history = () => document.querySelectorAll(".sa-review-history li");
  const acknowledgement = () => document.querySelector<HTMLInputElement>('.sa-review-progress input[type="checkbox"]')!;
  await click("Open batch", history()[0]);
  await act(async () => acknowledgement().click());
  expect(acknowledgement().checked).toBe(true);
  await click("Stored batches"); await click("Open batch", history()[1]);
  expect(acknowledgement().checked).toBe(false);
  await click("Resume batch");
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
  await act(async () => acknowledgement().click());
  await click("Resume batch");
  expect(mocks.resumeSAArticleReview).toHaveBeenLastCalledWith("batch-b", expect.any(String), true);
  expect(acknowledgement().checked).toBe(false);
  await click("Stored batches");
  await click("Open batch", history()[0]);
  expect(acknowledgement().checked).toBe(false);
  mocks.resumeSAArticleReview.mockRejectedValueOnce(new Error("lost resume response"));
  await act(async () => acknowledgement().click());
  await click("Resume batch");
  expect(mocks.resumeSAArticleReview).toHaveBeenLastCalledWith("batch-a", expect.any(String), true);
  expect(acknowledgement().checked).toBe(false);
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});
it("slowStoredPollingRemainsSerialAndSchedulesAgainAfterSettlement", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-11-19T01:00:00Z"));
  const timing = { started_at: "2026-11-19T00:00:00Z", updated_at: "2026-11-19T01:00:00Z", elapsed_seconds: 3600 };
  const running: SAReviewPage = { status: "ok", batch_id: "batch", snapshot_id: "running", pagination,
    execution: { state: "running", running: true, reason_code: null, timing }, usage: { calls: 1 },
    rows: [{ unit_id: "unit", state: "running", title: "Initial progress" }] };
  let settleSlow!: (page: SAReviewPage) => void, settleNext!: (page: SAReviewPage) => void;
  mocks.getSAArticleReviewBatches.mockResolvedValue({ status: "ok", pagination,
    rows: [{ batch_id: "batch", state: "running", created_at: "2026-10-21" }] });
  mocks.getSAArticleReview.mockImplementation(() => new Promise(() => {}))
    .mockResolvedValueOnce(running)
    .mockImplementationOnce(() => new Promise<SAReviewPage>(resolve => { settleSlow = resolve; }))
    .mockImplementationOnce(() => new Promise<SAReviewPage>(resolve => { settleNext = resolve; }))
    .mockResolvedValueOnce({ ...running, execution: { state: "completed", running: false, reason_code: null, timing: { ...timing, elapsed_seconds: 3612 } },
      rows: [{ unit_id: "unit", state: "applied", title: "Finished progress" }] });
  await render(); await click("Open batch");
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(mocks.getSAArticleReview).toHaveBeenCalledTimes(2);
  await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
  expect(mocks.getSAArticleReview).toHaveBeenCalledTimes(2);
  expect(document.querySelector(".sa-review-activity")?.textContent).toContain("1:00:08");
  await act(async () => settleSlow({ ...running, usage: { calls: 2 }, rows: [{ unit_id: "unit", state: "running", title: "Slow progress received" }] }));
  expect(document.body.textContent).toContain("Slow progress received");
  await act(async () => { await vi.advanceTimersByTimeAsync(1999); });
  expect(mocks.getSAArticleReview).toHaveBeenCalledTimes(2);
  await act(async () => { await vi.advanceTimersByTimeAsync(1); });
  expect(mocks.getSAArticleReview).toHaveBeenCalledTimes(3);
  await act(async () => settleNext({ ...running, rows: [{ unit_id: "unit", state: "running", title: "Next progress received" }] }));
  expect(document.body.textContent).toContain("Next progress received");
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(document.body.textContent).toContain("Finished progress");
  await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
  expect(document.querySelector(".sa-review-activity")?.textContent).toContain("1:00:12");
  expect(mocks.getSAArticleReview).toHaveBeenCalledTimes(4);
  expect(mocks.resumeSAArticleReview).not.toHaveBeenCalled();
});
it("targetPickerRecoversOversizedPagesWithTheSameSnapshotAndReducedContinuation", async () => {
  const snapshot = "c".repeat(64);
  const knownTargets = Array.from({ length: 12 }, (_, index) => ({ level: "stock" as const, target_key: `KNOWN${index}`,
    identity_id: `canonical-${index}`, period_id: String(index).padStart(64, "0") }));
  const tooLarge: SAReviewSelection = { status: "unavailable", snapshot_id: snapshot,
    error_code: "sa_article_review_selection_page_too_large", required_action: "retry_same_snapshot_with_smaller_page" };
  mocks.getSAArticleReviewSelection.mockImplementation(async (mode: string, page: SAReadOptions): Promise<SAReviewSelection> => {
    if (mode !== "targets") return { status: "ok", snapshot_id: "selection", pagination,
      rows: mode === "events" ? [event] : [{ article_id: "a1", title: "Retained article" }] };
    if ((page.limit ?? 20) > (page.offset ? 5 : 10)) return tooLarge;
    const offset = page.offset ?? 0, limit = page.limit!;
    return { status: "ok", snapshot_id: snapshot, rows: knownTargets.slice(offset, offset + limit).map(target => ({ target })),
      pagination: { offset, limit, total: 12, next_offset: offset + limit < 12 ? offset + limit : null } };
  });
  await render(); await click("Articles");
  const picker = document.querySelector(".sa-review-targets")!;
  const targetReads = () => mocks.getSAArticleReviewSelection.mock.calls.filter(([mode]) => mode === "targets");
  expect(picker.querySelector('[role="alert"]')?.textContent ?? "").toContain("This stored page is unavailable");
  await click("Smaller page", picker);
  expect(targetReads().at(-1)).toEqual(["targets", { offset: 0, limit: 10, snapshot_id: snapshot }]);
  expect(picker.querySelectorAll("select[multiple] option")).toHaveLength(10);
  await click("Next page", picker);
  expect(targetReads().at(-1)).toEqual(["targets", { offset: 10, limit: 10, snapshot_id: snapshot }]);
  expect(picker.querySelector('[role="alert"]')?.textContent ?? "").toContain("This stored page is unavailable");
  expect(picker.querySelectorAll("select[multiple] option")).toHaveLength(10);
  await click("Smaller page", picker);
  expect(targetReads().at(-1)).toEqual(["targets", { offset: 10, limit: 5, snapshot_id: snapshot }]);
  const select = picker.querySelector<HTMLSelectElement>("select[multiple]")!;
  expect(select.options).toHaveLength(12);
  expect(picker.querySelector('[role="alert"]')).toBeNull();
  await act(async () => { select.options[11].selected = true; select.dispatchEvent(new Event("change", { bubbles: true })); });
  await selectFirst(); await click("Preview batch");
  expect(mocks.preflightSAArticleReview.mock.calls[0][0]).toMatchObject({ mode: "articles", article_ids: ["a1"],
    targets: [{ level: "stock", target_key: "KNOWN11", identity_id: "canonical-11", period_id: "0".repeat(62) + "11" }] });
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
});

it("canStartAnEntirelyReusableBatchWithoutAuthorizingAnyNewCall", async () => {
  mocks.preflightSAArticleReview.mockResolvedValue({ ...preview, total_calls: 0, article_calls: 0, comparison_calls: 0,
    reusable_dossiers: 3, reusable_comparisons: 1 });
  await prepare();
  expect(document.body.textContent).toContain(enReviewText.perRequestLimits);
  expect(mocks.startSAArticleReview).not.toHaveBeenCalled();
  await click("Start batch");
  expect(mocks.startSAArticleReview.mock.calls[0][0].policy).toMatchObject({ max_calls: 0, limits_mode: "per_request" });
});

it("manualRecoveryIsNotPresentedOrPolledAsHealthyRunning", async () => {
  vi.useFakeTimers();
  mocks.getSAArticleReviewBatches.mockResolvedValue({ status: "ok", rows: [{ batch_id: "batch", state: "running" }], pagination });
  mocks.getSAArticleReview.mockResolvedValue({ status: "ok", rows: [], pagination, execution: { state: "running", running: true,
    recovery: { status: "manual_intervention", reason: "review_process_identity_uncertain" } } });
  await render(); await click("Open batch");
  expect(document.querySelector(".sa-review-progress h3")?.textContent).toBe("Manual intervention required");
  expect(document.querySelector('.sa-review-progress [role="alert"]')?.textContent).toContain("review_process_identity_uncertain");
  await click("Cancel batch"); expect(mocks.cancelSAArticleReview).not.toHaveBeenCalled();
  await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
  expect(mocks.getSAArticleReview).toHaveBeenCalledTimes(1);
});
