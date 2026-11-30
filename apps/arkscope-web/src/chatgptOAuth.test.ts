/** @vitest-environment jsdom */
import { afterEach, describe, expect, it, vi } from "vitest";
import i18n from "i18next";

import { cancelOpenAIOAuth, completeOpenAIOAuthManual, openAIOAuthStatus, startOpenAIOAuth, updateCredential } from "./api";
import type { OAuthStatusResult, ProbeResult } from "./api";
import {
  buildManualCompletion,
  extractProbeModels,
  probeDisplayLabel,
  probeRuntimeNote,
  probeDisplaySummary,
  pollOAuthStatus,
} from "./chatgptOAuth";
import type { SettingsT } from "./settings/settingsCopy";

function settingsT(locale: "zh-Hant" | "en"): SettingsT {
  return i18n.getFixedT(locale, "settings") as SettingsT;
}

const zhT = settingsT("zh-Hant");

afterEach(() => vi.unstubAllGlobals());

const okJson = (body: unknown) =>
  vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => body });

// --- api clients (request shape) ----------------------------------------------
describe("OpenAI OAuth api clients", () => {
  it("startOpenAIOAuth POSTs make_active to the start route (default false)", async () => {
    const fetchMock = okJson({ auth_url: "https://auth.openai.com/x", state: "S", expires_at: "t", manual_code_supported: true });
    vi.stubGlobal("fetch", fetchMock);

    const out = await startOpenAIOAuth();

    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/config\/credentials\/openai\/oauth\/start$/);
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ make_active: false }); // default OFF (never silently switch the active credential)
    expect(out.state).toBe("S");
    expect(out.manual_code_supported).toBe(true);
  });

  it("startOpenAIOAuth carries the relogin target only when provided (S3)", async () => {
    const fetchMock = okJson({ auth_url: "x", state: "S", expires_at: "t", manual_code_supported: true });
    vi.stubGlobal("fetch", fetchMock);
    await startOpenAIOAuth(false, "local:7");
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      make_active: false,
      relogin_credential_id: "local:7",
    });
  });

  it("startOpenAIOAuth forwards make_active=true when the user opts in", async () => {
    const fetchMock = okJson({ auth_url: "x", state: "S", expires_at: "t", manual_code_supported: true });
    vi.stubGlobal("fetch", fetchMock);
    await startOpenAIOAuth(true);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ make_active: true });
  });

  it("openAIOAuthStatus GETs the status route with the state url-encoded", async () => {
    const fetchMock = okJson({ status: "pending", credential: null, detail: null });
    vi.stubGlobal("fetch", fetchMock);

    await openAIOAuthStatus("a b/c+d");

    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain("/config/credentials/openai/oauth/status?state=a%20b%2Fc%2Bd");
    // GET: fetchWithTimeout is called without an explicit method (defaults to GET)
    expect(init?.method).toBeUndefined();
  });

  it("completeOpenAIOAuthManual POSTs the state + code", async () => {
    const fetchMock = okJson({ credential: { id: "local:1" } });
    vi.stubGlobal("fetch", fetchMock);

    await completeOpenAIOAuthManual({ state: "S", code: "CODE" });

    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/config\/credentials\/openai\/oauth\/complete-manual$/);
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ state: "S", code: "CODE" });
  });

  it("completeOpenAIOAuthManual forwards a redirect_url instead of a code", async () => {
    const fetchMock = okJson({ credential: { id: "local:1" } });
    vi.stubGlobal("fetch", fetchMock);

    await completeOpenAIOAuthManual({ state: "S", redirect_url: "http://localhost:1455/auth/callback?code=C&state=S" });

    const [, init] = fetchMock.mock.calls[0];
    expect(JSON.parse(init.body)).toEqual({ state: "S", redirect_url: "http://localhost:1455/auth/callback?code=C&state=S" });
  });

  it("throws on a non-ok status response", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 400, json: async () => ({}) }));
    await expect(openAIOAuthStatus("S")).rejects.toThrow();
  });

  it("surfaces backend detail when an update request is rejected", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: false,
      status: 400,
      json: async () => ({ detail: "invalid expires_at" }),
    }));

    await expect(updateCredential("local:7", { account_label: "Claude Max" })).rejects.toThrow(
      "/config/credentials/local%3A7 returned 400: invalid expires_at",
    );
  });

  it("cancelOpenAIOAuth POSTs the state to the cancel route", async () => {
    const fetchMock = okJson({ ok: true });
    vi.stubGlobal("fetch", fetchMock);
    await cancelOpenAIOAuth("S");
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/config\/credentials\/openai\/oauth\/cancel$/);
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ state: "S" });
  });
});

// --- pollOAuthStatus state machine (pure; injected statusFn + fake clock) ------
function fakeClock() {
  let t = 0;
  return { now: () => t, sleep: async (ms: number) => { t += ms; } };
}

const PENDING: OAuthStatusResult = { status: "pending", credential: null, detail: null };

