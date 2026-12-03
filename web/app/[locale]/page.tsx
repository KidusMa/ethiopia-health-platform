import { notFound } from "next/navigation";
import { EthiopiaMap, LEVEL_COLOR } from "@/components/EthiopiaMap";
import { ApiError, Shell } from "@/components/Shell";
import { get, isoDaysAgo, type WatchRow } from "@/lib/api";
import { formatEc } from "@/lib/ethiopian";
import { areaKey, areas, centroids } from "@/lib/geo";
import { diseaseName, fmtNumber, isLocale, regionName, t } from "@/lib/i18n";

export const dynamic = "force-dynamic";

export default async function Overview({ params }: { params: Promise<{ locale: string }> }) {
  const { locale } = await params;
  if (!isLocale(locale)) notFound();
  const d = t(locale);
  const wl = await get<WatchRow>("outbreak/watchlist", { from: isoDaysAgo(70) });
  const latest = wl.rows.reduce<string | null>((m, r) => (m && m > r.week_start ? m : r.week_start), null);
  const week = wl.rows.filter((r) => r.week_start === latest);

  const levels = new Map<string, "alert" | "watch">();
  for (const r of week) {
    const k = areaKey(r);
    if (r.level === "alert" || !levels.has(k)) levels.set(k, r.level);
  }
  const count = (lv: string) => [...levels.values()].filter((v) => v === lv).length;
  const alertDiseases = new Set(week.filter((r) => r.level === "alert").map((r) => r.idsr_disease));
  const byArea = new Map<string, WatchRow[]>();
  for (const r of week) byArea.set(areaKey(r), [...(byArea.get(areaKey(r)) ?? []), r]);
  const label = (k: string, lv: "alert" | "watch" | "none") => {
    const [region, , woreda] = k.split("|");
    const ds = (byArea.get(k) ?? []).map((r) => diseaseName(r.idsr_disease, locale)).join(", ");
    return `${woreda}, ${regionName(region, locale)}: ${d.level[lv]}${ds ? ` (${ds})` : ""}`;
  };
  const why = (r: WatchRow) =>
    [...(r.phase3_alert ? [d.phase3] : []), ...r.methods_fired.map((m) => d.methods[m as keyof typeof d.methods] ?? m)]
      .filter((v, i, a) => a.indexOf(v) === i).join(", ");
  const sorted = [...week].sort((a, b) => (a.level === b.level ? (b.cases ?? 0) - (a.cases ?? 0) : a.level === "alert" ? -1 : 1));
  const polygons = areas();

  return (
    <Shell locale={locale} page="home">
      <h1>{d.siteName}</h1>
      <p className="sub">{d.tagline}{latest ? ` · ${d.thisWeek}: ${formatEc(latest, locale)}` : ""}</p>
      <ApiError locale={locale} show={!wl.ok} />
      {wl.ok && !latest && <p className="note">{d.noData}</p>}
      {latest && (
        <>
          <div className="cards">
            <div className="card"><div className="num alert">{fmtNumber(count("alert"), locale)}</div><div className="lbl">{d.alertsThisWeek}</div></div>
            <div className="card"><div className="num watch">{fmtNumber(count("watch"), locale)}</div><div className="lbl">{d.watchThisWeek}</div></div>
            <div className="card"><div className="num">{fmtNumber(alertDiseases.size, locale)}</div>
              <div className="lbl">{d.diseasesWithAlerts}{alertDiseases.size ? `: ${[...alertDiseases].map((x) => diseaseName(x, locale)).join(", ")}` : ""}</div></div>
          </div>
          <section className="panel">
            <h2 style={{ marginTop: 4 }}>{d.mapTitle}</h2>
            <EthiopiaMap points={centroids()} polygons={polygons} levels={levels} labels={label} title={d.mapTitle} />
            <div className="legend">
              {(["alert", "watch", "none"] as const).map((lv) => (
                <span key={lv}><i style={{ background: LEVEL_COLOR[lv] }} />{d.level[lv]}</span>
              ))}
            </div>
            {polygons.length === 0 && <p className="note">{d.mapNoBoundaries}</p>}
          </section>
          <h2>{d.latestAlerts}</h2>
          <div className="panel tbl">
            <table>
              <thead><tr><th>{d.disease}</th><th>{d.region}</th><th>{d.woreda}</th><th className="num">{d.cases}</th><th /><th className="col-why">{d.method}</th></tr></thead>
              <tbody>
                {sorted.slice(0, 25).map((r) => (
                  <tr key={areaKey(r) + r.idsr_disease}>
                    <td>{diseaseName(r.idsr_disease, locale)}<div className="note why-inline">{why(r)}</div></td>
                    <td>{regionName(r.region, locale)}</td>
                    <td>{r.woreda}</td>
                    <td className="num">{r.cases_suppressed ? `<5` : fmtNumber(r.cases, locale)}</td>
                    <td><span className={`badge ${r.level}`}>{d.level[r.level]}</span></td>
                    <td className="col-why">{why(r)}</td>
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
