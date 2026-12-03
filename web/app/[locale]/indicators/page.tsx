import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { HorizontalBars } from "@/components/Charts";
import { ApiError, Shell } from "@/components/Shell";
import { get, type IndicatorRow } from "@/lib/api";
import { formatEcPeriod } from "@/lib/ethiopian";
import { fmtNumber, isLocale, regionName, t } from "@/lib/i18n";

export const dynamic = "force-dynamic";

export async function generateMetadata({ params }: { params: Promise<{ locale: string }> }): Promise<Metadata> {
  const { locale } = await params;
  return isLocale(locale) ? { title: t(locale).nav.indicators } : {};
}

export default async function Indicators({ params, searchParams }: {
  params: Promise<{ locale: string }>; searchParams: Promise<{ indicator?: string; period?: string }>;
}) {
  const { locale } = await params;
  if (!isLocale(locale)) notFound();
  const d = t(locale);
  const sp = await searchParams;
  const res = await get<IndicatorRow>("hmis/indicators", { level: "region" });
  const names = new Map(res.rows.map((r) => [r.indicator_id, r.indicator_name]));
  const indicator = names.has(sp.indicator ?? "") ? sp.indicator! : [...names.keys()][0];
  const rows = res.rows.filter((r) => r.indicator_id === indicator);
  const periods = [...new Set(rows.map((r) => r.period))].sort().reverse();
  const period = periods.includes(sp.period ?? "") ? sp.period! : periods[0];
  const current = rows.filter((r) => r.period === period).sort((a, b) => (b.value ?? -1) - (a.value ?? -1));
  const unit = current[0]?.unit;

  return (
    <Shell locale={locale} page="indicators">
      <h1>{d.nav.indicators}</h1>
      <ApiError locale={locale} show={!res.ok} />
      {names.size === 0 ? <p className="note">{d.noData}</p> : (
        <>
          <form className="filters" method="get">
            <label>{d.indicator}
              <select name="indicator" defaultValue={indicator}>
                {[...names].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
              </select>
            </label>
            <label>{d.period}
              <select name="period" defaultValue={period}>
                {periods.map((p) => <option key={p} value={p}>{formatEcPeriod(p, locale)}</option>)}
              </select>
            </label>
            <button type="submit">{d.show}</button>
          </form>
          <h2>{names.get(indicator)} · {formatEcPeriod(period, locale)}</h2>
          <div className="panel">
            <HorizontalBars locale={locale} unit={unit} title={names.get(indicator) ?? ""}
              rows={current.map((r) => ({ label: regionName(r.region, locale), value: r.value_suppressed ? null : r.value, note: d.hidden }))} />
          </div>
          <div className="panel tbl">
            <table>
              <thead><tr><th>{d.region}</th><th className="num">{d.numerator}</th><th className="num">{d.denominator}</th><th className="num">{d.value}</th></tr></thead>
              <tbody>
                {current.map((r) => (
                  <tr key={r.area_id}>
                    <td>{regionName(r.region, locale)}</td>
                    <td className="num">{r.numerator === null ? d.hidden : fmtNumber(r.numerator, locale)}</td>
                    <td className="num">{r.denominator === null ? d.hidden : fmtNumber(r.denominator, locale)}</td>
                    <td className="num">{r.value === null ? d.hidden : `${fmtNumber(r.value, locale, 1)}${unit === "%" ? "%" : ""}`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </Shell>
  );
}
