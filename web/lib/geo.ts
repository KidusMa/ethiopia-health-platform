// Woreda locations for the map: centre points (always) and boundaries (optional).
import "server-only";
import { readFileSync, existsSync } from "node:fs";
import path from "node:path";

export type Centroid = { region: string; zone: string; woreda: string; lat: number; lon: number };
export type Area = Centroid & { rings: number[][][] }; // [ring][point][lon, lat]

// Same region aliases as the platform (ethhealth/common/regions.py), for the names used in
// reference files. Codes are what the API returns.
const REGION_ALIASES: Record<string, string> = {
  "addis ababa": "addis_ababa", "addis abeba": "addis_ababa", afar: "afar", amhara: "amhara",
  "benishangul gumuz": "benishangul_gumuz", "central ethiopia": "central_ethiopia",
  "dire dawa": "dire_dawa", gambela: "gambela", gambella: "gambela", harari: "harari",
  oromia: "oromia", oromiya: "oromia", sidama: "sidama", somali: "somali",
  "south ethiopia": "south_ethiopia", "south west ethiopia": "south_west_ethiopia",
  "south west ethiopia peoples": "south_west_ethiopia", tigray: "tigray",
};

export function regionCode(name: string): string {
  const key = name.toLowerCase().replace(/['’]/g, "").replace(/[^\p{L}\p{N}]+/gu, " ")
    .replace(/\b(regional state|region|city administration)\b/g, "").trim();
  return REGION_ALIASES[key] ?? key.replace(/ /g, "_");
}

export const areaKey = (r: { region: string; zone: string | null; woreda: string }) =>
  `${r.region}|${r.zone ?? ""}|${r.woreda}`;

const DATA_DIR = process.env.WEB_DATA_DIR ?? path.join(process.cwd(), "data");

let centroidCache: Centroid[] | null = null;
export function centroids(): Centroid[] {
  if (centroidCache) return centroidCache;
  const file = path.join(DATA_DIR, "woreda_centroids.csv");
  if (!existsSync(file)) return (centroidCache = []);
  const [header, ...lines] = readFileSync(file, "utf8").trim().split(/\r?\n/);
  const cols = header.split(",");
  centroidCache = lines.map((line) => {
    // simple CSV: quoted fields may contain commas
    const cells = line.match(/("([^"]|"")*"|[^,]*)(,|$)/g)!.map((c) => c.replace(/,$/, "").replace(/^"|"$/g, ""));
    const row = Object.fromEntries(cols.map((c, i) => [c, cells[i] ?? ""]));
    return { region: regionCode(row.region), zone: row.zone, woreda: row.woreda,
             lat: Number(row.latitude), lon: Number(row.longitude) };
  }).filter((c) => Number.isFinite(c.lat) && Number.isFinite(c.lon));
  return centroidCache;
}

/** Optional woreda polygons: data/woredas.geojson with properties region, zone, woreda. */
let areaCache: Area[] | null = null;
export function areas(): Area[] {
  if (areaCache) return areaCache;
  const file = path.join(DATA_DIR, "woredas.geojson");
  if (!existsSync(file)) return (areaCache = []);
  const fc = JSON.parse(readFileSync(file, "utf8")) as {
    features: { properties: Record<string, string>; geometry: { type: string; coordinates: any } }[];
  };
  const props = { region: process.env.WEB_GEO_REGION ?? "region", zone: process.env.WEB_GEO_ZONE ?? "zone",
                  woreda: process.env.WEB_GEO_WOREDA ?? "woreda" };
  areaCache = fc.features.map((f) => {
    const polys = f.geometry.type === "Polygon" ? [f.geometry.coordinates] : f.geometry.coordinates;
    const rings: number[][][] = polys.flat();
    const pts = rings[0] ?? [[0, 0]];
    const lon = pts.reduce((s, p) => s + p[0], 0) / pts.length;
    const lat = pts.reduce((s, p) => s + p[1], 0) / pts.length;
    return { region: regionCode(f.properties[props.region] ?? ""), zone: f.properties[props.zone] ?? "",
             woreda: f.properties[props.woreda] ?? "", lat, lon, rings };
  });
  return areaCache;
}
