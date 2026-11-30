/** @vitest-environment jsdom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { FixedTaskRuntimeMap } from "../api";
import { FixedTaskRuntimeSection } from "./RuntimeLimitSections";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const original: FixedTaskRuntimeMap = {
  card_synthesis: { task: "card_synthesis", model_timeout_s: 600, source: "db", db_saved: true, warning: null },
  card_translation: { task: "card_translation", model_timeout_s: 300, source: "default", db_saved: false, warning: null },
};
const withReview: FixedTaskRuntimeMap = {
  ...original,
  sa_article_classification: { task: "sa_article_classification", model_timeout_s: 900, source: "default", db_saved: false, warning: null },
};

let host: HTMLDivElement;
let root: ReturnType<typeof createRoot>;
const onSave = vi.fn();
const onReset = vi.fn();
const onGuard = vi.fn();

beforeEach(async () => {
  await i18n.changeLanguage("zh-Hant");
  vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new Error("Unexpected Settings network call"))));
  onSave.mockReset();
  onReset.mockReset();
  onGuard.mockReset();
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

async function render(settings: FixedTaskRuntimeMap) {
  await act(async () => root.render(<FixedTaskRuntimeSection
    settings={settings} saving={false} onSave={onSave} onReset={onReset}
    onNavigationGuardChange={onGuard} developerMode={false}
  />));
}

function input(task: string) {
  const result = host.querySelector<HTMLInputElement>(`input[name="${task}_model_timeout_s"]`);
  expect(result).not.toBeNull();
  return result!;
}

function saveButton() {
  return Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
    .find((button) => button.textContent === (i18n.language === "en" ? "Save" : "儲存"))!;
}

async function edit(task: string, value: string) {
  const field = input(task);
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, value);
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

describe("review fixed runtime", () => {
  it.each([
    ["zh-Hant", "SA 文章審查 - 模型執行上限（秒）"],
    ["en", "SA Article Review - model runtime limit (seconds)"],
  ])("uses a localized review timeout label in %s", async (locale, expected) => {
    await i18n.changeLanguage(locale);
    await render(withReview);
    expect(input("sa_article_classification").closest("label")!.querySelector("span")!.textContent).toBe(expected);
    expect(input("sa_article_classification").value).toBe("900");
    expect(onSave).not.toHaveBeenCalled();
    expect(globalThis.fetch).not.toHaveBeenCalled();
  });

  it("saves a review timeout without changing unrelated runtime values", async () => {
    await render(withReview);
    await edit("sa_article_classification", "1200");
    expect(onGuard).toHaveBeenLastCalledWith({ dirty: true, busy: false, reason: "固定任務執行限制有未儲存的變更。" });
    await act(async () => saveButton().click());
    expect(onSave).toHaveBeenCalledExactlyOnceWith({ tasks: {
      card_synthesis: { model_timeout_s: 600 },
      card_translation: { model_timeout_s: 300 },
      sa_article_classification: { model_timeout_s: 1200 },
    } });
    expect(withReview.sa_article_classification!.model_timeout_s).toBe(900);
  });

  it("preserves the review timeout when an existing task is edited", async () => {
    await render(withReview);
    await edit("card_translation", "480");
    await act(async () => saveButton().click());
    expect(onSave).toHaveBeenCalledExactlyOnceWith({ tasks: {
      card_synthesis: { model_timeout_s: 600 },
      card_translation: { model_timeout_s: 480 },
      sa_article_classification: { model_timeout_s: 900 },
    } });
  });

  it.each(["", "59", "3601"])("rejects invalid review timeout %s before saving", async (value) => {
    await render(withReview);
    await edit("sa_article_classification", value);
    expect(saveButton().disabled).toBe(true);
    await act(async () => saveButton().click());
    expect(onSave).not.toHaveBeenCalled();
  });

  it("does not fabricate a review timeout for an older sidecar", async () => {
    await render(original);
    expect(host.querySelector('[name="sa_article_classification_model_timeout_s"]')).toBeNull();
    await edit("card_synthesis", "1200");
    await act(async () => saveButton().click());
    expect(onSave).toHaveBeenCalledExactlyOnceWith({ tasks: {
      card_synthesis: { model_timeout_s: 1200 }, card_translation: { model_timeout_s: 300 },
    } });
  });

  it("refreshes the review draft from confirmed runtime settings", async () => {
    await render(withReview);
    await edit("sa_article_classification", "1200");
    await render({ ...withReview, sa_article_classification: {
      ...withReview.sa_article_classification!, model_timeout_s: 1500, source: "db", db_saved: true,
    } });
    expect(input("sa_article_classification").value).toBe("1500");
    expect(onGuard).toHaveBeenLastCalledWith({ dirty: false, busy: false, reason: null });
  });

  it("permits reset when only review has a saved runtime override", async () => {
    await render({ ...withReview,
      card_synthesis: { ...original.card_synthesis, source: "default", db_saved: false },
      sa_article_classification: { ...withReview.sa_article_classification!, source: "db", db_saved: true },
    });
    const reset = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent === "重設");
    expect(reset).toBeDefined();
    await act(async () => reset!.click());
    expect(onReset).toHaveBeenCalledOnce();
  });
});
