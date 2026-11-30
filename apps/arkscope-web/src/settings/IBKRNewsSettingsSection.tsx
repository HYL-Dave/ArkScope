import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { RefreshCw, Save, Undo2 } from "lucide-react";
import {
  ApiError, getIBKRNewsSettings, putIBKRNewsSettings,
  type IBKRNewsSettings, type IBKRNewsSettingsResponse,
} from "../api";
import { IconButton } from "../ui/Button";
import type { SettingsReadCache } from "./settingsReadCache";
import { IBKRNewsDiagnostics } from "./IBKRNewsDiagnostics";
import {
  CLEAR_SETTINGS_NAVIGATION_GUARD,
  type SettingsNavigationGuardReporter,
} from "./settingsNavigationGuard";

const keys = [
  "headline_initial_results",
  "headline_timeout_seconds", "body_timeout_seconds", "request_retry_count",
  "retry_delay_seconds", "request_spacing_seconds", "job_timeout_seconds",
] as const;
type Key = typeof keys[number];
type Draft = Record<Key, string> & { provider_codes: string[] | null };
const bounds: Record<Key, [number, number, number]> = {
  headline_initial_results: [1, 300, 1],
  headline_timeout_seconds: [1, 3600, 1], body_timeout_seconds: [1, 3600, 1], request_retry_count: [0, 10, 1],
  retry_delay_seconds: [0, 3600, .5], request_spacing_seconds: [.5, 3600, .5], job_timeout_seconds: [1, 86400, 1],
};
function draftOf(value: IBKRNewsSettings): Draft {
  return {
    headline_initial_results: String(value.headline_initial_results),
    headline_timeout_seconds: String(value.headline_timeout_seconds),
    body_timeout_seconds: String(value.body_timeout_seconds),
    request_retry_count: String(value.request_retry_count),
    retry_delay_seconds: String(value.retry_delay_seconds),
    request_spacing_seconds: String(value.request_spacing_seconds),
    job_timeout_seconds: String(value.job_timeout_seconds),
    provider_codes: value.provider_codes,
  };
}
function valuesOf(draft: Draft): IBKRNewsSettings | null {
  const out = { provider_codes: draft.provider_codes } as IBKRNewsSettings;
  for (const key of keys) {
    const value = Number(draft[key]);
    const [min, max, step] = bounds[key];
    if (!draft[key].trim() || !Number.isFinite(value) || value < min || value > max || (step === 1 && !Number.isInteger(value))) return null;
    out[key] = value;
  }
  return out;
}

