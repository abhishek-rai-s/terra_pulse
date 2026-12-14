import { DATASETS } from "../lib/references";
import { useId, useState } from "react";
import {
  Bar, BarChart, CartesianGrid, Cell, Rectangle, ReferenceDot, ReferenceLine, ResponsiveContainer,
  XAxis, YAxis, useXAxisScale,
} from "recharts";
import Tooltip from "./ChartTooltip";
import type { BarShapeProps } from "recharts";
import { post } from "../api";
import { chartDecimalPlaces, niceAxisProps, chartNumber, chartTickNumber, chartXAxisLabel, chartYAxisLabel, fmtKm2, formatMeasurement } from "../lib/format";
import { RUNOFF_HIGH_COLOR, RUNOFF_LOW_COLOR, runoffAreaColor } from "../lib/runoff";
import ExpandableChart from "./ExpandableChart";
import type { RunoffNetwork } from "./MapView";
import { TWI_THRESHOLD_COLORS } from "../lib/report-palette";

const percentDegrees = (value: number) => Math.atan(value / 100) * 180 / Math.PI;
const SLOPE_CLASS_BOUNDS: Record<string, [number, number | null]> = {
  "0-2°": [0, 2], "2-5°": [2, 5], "5-10°": [5, 10], "10-20°": [10, 20], ">20°": [20, null],
  "0-1%": [0, percentDegrees(1)], "1-3%": [percentDegrees(1), percentDegrees(3)],
  "3-8%": [percentDegrees(3), percentDegrees(8)], "8-15%": [percentDegrees(8), percentDegrees(15)],
  "15-30%": [percentDegrees(15), percentDegrees(30)], ">30%": [percentDegrees(30), null],
};
const SLOPE_CLASS_NAMES: Record<string, string> = {
  "0-1%": "Nearly level", "1-3%": "Very gently sloping", "3-8%": "Gently sloping",
  "8-15%": "Moderately sloping", "15-30%": "Moderately steep", ">30%": "Steeply sloping",
};

export interface SlopeLegend {
  type: "ramp";
  min: number;
  max: number;
  stops: [number, string][];
}
export interface ElevationLegend {
  histogram_colors: (string | null)[];
}
export interface WetnessLegend {
  type: "classes";
  items: Array<{ label: string; color: string | null }>;
}

type ColorStop = { offset: number; color: string };
const WETNESS_CLASSES = ["Low", "Moderate", "High", "Very high"];

function wetnessClassIndex(value: number, thresholds: number[]) {
  return value < thresholds[0] ? 0 : value < thresholds[1] ? 1 : value <= thresholds[2] ? 2 : 3;
}

export function wetnessBinStops(
  bin: { start?: number; end?: number; area_km2?: number }, thresholds: number[], colors: (string | null)[],
  uniformValue?: number,
): ColorStop[] | null {
  const { start, end } = bin;
  if (typeof start !== "number" || !Number.isFinite(start) || typeof end !== "number" || !Number.isFinite(end) ||
      end <= start || thresholds.length !== 3 || !thresholds.every(Number.isFinite) ||
      thresholds[0] > thresholds[1] || thresholds[1] > thresholds[2]) return null;
  if (typeof uniformValue === "number" && Number.isFinite(uniformValue) && (bin.area_km2 ?? 0) > 0) {
    const color = colors[wetnessClassIndex(uniformValue, thresholds)] ?? "#b8b8b8";
    return [{ offset: 0, color }, { offset: 1, color }];
  }
  const edges = [start, ...new Set(thresholds.filter(value => value > start && value < end)), end];
  return edges.slice(0, -1).flatMap((left, index) => {
    const right = edges[index + 1];
    const value = (left + right) / 2;
    const classIndex = wetnessClassIndex(value, thresholds);
    const color = colors[classIndex] ?? "#b8b8b8";
    return [{ offset: (left - start) / (end - start), color }, { offset: (right - start) / (end - start), color }];
  });
}