describe("pollOAuthStatus", () => {
  it("returns success with the masked credential", async () => {
    const cred = { id: "local:1", auth_type: "chatgpt_oauth" } as OAuthStatusResult["credential"];
    const statusFn = vi.fn().mockResolvedValue({ status: "success", credential: cred, detail: null });
    const clk = fakeClock();

    const res = await pollOAuthStatus("S", { statusFn, ...clk, timeoutMs: 5000, intervalMs: 100 });

    expect(res).toEqual({ kind: "success", credential: cred });
  });

  it("returns an error kind carrying the backend detail (no fallback)", async () => {
    const statusFn = vi.fn().mockResolvedValue({ status: "error", credential: null, detail: "loopback callback port 1455 is unavailable" });
    const res = await pollOAuthStatus("S", { statusFn, ...fakeClock(), timeoutMs: 5000, intervalMs: 100 });
    expect(res.kind).toBe("error");
    if (res.kind === "error") expect(res.detail).toContain("1455");
  });

  it("re-checks abort AFTER an in-flight status response (round-5 SF)", async () => {
    // the user cancels while the request is in flight — its response (even a
    // success) must not be processed as a terminal outcome.
    let aborted = false;
    const statusFn = vi.fn().mockImplementation(async () => {
      aborted = true; // cancel lands mid-request
      return { status: "error", credential: null, detail: "late response" };
    });
    const res = await pollOAuthStatus("S", { statusFn, ...fakeClock(), shouldAbort: () => aborted });
    expect(res).toEqual({ kind: "aborted" });
  });

  it("threads manual_completable=false through the error result (F4)", async () => {
    const statusFn = vi.fn().mockResolvedValue({ status: "error", credential: null, detail: "completion failed", manual_completable: false });
    const res = await pollOAuthStatus("S", { statusFn, ...fakeClock(), timeoutMs: 5000, intervalMs: 100 });
    expect(res).toEqual({ kind: "error", detail: "completion failed", manualCompletable: false });
  });

  it("defaults manualCompletable to true when the backend omits the flag", async () => {
    const statusFn = vi.fn().mockResolvedValue({ status: "error", credential: null, detail: "port busy" });
    const res = await pollOAuthStatus("S", { statusFn, ...fakeClock(), timeoutMs: 5000, intervalMs: 100 });
    expect(res.kind).toBe("error");
    if (res.kind === "error") expect(res.manualCompletable).toBe(true);
  });

  it("returns unknown and stops (does not spin) when the login is not tracked", async () => {
    const statusFn = vi.fn().mockResolvedValue({ status: "unknown", credential: null, detail: null });
    const res = await pollOAuthStatus("S", { statusFn, ...fakeClock(), timeoutMs: 5000, intervalMs: 100 });
    expect(res.kind).toBe("unknown");
    expect(statusFn).toHaveBeenCalledTimes(1);
  });

  it("polls through pendings until success, sleeping between", async () => {
    const cred = { id: "local:9" } as OAuthStatusResult["credential"];
    const statusFn = vi.fn()
      .mockResolvedValueOnce(PENDING)
      .mockResolvedValueOnce(PENDING)
      .mockResolvedValueOnce({ status: "success", credential: cred, detail: null });
    const res = await pollOAuthStatus("S", { statusFn, ...fakeClock(), timeoutMs: 5000, intervalMs: 100 });
    expect(res.kind).toBe("success");
    expect(statusFn).toHaveBeenCalledTimes(3);
  });

  it("returns a timeout kind when pending persists past the budget", async () => {
    const statusFn = vi.fn().mockResolvedValue(PENDING);
    const res = await pollOAuthStatus("S", { statusFn, ...fakeClock(), timeoutMs: 1000, intervalMs: 300 });
    expect(res.kind).toBe("timeout");
    expect(statusFn.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it("returns aborted before the first status check when already aborted", async () => {
    const statusFn = vi.fn().mockResolvedValue(PENDING);
    const res = await pollOAuthStatus("S", { statusFn, ...fakeClock(), shouldAbort: () => true });
    expect(res.kind).toBe("aborted");
    expect(statusFn).not.toHaveBeenCalled(); // a superseded login must not keep hitting the backend
  });

  it("stops with aborted when shouldAbort flips during pending polling", async () => {
    let aborted = false;
    const statusFn = vi.fn().mockResolvedValue(PENDING);
    const clk = fakeClock();
    const res = await pollOAuthStatus("S", {
      statusFn,
      now: clk.now,
      sleep: async (ms) => { aborted = true; await clk.sleep(ms); }, // manual-success/cancel mid-poll
      shouldAbort: () => aborted,
      timeoutMs: 5000,
      intervalMs: 100,
    });
    expect(res.kind).toBe("aborted");
    expect(statusFn).toHaveBeenCalledTimes(1);
  });
});

describe("buildManualCompletion", () => {
  it("sends a bare authorization code as `code`", () => {
    expect(buildManualCompletion("S", "AUTHCODE123")).toEqual({ state: "S", code: "AUTHCODE123" });
  });

  it("sends a full redirect URL as `redirect_url`", () => {
    const url = "http://localhost:1455/auth/callback?code=C&state=S";
    expect(buildManualCompletion("S", url)).toEqual({ state: "S", redirect_url: url });
  });

  it("treats a value containing ?code= as a redirect URL even without a scheme", () => {
    const v = "localhost:1455/auth/callback?code=C&state=S";
    expect(buildManualCompletion("S", v)).toEqual({ state: "S", redirect_url: v });
  });

  it("trims surrounding whitespace", () => {
    expect(buildManualCompletion("S", "  AUTHCODE  ")).toEqual({ state: "S", code: "AUTHCODE" });
  });
});

describe("probe display helpers", () => {
  const probe = (name: string, observed: string, error: string | null = null): ProbeResult => ({
    name,
    passed: error === null,
    expected: "expected shape",
    observed,
    error,
  });

  it("uses short stable labels for the ChatGPT OAuth probe steps", () => {
    expect(probeDisplayLabel("P1: OAuth token rejected by api.openai.com", zhT)).toBe("實際後端探測");
    expect(probeDisplayLabel("P2a: ChatGPT backend 400s max_output_tokens", zhT)).toBe("探測細節");
    expect(probeDisplayLabel("P2b: ChatGPT backend returns a function-call output item", zhT)).toBe("最多工具呼叫次數");
    expect(probeDisplayLabel("P2c: model discovery needs extra_query", zhT)).toBe("模型探索");
  });

  it("extracts model ids from P2c observed text", () => {
    expect(
      extractProbeModels("plain models.list 400'd; extra_query client_version returned 3 model ids: gpt-6-luna, gpt-6-astra, codex-mini"),
    ).toEqual(["gpt-6-luna", "gpt-6-astra", "codex-mini"]);
  });

  it("summarizes P2c as available models instead of raw probe text", () => {
    const summary = probeDisplaySummary(probe(
      "P2c: model discovery needs extra_query",
      "plain models.list 400'd; extra_query client_version returned 2 model ids: gpt-6-luna, gpt-6-astra",
    ), zhT);
    expect(summary.text).toBe("2 個 provider 回傳模型");
    expect(summary.models).toEqual(["gpt-6-luna", "gpt-6-astra"]);
  });

  it("keeps failed probe detail visible but compact", () => {
    expect(probeDisplaySummary(probe("P2b: ChatGPT backend returns a function-call output item", "raw observed", "no call"), zhT).text)
      .toBe("OAuth 驗證未通過");
  });

  it("uses auth-mode-specific probe notes", () => {
    expect(probeRuntimeNote('chatgpt_oauth', zhT, 'siwc_v1')).toContain('官方方案授權');
    expect(probeDisplayLabel('Official schema tool and effort', zhT)).toBe('官方工具、結構化輸出與推理');
    expect(probeDisplayLabel('Official Web search', zhT)).toBe('官方網頁搜尋');
    expect(probeRuntimeNote("chatgpt_oauth", zhT)).toContain("ChatGPT 訂閱後端");
    expect(probeRuntimeNote("claude_code_oauth", zhT)).toContain("本機 token-store");
    expect(probeRuntimeNote("api_key", zhT)).toBeNull();
  });
});

describe("localized OAuth probe presentation", () => {
  it("renders OAuth probe labels and notes in both locales", () => {
    const enT = settingsT("en");
    expect(probeDisplayLabel("P2a: parameter compatibility", zhT)).toBe("探測細節");
    expect(probeDisplayLabel("P2a: parameter compatibility", enT)).toBe("Probe details");
    expect(probeDisplayLabel("P2b: tool call", zhT)).toBe("最多工具呼叫次數");
    expect(probeDisplayLabel("P2b: tool call", enT)).toBe("Maximum tool calls");
    expect(probeRuntimeNote("chatgpt_oauth", zhT)).toContain("ChatGPT 訂閱後端");
    expect(probeRuntimeNote("chatgpt_oauth", enT)).toContain("ChatGPT subscription backend");
    expect(probeRuntimeNote("claude_code_oauth", zhT)).toContain("本機 token-store");
    expect(probeRuntimeNote("claude_code_oauth", enT)).toContain("local token store");
  });

  it("keeps OAuth result detail as diagnostic data instead of translated copy", async () => {
    const detail = "planted-oauth-transport-detail";
    const statusFn = vi.fn().mockResolvedValue({
      status: "error",
      credential: null,
      detail,
      manual_completable: false,
    });
    const result = await pollOAuthStatus("S", {
      statusFn,
      ...fakeClock(),
      timeoutMs: 5000,
      intervalMs: 100,
    });

    expect(result).toEqual({ kind: "error", detail, manualCompletable: false });
    expect(JSON.stringify(result)).not.toContain("登入失敗");
    expect(JSON.stringify(result)).not.toContain("Sign-in failed");
  });
});
