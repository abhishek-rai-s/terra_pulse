import type { RunoffNetwork } from "../components/MapView";
import { chartDecimalPlaces, chartNumber, formatMeasurement } from "./format";

export const RUNOFF_LOW_COLOR = "#62b9d1";
export const RUNOFF_HIGH_COLOR = "#084081";
const RUNOFF_REFERENCE_ZOOM = 9;

export function runoffAreaRange(network: RunoffNetwork) {
  let min = Infinity;
  let max = -Infinity;
  for (const feature of network.features) {
    const area = feature.properties.contributing_area_km2;
    if (typeof area === "number" && Number.isFinite(area) && area > 0) {
      min = Math.min(min, area);
      max = Math.max(max, area);
    }
  }
  return Number.isFinite(min) ? { min, max } : null;
}

export function runoffRangeLabels(range: { min: number; max: number }) {
  const limits = [range.min, range.max];
  let labels = limits.map(value => value !== 0 && Math.abs(value) < 0.01
    ? formatMeasurement(value) : String(Number(value.toPrecision(4))));
  if (range.min !== range.max && labels[0] === labels[1])
    labels = limits.map(value => chartNumber(value, chartDecimalPlaces(limits)));
  return labels;
}

export function runoffAreaColor(area: unknown, range: { min: number; max: number } | null) {
  if (!range || typeof area !== "number" || !Number.isFinite(area) || area <= 0) return "#969e9b";
  const fraction = range.min === range.max ? 1
    : Math.max(0, Math.min(1, (Math.log(area) - Math.log(range.min)) / (Math.log(range.max) - Math.log(range.min))));
  const channels = [1, 3, 5].map(index => {
    const low = parseInt(RUNOFF_LOW_COLOR.slice(index, index + 2), 16);
    const high = parseInt(RUNOFF_HIGH_COLOR.slice(index, index + 2), 16);
    return Math.round(low + (high - low) * fraction).toString(16).padStart(2, "0");
  });
  return `#${channels.join("")}`;
}

export function runoffAreaWidth(area: unknown, threshold: number, zoom = RUNOFF_REFERENCE_ZOOM) {
  const baseWidth = Number(area) >= threshold * 4 ? 2 : 1;
  return baseWidth * 2 ** ((zoom - RUNOFF_REFERENCE_ZOOM) / 8);
}

