// Small SVG charts rendered on the server: readable on a phone, no chart library.
import { fmtNumber } from "@/lib/i18n";
import type { Locale } from "@/lib/ethiopian";

export function WeeklyBars({ weeks, title, locale, highlight }: {
  weeks: { label: string; value: number; partial: boolean; alert?: boolean }[];
  title: string; locale: Locale; highlight?: string;
}) {
  const W = 640, H = 220, pad = { l: 40, r: 8, t: 12, b: 28 };
  const max = Math.max(1, ...weeks.map((w) => w.value));
  const bw = (W - pad.l - pad.r) / Math.max(1, weeks.length);
  const yv = (v: number) => pad.t + (H - pad.t - pad.b) * (1 - v / max);
  const ticks = [0, Math.round(max / 2), max];
  return (
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={title} className="chart">
      {ticks.map((t) => (
        <g key={t}>
          <line x1={pad.l} x2={W - pad.r} y1={yv(t)} y2={yv(t)} className="grid" />
          <text x={pad.l - 6} y={yv(t) + 4} textAnchor="end" className="axis">{fmtNumber(t, locale)}</text>
        </g>
      ))}
      {weeks.map((w, i) => (
        <g key={w.label + i}>
          <rect x={pad.l + i * bw + 1} y={yv(w.value)} width={Math.max(1, bw - 2)}
                height={H - pad.b - yv(w.value)}
                className={w.alert ? "bar bar-alert" : w.label === highlight ? "bar bar-current" : "bar"} />
          {w.partial && <text x={pad.l + i * bw + bw / 2} y={yv(w.value) - 3} textAnchor="middle" className="axis">≥</text>}
          <title>{`${w.label}: ${w.partial ? "≥ " : ""}${fmtNumber(w.value, locale)}`}</title>
          {(i % Math.ceil(weeks.length / 6) === 0 || i === weeks.length - 1) && (
            <text x={pad.l + i * bw + bw / 2} y={H - 8} textAnchor="middle" className="axis">{w.label}</text>
          )}
        </g>
      ))}
    </svg>
  );
}

export function HorizontalBars({ rows, locale, unit, title }: {
  rows: { label: string; value: number | null; note?: string }[]; locale: Locale; unit?: string | null; title: string;
}) {
  const W = 640, row = 26, labelW = 190, H = rows.length * row + 8;
  const max = Math.max(1, ...rows.map((r) => r.value ?? 0));
  return (
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={title} className="chart">
      {rows.map((r, i) => {
        const w = r.value === null ? 0 : ((W - labelW - 80) * r.value) / max;
        return (
          <g key={r.label} transform={`translate(0 ${i * row + 4})`}>
            <text x={labelW - 8} y={16} textAnchor="end" className="label">{r.label}</text>
            <rect x={labelW} y={4} width={w} height={16} className="bar" />
            <text x={labelW + w + 6} y={17} className="value">
              {r.value === null ? (r.note ?? "–") : `${fmtNumber(r.value, locale, 1)}${unit === "%" ? "%" : ""}`}
            </text>
          </g>
        );
      })}
    </svg>
  );
}
