function significantDecimalPlaces(value: number) {
  const exponent = Number(Number(value.toPrecision(1)).toExponential().split("e")[1]);
  return Math.max(0, -exponent);
}

export function formatMeasurement(value: number, digits = 2) {
  if (!Number.isFinite(value)) return "—";
  if (value !== 0 && Math.abs(value) < 0.01) {
    const [mantissa, exponent] = Math.abs(value).toExponential().split("e");
    const rounded = Math.sign(value) * Number(`${Math.round(Number(mantissa))}e${exponent}`);
    const places = significantDecimalPlaces(rounded);
    return places > 100 ? rounded.toExponential(0) : rounded.toFixed(places);
  }
  return value.toFixed(digits);
}

export const fmtKm2 = (v: number | null | undefined) => v == null ? "–" : formatMeasurement(v, v >= 100 ? 0 : v >= 10 ? 1 : 2);

export function chartDecimalPlaces(values: number[]) {
  const finite = [...new Set(values.filter(Number.isFinite))];
  const minimum = Math.min(100, Math.max(2, ...finite.filter(value => value !== 0 && Math.abs(value) < 0.01)
    .map(value => significantDecimalPlaces(value) + 1)));
  for (let digits = minimum; digits <= 100; digits++) {
    const labels = finite.map(value => value.toFixed(digits));
    if (new Set(labels).size === finite.length &&
        finite.every((value, index) => value === 0 || Number(labels[index]) !== 0)) return digits;
  }
  return 100;
}

export function chartNumber(value: number, digits?: number) {
  if (digits === undefined) return formatMeasurement(value);
  if (!Number.isFinite(value)) return "—";
  const formatted = value.toFixed(digits);
  return value !== 0 && digits === 100 && Math.abs(value) < 1e-99 ? String(value) : formatted;
}

/* Round tick steps: whole-number steps (1, 2, 2.5×10ⁿ⁺¹, 5 …) first, then one decimal (0.1, 0.2, 0.5),
   and finer steps only when the range is too small for those to give at least two gridlines. */
const TICK_STEPS = (() => {
  const steps: number[] = [];
  for (let e = -8; e <= 9; e++) {
    for (const f of [1, 2, 5]) steps.push(Number((f * 10 ** e).toPrecision(3)));
    if (e >= 1) steps.push(Number((2.5 * 10 ** e).toPrecision(3)));
  }
  return steps.sort((a, b) => a - b);
})();

/** Round gridline values covering [min, max]: about `target` intervals, at integers where possible,
    one decimal place if needed. The first and last tick enclose the data. */
export function niceTicks(min: number, max: number, { includeZero = false, target = 5 } = {}): number[] {
  if (!Number.isFinite(min) || !Number.isFinite(max)) return [0, 1];
  if (max < min) [min, max] = [max, min];
  if (includeZero) { min = Math.min(0, min); max = Math.max(0, max); }
  if (max === min) {
    if (max === 0) max = 1;
    else { const pad = Math.abs(max) * 0.1; min -= pad; max += pad; }
  }
  const onStep = (value: number, step: number) => Math.abs(value / step - Math.round(value / step)) < 1e-9;
  const exact = (step: number) => Number(onStep(min, step) && onStep(max, step));
  const intervals = (step: number) => Math.ceil(max / step - 1e-9) - Math.floor(min / step + 1e-9);
  const best = (steps: number[], fewest: number) => steps
    .filter(step => intervals(step) >= fewest && intervals(step) <= 8)
    .sort((a, b) => Math.abs(intervals(a) - target) - Math.abs(intervals(b) - target) || exact(b) - exact(a) || b - a)[0];
  const step = best(TICK_STEPS.filter(step => step >= 1), 3)
    ?? best(TICK_STEPS.filter(step => step >= 0.1 - 1e-12), 2)
    ?? best(TICK_STEPS, 2) ?? (max - min) / 4;
  const low = Math.floor(min / step + 1e-9) * step;
  return Array.from({ length: intervals(step) + 1 }, (_, i) => Number((low + i * step).toPrecision(12)));
}

