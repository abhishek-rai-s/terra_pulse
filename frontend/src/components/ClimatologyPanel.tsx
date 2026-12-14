import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import { Bar, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Scatter, XAxis, YAxis } from "recharts";
import Tooltip from "./ChartTooltip";
import { analyzeClimate } from "../api";
import { CLIMATE_PARAMETERS } from "../climatology/parameters";
import { axisTickNumber, chartDecimalPlaces, niceAxisProps, niceTicks, chartNumber, chartXAxisLabel, chartYAxisLabel, formatMeasurement } from "../lib/format";
import ExpandableChart, { useExpandedChart } from "./ExpandableChart";
import { MovingAverageLegend, MovingAverageLine, withThreeMonthAverage } from "./MovingAverage";
import { CLIMATE_TEMPERATURE_SERIES } from "../lib/chart-config";

const rawMeasurement = (value: number) => value !== 0 && Math.abs(value) < 0.01 ? formatMeasurement(value) : value;

type Monthly = { month: string; precipitation_mm: number | null; temperature_c: number | null; temperature_max_c: number | null; temperature_min_c: number | null; valid_cells: number; valid_temperature_cells: number; valid_precipitation_cells: number; temperature_intersecting_cells: number; intersecting_cells: number; precipitation_coverage_pct: number; temperature_coverage_pct: number; is_partial: boolean };
type ClimateSource = { name: string; dataset: string; resource: string; attribution: string; attribution_url: string; resolution_km: number; methodology: string };
type ClimateResult = {
  start_date: string;
  end_date: string;
  monthly: Monthly[];
  monthly_climatology: { month: string; month_number: number; rainfall_mm: number; min_mm: number; q1_mm: number; median_mm: number; q3_mm: number; max_mm: number; years: number; samples: number; observations: number[] }[];
  temperature_climatology: { month: string; month_number: number; temperature_c: number; min_c: number; q1_c: number; median_c: number; q3_c: number; max_c: number; min_daily_c: number | null; max_daily_c: number | null; years: number; observations: number[] }[];
  annual: { year: number; precipitation_total_mm: number | null; mean_2m_temperature_c: number | null }[];
  summary: { annual_mean_mm: number | null; monthly_mean_mm: number | null; wettest_month: string | null; wettest_month_mm: number | null; wettest_period: string | null; wettest_period_mm: number | null; annual_mean_temperature_c: number | null; monthly_mean_temperature_c: number | null; warmest_month: string | null; warmest_month_c: number | null; coldest_month: string | null; coldest_month_c: number | null; highest_monthly_max_period: string | null; highest_monthly_max_c: number | null; lowest_monthly_min_period: string | null; lowest_monthly_min_c: number | null; total_precipitation_mm: number | null; complete_rainfall_years: number; valid_months: number; requested_months: number; missing_data_months: string[]; valid_cells: number; intersecting_cells: number; aoi_grid_coverage_pct: number; precipitation_grid_coverage_pct: number; temperature_grid_coverage_pct: number; latest_data: string | null; latest_available_date: string; unavailable_period: { start_date: string; end_date: string } | null };
  spatial_distribution: any;
  soil_moisture: SoilMoistureResult;
  sources: { precipitation: ClimateSource; temperature: ClimateSource; soil_moisture: ClimateSource };
};

export type SoilLayerKey = "soil_moisture_0_7cm" | "soil_moisture_7_28cm" | "soil_moisture_28_100cm" | "soil_moisture_0_100cm";
export type SoilDistributionDatum = { month: string; month_number: number; observations: { year: number; value: number }[]; mean: number; min: number; q1: number; median: number; q3: number; max: number; samples: number; status_reason?: string };
export type SoilMoistureResult = {
  unit: string;
  monthly: { month: string; year: number; month_number: number; is_partial: boolean; [key: string]: string | number | boolean | null }[];
  annual: { year: number; [key: string]: string | number | null }[];
  seasonal: { year: number; season: string; [key: string]: string | number | null }[];
  monthly_distributions: Record<SoilLayerKey, SoilDistributionDatum[]>;
  seasons: { id: string; months: number[] }[];
  summary: {
    profile_average: number | null; surface_average: number | null; middle_layer_average: number | null;
    deep_average: number | null; valid_observations: number; wettest_rainfall_season: string | null;
    driest_rainfall_season: string | null; wettest_season_soil_moisture: number | null;
    driest_season_soil_moisture: number | null;
  };
  source: ClimateSource;
  methodology: string;
};

export type BoxPlotDatum = { month: string; mean: number; min: number; q1: number; median: number; q3: number; max: number; samples: number; observations?: number[]; status_reason?: string };
type TukeyWhiskers = { low: number; high: number; outliers: number[] };
const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function MissingDataHint({ label, reason, children, disabled = false }: { label: string; reason: string; children: ReactNode; disabled?: boolean }) {
  const [anchor, setAnchor] = useState<SVGGElement | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);
  useLayoutEffect(() => {
    if (!anchor) return;
    const update = () => {
      const bounds = anchor.getBoundingClientRect();
      const tip = box.current?.getBoundingClientRect();
      if (!tip) return;
      const left = Math.max(8, Math.min(bounds.left + bounds.width / 2 - tip.width / 2, window.innerWidth - tip.width - 8));
      const top = Math.max(8, Math.min(bounds.top - tip.height - 8, window.innerHeight - tip.height - 8));
      setPosition({ left, top });
    };
    update();
    window.addEventListener("scroll", update, true);
    window.addEventListener("resize", update);
    return () => {
      window.removeEventListener("scroll", update, true);
      window.removeEventListener("resize", update);
    };
  }, [anchor]);
  return <g className={disabled ? undefined : "missing-data-marker"}
    role={disabled ? undefined : "img"}
    aria-label={disabled ? undefined : `${label}: ${reason}`}
    tabIndex={disabled ? undefined : 0}
    onMouseEnter={event => { if (!disabled) setAnchor(event.currentTarget); }}
    onMouseLeave={() => setAnchor(null)}
    onFocus={event => { if (!disabled) setAnchor(event.currentTarget); }}
    onBlur={() => setAnchor(null)}>
    {children}
    {anchor && createPortal(<div ref={box} className="floating-chart-tooltip missing-data-tooltip" role="tooltip"
      style={{ left: position?.left ?? 0, top: position?.top ?? 0, visibility: position ? "visible" : "hidden" }}>
      <b>{label}</b><div>{reason}</div>
    </div>, document.body)}
  </g>;
}