export function slopeColor(className: string, maximum: number | undefined, legend: SlopeLegend | null | undefined) {
  const bounds = SLOPE_CLASS_BOUNDS[className];
  const upper = bounds?.[1] ?? maximum;
  const midpoint = bounds && typeof upper === "number" && Number.isFinite(upper) && upper >= bounds[0]
    ? (bounds[0] + upper) / 2 : undefined;
  if (midpoint == null || !legend || legend.type !== "ramp" ||
      !Number.isFinite(legend.min) || !Number.isFinite(legend.max) || legend.max < legend.min ||
      !Array.isArray(legend.stops) || legend.stops.length < 2 ||
      !legend.stops.every(([position, color], index) =>
        Number.isFinite(position) && /^#[\da-f]{6}$/i.test(color) &&
        (index === 0 || position > legend.stops[index - 1][0]))) return null;

  const value = legend.max === legend.min ? 0 : Math.max(0, Math.min(1, (midpoint - legend.min) / (legend.max - legend.min)));
  const upperIndex = legend.stops.findIndex(([position]) => position >= value);
  if (upperIndex <= 0) return upperIndex === 0 ? legend.stops[0][1] : legend.stops[legend.stops.length - 1][1];
  const [start, startColor] = legend.stops[upperIndex - 1];
  const [end, endColor] = legend.stops[upperIndex];
  const fraction = (value - start) / (end - start);
  const channels = [1, 3, 5].map(index => {
    const first = parseInt(startColor.slice(index, index + 2), 16);
    const second = parseInt(endColor.slice(index, index + 2), 16);
    return Math.floor(first + (second - first) * fraction).toString(16).padStart(2, "0");
  });
  return `#${channels.join("")}`;
}

function metric(value: number | null | undefined, digits = 2) {
  return value == null ? "—" : formatMeasurement(value, digits);
}

function displayNumber(value: unknown) {
  return typeof value === "number" && Number.isFinite(value)
    ? chartNumber(value) : "—";
}

function runoffPrecision(values: number[]) {
  const distinct = [...new Set(values)];
  for (let digits = 3; digits <= 12; digits++) {
    if (new Set(distinct.map(value => value.toPrecision(digits))).size === distinct.length) return digits;
  }
  return 12;
}

function runoffNumber(value: number, precision: number) {
  return Number(value.toPrecision(precision)).toLocaleString("en-US", {
    useGrouping: false, minimumFractionDigits: 2, maximumFractionDigits: 20,
  });
}

function runoffLabels(values: number[]) {
  const precision = runoffPrecision(values);
  const labels = values.map(value => value !== 0 && Math.abs(value) < 0.01
    ? formatMeasurement(value) : runoffNumber(value, precision));
  if (new Set(labels).size === new Set(values).size) return labels;
  const digits = chartDecimalPlaces(values);
  return values.map(value => chartNumber(value, digits));
}

function areaPercentage(area: unknown, total: number | null) {
  if (typeof area !== "number" || !Number.isFinite(area) || area < 0 || total == null || total <= 0 ||
      area > total * (1 + 1e-9)) return null;
  return Math.min(area / total * 100, 100);
}

function percentageLabel(value: number | null) {
  return value == null ? "—" : `${metric(value, 1)}%`;
}

function chartPercentageLabel(value: number | null) {
  return value == null ? "—" : `${chartNumber(value)}%`;
}

function noDataPercentage(validArea: unknown, total: number | null) {
  const validPercentage = areaPercentage(validArea, total);
  return validPercentage == null ? null : 100 - validPercentage;
}

export function statisticMarkers(statistics: { min?: number; mean?: number; median?: number; max?: number } | null | undefined) {
  return [
    { value: statistics?.min, label: "Min", color: "#355c3a" },
    { value: statistics?.mean, label: "Mean", color: "#fd8d3c" },
    { value: statistics?.median, label: "Median", color: "#2171b5" },
    { value: statistics?.max, label: "Max", color: "#8c6747" },
  ].filter((marker): marker is { value: number; label: string; color: string } =>
    typeof marker.value === "number" && Number.isFinite(marker.value));
}

function slopePosition(value: number, classes: Array<{ class: string }>, maximum: number | undefined) {
  for (let index = 0; index < classes.length; index++) {
    const bounds = SLOPE_CLASS_BOUNDS[classes[index].class];
    if (!bounds) continue;
    const [start, end] = bounds;
    const upper = end ?? maximum;
    if (upper != null && Number.isFinite(upper) && value >= start && value <= upper) {
      return index + (upper === start ? 0 : (value - start) / (upper - start));
    }
  }
  return null;
}

function Stat({ label, value, detail }: { label: string; value: string; detail: string }) {
  return <div className="kpi"><b>{value}</b><span>{label}{detail ? ` · ${detail}` : ""}</span></div>;
}

function HistogramAxisNote({ unit }: { unit: string }) {
  return <div className="terrain-chart-axis-note">Value ({unit}) · bar height is area within the AOI (km²)</div>;
}

