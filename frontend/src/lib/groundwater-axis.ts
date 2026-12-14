import { niceTicks } from "./format";

export const dataExtent = (values: (number | null | undefined)[]) => {
  const valid = values.filter((value): value is number => value != null && Number.isFinite(value));
  if (!valid.length) return [0, 1] as [number, number];
  const min = Math.min(...valid), max = Math.max(...valid);
  const pad = min === max ? Math.max(Math.abs(min) * 0.02, 0.1) : Math.max((max - min) * 0.1, 0.01);
  return [min < 0 ? min - pad : Math.max(0, min - pad), Math.max(0.1, max + pad)] as [number, number];
};

/** "YYYY-MM" → months since year 0, so the x-axis spaces observations by real elapsed time. */
export const monthIndex = (month: string) => Number(month.slice(0, 4)) * 12 + Number(month.slice(5, 7)) - 1;
export const monthLabel = (index: number) => `${Math.floor(index / 12)}-${String((index % 12) + 1).padStart(2, "0")}`;

/** Numeric time axis over observed months only: ticks on calendar-aligned steps (1, 2, 3, 6, 12, 24… months). */
export function monthTimeAxis(months: string[], maxTicks = 8) {
  const indices = months.map(monthIndex).filter(Number.isFinite);
  if (!indices.length) return { domain: [0, 1] as [number, number], ticks: [] as number[] };
  const min = Math.min(...indices), max = Math.max(...indices);
  const steps = [1, 2, 3, 6, 12, 24, 36, 60, 120];
  const step = steps.find(s => Math.floor(max / s) - Math.ceil(min / s) + 1 <= maxTicks) ?? steps[steps.length - 1];
  const ticks: number[] = [];
  for (let t = Math.ceil(min / step) * step; t <= max; t += step) ticks.push(t);
  return { domain: [min, max] as [number, number], ticks: ticks.length ? ticks : [min] };
}

/**
 * Break each series where consecutive readings are more than `maxGap` months apart, without
 * adding rows: every connected run gets its own data key (`${key}#${n}`), so a line never spans a longer gap.
 * Rows must carry the month index in `t` and be sorted by it.
 */
export function splitSeriesAtGaps<T extends Record<string, any>>(rows: T[], keys: string[], maxGap: number) {
  const out: Record<string, any>[] = rows.map(row => Object.fromEntries(Object.entries(row).filter(([key]) => !keys.includes(key))));
  const segments: { key: string; base: string; points: number }[] = [];
  for (const base of keys) {
    let prevT: number | null = null;
    let current: { key: string; base: string; points: number } | null = null;
    rows.forEach((row, index) => {
      const value = row[base];
      if (typeof value !== "number" || !Number.isFinite(value)) return;
      if (!current || prevT == null || row.t - prevT > maxGap) {
        current = { key: `${base}#${segments.filter(s => s.base === base).length}`, base, points: 0 };
        segments.push(current);
      }
      out[index][current.key] = value;
      current.points += 1;
      prevT = row.t;
    });
  }
  return { rows: out, segments };
}

export function groundwaterAxis(values: (number | null | undefined)[]) {
  const valid = values.filter((value): value is number => value != null && Number.isFinite(value));
  const [paddedLow, paddedHigh] = dataExtent(valid);
  const broken = valid.length > 0 && paddedLow > paddedHigh * 0.25;
  // gridlines at round elevations (integers, or one decimal for very flat records)
  const levels = niceTicks(broken ? paddedLow : Math.min(0, paddedLow), paddedHigh);
  const low = levels[0], high = levels[levels.length - 1];
  const encode = (value: number) => !broken ? value : value < low ? value / low * 0.2 : 0.2 + 0.8 * (value - low) / (high - low);
  const decode = (value: number) => !broken ? value : value < 0.2 ? value * low / 0.2 : low + (value - 0.2) * (high - low) / 0.8;
  return { broken, encode, decode, domain: [broken ? 0 : low, broken ? 1 : high] as [number, number],
    ticks: broken ? [0, 0.1, ...levels.map(encode)] : levels };
}
