import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { ApiError, Shell } from "@/components/Shell";
import { get, type CompletenessRow } from "@/lib/api";
import { formatEcPeriod } from "@/lib/ethiopian";
import { fmtNumber, isLocale, regionName, t } from "@/lib/i18n";

export const dynamic = "force-dynamic";

export async function generateMetadata({ params }: { params: Promise<{ locale: string }> }): Promise<Metadata> {
  const { locale } = await params;
  return isLocale(locale) ? { title: t(locale).nav.completeness } : {};
}

// Red below 50%, amber to 80%, green from 80% (common HMIS targets; adjust as needed).
const colour = (pct: number) => (pct >= 80 ? "#2e7d4f" : pct >= 50 ? "#c98a1b" : "#b03a2e");

export default async function Completeness({ params }: { params: Promise<{ locale: string }> }) {
  const { locale } = await params;
  if (!isLocale(locale)) notFound();
  const d = t(locale);
  const res = await get<CompletenessRow>("hmis/completeness");
  const dataSets = [...new Set(res.rows.map((r) => r.data_set))];

  return (
    <Shell locale={locale} page="completeness">
      <h1>{d.completenessTitle}</h1>
      <p className="sub">{d.completenessNote}</p>
      <ApiError locale={locale} show={!res.ok} />
      {dataSets.length === 0 && <p className="note">{d.noData}</p>}
      {dataSets.map((ds) => {
        const rows = res.rows.filter((r) => r.data_set === ds);
        const periods = [...new Set(rows.map((r) => r.period))].sort().slice(-6);
        const regions = [...new Set(rows.map((r) => r.region))].sort();
        const cell = new Map(rows.map((r) => [`${r.region}|${r.period}`, r]));
        return (
          <section key={ds}>
            <h2>{d.dataSet}: {ds}</h2>
            <div className="panel tbl">
              <table className="heat">
                <thead><tr><th>{d.region}</th>{periods.map((p) => <th key={p} className="num">{formatEcPeriod(p, locale)}</th>)}</tr></thead>
                <tbody>
                  {regions.map((rg) => (
                    <tr key={rg}>
                      <td>{regionName(rg, locale)}</td>
                      {periods.map((p) => {
                        const c = cell.get(`${rg}|${p}`);
                        return c ? (
                          <td key={p} className="num" style={{ background: colour(c.completeness_pct) }}
                              title={`${c.actual_reports} / ${c.expected_reports}`}>
                            {fmtNumber(c.completeness_pct, locale)}%
                          </td>
                        ) : <td key={p} className="num" style={{ color: "#999" }}>–</td>;
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        );
      })}
    </Shell>
  );
}