export function Histogram({
  data,
  unit,
  color,
  barColors,
  barStops,
  outline,
  showAxisNote = true,
  markers = [],
}: {
  data?: any[] | null;
  unit: string;
  color: string;
  barColors?: (string | null)[];
  barStops?: (ColorStop[] | null)[];
  outline?: string;
  showAxisNote?: boolean;
  markers?: Array<{ value: number; label: string; color: string }>;
}) {
  const gradientId = `terrain-wetness-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  if (!Array.isArray(data)) {
    return <p className="terrain-chart-empty">Histogram data is missing from this saved result. Run analysis again to generate it.</p>;
  }
  if (!data.length) return <p className="terrain-chart-empty">No valid AOI pixels for this histogram.</p>;
  const domainMin = Number(data[0].start);
  const domainMax = Number(data[data.length - 1].end);
  const maxArea = Math.max(...data.map(bin => Number(bin.area_km2)));

  return <div className="terrain-chart">
    <div className="terrain-chart-annotations">
      {markers.map(marker => <span key={marker.label} style={{ color: marker.color }}>
        <i style={{ backgroundColor: marker.color }} />{marker.label}: {chartNumber(marker.value)} {unit}
      </span>)}
    </div>
    <div className="terrain-chart-plot">
      <ResponsiveContainer>
        <BarChart data={data} margin={{ top: 28, right: 12, bottom: 8, left: 0 }}>
          {barStops && <defs>{barStops.map((stops, index) => stops && stops.length > 2 &&
            <linearGradient key={index} id={`${gradientId}-${index}`} x1="0%" y1="0%" x2="100%" y2="0%">
              {stops.map((stop, stopIndex) => <stop key={stopIndex} offset={`${stop.offset * 100}%`} stopColor={stop.color} />)}
            </linearGradient>)}</defs>}
          <CartesianGrid stroke="#dfe6e0" strokeDasharray="3 3" vertical={false} />
          <XAxis type="number" dataKey="center" domain={[domainMin, domainMax]} height={45}
            label={chartXAxisLabel(`Value (${unit})`)}
            tickFormatter={value => chartTickNumber(Number(value), chartDecimalPlaces(data.flatMap(bin => [Number(bin.start), Number(bin.end)])))}
            tick={{ fontSize: 10, fill: "#69756f" }} />
          <YAxis tick={{ fontSize: 10, fill: "#69756f" }} width={85} label={chartYAxisLabel("AOI area (km²)")}
            {...niceAxisProps(data.map(bin => Number(bin.area_km2)))} />
          <Tooltip shared={false} content={({ active, payload }) => {
            if (!active || !payload?.length) return null;
            const bin = payload[0].payload;
            const digits = chartDecimalPlaces([bin.start, bin.end]);
            return <div className="terrain-chart-tooltip">
              <b>{chartNumber(bin.start, digits)}–{chartNumber(bin.end, digits)} {unit}</b>
              <span>{displayNumber(bin.area_km2)} km² of valid AOI</span>
            </div>;
          }} />
          <Bar dataKey="area_km2" name="AOI area" fill={color} stroke={outline} strokeWidth={outline ? 0.8 : undefined} isAnimationActive={false}>
            {(barColors || barStops) && data.map((_bin, index) => {
              const stops = barStops?.[index];
              return <Cell key={index} fill={stops ? stops.length > 2 ? `url(#${gradientId}-${index})` : stops[0].color
                : barColors?.[index] ?? "#b8b8b8"} />;
            })}
          </Bar>
          
          {markers.map(marker => <ReferenceLine key={marker.label} x={marker.value}
            stroke={marker.color} strokeDasharray="4 3" strokeWidth={2} />)}
          {markers.map(marker => <ReferenceDot key={`${marker.label}-dot`} x={marker.value} y={maxArea}
            r={4} fill={marker.color} stroke="#fff" strokeWidth={1.5} />)}
        </BarChart>
      </ResponsiveContainer>
      
    </div>
    {showAxisNote && <HistogramAxisNote unit={unit} />}
  </div>
  
}

function RunoffBar(props: BarShapeProps) {
  const scale = useXAxisScale();
  const bin = props.payload as { start: number; end: number };
  if (!scale) return null;
  if (bin.start === bin.end) return <Rectangle {...props} />;
  const left = scale(bin.start);
  const right = scale(bin.end);
  if (left == null || right == null) return null;
  return <Rectangle {...props} x={left} width={right - left} />;
}

