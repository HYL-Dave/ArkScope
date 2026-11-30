/** @vitest-environment jsdom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it } from "vitest";
import i18n from "i18next";
import type { IBKRNewsRequests } from "../api";
import { IBKRNewsDiagnostics } from "./IBKRNewsDiagnostics";
(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: ReturnType<typeof createRoot>, host: HTMLDivElement;
afterEach(() => { act(() => root.unmount()); host.remove(); });
const report = { version: 1, stage: "complete", coverage: "incomplete", counts_complete: false, elapsed_seconds: 123, gateway_lock_seconds: null, attempts: 2, committed_counts: { articles_inserted: 3 }, deferred: {}, outcomes: {}, discovered_providers: ["FLY", "DJ-N"], selected_providers: ["FLY", "DJ-N"], requested_providers: ["FLY", "DJ-N"], tickers: [], providers: [{ provider: "FLY", not_requested: 1 }], combined_requests: [{ providers: ["FLY", "DJ-N"], timeout: 1 }], failures: [], omitted_failure_count: 0 } as IBKRNewsRequests;
async function mount(value = report) { await i18n.changeLanguage("en"); host = document.createElement("div"); document.body.append(host); root = createRoot(host); await act(async () => root.render(<IBKRNewsDiagnostics diagnostics={value} />)); }
it("shows_incomplete_and_unknown_measurements_without_green_success", async () => { await mount(); expect(host.textContent).toContain("Incomplete coverage"); expect(host.textContent).toContain("Confirmed saved lower bound"); expect(host.textContent).toContain("Unmeasured"); expect(host.querySelector("details")!.open).toBe(false); expect(host.textContent).not.toContain("Last run succeeded"); });
it("distinguishes_combined_requests_from_unmeasured_individual_feeds", async () => { await mount(); expect(host.textContent).toContain("Combined requests"); expect(host.textContent).toContain("Not requested"); expect(host.textContent).not.toContain("PRIVATE"); });
