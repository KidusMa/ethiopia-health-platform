import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { WeeklyBars } from "@/components/Charts";
import { ApiError, Shell } from "@/components/Shell";
import { get, isoDaysAgo, type ForecastRow, type WeeklyRow } from "@/lib/api";
import { formatEc, shortEc } from "@/lib/ethiopian";
import { diseaseName, fmtNumber, isLocale, regionName, t } from "@/lib/i18n";

export const dynamic = "force-dynamic";
const DISEASES = ["malaria", "acute_watery_diarrhoea", "measles", "cholera", "dysentery", "typhoid_fever",
  "meningitis", "rabies_exposure", "severe_acute_malnutrition", "dengue", "anthrax", "yellow_fever"];
const REGIONS = ["addis_ababa", "afar", "amhara", "benishangul_gumuz", "central_ethiopia", "dire_dawa", "gambela",
  "harari", "oromia", "sidama", "somali", "south_ethiopia", "south_west_ethiopia", "tigray"];

export async function generateMetadata({ params }: { params: Promise<{ locale: string }> }): Promise<Metadata> {
  const { locale } = await params;
  return isLocale(locale) ? { title: t(locale).nav.surveillance } : {};
}

export default async function Surveillance({ params, searchParams }: {
  params: Promise<{ locale: string }>; searchParams: Promise<{ disease?: string; region?: string }>;
}) {
  const { locale } = await params;
  if (!isLocale(locale)) notFound();
  const d = t(locale);
  const sp = await searchParams;
  const disease = DISEASES.includes(sp.disease ?? "") ? sp.disease! : "malaria";
  const region = REGIONS.includes(sp.region ?? "") ? sp.region : undefined;

  const [weekly, forecasts] = await Promise.all([
    get<WeeklyRow>("idsr/weekly", { disease, region, from: isoDaysAgo(26 * 7 + 6) }),
    get<ForecastRow>("forecasts", { disease, region }),
  ]);

  // Totals per week. Suppressed cells (1-4 cases) are unknown, so a week that has any is
  // shown as "at least" the known total.
  const byWeek = new Map<string, { value: number; hidden: number; alert: boolean }>();
  for (const r of weekly.rows) {
    const w = byWeek.get(r.week_start) ?? { value: 0, hidden: 0, alert: false };
    if (r.cases_suppressed) w.hidden += 1; else w.value += r.cases ?? 0;
    w.alert ||= r.alert;
    byWeek.set(r.week_start, w);
  }
  const weeks = [...byWeek.entries()].sort(([a], [b]) => a.localeCompare(b));
  const hidden = weeks.reduce((s, [, w]) => s + w.hidden, 0);
  const latest = weeks.at(-1)?.[0];
  const topWoredas = weekly.rows.filter((r) => r.week_start === latest)
    .sort((a, b) => (b.cases ?? 2.5) - (a.cases ?? 2.5)).slice(0, 15);
  const fcWoredas = new Map<string, ForecastRow[]>();
  for (const f of forecasts.rows) {
    const k = `${f.region}|${f.woreda}`;
    fcWoredas.set(k, [...(fcWoredas.get(k) ?? []), f].sort((a, b) => a.horizon - b.horizon));
  }
  const fcTop = [...fcWoredas.values()].sort((a, b) => b[0].p50 - a[0].p50).slice(0, 15);
  const title = `${diseaseName(disease, locale)} · ${region ? regionName(region, locale) : d.allRegions}`;

  return (
    <Shell locale={locale} page="surveillance">
      <h1>{d.nav.surveillance}</h1>
      <form className="filters" method="get">
        <label>{d.disease}
          <select name="disease" defaultValue={disease}>
            {DISEASES.map((x) => <option key={x} value={x}>{diseaseName(x, locale)}</option>)}
          </select>
        </label>
        <label>{d.region}
          <select name="region" defaultValue={region ?? ""}>
            <option value="">{d.allRegions}</option>
            {REGIONS.map((x) => <option key={x} value={x}>{regionName(x, locale)}</option>)}
          </select>
        </label>
        <button type="submit">{d.show}</button>
      </form>
      <ApiError locale={locale} show={!weekly.ok || !forecasts.ok} />

      <h2>{d.weeklyCases}: {title} <span className="note">({d.last26Weeks})</span></h2>
      {weeks.length === 0 ? <p className="note">{d.noData}</p> : (
        <div className="panel">
          <WeeklyBars locale={locale} title={title} highlight={latest ? shortEc(latest, locale) : undefined}
            weeks={weeks.map(([w, v]) => ({ label: shortEc(w, locale), value: v.value, partial: v.hidden > 0, alert: v.alert }))} />
          {hidden > 0 && <p className="note">{d.hiddenNote(hidden)}</p>}
        </div>
      )}

      {topWoredas.length > 0 && (
        <div className="panel tbl">
          <table>
            <caption className="note" style={{ textAlign: "left" }}>{d.week}: {formatEc(latest, locale)}</caption>
            <thead><tr><th>{d.region}</th><th>{d.woreda}</th><th className="num">{d.cases}</th><th className="num">{d.threshold}</th><th /></tr></thead>
            <tbody>
              {topWoredas.map((r) => (
                <tr key={`${r.region}|${r.zone}|${r.woreda}`}>
                  <td>{regionName(r.region, locale)}</td><td>{r.woreda}</td>
                  <td className="num">{r.cases_suppressed ? "<5" : fmtNumber(r.cases, locale)}</td>
                  <td className="num">{fmtNumber(r.threshold, locale)}</td>
                  <td>{r.alert && <span className="badge alert">{d.level.alert}</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h2>{d.forecastTitle}</h2>
      <p className="note">{d.forecastNote}</p>
      {fcTop.length === 0 ? <p className="note">{d.forecastNone}</p> : (
        <div className="panel tbl">
          <table>
            <thead><tr><th>{d.region}</th><th>{d.woreda}</th>
              {fcTop[0].map((f) => <th key={f.horizon} className="num">{shortEc(f.forecast_week, locale)}</th>)}</tr></thead>
            <tbody>
              {fcTop.map((fs) => (
                <tr key={`${fs[0].region}|${fs[0].woreda}`}>
                  <td>{regionName(fs[0].region, locale)}</td><td>{fs[0].woreda}</td>
                  {fs.map((f) => (
                    <td key={f.horizon} className="num">{fmtNumber(f.p50, locale)}
                      <div className="note">{fmtNumber(f.p10, locale)}–{fmtNumber(f.p90, locale)}</div></td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          <p className="note">{d.expected} · {d.range80}</p>
        </div>
      )}
    </Shell>
  );
}