export function RunoffHistogram({ network, status }: {
  network?: RunoffNetwork | null;
  status: "idle" | "starting" | "loading" | "queued" | "ready" | "error";
}) {
  if (status === "error") return <p className="terrain-chart-empty">Runoff calculation failed. Retry it from the map layers panel.</p>;
  if (!network) return <p className="terrain-chart-empty">
    {status === "queued" ? "Waiting for the runoff calculation…" : "Runoff calculation is not yet available."}
  </p>;
  const distribution = network.corridor_length_distribution;
  if (!distribution || distribution.binning !== "log_length_v1" ||
      distribution.length_basis !== "aoi_length_km" || !Array.isArray(distribution.bins))
    return <p className="terrain-chart-empty">Corridor chart data are unavailable. Retry the runoff calculation.</p>;
  const bins = distribution.bins.map(bin => ({
    index: bin.index,
    start: bin.start_km,
    end: bin.end_km,
    center: bin.center_km,
    count: bin.corridor_count,
    plotCount: bin.corridor_count + 1,
    medianArea: bin.median_catchment_area_km2,
  }));
  if (!bins.length || distribution.corridor_count === 0)
    return <p className="terrain-chart-empty">No corridors intersect the AOI.</p>;
  const range = typeof distribution.min_catchment_area_km2 === "number" &&
    Number.isFinite(distribution.min_catchment_area_km2) && distribution.min_catchment_area_km2 > 0 &&
    typeof distribution.max_catchment_area_km2 === "number" &&
    Number.isFinite(distribution.max_catchment_area_km2) &&
    distribution.max_catchment_area_km2 >= distribution.min_catchment_area_km2
    ? { min: distribution.min_catchment_area_km2, max: distribution.max_catchment_area_km2 } : null;
  const maxCount = Math.max(...bins.map(bin => bin.count));
  const countTicks = [...new Set([0, ...Array.from({ length: Math.ceil(Math.log10(Math.max(1, maxCount))) + 1 }, (_, index) => 10 ** index)
    .filter(count => count <= maxCount), maxCount])].sort((a, b) => a - b);
  const minLength = distribution.min_length_km ?? bins[0].start;
  const maxLength = distribution.max_length_km ?? bins[bins.length - 1].end;
  const uniform = minLength === maxLength;
  const domain = uniform ? [minLength / 1.05, maxLength * 1.05] : [minLength, maxLength];
  const ticks = uniform ? [minLength] : [...new Set([minLength, ...[1, 2, 3].map(index =>
    Math.exp(Math.log(minLength) + (Math.log(maxLength) - Math.log(minLength)) * index / 4)), maxLength])];
  const tickLabels = runoffLabels(ticks);
  const areaLabels = range ? runoffLabels([range.min, range.max]) : null;
  const corridorCount = distribution.corridor_count;
  const areaGradient = range
    ? range.min === range.max ? RUNOFF_HIGH_COLOR : `linear-gradient(to right, ${RUNOFF_LOW_COLOR}, ${RUNOFF_HIGH_COLOR})`
    : "#969e9b";
  return <>
    <p>{corridorCount ? `${corridorCount} corridor(s) shown` : "No corridors intersect the AOI"}
      {` at the 90th-percentile cell threshold of ${Math.abs(network.threshold_km2) < 0.01
        ? formatMeasurement(network.threshold_km2) : runoffNumber(network.threshold_km2, runoffPrecision([network.threshold_km2]))} km².`}</p>
    <div className="terrain-chart">
      <div className="terrain-chart-annotations" aria-label="Runoff corridor color scale">
        <span><i className="runoff-catchment-gradient" style={{ background: areaGradient }} />
          Bar color: median catchment area per length bin (log scale)
          {areaLabels ? ` · ${areaLabels[0]}–${areaLabels[1]} km²` : " · unavailable"}</span>
      </div>
      <div className="terrain-chart-plot"><ResponsiveContainer>
        <BarChart data={bins} margin={{ top: 28, right: 12, bottom: 8, left: 0 }}>
          <CartesianGrid stroke="#dfe6e0" strokeDasharray="3 3" vertical={false} />
          <XAxis type="number" scale="log" dataKey="center" domain={domain} ticks={ticks} height={45}
            label={chartXAxisLabel("Map-visible corridor length (km, log scale)")}
            tickFormatter={value => tickLabels[ticks.indexOf(Number(value))] ?? runoffNumber(Number(value), runoffPrecision(ticks))}
            tick={{ fontSize: 10, fill: "#69756f" }} />
          <YAxis scale="log" domain={[1, Math.max(2, maxCount + 1)]} ticks={countTicks.map(count => count + 1)}
            tickFormatter={value => chartNumber(Number(value) - 1, 0)} tick={{ fontSize: 10, fill: "#69756f" }}
            width={90} label={chartYAxisLabel("Corridors (log₁₀(count + 1))")} />
          <Tooltip shared={false} content={({ active, payload }) => {
            if (!active || !payload?.length) return null;
            const bin = payload[0].payload as typeof bins[number];
            const digits = chartDecimalPlaces([bin.start, bin.end]);
            const interval = bin.start === bin.end ? chartNumber(bin.start, digits)
              : `${chartNumber(bin.start, digits)}–${bin.index === bins.length - 1 ? "" : "<"}${chartNumber(bin.end, digits)}`;
            return <div className="terrain-chart-tooltip"><b>{interval} km</b>
              <span>{chartNumber(bin.count, 0)} corridor(s)</span>
              <span>{bin.medianArea == null ? "Catchment area unavailable"
                : `Median catchment area: ${chartNumber(bin.medianArea)} km²`}</span></div>;
          }} />
          <Bar dataKey="plotCount" name="Corridors" stroke="#aebbc2" strokeWidth={0.8}
            shape={props => <RunoffBar {...props} />} barSize={uniform ? 40 : undefined} isAnimationActive={false}>
            {bins.map((bin, index) => <Cell key={index} fill={bin.count ? runoffAreaColor(bin.medianArea, range) : "#969e9b"} />)}
          </Bar>
        </BarChart>
      </ResponsiveContainer></div>
      <div className="terrain-chart-axis-note">Bar height uses log₁₀(corridor count + 1); x-axis uses the complete corridor length shown on the map.</div>
    </div>
  </>;
}