/** Annual intensity axes stay fixed to the AOI area; gridlines are the round values inside it. */
export function intensityAxisProps(area: unknown) {
  if (typeof area !== "number" || !Number.isFinite(area) || area <= 0) return {};
  const ticks = niceTicks(0, area, { target: 6 }).filter(tick => tick <= area * (1 + 1e-9));
  return {
    domain: [0, area] as [number, number],
    ticks,
    interval: 0 as const,
    tickFormatter: axisTickNumber,
  };
}

/** Recharts y-axis props with round gridlines enclosing the data (from 0 unless includeZero is false). */
export function niceAxisProps(values: Array<number | null | undefined>, { includeZero = true } = {}) {
  const finite = values.filter((v): v is number => v != null && Number.isFinite(v));
  const ticks = finite.length ? niceTicks(Math.min(...finite), Math.max(...finite), { includeZero }) : [0, 1];
  return {
    domain: [ticks[0], ticks[ticks.length - 1]] as [number, number],
    ticks,
    interval: 0 as const,
    allowDataOverflow: true,
    tickFormatter: axisTickNumber,
  };
}

/** Y-axis tick label: whole numbers without decimals, otherwise at most 2 decimals (trailing zeros dropped).
    Non-zero values below 0.01 would all read "0", so those keep 2 significant figures instead. */
export function axisTickNumber(value: number): string {
  if (!Number.isFinite(value)) return "";
  if (value !== 0 && Math.abs(value) < 0.01) {
    const decimals = Math.min(20, 1 - Math.floor(Math.log10(Math.abs(value))));
    return value.toFixed(decimals).replace(/\.?0+$/, "");
  }
  return reportNumber(Number(value.toFixed(2)), 2);
}

export function chartTickNumber(value: number, digits?: number) {
  return Number.isFinite(value) && value !== 0 && Math.abs(value) < 0.01 ? String(value) : chartNumber(value, digits);
}

/** Narrow no-break space placed between a value and its unit. */
export const UNIT_SPACE = "\u202f";

/**
 * Single report formatting helper (PDR P12): fixed precision, grouped
 * thousands, and no "-0" artefacts from rounded negative values.
 */
export function reportNumber(value: number, digits = 2): string {
  if (!Number.isFinite(value)) return "—";
  const formatted = new Intl.NumberFormat("en", { maximumFractionDigits: digits }).format(value);
  return formatted.replace(/^-(?=0(\.0+)?$)/, "");
}

/** Formats a value with its unit, keeping the unit on the same line. */
const axisLabelStyle = { fontSize: 11, fill: "#506057" };
export const chartXAxisLabel = (value: string) => ({ value, position: "insideBottom" as const, style: axisLabelStyle });
export const chartYAxisLabel = (value: string) => ({ value, angle: -90, position: "insideLeft" as const,
  offset: 12, textAnchor: "middle" as const, style: axisLabelStyle });

export interface Chip { tone: "ok" | "warn" | "err" | "busy"; text: string; detail?: string }
/** One honest status line for the header, derived only from the backend's store status. */
export function storeChip(s: any): Chip {
  if (!s) return { tone: "warn", text: "Connecting…" };
  if (s.active_run) {
    const what = s.active_run.kind === "export" ? "Preparing export"
      : s.active_run.kind === "runoff" ? "Processing terrain data"
        : s.active_run.kind === "batch" ? "Processing analysis"
          : s.active_run.product === "terrain" ? "Processing terrain data"
          : s.active_run.product === "water" ? "Processing surface water data"
            : s.active_run.product === "area_profile" ? "Processing Site Profile" : "Processing vegetation data";
    return { tone: "busy", text: what };
  }
  if (!s.ready) return { tone: "err", text: "Vegetation store unavailable", detail: s.problem };
  const failed = (s.failed_months?.length ?? 0) > 0;
  const cells = s.cached_cells ?? 0, products = s.cached_cell_months ?? 0;
  return {
    tone: failed ? "warn" : "ok",
    text: cells ? `${cells.toLocaleString()} cached cells` : "Ready · data loads on demand",
    detail: `${products.toLocaleString()} cell-month products${s.latest_month ? ` · latest ${s.latest_month}` : ""}${failed ? ` · ${s.failed_months.length} failed` : ""}`,
  };
}