function MissingDataMarker({ x, y, label, reason }: { x: number; y: number; label: string; reason: string }) {
  return <MissingDataHint label={label} reason={reason}>
    <circle cx={x} cy={y} r="5" fill="#fff" stroke="#7b8780" strokeWidth="1.5" />
    <path d={`M${x - 2.5},${y}h5 M${x},${y - 2.5}v5`} stroke="#7b8780" strokeWidth="1" />
  </MissingDataHint>;
}

function climateMissingReason(parameter: string) {
  return parameter === "precipitation" ? "No rainfall data." : "No temperature data.";
}

function completeMonthlyTimeline(data: Monthly[], startDate?: string, endDate?: string): Monthly[] {
  const byMonth = new Map(data.map(row => [row.month, row]));
  if (!startDate || !endDate) return data;
  const cursor = new Date(`${startDate.slice(0, 7)}-01T00:00:00Z`);
  const last = new Date(`${endDate.slice(0, 7)}-01T00:00:00Z`);
  const months: Monthly[] = [];
  while (cursor <= last) {
    const month = cursor.toISOString().slice(0, 7);
    const existing = byMonth.get(month);
    months.push(existing ?? ({
      month, precipitation_mm: null, temperature_c: null, temperature_max_c: null, temperature_min_c: null,
      valid_cells: 0, valid_temperature_cells: 0, valid_precipitation_cells: 0, temperature_intersecting_cells: 0,
      intersecting_cells: 0, precipitation_coverage_pct: 0, temperature_coverage_pct: 0, is_partial: false,
    }));
    cursor.setUTCMonth(cursor.getUTCMonth() + 1);
  }
  return months;
}

function completeCalendarMonths<T extends { month: string; month_number: number }>(
  data: T[],
  createMissing: (month: string, monthNumber: number) => T & { status_reason?: string },
): Array<T & { status_reason?: string }> {
  const byMonth = new Map(data.map(row => [row.month_number, row]));
  return MONTH_NAMES.map((month, index) => byMonth.get(index + 1) ?? createMissing(month, index + 1));
}

export function ClimateChartTooltip({ active, label, payload = [], parameter }: {
  active?: boolean;
  label?: string | number;
  payload?: Array<{ value?: number | null; name?: string; payload?: Record<string, any> }>;
  parameter: "precipitation" | "temperature";
}) {
  if (!active || !payload.length) return null;
  const month = payload[0]?.payload;
  if (!month) return null;
  const title = label ?? month.month;
  const value = parameter === "precipitation" ? month.precipitation_mm : month.temperature_c;
  const unit = parameter === "precipitation" ? " mm" : " °C";
  return <div className="missing-data-tooltip">
    <b>{title}</b>
    <div>{value == null ? climateMissingReason(parameter) : `${chartNumber(value)}${unit}`}</div>
    {parameter === "precipitation" && month.moving_average != null && <div>3-month moving average: {chartNumber(month.moving_average)} mm</div>}
  </div>;
}

export function MissingClimatePoint({ cx = 0, cy = 0, payload, parameter }: {
  cx?: number; cy?: number; payload?: Record<string, any>; parameter: "precipitation" | "temperature";
}) {
  const isMissing = parameter === "precipitation"
    ? payload?.precipitation_mm == null
    : payload?.temperature_c == null && payload?.temperature_max_c == null && payload?.temperature_min_c == null;
  if (!isMissing) return null;
  const reason = climateMissingReason(parameter);
  return <g pointerEvents="all" role="img" aria-label={`${payload?.month ?? "Month"}: ${reason}`}>
    <circle cx={cx} cy={cy} r="5" fill="#fff" stroke="#7b8780" strokeWidth="1.5" />
    <path d={`M${cx - 2.5},${cy}h5 M${cx},${cy - 2.5}v5`} stroke="#7b8780" strokeWidth="1" pointerEvents="none" /></g>;
}

export function calculatePaddedDomain(values: number[], minimumPadding: number): [number, number] {
  const finiteValues = values.filter(Number.isFinite);
  if (!finiteValues.length) return [0, 1];
  const low = Math.min(...finiteValues), high = Math.max(...finiteValues);
  const padding = Math.max((high - low) * .08, minimumPadding);
  const min = Math.max(0, low - padding);
  const max = Math.max(high + padding, min + minimumPadding * 2);
  return [min, max];
}
export function calculateTukeyWhiskers(values: number[], q1: number, q3: number, min: number, max: number): TukeyWhiskers {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!sorted.length) return { low: min, high: max, outliers: [] };
  const iqr = q3 - q1, lowerFence = q1 - 1.5 * iqr, upperFence = q3 + 1.5 * iqr;
  const inliers = sorted.filter(value => value >= lowerFence && value <= upperFence);
  return {
    low: inliers.length ? inliers[0] : min,
    high: inliers.length ? inliers[inliers.length - 1] : max,
    outliers: sorted.filter(value => value < lowerFence || value > upperFence),
  };
}
export function formatBoxPlotTooltip(row: BoxPlotDatum, unit: string) {
  const { low, high, outliers } = calculateTukeyWhiskers(row.observations ?? [], row.q1, row.q3, row.min, row.max);
  return [
    row.month,
    `Mean: ${chartNumber(row.mean)} ${unit}`,
    `Median: ${chartNumber(row.median)} ${unit}`,
    `Q1–Q3: ${chartNumber(row.q1, chartDecimalPlaces([row.q1, row.q3]))}–${chartNumber(row.q3, chartDecimalPlaces([row.q1, row.q3]))} ${unit}`,
    `Range: ${chartNumber(row.min, chartDecimalPlaces([row.min, row.max]))}–${chartNumber(row.max, chartDecimalPlaces([row.min, row.max]))} ${unit}`,
    `Tukey whiskers: ${chartNumber(low, chartDecimalPlaces([low, high]))}–${chartNumber(high, chartDecimalPlaces([low, high]))} ${unit}`,
    `Outliers: ${outliers.length}`,
    `Samples: ${row.samples}`,
  ].join("\n");
}