export default function TerrainResults({
  analysis,
  onAnalysisChange,
  onThresholdsChanged,
  slopeLegend,
  elevationLegend,
  wetnessLegend,
  runoff,
  runoffStatus = "idle",
}: {
  analysis: any;
  onAnalysisChange: (analysis: any) => void;
  onThresholdsChanged: () => void;
  slopeLegend?: SlopeLegend | null;
  elevationLegend?: ElevationLegend | null;
  wetnessLegend?: WetnessLegend | null;
  runoff?: RunoffNetwork | null;
  runoffStatus?: "idle" | "starting" | "loading" | "queued" | "ready" | "error";
}) {
  const [savingThresholds, setSavingThresholds] = useState(false);
  const [error, setError] = useState("");
  const result = analysis?.result;
  const summary = result?.summary;
  const elevation = summary?.elevation;
  const slope = summary?.slope;
  const twi = summary?.twi;
  const slopes = summary?.slope_classes ?? [];
  const slopeChartData = slopes.map((item: any, index: number) => ({ ...item, position: index + 0.5 }));
  const slopeColors: (string | null)[] = slopes.map((item: any) => slopeColor(item.class, slope?.max, slopeLegend));
  const wetness = summary?.twi_classes ?? [];
  const aoiPixels = summary?.aoi_pixels;
  const resolution = result?.source?.resolution_m;
  const pixelArea = typeof resolution === "number" && Number.isFinite(resolution) && resolution > 0
    ? resolution * resolution / 1e6
    : typeof elevation?.area_km2 === "number" && Number.isFinite(elevation.area_km2) &&
      typeof elevation?.count === "number" && elevation.count > 0 ? elevation.area_km2 / elevation.count : null;
  const totalAoiArea = typeof aoiPixels === "number" && Number.isFinite(aoiPixels) && aoiPixels > 0 &&
    pixelArea != null && Number.isFinite(pixelArea) && pixelArea > 0 ? aoiPixels * pixelArea : null;
  const elevationMarkers = statisticMarkers(elevation);
  const slopeMarkers = statisticMarkers(slope);
  const slopeMaxArea = Math.max(0, ...slopes.map((item: any) => Number(item.area_km2)));
  const relief = typeof elevation?.min === "number" && Number.isFinite(elevation.min) &&
    typeof elevation?.max === "number" && Number.isFinite(elevation.max) && elevation.max >= elevation.min
    ? elevation.max - elevation.min : null;
  const gentleClasses = ["0-2°", "2-5°"].map(name => slopes.find((item: any) => item.class === name));
  const validSlopeArea = slopes.length > 0 && slopes.every((item: any) =>
    typeof item.area_km2 === "number" && Number.isFinite(item.area_km2) && item.area_km2 >= 0)
    ? slopes.reduce((sum: number, item: any) => sum + item.area_km2, 0) : 0;
  const gentleArea = validSlopeArea > 0 && gentleClasses.every((item: any) =>
    item && typeof item.area_km2 === "number" && Number.isFinite(item.area_km2) && item.area_km2 >= 0)
    ? gentleClasses.reduce((sum: number, item: any) => sum + item.area_km2, 0) : null;
  const gentlePercentage = areaPercentage(gentleArea, totalAoiArea);
  const percentSlopeClasses = slopes.length === 6 && slopes.every((item: any) => item.class in SLOPE_CLASS_NAMES);
  const dominantSlope = percentSlopeClasses && validSlopeArea > 0
    ? slopes.reduce((best: any, item: any) => item.area_km2 > best.area_km2 ? item : best) : null;
  const slopeNoData = noDataPercentage(slope?.area_km2, totalAoiArea);
  const twiNoData = noDataPercentage(twi?.area_km2, totalAoiArea);
  const veryHighArea = wetness.find((item: any) => item.class === "Very high")?.area_km2;
  const veryHighPercentage = areaPercentage(veryHighArea, totalAoiArea);
  const corridor = runoff?.longest_corridor;
  const corridorArea = corridor?.upstream_aoi_area_km2;
  const corridorPercentage = areaPercentage(corridorArea, totalAoiArea);
  const validCorridor = corridor && typeof corridor.aoi_length_km === "number" &&
    Number.isFinite(corridor.aoi_length_km) && corridor.aoi_length_km > 0 &&
    typeof corridorArea === "number" && Number.isFinite(corridorArea) && corridorArea >= 0;
  const corridorDetail = validCorridor
    ? `Upstream Catchment inside AOI: ${metric(corridorArea)} km² (${percentageLabel(corridorPercentage)} of total AOI)`
    : runoffStatus === "error" ? "runoff calculation failed" : runoffStatus === "ready" && runoff?.longest_corridor === null
      ? "no corridor intersects the AOI" : "awaiting runoff calculation";
  const twiThresholds: number[] = summary?.twi_thresholds?.thresholds ?? [];
  const wetnessColors = WETNESS_CLASSES.map(name =>
    wetnessLegend?.type === "classes" && Array.isArray(wetnessLegend.items)
      ? wetnessLegend.items.find(item => item.label === name)?.color ?? null : null);
  const twiBarStops = Array.isArray(summary?.twi_histogram)
    ? summary.twi_histogram.map((bin: { start?: number; end?: number; area_km2?: number }) =>
      wetnessBinStops(bin, twiThresholds, wetnessColors,
        summary?.twi_thresholds?.uniform ? summary.twi_thresholds.median : undefined)) : [];
  const currentWetnessMethod = summary?.twi_thresholds?.method === "median_mad_fixed_v2";
  const twiMarkers = twiThresholds.map((value, index) => ({
    value,
    label: currentWetnessMethod && index === 1 ? "Median (M) · Moderate / high"
      : ["Low / moderate", "Moderate / high", "High / very high"][index] ?? `Threshold ${index + 1}`,
    color: currentWetnessMethod && index === 1 ? "#fd8d3c" : TWI_THRESHOLD_COLORS[index % TWI_THRESHOLD_COLORS.length],
  }));
  const twiMedian = summary?.twi_thresholds?.median;
  if ((!currentWetnessMethod || twiThresholds[1] !== twiMedian) &&
      typeof twiMedian === "number" && Number.isFinite(twiMedian)) {
    twiMarkers.push({ value: twiMedian, label: "Median (M)", color: "#fd8d3c" });
  }

  const saveThresholds = async () => {
    setError("");
    setSavingThresholds(true);
    try {
      const response = await post<{ summary: any }>(
        `/api/terrain/analyses/${analysis.id}/thresholds`,
        {},
      );
      if (response.summary?.twi_thresholds?.method !== "median_mad_fixed_v2") {
        throw new Error("The current wetness classification is unavailable. Restart the backend and try again.");
      }
      onAnalysisChange({
        ...analysis,
        result: { ...result, summary: response.summary },
      });
      onThresholdsChanged();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not update wetness thresholds.");
    } finally {
      setSavingThresholds(false);
    }
  };

  if (!result || !summary) {
    return <div className="terrain-placeholder" role="status">
      {analysis?.status === "failed"
        ? `Terrain processing failed: ${analysis.error ?? "See the server log for details."}`
        : "Terrain analysis is processing. Results will appear here when the worker finishes."}
    </div>;
  }

  return <div className="terrain-results">
    <div className="kpis terrain-kpis" aria-label="Terrain summary">
      <Stat label="Terrain relief" value={relief == null ? "—" : `${metric(relief)} m`} detail="elevation difference" />
      {percentSlopeClasses ? <Stat label="Predominant slope" value={dominantSlope ? `${SLOPE_CLASS_NAMES[dominantSlope.class]} (${dominantSlope.class})` : "—"}
        detail={dominantSlope ? `${fmtKm2(dominantSlope.area_km2)} km² (${percentageLabel(areaPercentage(dominantSlope.area_km2, totalAoiArea))} of total AOI)` : "No valid slope area"} />
        : <Stat label="Gentle terrain" value={gentleArea == null ? "—" : `${fmtKm2(gentleArea)} km² (${percentageLabel(gentlePercentage)})`}
          detail="slope below 5° · legacy classification" />}
      <Stat label="Very high potential accumulation" value={typeof veryHighArea === "number" && Number.isFinite(veryHighArea) && veryHighArea >= 0
        ? `${metric(veryHighArea)} km² (${percentageLabel(veryHighPercentage)})` : "—"} detail="% of total AOI" />
      <Stat label="Longest potential runoff corridor" value={validCorridor ? `${metric(corridor.aoi_length_km)} km` : "—"}
        detail={`length inside AOI · ${corridorDetail}`} />
    </div>
    <ExpandableChart as="section" className="terrain-metric-panel" title="Elevation" labelledBy="terrain-elevation-heading">
      <h4 id="terrain-elevation-heading">Elevation</h4>
      <Histogram data={summary.elevation_histogram} unit="m" color="#b8b8b8"
        barColors={elevationLegend?.histogram_colors ?? []} markers={elevationMarkers} />
      {summary.elevation_histogram?.length > 0 &&
        (!elevationLegend || summary.elevation_histogram.some((_bin: unknown, index: number) => !elevationLegend.histogram_colors?.[index])) &&
        <p>Grey bars indicate that a map colour is unavailable.</p>}
    </ExpandableChart>
    <ExpandableChart as="section" className="terrain-metric-panel" title="Slope" labelledBy="terrain-slope-heading">
      <h4 id="terrain-slope-heading">Slope</h4>
      {slopes.length ? <div className="terrain-chart">
        <div className="terrain-chart-annotations">
          {slopeMarkers.map(marker => <span key={marker.label} style={{ color: marker.color }}>
            <i style={{ backgroundColor: marker.color }} />{marker.label}: {chartNumber(marker.value)} °
          </span>)}
        </div>
        <div className="terrain-chart-plot">
          <ResponsiveContainer>
            <BarChart data={slopeChartData} margin={{ top: 28, right: 12, bottom: 8, left: 0 }}>
              <CartesianGrid stroke="#dfe6e0" strokeDasharray="3 3" vertical={false} />
              <XAxis xAxisId="class" dataKey="class" height={45} label={chartXAxisLabel(`Slope class (${percentSlopeClasses ? "%" : "°"})`)} tick={{ fontSize: 10, fill: "#69756f" }} />
              <XAxis xAxisId="position" dataKey="position" type="number" scale="linear" domain={[0, slopes.length]} allowDataOverflow hide />
              <YAxis tick={{ fontSize: 10, fill: "#69756f" }} width={85} label={chartYAxisLabel("AOI area (km²)")}
                {...niceAxisProps(slopes.map((item: any) => Number(item.area_km2)))} />
              <Tooltip shared={false} content={({ active, payload }) => {
                if (!active || !payload?.length) return null;
                const item = payload[0].payload;
                return <div className="terrain-chart-tooltip"><b>{item.class}</b>
                  <span>{displayNumber(item.area_km2)} km² ({chartPercentageLabel(areaPercentage(item.area_km2, totalAoiArea))})</span></div>;
              }} />
              <Bar xAxisId="class" dataKey="area_km2" name="AOI area" isAnimationActive={false}>
                {slopes.map((item: any, index: number) => <Cell key={item.class}
                  fill={slopeColors[index] ?? "#b8b8b8"} />)}
              </Bar>
              {slopeMarkers.map(marker => {
                const position = slopePosition(marker.value, slopes, slope?.max);
                return position == null ? null : <ReferenceLine key={marker.label} xAxisId="position" x={position}
                  stroke={marker.color} strokeDasharray="4 3" strokeWidth={2} />;
              })}
              {slopeMarkers.map(marker => {
                const position = slopePosition(marker.value, slopes, slope?.max);
                return position == null ? null : <ReferenceDot key={`${marker.label}-dot`} xAxisId="position"
                  x={position} y={slopeMaxArea} r={4} fill={marker.color} stroke="#fff" strokeWidth={1.5} />;
              })}
            </BarChart>
          </ResponsiveContainer>
        </div>
        
        <div className="terrain-class-legend" aria-label="Slope classes">{slopes.map((item: any, index: number) =>
          <span key={item.class}><i style={{ backgroundColor: slopeColors[index] ?? "#b8b8b8" }} />
            {SLOPE_CLASS_NAMES[item.class] ? `${SLOPE_CLASS_NAMES[item.class]} (${item.class})` : item.class} · {chartPercentageLabel(areaPercentage(item.area_km2, totalAoiArea))}</span>)}
          <span><i className="terrain-no-data" />No data · {chartPercentageLabel(slopeNoData)}</span>
        </div><br />
        <div className="terrain-chart-axis-note">Slope class ({percentSlopeClasses ? "percent gradient" : "degrees"}) · bar height is area within the AOI (km²) · percentages of total AOI</div>
       
      </div> : <p className="terrain-chart-empty">Slope class summaries are unavailable for this AOI.</p>}
    </ExpandableChart>
    <ExpandableChart as="section" className="terrain-metric-panel" title="Potential Water Accumulation" labelledBy="terrain-hydrology-heading">
      <h4 id="terrain-hydrology-heading">Potential Water Accumulation</h4>
      <Histogram data={summary.twi_histogram} unit="TWI" color="#b8b8b8" barStops={twiBarStops} outline="#aebbc2" markers={twiMarkers} showAxisNote={false} />
      {!!wetness.length && <div className="terrain-class-legend" aria-label="Wetness classes">
        {wetness.map((item: any) => <span key={item.class}>
          <i style={{ backgroundColor: wetnessColors[WETNESS_CLASSES.indexOf(item.class)] ?? "#b8b8b8" }} />
          {item.class} · {chartPercentageLabel(areaPercentage(item.area_km2, totalAoiArea))}
        </span>)}
        <span><i className="terrain-no-data" />No data · {chartPercentageLabel(twiNoData)}</span>
      </div>}
      {Array.isArray(summary.twi_histogram) && summary.twi_histogram.length > 0 && <>
        {!!wetness.length && <br />}
        <div className="terrain-chart-axis-note">TWI value · bar height is area within the AOI (km²) · percentages of total AOI
          {currentWetnessMethod && <><br />Wetness class boundaries: M − 1.4826 × MAD, M, and M + 1.4826 × MAD.</>}</div>
      </>}
      {Array.isArray(summary.twi_histogram) && summary.twi_histogram.length > 0 &&
        (wetnessColors.some(color => !color) || twiBarStops.some((stops: ColorStop[] | null) => !stops)) &&
        <p>Grey bars indicate that a map colour or classification threshold is unavailable.</p>}
      {!currentWetnessMethod && <div className="terrain-threshold-control">
        <p>This saved result uses the previous wetness classification. Apply the current classification to update the chart and map.</p>
        <button type="button" onClick={saveThresholds} disabled={savingThresholds}>
          {savingThresholds ? "Updating…" : "Apply fixed-MAD classification"}
        </button>
      </div>}
      
    </ExpandableChart>
    <ExpandableChart as="section" className="terrain-metric-panel" title="Potential Runoff Corridors" labelledBy="terrain-runoff-heading">
      <h4 id="terrain-runoff-heading">Potential Runoff Corridors</h4>
      <RunoffHistogram network={runoff} status={runoffStatus} />
    </ExpandableChart>
    {error && <div className="err terrain-error" role="alert">{error}</div>}
    <div className="climate-method terrain-method">
      <b>Source</b>
      <p><a href={DATASETS.gem15.data_url}
        target="_blank" rel="noopener noreferrer">{DATASETS.gem15.name}</a>, native 15 m resolution.
        Produced by Google under CC BY 4.0. Elevation is referenced to EGM96 (EPSG:5773); built from sub-meter optical stereo imagery captured between 2022 and 2024.
        published India-specific vertical offsets are not corrected.<br /><br />
        Elevation and TWI histograms and slope-class areas are weighted by pixel area and summarized within the AOI.
        Slope uses the Horn 3×3 method; hydrology uses depression conditioning and D8 flow accumulation over a 3 km
        context around the AOI. TWI is a modelled topographic indicator, not measured hydrological flow or soil moisture or observed flow.
        The longest corridor follows connected runoff cells; its upstream AOI area is based on the downstream end of its last
        intersecting grid link and can be incomplete where flow enters from beyond the processing context.
        </p>
    </div>
  </div>;
}
