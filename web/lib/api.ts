// Server-side client for the partner API. Runs only on the website's server: the API key
// is read from the environment and never sent to the browser.
import "server-only";

const BASE = process.env.WEB_PARTNER_API_URL ?? "http://localhost:8000";
const KEY = process.env.WEB_PARTNER_API_KEY ?? "";
const REVALIDATE_SECONDS = Number(process.env.WEB_CACHE_SECONDS ?? 300);

export type Result<T> = { rows: T[]; ok: boolean; error?: string };

export type WeeklyRow = {
  idsr_disease: string; region: string; zone: string; woreda: string; week_start: string;
  cases: number | null; cases_suppressed: boolean; alert: boolean; threshold: number;
};
export type WatchRow = {
  idsr_disease: string; region: string; zone: string; woreda: string; week_start: string;
  cases: number | null; cases_suppressed: boolean; level: "alert" | "watch";
  phase3_alert: boolean; methods_fired: string[];
};
export type AlertRow = {
  idsr_disease: string; region: string; zone: string; woreda: string; week_start: string;
  cases: number | null; cases_suppressed: boolean; threshold: number; alert_rule: string;
};
export type ForecastRow = {
  idsr_disease: string; region: string; zone: string; woreda: string; origin_week: string;
  forecast_week: string; horizon: number; p10: number; p50: number; p90: number;
};
export type IndicatorRow = {
  indicator_id: string; indicator_name: string; level: string; area_id: string; region: string;
  period: string; period_start: string; numerator: number | null; denominator: number | null;
  value: number | null; value_suppressed: boolean; unit: string | null;
};
export type CompletenessRow = {
  data_set: string; period: string; period_start: string; region: string;
  expected_reports: number; actual_reports: number; completeness_pct: number;
};

/** GET /v1/<path>, following pages up to `maxRows`. Never throws: errors come back as ok=false. */
export async function get<T>(path: string, params: Record<string, string | undefined> = {},
                             maxRows = 10_000): Promise<Result<T>> {
  const rows: T[] = [];
  const pageSize = Math.min(maxRows, 10_000);
  try {
    for (let offset = 0; offset < maxRows; offset += pageSize) {
      const qs = new URLSearchParams({ limit: String(pageSize), offset: String(offset) });
      for (const [k, v] of Object.entries(params)) if (v) qs.set(k, v);
      const res = await fetch(`${BASE}/v1/${path}?${qs}`, {
        headers: { "X-API-Key": KEY },
        next: { revalidate: REVALIDATE_SECONDS },
      });
      if (res.status === 404) return { rows: [], ok: true }; // table not published yet
      if (!res.ok) return { rows, ok: false, error: `${res.status} ${await res.text()}` };
      const body = (await res.json()) as { data: T[]; count: number };
      rows.push(...body.data);
      if (body.count < pageSize) break;
    }
    return { rows, ok: true };
  } catch (e) {
    return { rows, ok: false, error: String(e) };
  }
}

export const isoDaysAgo = (days: number) =>
  new Date(Date.now() - days * 86_400_000).toISOString().slice(0, 10);