export function IBKRNewsSettingsSection({ settingsReadCache, readOnly = false, onNavigationGuardChange }: {
  settingsReadCache: SettingsReadCache; readOnly?: boolean; onNavigationGuardChange?: SettingsNavigationGuardReporter;
}) {
  const { t } = useTranslation("settings");
  const [view, setView] = useState<IBKRNewsSettingsResponse | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const [denied, setDenied] = useState(false);
  const mounted = useRef(true);
  const load = useCallback(async (force = false) => {
    const result = await settingsReadCache.load("ibkr_news_settings", getIBKRNewsSettings, { force });
    if (!mounted.current) return;
    if (result.status === "success" && result.value?.settings) {
      setView(result.value);
      setError(false);
    } else if (result.status === "error") setError(true);
  }, [settingsReadCache]);
  useEffect(() => {
    mounted.current = true;
    void load();
    const unsubscribe = settingsReadCache.subscribeInvalidation("ibkr_news_settings", () => { void load(); });
    return () => { mounted.current = false; unsubscribe(); };
  }, [load, settingsReadCache]);
  useEffect(() => {
    onNavigationGuardChange?.({
      dirty: draft !== null, busy,
      reason: busy ? t(($) => $.dataSources.guard.busy)
        : draft ? t(($) => $.dataSources.guard.dirty) : null,
    });
  }, [draft, busy, t, onNavigationGuardChange]);
  useEffect(() => () => onNavigationGuardChange?.(CLEAR_SETTINGS_NAVIGATION_GUARD), [onNavigationGuardChange]);
  const current = draft ?? (view ? draftOf(view.settings) : null);
  const values = current ? valuesOf(current) : null;
  const selected = current?.provider_codes;
  const discovered = view?.provider_snapshot?.discovered_providers ?? [];
  const feeds = [...new Set([...discovered, ...(selected ?? [])])].sort();
  const labels: Record<Key, string> = {
    headline_initial_results: t(($) => $.ibkrNews.headlineInitialResults),
    headline_timeout_seconds: t(($) => $.ibkrNews.headlineTimeout), body_timeout_seconds: t(($) => $.ibkrNews.bodyTimeout),
    request_retry_count: t(($) => $.ibkrNews.retries), retry_delay_seconds: t(($) => $.ibkrNews.retryDelay),
    request_spacing_seconds: t(($) => $.ibkrNews.spacing), job_timeout_seconds: t(($) => $.ibkrNews.jobTimeout),
  };
  async function save() {
    if (!values || !draft || busy || readOnly || denied) return;
    setBusy(true);
    setError(false);
    try {
      const next = await putIBKRNewsSettings(values);
      if (mounted.current) {
        setView(next);
        setDraft(null);
        settingsReadCache.replace("ibkr_news_settings", next);
      }
    } catch (error) {
      if (mounted.current) {
        setError(true);
        setDenied(error instanceof ApiError && error.status === 403);
      }
    } finally {
      if (mounted.current) setBusy(false);
    }
  }
  return <section className="ibkr-news-settings" aria-labelledby="ibkr-news-settings-heading">
    <div className="settings-section-head"><h3 id="ibkr-news-settings-heading">{t(($) => $.ibkrNews.title)}</h3><div className="data-route-actions">
      <IconButton label={t(($) => $.ibkrNews.refresh)} icon={<RefreshCw size={16} />} disabled={busy || draft !== null} onClick={() => void load(true)} />
      <IconButton label={t(($) => $.ibkrNews.apply)} icon={<Save size={16} />} disabled={busy || !draft || !values || readOnly || denied} onClick={() => void save()} />
      <IconButton label={t(($) => $.ibkrNews.undo)} icon={<Undo2 size={16} />} disabled={busy || !draft} onClick={() => { setDraft(null); setError(false); }} />
    </div></div>
    {error ? <p role="alert" className="refresh-err tiny">{t(($) => $.ibkrNews.unavailable)}</p> : null}
    {view && current ? <>
      <fieldset className="ui-inline-form ibkr-news-fields" disabled={busy || readOnly || denied}>
        {keys.map(key => <label key={key}>{labels[key]}<input name={key} aria-label={labels[key]} type="number" inputMode="decimal" min={bounds[key][0]} max={bounds[key][1]} step={bounds[key][2]} value={current[key]} onChange={event => setDraft({ ...current, [key]: event.target.value })} /></label>)}
      </fieldset>
      <fieldset className="ibkr-news-feeds" disabled={busy || readOnly || denied}>
        <legend>{t(($) => $.ibkrNews.providers)}</legend>
        <label><input type="checkbox" checked={selected === null} onChange={event => setDraft({ ...current, provider_codes: event.target.checked ? null : [...discovered] })} />{t(($) => $.ibkrNews.followDiscovered)}</label>
        {selected !== null ? feeds.map(code => <label key={code}><input type="checkbox" data-provider={code} checked={selected?.includes(code) ?? false} onChange={event => setDraft({ ...current, provider_codes: event.target.checked ? [...(selected ?? []), code] : (selected ?? []).filter(item => item !== code) })} />{code}{!discovered.includes(code) ? <span className="muted tiny">{t(($) => $.ibkrNews.notAvailable)}</span> : null}</label>) : null}
        {selected?.length === 0 ? <p role="status" className="muted tiny">{t(($) => $.ibkrNews.allOff)}</p> : null}
      </fieldset>
      {view.provider_snapshot ? <IBKRNewsDiagnostics diagnostics={view.provider_snapshot} /> : <p className="muted tiny">{t(($) => $.ibkrNews.noSnapshot)}</p>}
    </> : !error ? <p className="muted">{t(($) => $.newsStorage.loading)}</p> : null}
  </section>;
}