export function MonthlyBoxPlot({ data, color, unit, referenceWidth }: { data: BoxPlotDatum[]; color: string; unit: string; referenceWidth?: number }) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const expanded = useExpandedChart();
  const height = referenceWidth && width ? 280 * width / referenceWidth : expanded ? 440 : 280, margin = { top: 10, right: 12, bottom: 48, left: 80 }, plotHeight = height - margin.top - margin.bottom;
  useEffect(() => {
    const node = ref.current; if (!node) return;
    const observer = new ResizeObserver(entries => setWidth(entries[0]?.contentRect.width ?? 0)); observer.observe(node);
    return () => observer.disconnect();
  }, []);
  const boxes = data.map(row => ({ row, ...calculateTukeyWhiskers(row.observations ?? [], row.q1, row.q3, row.min, row.max) }));
  const values = boxes.filter(box => !box.row.status_reason).flatMap(box => [box.low, box.high, ...box.outliers]).filter(Number.isFinite);
  const [paddedMin, paddedMax] = calculatePaddedDomain(values, unit === "mm/month" ? .2 : .02);
  const ticks = niceTicks(paddedMin, paddedMax), min = ticks[0], max = ticks[ticks.length - 1];
  const y = (value: number) => margin.top + plotHeight * (1 - (value - min) / (max - min));
  const plotWidth = Math.max(0, width - margin.left - margin.right), slot = data.length ? plotWidth / data.length : plotWidth, box = Math.min(24, slot * .58);
  return <div ref={ref} style={{ height }}>
    {width > 0 && <svg width={width} height={height} data-y-min={min} data-y-max={max} role="img" aria-label={`Monthly ${unit} distribution; red dot marks the mean`}>
      <text x="14" y={margin.top + plotHeight / 2} textAnchor="middle" transform={`rotate(-90 14 ${margin.top + plotHeight / 2})`} fontSize="11" fill="#506057">Value ({unit})</text>
      <text x={margin.left + plotWidth / 2} y={height - 4} textAnchor="middle" fontSize="11" fill="#506057">Month</text>
      {ticks.map((tick, index) => { return <g key={index}><line x1={margin.left} x2={width - margin.right} y1={y(tick)} y2={y(tick)} stroke="#dfe6e0" strokeDasharray="3 3" /><text x={margin.left - 6} y={y(tick) + 4} textAnchor="end" fontSize="10" fill="#69756f">{axisTickNumber(tick)}</text></g>; })}
      {boxes.map(({ row, low, high, outliers }, index) => {
        const center = margin.left + slot * (index + .5), left = center - box / 2;
        if (row.status_reason) return <MissingDataMarker key={row.month} x={center} y={y(min)} label={row.month} reason={row.status_reason} />;
        return <g key={row.month}><title>{formatBoxPlotTooltip(row, unit)}</title>
          <line x1={center} x2={center} y1={y(low)} y2={y(high)} stroke={color} />
          <line x1={center - box * .28} x2={center + box * .28} y1={y(low)} y2={y(low)} stroke={color} />
          <line x1={center - box * .28} x2={center + box * .28} y1={y(high)} y2={y(high)} stroke={color} />
          <rect x={left} y={y(row.q3)} width={box} height={Math.max(1, y(row.q1) - y(row.q3))} fill="#d9eaf0" stroke={color} />
          <line x1={left} x2={left + box} y1={y(row.median)} y2={y(row.median)} stroke={color} strokeWidth="2" />
          <circle cx={center} cy={y(row.mean)} r="3.5" fill="#d05a32" />
          {outliers.map((value, outlierIndex) => <circle key={outlierIndex} cx={center} cy={y(value)} r="2.5" fill="#fff" stroke={color}><title>{`${row.month} outlier ${outlierIndex + 1}: ${chartNumber(value)} ${unit}`}</title></circle>)}
          <text x={center} y={height - 24} textAnchor="middle" fontSize="10" fill="#69756f">{row.month}</text>
        </g>;
      })}
    </svg>}
  </div>;
}

