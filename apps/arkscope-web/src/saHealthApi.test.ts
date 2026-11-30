/** @vitest-environment jsdom */
import { afterEach, expect, it, vi } from "vitest";
import { getSAExtensionHealth } from "./api";

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("allows the 15-second native probe to finish but bounds an unresponsive health read", async () => {
  vi.useFakeTimers();
  let signal: AbortSignal | undefined;
  vi.stubGlobal("fetch", vi.fn((_url, init: RequestInit) => new Promise((_resolve, reject) => {
    signal = init.signal as AbortSignal;
    signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
  })));
  const outcome = getSAExtensionHealth().then(() => "unexpected_success", () => "failed");
  await vi.advanceTimersByTimeAsync(15_000);
  expect(signal?.aborted).toBe(false);
  await vi.advanceTimersByTimeAsync(5_000);
  expect(signal?.aborted).toBe(true);
  expect(await outcome).toBe("failed");
});
