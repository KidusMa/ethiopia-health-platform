// Woreda map as plain SVG: no map library, no tile server, a few kilobytes on the wire.
//
// With woreda boundaries (data/woredas.geojson) it draws the areas, fitted to their extent.
// Without them it falls back to a labelled point map zoomed to the woredas that have
// locations: no hand-drawn country outline, because an approximate border is wrong and can
// be politically sensitive. Use official boundaries (OCHA COD-AB) for the real map.
import type { Area, Centroid } from "@/lib/geo";
import { areaKey } from "@/lib/geo";

export const LEVEL_COLOR = { alert: "#c0392b", watch: "#e6a23c", none: "#b0bec5" } as const;
type Level = keyof typeof LEVEL_COLOR;

const W = 640;

function frame(lons: number[], lats: number[], minSpan: number) {
  let [west, east, south, north] = [Math.min(...lons), Math.max(...lons), Math.min(...lats), Math.max(...lats)];
  const padLon = Math.max((east - west) * 0.12, (minSpan - (east - west)) / 2, 0.15);
  const padLat = Math.max((north - south) * 0.12, (minSpan * 0.75 - (north - south)) / 2, 0.15);
  [west, east, south, north] = [west - padLon, east + padLon, south - padLat, north + padLat];
  const kx = Math.cos(((north + south) / 2) * (Math.PI / 180)); // keep shapes undistorted
  const H = Math.round((W * (north - south)) / ((east - west) * kx));
  return {
    H,
    x: (lon: number) => ((lon - west) / (east - west)) * W,
    y: (lat: number) => ((north - lat) / (north - south)) * H,
  };
}

export function EthiopiaMap({ points, polygons, levels, labels, title }: {
  points: Centroid[]; polygons: Area[]; levels: Map<string, Level>;
  labels: (key: string, level: Level) => string; title: string;
}) {
  const level = (k: string): Level => levels.get(k) ?? "none";
  if (polygons.length > 0) {
    const all = polygons.flatMap((a) => a.rings.flat());
    const { H, x, y } = frame(all.map((p) => p[0]), all.map((p) => p[1]), 1);
    return (
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={title} className="map">
        {polygons.map((a) => {
          const k = areaKey(a);
          const d = a.rings.map((r) => "M" + r.map(([lo, la]) => `${x(lo).toFixed(1)},${y(la).toFixed(1)}`).join("L") + "Z").join("");
          return (
            <path key={k} d={d} fill={LEVEL_COLOR[level(k)]} stroke="#fff" strokeWidth={0.4}>
              <title>{labels(k, level(k))}</title>
            </path>
          );
        })}
      </svg>
    );
  }
  if (points.length === 0) return null;
  const { H, x, y } = frame(points.map((p) => p.lon), points.map((p) => p.lat), 4);
  const order: Level[] = ["none", "watch", "alert"]; // draw alerts on top
  const sorted = [...points].sort((a, b) => order.indexOf(level(areaKey(a))) - order.indexOf(level(areaKey(b))));
  // Label points from the most important down; skip a label that would overlap one already
  // placed (hover still shows every point's name).
  const placed: [number, number][] = [];
  const labelled = new Set<string>();
  for (const c of [...sorted].reverse()) {
    const px = x(c.lon), py = y(c.lat);
    if (placed.every(([qx, qy]) => Math.abs(qx - px) > 90 || Math.abs(qy - py) > 16)) {
      placed.push([px, py]);
      labelled.add(areaKey(c));
    }
  }
  return (
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={title} className="map">
      <rect x={0} y={0} width={W} height={H} className="map-bg" rx={6} />
      {sorted.map((c) => {
        const k = areaKey(c);
        const lv = level(k);
        const cx = x(c.lon), cy = y(c.lat);
        const right = cx < W - 120;
        return (
          <g key={k}>
            <circle cx={cx} cy={cy} r={lv === "none" ? 5 : 9} fill={LEVEL_COLOR[lv]} stroke="#fff" strokeWidth={2}>
              <title>{labels(k, lv)}</title>
            </circle>
            {labelled.has(k) && (
              <text x={right ? cx + 12 : cx - 12} y={cy + 4} textAnchor={right ? "start" : "end"}
                    className={lv === "none" ? "map-label" : "map-label strong"}>{c.woreda}</text>
            )}
          </g>
        );
      })}
    </svg>
  );
}