export function SoilMoistureBoxPlot({ data, color, layerLabel, referenceWidth }: { data: SoilDistributionDatum[]; color: string; layerLabel: string; referenceWidth?: number }) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const expanded = useExpandedChart();
  const height = referenceWidth && width ? 290 * width / referenceWidth : expanded ? 440 : 290, margin = { top: 12, right: 12, bottom: 48, left: 80 }, plotHeight = height - margin.top - margin.bottom;
  useEffect(() => {
    const node = ref.current; if (!node) return;
    const observer = new ResizeObserver(entries => setWidth(entries[0]?.contentRect.width ?? 0)); observer.observe(node);
    return () => observer.disconnect();
  }, []);
  const boxes = data.map(row => ({ row, ...calculateTukeyWhiskers(row.observations.map(item => item.value), row.q1, row.q3, row.min, row.max) }));
  const allValues = boxes.filter(box => !box.row.status_reason).flatMap(box => [box.low, box.high, ...box.outliers]);
  const [paddedMin, paddedMax] = calculatePaddedDomain(allValues, .002);
  const ticks = niceTicks(paddedMin, paddedMax), min = ticks[0], max = ticks[ticks.length - 1];
  const y = (value: number) => margin.top + plotHeight * (1 - (value - min) / (max - min));
  const plotWidth = Math.max(0, width - margin.left - margin.right), slot = data.length ? plotWidth / data.length : plotWidth, boxWidth = Math.min(24, slot * .58);
  const tooltip = (row: SoilDistributionDatum, low: number, high: number, outliers: number[]) => {
    const digits = Math.max(3, chartDecimalPlaces([row.mean, row.median, row.q1, row.q3, low, high]));
    return [`${row.month} · ${layerLabel}`, `Mean: ${formatMeasurement(row.mean, digits)} m³/m³`, `Median: ${formatMeasurement(row.median, digits)} m³/m³`,
      `Q1–Q3: ${chartNumber(row.q1, digits)}–${chartNumber(row.q3, digits)} m³/m³`, `Tukey whiskers: ${chartNumber(low, digits)}–${chartNumber(high, digits)} m³/m³`,
      `Outliers: ${outliers.length}`, `Complete-year samples: ${row.samples}`].join("\n");
  };
  return <div ref={ref} data-depth-layer={layerLabel} style={{ height }}>
    {width > 0 && <svg style={{ width: '708px' }} width={width} height={height} data-y-min={min} data-y-max={max} role="img" aria-label={`Monthly soil-moisture distribution for ${layerLabel}; Tukey whiskers and outliers`}>
      <text x="14" y={margin.top + plotHeight / 2} textAnchor="middle" transform={`rotate(-90 14 ${margin.top + plotHeight / 2})`} fontSize="11" fill="#506057">Soil moisture (m³/m³)</text>
      <text x={margin.left + plotWidth / 2} y={height - 4} textAnchor="middle" fontSize="11" fill="#506057">Month</text>
      {ticks.map((tick, index) => { return <g key={index}><line x1={margin.left} x2={width - margin.right} y1={y(tick)} y2={y(tick)} stroke="#dfe6e0" strokeDasharray="3 3" /><text x={margin.left - 6} y={y(tick) + 4} textAnchor="end" fontSize="10" fill="#69756f">{axisTickNumber(tick)}</text></g>; })}
      {boxes.map(({ row, low, high, outliers }, index) => {
        const center = margin.left + slot * (index + .5), left = center - boxWidth / 2;
        if (row.status_reason) return <MissingDataMarker key={row.month} x={center} y={y(min)} label={row.month} reason={row.status_reason} />;
        return <g key={row.month}><title>{tooltip(row, low, high, outliers)}</title>
          <line x1={center} x2={center} y1={y(low)} y2={y(high)} stroke={color} />
          <line x1={center - boxWidth * .28} x2={center + boxWidth * .28} y1={y(low)} y2={y(low)} stroke={color} />
          <line x1={center - boxWidth * .28} x2={center + boxWidth * .28} y1={y(high)} y2={y(high)} stroke={color} />
          <rect x={left} y={y(row.q3)} width={boxWidth} height={Math.max(1, y(row.q1) - y(row.q3))} fill="#d6efed" stroke={color} />
          <line x1={left} x2={left + boxWidth} y1={y(row.median)} y2={y(row.median)} stroke={color} strokeWidth="2" />
          <circle cx={center} cy={y(row.mean)} r="3" fill="#d05a32" />
          {outliers.map((value, outlierIndex) => <circle key={outlierIndex} cx={center} cy={y(value)} r="2.5" fill="#fff" stroke={color}><title>{`${row.month} ${outlierIndex + 1}: ${formatMeasurement(value, 3)} m³/m³`}</title></circle>)}
          <text x={center} y={height - 24} textAnchor="middle" fontSize="10" fill="#69756f">{row.month}</text>
        </g>;
      })}
    </svg>}
  </div>;
}

export function SoilProfileChart({ data, seasons, layers, showHoverHint = true }: {
  data: SoilMoistureResult["seasonal"];
  seasons: SoilMoistureResult["seasons"];
  layers: { key: SoilLayerKey; label: string; depthCm: number }[];
  showHoverHint?: boolean;
}) {
  const seasonOrder = new Map(seasons.map((season, index) => [season.id, index]));
  const rows = [...data].sort((a, b) => a.year - b.year
    || (seasonOrder.get(a.season) ?? Number.MAX_SAFE_INTEGER) - (seasonOrder.get(b.season) ?? Number.MAX_SAFE_INTEGER));
  const left = 100, right = 12, top = 38, plotHeight = 210, bottom = 54, width = 1000;
  const height = top + plotHeight + bottom;
  const columnWidth = rows.length ? (width - left - right) / rows.length : width - left - right;
  const values = rows.flatMap(row => layers.flatMap(layer => {
    const value = row[layer.key];
    return typeof value === "number" && Number.isFinite(value) ? [value] : [];
  }));
  const maximum = values.length ? Math.max(...values) : 0;
  const palette = ["#8c510a", "#d8b365", "#f6e8c3", "#c7eae5", "#5ab4ac", "#01665e"];
  const colorForValue = (value: number) => {
    const scaled = maximum > 0 ? Math.max(0, Math.min(1, value / maximum)) * (palette.length - 1) : 0;
    const index = Math.floor(scaled), fraction = scaled - index;
    const from = palette[index], to = palette[Math.min(index + 1, palette.length - 1)];
    const channel = (hex: string, offset: number) => parseInt(hex.slice(offset, offset + 2), 16);
    const blended = [1, 3, 5].map(offset => Math.round(channel(from, offset) + (channel(to, offset) - channel(from, offset)) * fraction));
    return `rgb(${blended.join(",")})`;
  };
  const legendGradient = `linear-gradient(90deg, ${palette.map((color, index) => `${color} ${index / (palette.length - 1) * 100}%`).join(", ")})`;
  let depthOffset = 0;
  const depthBands = layers.map(layer => {
    const band = { ...layer, y: top + depthOffset, height: plotHeight * layer.depthCm / 100 };
    depthOffset += band.height;
    return band;
  });
  const years = [...new Set(rows.map(row => row.year))];
  return <div className="soil-heatmap-scroll">
    <svg viewBox={`0 0 ${width} ${height}`} data-scale-max={maximum} role="img" aria-label="Soil-moisture heatmap across all years and seasons">
      <text x="15" y={top + plotHeight / 2} textAnchor="middle" transform={`rotate(-90 15 ${top + plotHeight / 2})`} fontSize="11" fill="#506057">Depth (cm)</text>
      <text x={left + (width - left - right) / 2} y={height - 4} textAnchor="middle" fontSize="11" fill="#506057">Year-Season</text>
      {years.map(year => {
        const indexes = rows.flatMap((row, index) => row.year === year ? [index] : []);
        const center = left + (indexes[0] + indexes[indexes.length - 1] + 1) * columnWidth / 2;
        const boundary = left + indexes[0] * columnWidth;
        return <g key={year}>{indexes.length * columnWidth >= 28 && <text x={center} y="16" textAnchor="middle" fontSize="12" fontWeight="600" fill="#33433b">{year}</text>}
          {indexes.length > 0 && <line x1={boundary} x2={boundary} y1="22" y2={top + plotHeight} stroke="#cbd5cf" strokeDasharray="2 3" />}</g>;
      })}
      {depthBands.map(layer => {
        const center = layer.y + layer.height / 2;
        return <g key={layer.key}>
          <text x={left - 8} y={center + 4} textAnchor="end" fontSize="11" fill="#506057">{layer.label}</text>
          {rows.map((row, index) => {
            const value = row[layer.key];
            const validValue = typeof value === "number" && Number.isFinite(value) ? value : null;
            const cellGap = Math.min(2, columnWidth * .08);
            const x = left + index * columnWidth + cellGap, cellWidth = columnWidth - cellGap * 2;
            return <MissingDataHint key={`${row.year}-${row.season}-${layer.key}`}
              label={`${row.year} ${row.season} · ${layer.label}`} reason="No data." disabled={validValue != null}>
              {validValue != null && <title>{`${row.year} ${row.season} · ${layer.label}: ${formatMeasurement(validValue, 3)} m³/m³`}</title>}
              <rect className="soil-heatmap-cell" data-year={row.year} data-season={row.season} data-layer={layer.key}
                data-value={validValue ?? ""} x={x} y={layer.y} width={cellWidth} height={layer.height}
                fill={validValue == null ? "#e4e9e6" : colorForValue(validValue)} stroke="#fff" strokeWidth="1" />
              {validValue == null && cellWidth >= 8 && layer.height >= 8 && <path d={`M${x + 2},${layer.y + 2}l${cellWidth - 4},${layer.height - 4} M${x + cellWidth - 2},${layer.y + 2}l-${cellWidth - 4},${layer.height - 4}`}
                stroke="#8a9690" strokeWidth="1" pointerEvents="none" />}
            </MissingDataHint>;
          })}
        </g>;
      })}
      {rows.map((row, index) => columnWidth >= 22 ? <text key={`${row.year}-${row.season}`} x={left + index * columnWidth + columnWidth / 2}
        y={top + plotHeight + 18} textAnchor="middle" fontSize="11" fill="#506057">{row.season}</text> : null)}
    </svg>
    <div className="soil-heatmap-legend" aria-label="Soil moisture color scale">
      <span>0.00</span><i style={{ background: legendGradient }} /><span>{formatMeasurement(maximum, 3)} m³/m³</span>
    </div>
    <div className="muted" style={{ fontSize: 10, textAlign: "center" }}>Crossed cells = no data{showHoverHint ? "; hover for reason" : ""}.</div>
  </div>;
}

