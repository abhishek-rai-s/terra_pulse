/* Water-cycle indicators and crop seasons by calendar month: data processing and lane geometry.
   Every series is smoothed with a 3-month rolling mean (wrapping Dec↔Jan) and scaled 0–1 over its own range,
   so the timing of indicators with different units can be read on one axis. */

export type MonthSeries = Array<number | null>;

/** Report colours shared by the water-cycle calendar table and chart (RGB). */
export const WATER_CYCLE_COLORS = {
  rain: [31, 97, 140],
  soil: [138, 90, 43],
  green: [63, 133, 58],
  water: [8, 132, 178],
  well: [107, 79, 160],
} as const satisfies Record<string, readonly [number, number, number]>;

export const rgb = (c: readonly [number, number, number]) => `rgb(${c.join(",")})`;

const finite = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/** Each month = mean of itself and its two neighbours (Jan uses Dec, Dec uses Jan); needs ≥2 of the 3 months. */
export function rollingThreeMonth(values: MonthSeries): MonthSeries {
  const n = values.length;
  return values.map((_, i) => {
    const window = [values[(i + n - 1) % n], values[i], values[(i + 1) % n]].filter(finite);
    return window.length >= 2 ? window.reduce((a, b) => a + b, 0) / window.length : null;
  });
}

/** (value − min) ÷ (max − min) over the series' own months; null when the series is flat or nearly empty. */
export function scaleToUnit(values: MonthSeries): MonthSeries | null {
  const present = values.filter(finite);
  if (present.length < 2) return null;
  const lo = Math.min(...present), hi = Math.max(...present);
  if (hi === lo) return null;
  return values.map(v => finite(v) ? (v - lo) / (hi - lo) : null);
}

/** Month with the highest value (first one on a tie). */
export function peakMonth(values: MonthSeries): number | null {
  let best: number | null = null;
  values.forEach((v, i) => { if (finite(v) && (best == null || v > values[best]!)) best = i; });
  return best;
}

/** Contiguous runs of months that have a value; gaps are never filled. */
export function contiguousRuns(values: MonthSeries): number[][] {
  const runs: number[][] = [];
  let current: number[] = [];
  values.forEach((v, i) => {
    if (finite(v)) current.push(i);
    else if (current.length) { runs.push(current); current = []; }
  });
  if (current.length) runs.push(current);
  return runs;
}

/** Monotone cubic (Fritsch–Carlson, as d3 curveMonotoneX) "C" commands through the points, after an implied M at the first. */
function monotoneCurves(points: Array<[number, number]>): string {
  const n = points.length;
  if (n < 2) return "";
  const h = points.slice(1).map((p, i) => p[0] - points[i][0]);
  const s = points.slice(1).map((p, i) => (p[1] - points[i][1]) / h[i]);
  const m = points.map((_, i) => {
    if (i === 0) return s[0];
    if (i === n - 1) return s[n - 2];
    const s0 = s[i - 1], s1 = s[i];
    if (s0 * s1 <= 0) return 0;
    const p = (s0 * h[i] + s1 * h[i - 1]) / (h[i - 1] + h[i]);
    return (Math.sign(s0) + Math.sign(s1)) * Math.min(Math.abs(s0), Math.abs(s1), 0.5 * Math.abs(p));
  });
  const r = (v: number) => Math.round(v * 100) / 100;
  return points.slice(1).map(([x1, y1], i) => {
    const [x0, y0] = points[i], dx = h[i] / 3;
    return `C${r(x0 + dx)},${r(y0 + m[i] * dx)} ${r(x1 - dx)},${r(y1 - m[i + 1] * dx)} ${r(x1)},${r(y1)}`;
  }).join("");
}

export function smoothPath(points: Array<[number, number]>): string {
  if (!points.length) return "";
  return `M${points[0][0]},${points[0][1]}${monotoneCurves(points)}`;
}

/** Closed smooth area between an upper and a lower edge sampled at the same x positions. */
export function smoothBand(upper: Array<[number, number]>, lower: Array<[number, number]>): string {
  if (upper.length < 2) return "";
  const back = [...lower].reverse();
  return `${smoothPath(upper)}L${back[0][0]},${back[0][1]}${monotoneCurves(back)}Z`;
}

/* ---------------- crop seasons ---------------- */

export type CropStage = "sow" | "grow" | "harvest";
export const STAGE_LABEL: Record<CropStage, string> = { sow: "Sow", grow: "Mid-season", harvest: "Harvest" };
/** Stroke dash per stage for a 3 px line: sowing dashed, mid-season solid, harvest dotted. */
export const STAGE_DASH: Record<CropStage, { dash?: string; cap: "butt" | "round" }> = {
  sow: { dash: "7 4", cap: "butt" },
  grow: { cap: "butt" },
  harvest: { dash: "0.5 5", cap: "round" },
};

export type CropSeason = {
  key: string; label: string; color: string;
  /** Month indices (0 = Jan), inclusive; a stage may run past December. */
  stages: Array<{ stage: CropStage; from: number; to: number }>;
  /** Wider season window drawn as a faint line behind the stages. */
  window?: [number, number];
};

/** General national timelines adapted from FEWS NET (2026), India Data Book. */
export const CROP_SEASONS: CropSeason[] = [
  { key: "kharif", label: "Kharif", color: "#1F6F6B", window: [5, 10],
    stages: [{ stage: "sow", from: 6, to: 7 }, { stage: "harvest", from: 8, to: 9 }] },
  { key: "rabi", label: "Rabi", color: "#8E3B5A",
    stages: [{ stage: "sow", from: 9, to: 11 }, { stage: "grow", from: 0, to: 2 }, { stage: "harvest", from: 3, to: 5 }] },
  { key: "zaid", label: "Zaid", color: "#B7861F",
    stages: [{ stage: "sow", from: 2, to: 3 }, { stage: "harvest", from: 4, to: 5 }] },
];