export default function ClimatologyPanel({ geometry, startYear, endYear, runId }: { geometry: any; startYear: number | ""; endYear: number | ""; runId?: string }) {
  const [parameter, setParameter] = useState("precipitation");
  const [soilLayer, setSoilLayer] = useState<SoilLayerKey>("soil_moisture_0_7cm");
  const [result, setResult] = useState<ClimateResult | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const requestId = useRef(0);
  const startDate = startYear === "" ? "" : `${startYear}-01-01`, endDate = endYear === "" ? "" : `${endYear}-12-31`;
  const selected = CLIMATE_PARAMETERS.find(item => item.id === parameter);
  const load = useCallback(async () => {
    const id = ++requestId.current;
    if (!geometry || !startDate || !endDate) { setResult(null); setBusy(false); setError(""); return; }
    setBusy(true); setError("");
    try {
      const data = await analyzeClimate<ClimateResult>({
        geometry, start_date: startDate, end_date: endDate, ...(runId ? { run_id: runId } : {}),
      });
      if (id === requestId.current) {
        setResult(data);
      }
    } catch (reason) {
      if (id === requestId.current) { setError(reason instanceof Error ? reason.message : "Could not load Open-Meteo climate data."); setResult(null); }
    } finally { if (id === requestId.current) setBusy(false); }
  }, [geometry, startDate, endDate, runId]);
  useEffect(() => { void load(); return () => { requestId.current += 1; }; }, [load]);

  const rainfall = parameter === "precipitation";
  const climateSource = rainfall ? result?.sources.precipitation : result?.sources.temperature;
  const allMonthly = completeMonthlyTimeline(result?.monthly ?? [], result?.start_date, result?.end_date);
  const rainfallMonthly = withThreeMonthAverage(allMonthly.map(row => ({
    ...row,
    chart_precipitation_mm: row.precipitation_mm ?? 0,
    chart_missing_precipitation: row.precipitation_mm == null ? 0 : null,
  })), row => row.precipitation_mm);
  const temperatureMonthly = allMonthly.map(row => {
    const hasTemperature = row.temperature_c != null || row.temperature_max_c != null || row.temperature_min_c != null;
    return {
      ...row,
      chart_missing_temperature: hasTemperature ? null : 0,
    };
  });
  const rainfallClimatology = completeCalendarMonths(result?.monthly_climatology ?? [], (month, month_number) => ({
    month, month_number, rainfall_mm: 0, min_mm: 0, q1_mm: 0, median_mm: 0, q3_mm: 0, max_mm: 0,
    years: 0, samples: 0, observations: [], status_reason: `No complete monthly rainfall values were available for ${month} in the selected years.`,
  }));
  const temperatureClimatology = completeCalendarMonths(result?.temperature_climatology ?? [], (month, month_number) => ({
    month, month_number, temperature_c: 0, min_c: 0, q1_c: 0, median_c: 0, q3_c: 0, max_c: 0,
    min_daily_c: null, max_daily_c: null, years: 0, observations: [],
    status_reason: `No complete monthly temperature values were available for ${month} in the selected years.`,
  }));
  const annualRainfall = result?.annual.filter(row => row.precipitation_total_mm != null) ?? [];
  const annualTemperature = result?.annual.filter(row => row.mean_2m_temperature_c != null) ?? [];
  const average = (values: number[]) => values.length ? values.reduce((total, value) => total + value, 0) / values.length : null;
  const period = (years: number[]) => years.length ? `${years[0]}–${years[years.length - 1]}` : "—";
  const rainfallAverage = average(annualRainfall.map(row => row.precipitation_total_mm!));
  const temperatureAverage = average(annualTemperature.map(row => row.mean_2m_temperature_c!));
  const currentRainfall = annualRainfall[annualRainfall.length - 1];
  const baselineRainfall = annualRainfall[0];
  const currentTemperature = annualTemperature[annualTemperature.length - 1];
  const baselineTemperature = annualTemperature[0];
  const rainfallAnomaly = annualRainfall.length > 1 && currentRainfall && baselineRainfall
    ? currentRainfall.precipitation_total_mm! - baselineRainfall.precipitation_total_mm!
    : null;
  const rainfallAnomalyPct = rainfallAnomaly != null && baselineRainfall?.precipitation_total_mm
    ? rainfallAnomaly / baselineRainfall.precipitation_total_mm * 100
    : null;
  const temperatureAnomaly = annualTemperature.length > 1 && currentTemperature && baselineTemperature
    ? currentTemperature.mean_2m_temperature_c! - baselineTemperature.mean_2m_temperature_c!
    : null;
  const driestMonth = result?.monthly_climatology.length
    ? result.monthly_climatology.reduce((driest, month) => month.rainfall_mm < driest.rainfall_mm ? month : driest)
    : null;
  const wettestMonth = result?.monthly_climatology.length
    ? result.monthly_climatology.reduce((wettest, month) => month.rainfall_mm > wettest.rainfall_mm ? month : wettest)
    : null;
  const hottestMonth = result?.temperature_climatology.length
    ? result.temperature_climatology.reduce((hottest, month) => month.temperature_c > hottest.temperature_c ? month : hottest)
    : null;
  const coldestMonth = result?.temperature_climatology.length
    ? result.temperature_climatology.reduce((coldest, month) => month.temperature_c < coldest.temperature_c ? month : coldest)
    : null;
  const soil = result?.soil_moisture;
  const soilLayers: { key: SoilLayerKey; label: string; color: string }[] = [
    { key: "soil_moisture_0_7cm", label: "0–7 cm", color: "#33928a" },
    { key: "soil_moisture_7_28cm", label: "7–28 cm", color: "#33928a" },
    { key: "soil_moisture_28_100cm", label: "28–100 cm", color: "#33928a" },
    { key: "soil_moisture_0_100cm", label: "0–100 cm", color: "#33928a" },
  ];
  const selectedSoilLayer = soilLayers.find(layer => layer.key === soilLayer) ?? soilLayers[0];
  const monthNames = MONTH_NAMES;
  const soilMoistureByMonth = new Map<number, { weightedTotal: number; weight: number }>();
  for (const row of soil?.monthly ?? []) {
    const value = row[`${soilLayer}_mean`];
    const areaDays = row[`${soilLayer}_valid_area_days`];
    if (row.is_partial || typeof value !== "number" || typeof areaDays !== "number" || areaDays <= 0) continue;
    const aggregate = soilMoistureByMonth.get(row.month_number) ?? { weightedTotal: 0, weight: 0 };
    aggregate.weightedTotal += value * areaDays;
    aggregate.weight += areaDays;
    soilMoistureByMonth.set(row.month_number, aggregate);
  }
  const soilMonthlyAverages = [...soilMoistureByMonth.entries()]
    .map(([month_number, aggregate]) => ({ month_number, mean: aggregate.weightedTotal / aggregate.weight }))
    .sort((a, b) => a.month_number - b.month_number);
  const wettestSoilMonth = soilMonthlyAverages.reduce<(typeof soilMonthlyAverages)[number] | null>(
    (wettest, month) => !wettest || month.mean > wettest.mean ? month : wettest, null);
  const driestSoilMonth = soilMonthlyAverages.reduce<(typeof soilMonthlyAverages)[number] | null>(
    (driest, month) => !driest || month.mean < driest.mean ? month : driest, null);
  const annualSelectedMoisture = (soil?.annual ?? [])
    .filter(row => typeof row[soilLayer] === "number")
    .sort((a, b) => a.year - b.year);
  const currentSelectedMoisture = annualSelectedMoisture[annualSelectedMoisture.length - 1];
  const baselineSelectedMoisture = annualSelectedMoisture[0];
  const selectedMoistureAnomaly = annualSelectedMoisture.length > 1
    ? Number(currentSelectedMoisture[soilLayer]) - Number(baselineSelectedMoisture[soilLayer])
    : null;
  const averageSelectedMoisture = {
    soil_moisture_0_7cm: soil?.summary.surface_average,
    soil_moisture_7_28cm: soil?.summary.middle_layer_average,
    soil_moisture_28_100cm: soil?.summary.deep_average,
    soil_moisture_0_100cm: soil?.summary.profile_average,
  }[soilLayer] ?? null;
  const soilDistribution = completeCalendarMonths(soil?.monthly_distributions[soilLayer] ?? [], month => ({
    month, month_number: MONTH_NAMES.indexOf(month) + 1, observations: [], mean: 0, min: 0, q1: 0, median: 0, q3: 0, max: 0, samples: 0,
    status_reason: `No complete-year soil-moisture observations were available for ${month} at this depth.`,
  }));
  return <section className="climatology-panel" aria-label="Climatology modules">
    <div className="climate-parameters" role="tablist" aria-label="Climate parameter">
      {CLIMATE_PARAMETERS.map(tab => <button key={tab.id} role="tab" aria-selected={parameter === tab.id} className={parameter === tab.id ? "selected" : ""} onClick={() => setParameter(tab.id)}>{tab.label}</button>)}
    </div>
    {busy && <p className="muted climate-note" role="status">Loading Open-Meteo daily climate and soil-moisture data for the selected AOI and years…</p>}
    {error && <p className="err climate-note" role="alert">{error}</p>}
    {!geometry && <p className="muted climate-note">Define an AOI using the map or existing AOI controls to view climatology.</p>}
    {geometry && (startYear === "" || endYear === "") && <p className="muted climate-note">Select a global vegetation year range to view climatology.</p>}
    
  
    {(parameter === "precipitation" || parameter === "temperature") && result && selected && <>
      <div className="kpis climate-kpis">
        {rainfall ? <>
          <div className="kpi"><b>{rainfallAverage == null ? "—" : `${formatMeasurement(rainfallAverage)} mm/year`}</b><span>Average annual rainfall ({period(annualRainfall.map(row => row.year))})</span></div>
          <div className="kpi"><b>{rainfallAnomaly == null ? "—" : `${rainfallAnomaly > 0 ? "+" : ""}${formatMeasurement(rainfallAnomaly)} mm${rainfallAnomalyPct == null ? "" : ` · ${rainfallAnomalyPct > 0 ? "+" : ""}${formatMeasurement(rainfallAnomalyPct, 1)}%`}`}</b><span>{currentRainfall && baselineRainfall ? `${currentRainfall.year} vs base year ${baselineRainfall.year} (${formatMeasurement(baselineRainfall.precipitation_total_mm!)} mm)` : "Annual rainfall anomaly; requires two complete years"}</span></div>
          <div className="kpi"><b>{wettestMonth == null ? "—" : `${rawMeasurement(wettestMonth.rainfall_mm)} mm · ${wettestMonth.month}`}</b><span>Wettest calendar month average</span></div>
          <div className="kpi"><b>{driestMonth == null ? "—" : `${rawMeasurement(driestMonth.rainfall_mm)} mm · ${driestMonth.month}`}</b><span>Driest calendar month average</span></div>
          
        </> : <>
          <div className="kpi"><b>{temperatureAverage == null ? "—" : `${formatMeasurement(temperatureAverage)} °C`}</b><span>Annual mean temperature ({period(annualTemperature.map(row => row.year))})</span></div>
          <div className="kpi"><b>{temperatureAnomaly == null ? "—" : `${temperatureAnomaly > 0 ? "+" : ""}${formatMeasurement(temperatureAnomaly)} °C`}</b><span>{currentTemperature && baselineTemperature ? `${currentTemperature.year} vs base year ${baselineTemperature.year} (annual mean ${formatMeasurement(baselineTemperature.mean_2m_temperature_c!)} °C)` : "Annual temperature anomaly; requires two complete years"}</span></div>
          <div className="kpi"><b>{hottestMonth == null ? "—" : `${rawMeasurement(hottestMonth.temperature_c)} °C · ${hottestMonth.month}`}</b><span>Hottest month (average monthly temperature)</span></div>
          <div className="kpi"><b>{coldestMonth == null ? "—" : `${rawMeasurement(coldestMonth.temperature_c)} °C · ${coldestMonth.month}`}</b><span>Coldest month (average monthly temperature)</span></div>
          
        </>}
      </div>
      {rainfall ? <>
        <ExpandableChart className="chartbox climate-chart" title="Monthly | Precipitation Trend (mm/month)"><h4>Monthly | Precipitation Trend (mm/month)</h4>
          <div className="chart-expandable-plot" style={{ height: 280 }}><ResponsiveContainer><ComposedChart data={rainfallMonthly}><CartesianGrid stroke="#dfe6e0" strokeDasharray="3 3" vertical={false} /><XAxis dataKey="month" tick={{ fontSize: 10, fill: "#69756f" }} minTickGap={18} height={45} label={chartXAxisLabel("Year-Month")} /><YAxis width={85} label={chartYAxisLabel("Precipitation (mm/month)")} {...niceAxisProps(rainfallMonthly.flatMap(row => [row.precipitation_mm, row.moving_average]))} tick={{ fontSize: 11, fill: "#69756f" }} /><Tooltip shared={false} content={<ClimateChartTooltip parameter="precipitation" />} />
            <YAxis yAxisId="missing" hide domain={[0, 1]} />
            <Bar dataKey="precipitation_mm" name="Rainfall" fill={selected.chart.color} isAnimationActive={false} />
            <MovingAverageLine />
            <Scatter isAnimationActive={false} yAxisId="missing" dataKey="chart_missing_precipitation" name="No data" shape={<MissingClimatePoint parameter="precipitation" />} fill="#7b8780" />
          </ComposedChart></ResponsiveContainer></div>
          
          <MovingAverageLegend />
          <small className="muted">Partial months are shown only for their available days and are included in the moving average.</small>
        </ExpandableChart>
        <ExpandableChart className="chartbox climate-chart" title="Monthly | Precipitation Distribution (mm/month)"><h4>Monthly | Precipitation Distribution (mm/month)</h4>
          <MonthlyBoxPlot data={rainfallClimatology.map(row => ({ month: row.month, mean: row.rainfall_mm, min: row.min_mm, q1: row.q1_mm, median: row.median_mm, q3: row.q3_mm, max: row.max_mm, samples: row.samples, observations: row.observations, status_reason: row.status_reason }))} color={selected.chart.color} unit="mm/month" />
          <div className="boxplot-legend"><span>Whiskers: Tukey 1.5×IQR · box: Q1–Q3 · line: median · red dot: mean · circle: outliers</span></div>
        </ExpandableChart>
      </> : <><ExpandableChart className="chartbox climate-chart" title="Monthly | Temperature Trend (°C)"><h4>Monthly | Temperature Trend (°C)</h4>
          <div className="chart-expandable-plot" style={{ height: 280 }}><ResponsiveContainer><ComposedChart data={temperatureMonthly}><CartesianGrid stroke="#dfe6e0" strokeDasharray="3 3" vertical={false} /><XAxis dataKey="month" tick={{ fontSize: 10, fill: "#69756f" }} minTickGap={18} height={45} label={chartXAxisLabel("Year-Month")} /><YAxis width={85} label={chartYAxisLabel("Temperature (°C)")} {...niceAxisProps(temperatureMonthly.flatMap(row => CLIMATE_TEMPERATURE_SERIES.map(series => (row as Record<string, any>)[series.key])), { includeZero: false })} tick={{ fontSize: 11, fill: "#69756f" }} /><Tooltip shared={false} content={<ClimateChartTooltip parameter="temperature" />} />
            {CLIMATE_TEMPERATURE_SERIES.map(series => <Line isAnimationActive={false} key={series.key} dataKey={series.key} name={series.label} stroke={series.color} strokeWidth={series.width} dot={series.key === "temperature_c" ? { r: 3 } : false} connectNulls={false} />)}
            <YAxis yAxisId="missing" hide domain={[0, 1]} />
            <Scatter isAnimationActive={false} yAxisId="missing" dataKey="chart_missing_temperature" name="No data" shape={<MissingClimatePoint parameter="temperature" />} fill="#7b8780" />
          </ComposedChart></ResponsiveContainer></div>
        
        <small className="muted">Partial months are shown only for their available days.</small>
      </ExpandableChart><ExpandableChart className="chartbox climate-chart" title="Monthly | Temperature Distribution (°C)"><h4>Monthly | Temperature Distribution (°C)</h4>
        <MonthlyBoxPlot data={temperatureClimatology.map(row => ({ month: row.month, mean: row.temperature_c, min: row.min_c, q1: row.q1_c, median: row.median_c, q3: row.q3_c, max: row.max_c, samples: row.years, observations: row.observations, status_reason: row.status_reason }))} color={selected.chart.color} unit="°C" />
        <div className="boxplot-legend"><span>Whiskers: Tukey 1.5×IQR · box: Q1–Q3 · line: median · red dot: mean · circle: outliers</span></div>
      </ExpandableChart></>}
      {climateSource && <div className="climate-method"><b>Source</b><p><a href={climateSource.resource} target="_blank" rel="noreferrer">{climateSource.name}</a> · {climateSource.dataset} · {rawMeasurement(climateSource.resolution_km)} km · {climateSource.methodology} · <a href={climateSource.attribution_url} target="_blank" rel="noreferrer">Open-Meteo, CC BY 4.0</a></p></div>}
    </>}
    {parameter === "soil_moisture" && result && soil && <>
      <div className="soil-layer-tabs" role="tablist" aria-label="Soil distribution depth layer">
        {soilLayers.map(layer => <button key={layer.key} type="button" role="tab" aria-selected={soilLayer === layer.key}
          className={soilLayer === layer.key ? "selected" : ""} onClick={() => setSoilLayer(layer.key)}>{layer.label}</button>)}
      </div>
      <div className="kpis climate-kpis soil-kpis">
        <div className="kpi"><b>{averageSelectedMoisture == null ? "—" : `${formatMeasurement(averageSelectedMoisture, 3)} m³/m³`}</b><span>Average soil moisture · {selectedSoilLayer.label} ({startYear}–{endYear})</span></div>
        <div className="kpi"><b>{selectedMoistureAnomaly == null ? "—" : `${selectedMoistureAnomaly > 0 ? "+" : ""}${formatMeasurement(selectedMoistureAnomaly, 3)} m³/m³`}</b><span>{currentSelectedMoisture && baselineSelectedMoisture ? `${currentSelectedMoisture.year} vs base year ${baselineSelectedMoisture.year} (annual mean ${formatMeasurement(Number(baselineSelectedMoisture[soilLayer]), 3)} m³/m³ · ${selectedSoilLayer.label})` : `Annual soil-moisture change · ${selectedSoilLayer.label}; requires two years with data`}</span></div>
        <div className="kpi"><b>{wettestSoilMonth == null ? "—" : `${formatMeasurement(wettestSoilMonth.mean, 3)} m³/m³ · ${monthNames[wettestSoilMonth.month_number - 1]}`}</b><span>Wettest soil-moisture month · {selectedSoilLayer.label}</span></div>
        <div className="kpi"><b>{driestSoilMonth == null ? "—" : `${formatMeasurement(driestSoilMonth.mean, 3)} m³/m³ · ${monthNames[driestSoilMonth.month_number - 1]}`}</b><span>Driest soil-moisture month · {selectedSoilLayer.label}</span></div>
      </div>
      <ExpandableChart className="chartbox climate-chart soil-chart" title="Monthly | Soil-Moisture Distribution (m³/m³)">
        <div className="climate-module-head"><div><h4>Monthly | Soil-Moisture Distribution (m³/m³)</h4><p>Each month’s distribution uses complete-year AOI monthly means across the selected period.</p></div></div>
        <SoilMoistureBoxPlot data={soilDistribution} color={soilLayers.find(layer => layer.key === soilLayer)?.color ?? "#378a58"} layerLabel={soilLayers.find(layer => layer.key === soilLayer)?.label ?? "soil"} />
        <div className="boxplot-legend"><span>Whiskers: Tukey 1.5×IQR · box: Q1–Q3 · line: median · red dot: mean · circle: outliers</span></div>
      </ExpandableChart>
      <ExpandableChart className="chartbox climate-chart soil-chart" title="Seasonal | Soil-moisture by Depth (m³/m³)">
        <div className="climate-module-head"><div><h4>Seasonal | Soil-moisture by Depth (m³/m³)</h4><p>All selected years and seasons. Vertical band height represents layer depth; color represents average moisture.</p></div></div>
        {soil.seasonal.length ? <SoilProfileChart data={soil.seasonal} seasons={soil.seasons} layers={[
          { key: "soil_moisture_0_7cm", label: "0–7 cm", depthCm: 7 },
          { key: "soil_moisture_7_28cm", label: "7–28 cm", depthCm: 21 },
          { key: "soil_moisture_28_100cm", label: "28–100 cm", depthCm: 72 },
        ]} /> : <p className="muted climate-note">No seasonal rows are available for this period.</p>}
      </ExpandableChart>
      <div className="climate-method"><b>Source</b><p><a href={soil.source.resource} target="_blank" rel="noreferrer">{soil.source.name}</a> · {soil.source.dataset} · {rawMeasurement(soil.source.resolution_km)} km · <a href={soil.source.attribution_url} target="_blank" rel="noreferrer">Open-Meteo, CC BY 4.0</a></p><p>{soil.methodology}</p></div>
      {soil.summary.profile_average == null && <p className="muted climate-note">No valid soil-moisture observations are available for this AOI and selected period.</p>}
    </>}
    {!busy && !error && geometry && result && parameter !== "soil_moisture" && !result.monthly.length && <p className="muted climate-note">No climate observations are available for this AOI and global year range.</p>}
  </section>;
}