/** Month positions run 0–11 at column centres; the plot edges are at −0.5 and 11.5 (the Dec→Jan wrap). */
export const YEAR_EDGE = 11.5;

type LanePiece = { stage: CropStage; from: number; to: number };
export type LaneGeometry = {
  pieces: LanePiece[];
  labels: Array<{ stage: CropStage; at: number }>;
  start: number; end: number; wraps: boolean;
};

/** Stage pieces in month units; style switches halfway between the last month of one stage and the first of the next. */
export function laneGeometry(season: CropSeason): LaneGeometry {
  // unwrap so months increase along the season (Oct → Jun becomes 9 → 17)
  const unwrapped: Array<{ stage: CropStage; from: number; to: number }> = [];
  let previous = -Infinity;
  for (const s of season.stages) {
    let from = s.from;
    while (from < previous) from += 12;
    let to = s.to;
    while (to < from) to += 12;
    unwrapped.push({ stage: s.stage, from, to });
    previous = to;
  }
  const spans = unwrapped.map((s, i) => ({
    stage: s.stage,
    from: i === 0 ? s.from : (unwrapped[i - 1].to + s.from) / 2,
    to: i === unwrapped.length - 1 ? s.to : (s.to + unwrapped[i + 1].from) / 2,
  }));
  const pieces: LanePiece[] = [];
  const labels: LaneGeometry["labels"] = [];
  for (const span of spans) {
    const parts: LanePiece[] = [];
    let { from, to } = span;
    while (from >= YEAR_EDGE) { from -= 12; to -= 12; }
    if (to > YEAR_EDGE) {
      parts.push({ stage: span.stage, from, to: YEAR_EDGE });
      parts.push({ stage: span.stage, from: YEAR_EDGE - 12, to: to - 12 });
    } else parts.push({ stage: span.stage, from, to });
    pieces.push(...parts);
    const longest = parts.reduce((a, b) => (b.to - b.from > a.to - a.from ? b : a));
    labels.push({ stage: span.stage, at: (longest.from + longest.to) / 2 });
  }
  const start = unwrapped[0].from % 12;
  const end = unwrapped[unwrapped.length - 1].to % 12;
  return { pieces, labels, start, end, wraps: unwrapped[unwrapped.length - 1].to > YEAR_EDGE };
}

/** Mean of a 0–1 series over the given months (available months only). */
export function meanOver(values: MonthSeries | null | undefined, months: number[]): number | null {
  if (!values) return null;
  const present = months.map(m => values[((m % 12) + 12) % 12]).filter(finite);
  return present.length ? present.reduce((a, b) => a + b, 0) / present.length : null;
}

/** Months of a stage, inclusive and wrapping past December. */
export function stageMonths(from: number, to: number): number[] {
  const out: number[] = [];
  for (let m = from; ; m = (m + 1) % 12) { out.push(m); if (m === to) break; }
  return out;
}

export type PeakLabel = { month: number; text: string; anchor: "start" | "middle" | "end"; row: number };

/** Peak labels at the top of the plot; colliding neighbours become right-, centre- and left-aligned. */
export function layoutPeakLabels(peaks: Array<{ month: number; text: string }>, x: (month: number) => number,
  bounds: [number, number], charWidth = 6.4, gap = 8): PeakLabel[] {
  const sorted = [...peaks].sort((a, b) => a.month - b.month);
  const width = (t: string) => t.length * charWidth;
  const extent = (l: PeakLabel): [number, number] => {
    const w = width(l.text), cx = x(l.month);
    return l.anchor === "end" ? [cx - w, cx] : l.anchor === "start" ? [cx, cx + w] : [cx - w / 2, cx + w / 2];
  };
  const place = (cluster: typeof sorted) => cluster.map((peak, i): PeakLabel => {
    let anchor: PeakLabel["anchor"] = cluster.length === 1 ? "middle" : i === 0 ? "end" : i === cluster.length - 1 ? "start" : "middle";
    const w = width(peak.text), cx = x(peak.month);
    if (anchor === "middle" && cx + w / 2 > bounds[1]) anchor = "end";
    if (anchor === "middle" && cx - w / 2 < bounds[0]) anchor = "start";
    return { month: peak.month, text: peak.text, anchor, row: 0 };
  });

  // start from labels that collide when centred, then merge groups until re-aligned groups no longer touch
  let clusters: Array<typeof sorted> = [];
  for (const peak of sorted) {
    const last = clusters[clusters.length - 1];
    const prev = last?.[last.length - 1];
    if (prev && x(peak.month) - x(prev.month) < (width(prev.text) + width(peak.text)) / 2 + gap) last.push(peak);
    else clusters.push([peak]);
  }
  for (let merged = true; merged;) {
    merged = false;
    for (let c = 0; c < clusters.length - 1; c++) {
      const a = place(clusters[c]), b = place(clusters[c + 1]);
      if (extent(a[a.length - 1])[1] + gap > extent(b[0])[0]) {
        clusters = [...clusters.slice(0, c), [...clusters[c], ...clusters[c + 1]], ...clusters.slice(c + 2)];
        merged = true;
        break;
      }
    }
  }

  // anything still overlapping (a crowded group) moves up to a second row
  const labels = clusters.flatMap(place);
  const lastRight = [-Infinity, -Infinity];
  for (const label of labels) {
    const [left, right] = extent(label);
    label.row = left >= lastRight[0] + gap ? 0 : 1;
    lastRight[label.row] = Math.max(lastRight[label.row], right);
  }
  return labels;
}
