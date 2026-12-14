import { useCallback, useContext, useEffect, useRef, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, Cell, ComposedChart, Line, LineChart, ReferenceArea, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { YAxisTickContentProps } from "recharts";
import { downloadReportPdf, get, post } from "../api";
import { isMappableStation, renderLocator, renderReportMap } from "../lib/report-static-map";
import type { ReportMapContext, ReportMapMarker } from "../lib/report-static-map";
import { ReportMapResources } from "../lib/report-map-context";
import type { MapBasemap, MapResources } from "../lib/report-map-context";
import { useReportValue } from "../lib/use-report-value";
import { CLIMATE_CHART_COLORS, SEASON_PALETTES, VEGETATION_INTENSITY, WATER_INTENSITY, VEGETATION_MONTHLY_COVERAGE, WATER_MONTHLY_COVERAGE, groundwaterStationColor } from "../lib/report-palette";
import { CLIMATE_TEMPERATURE_SERIES, SOIL_MOISTURE_DEPTH_SERIES } from "../lib/chart-config";
import { chartXAxisLabel, chartYAxisLabel, intensityAxisProps, reportNumber, UNIT_SPACE } from "../lib/format";
import { DATASETS, LITERATURE, MODULE_LITERATURE_IDS, REPORT_CREDITS as SOURCES, findSource } from "../lib/references";
import { groundwaterAxis, monthIndex, monthLabel, monthTimeAxis, splitSeriesAtGaps } from "../lib/groundwater-axis";
import { RUNOFF_HIGH_COLOR, RUNOFF_LOW_COLOR, runoffAreaRange } from "../lib/runoff";
import type { CatchmentFeature, RunoffNetwork } from "./MapView";
import MapFurniture from "./MapFurniture";
import { MonthlyBoxPlot, SoilMoistureBoxPlot, SoilProfileChart } from "./ClimatologyPanel";
import { MovingAverageLine, withThreeMonthAverage } from "./MovingAverage";
import { AreaProfileSankey } from "./AreaProfilePanel";
import { WaterCycleSeasonsChart, processWaterCycle } from "./WaterCycleSeasonsChart";
import { CROP_SEASONS, WATER_CYCLE_COLORS, meanOver, stageMonths } from "../lib/water-cycle-seasons";
import { Histogram, RunoffHistogram, slopeColor, statisticMarkers, wetnessBinStops } from "./TerrainResults";
import type { SlopeLegend, WetnessLegend } from "./TerrainResults";
import "./SummaryReport.css";

/* =====================================================================
   TerraPulse Regional Environmental Assessment report
   - All narrative is derived from the report payload (no fabricated values).
   - Observation → Interpretation → Planning relevance insight blocks.
   - Chapter-scoped numbering: ES.x (executive summary), 1.x … 8.x, A.x (annexes).
   ===================================================================== */

type Row = Record<string, any>;
type Module = { status: string; reason?: string | null; source?: Row; metrics?: Record<string, any>; coverage?: Row; analysis_id?: string; data?: Row };
type Report = {
  report_id: string; generated_at: string; schema_version?: string;
  period: { requested_start_year: number; requested_end_year: number; complete_calendar_years: number[] };
  aoi?: { geometry?: any; area_km2?: number; administrative_areas?: Record<string, string[]>; administrative_warnings?: string[] };
  modules: Record<string, Module>; groundwater?: Row;
  data_quality: { flags: Array<{ id: string; severity: string; message: string; modules: string[] }>; not_assessed: Array<{ module: string; status: string; reason: string }> };
  references: Array<{ id?: string; name: string; url?: string | null }>;
  findings?: Array<{ rule_id: string; evidence_type: string; confidence: string; confidence_reason?: string; observation: string }>;
  integrated_assessment?: Association[];
  water_cycle?: WaterCycle;
  water_anomalies?: WaterAnomalies;
  landscape_water?: LandscapeWater | null;
  crop_intensity?: CropIntensity | null;
  confidence_rules?: Array<{ rules: string; finding: string; basis: string; top: string; moderate: string; low: string }>;
  sector_priorities?: Array<{ sector: string; issue_and_location: string; evidence: string; rule_ids?: string[]; suggested_response: string; status: string; validation: string }>;
  cache: { hit: boolean };
};

type CropIntensitySummary = {
  has_cropland: boolean; map_year?: number; map_mask_year?: number; map_mask_fallback?: boolean; fallback_years: number[];
  land_cover_years: number[]; cropland_km2?: number; cropped_km2?: number; multi_season_km2?: number; fallow_km2?: number;
  cropping_intensity_pct?: number | null; vegetation_multi_season_km2?: number; multi_season_on_cropland_pct?: number | null;
  change?: { start_year: number; end_year: number; cropland_km2: number; multi_season_km2: number };
};
type CropIntensity = { annual: Row[]; summary: CropIntensitySummary; preview_url?: string };

type WaterCycleVariable = {
  key: string; label: string; unit: string; months_with_data: number; complete_cycle: boolean;
  peak_month: string; trough_month: string; peak_index: number; trough_index: number; lag_after_rain_peak_months: number | null;
};
type WaterAnomalyRow = {
  key: string; label: string; unit: string; mode: "pct" | "abs"; mean: number;
  values: Record<string, number>; anomalies: Record<string, number>; trend_per_year: number | null;
  n_years: number; highest_year: number; lowest_year: number;
};
type WaterAnomalies = { years: number[]; rows: WaterAnomalyRow[]; note?: string };
type WaterCycle = { months: Row[]; variables: WaterCycleVariable[]; rain_peak_index: number | null; note?: string };

type Association = {
  combination: string; what_data_show: string; evidence_type: string; spatial_reference: string; confidence: string; rule_ids: string[];
  test?: "temporal" | "interannual" | "spatial" | "none"; status?: "established" | "weak" | "not_established" | "insufficient_data" | "not_assessed";
  inference?: string; site_implication?: string; requirement?: string; method?: string; statistics?: Row;
};

type ReportProgress = { active: boolean; step: number; total: number; label: string; elapsed_s: number };

declare global { interface Window { __TERRAPULSE_REPORT_READY__?: boolean; __TERRAPULSE_REPORT_ERROR__?: string | null; __TERRAPULSE_REPORT_PENDING__?: number; } }

/** Static (print / PDF) rendering disables chart animation so captured frames are final. */
const STATIC_RENDER = typeof window !== "undefined" && window.location.pathname === "/report/print";
const ANIMATE = !STATIC_RENDER;

async function waitForReportAssets() {
  const deadline = Date.now() + 120000;
  await document.fonts.ready;
  do {
    while ((window.__TERRAPULSE_REPORT_PENDING__ ?? 0) > 0) {
      if (Date.now() > deadline) throw new Error("Timed out while preparing report maps.");
      await new Promise(resolve => window.setTimeout(resolve, 100));
    }
    await new Promise(resolve => window.setTimeout(resolve, 250));
  } while ((window.__TERRAPULSE_REPORT_PENDING__ ?? 0) > 0);
  await Promise.all(Array.from(document.images).map(image => image.decode().catch(() => undefined)));
}

function openIndexLists() {
  document.querySelectorAll<HTMLDetailsElement>(".report-index details").forEach(item => { item.open = true; });
}

const CHAPTERS = [
  ["ch-1", "1. Regional setting and approach"],
  ["ch-2", "2. Land cover, soils and geology"],
  ["ch-3", "3. Terrain and drainage"],
  ["ch-4", "4. Climate and soil moisture"],
  ["ch-5", "5. Vegetation"],
  ["ch-6", "6. Surface water and groundwater"],
  ["ch-7", "7. Integrated regional assessment"],
  ["ch-8", "8. Planning considerations"],
  ["annex", "Annexes: methods, limitations and supporting figures"],
] as const;

const NAV_ITEMS = [
  ["report-executive", "Summary"],
  ["report-ch-1", "Setting"],
  ["report-ch-2", "Land"],
  ["report-ch-3", "Terrain"],
  ["report-ch-4", "Climate"],
  ["report-ch-5", "Vegetation"],
  ["report-ch-6", "Water"],
  ["report-ch-7", "Synthesis"],
  ["report-ch-8", "Planning"],
  ["report-annex", "Annexes"],
] as const;

const FINDING_CHAPTERS: Record<string, string> = {
  LUC: "ch-2", TER: "ch-3", CLM: "ch-4", VEG: "ch-5", CRP: "ch-5", WAT: "ch-6", GWR: "ch-6",
};

const MODULE_TITLES: Record<string, string> = {
  area_profile: "Land, soils and geology", terrain: "Terrain and runoff", vegetation: "Vegetation",
  water: "Surface water", groundwater: "Groundwater", climate: "Climate and soil moisture",
};

const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const MONTH_FULL = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

const SEASON_SHORT: Record<string, string> = { WN: "Winter", SM: "Pre-monsoon", MO: "Monsoon", PM: "Post-monsoon" };
const SEASON_PHRASE: Record<string, string> = {
  WN: "winter (Jan–Feb)", SM: "the pre-monsoon summer (Mar–May)", MO: "the monsoon (Jun–Sep)", PM: "the post-monsoon season (Oct–Dec)",
};

const BRAND_LOGOS = {
  terrapulse: { src: "/logo.svg", name: "TerraPulse" },
  sattva: { src: "/Sattva_logo.png", name: "Sattva" },
} as const;

type IconName = "setting" | "land" | "terrain" | "climate" | "vegetation" | "water" | "synthesis" | "planning"
  | "annex" | "key" | "decision" | "data" | "insight" | "area" | "calendar" | "well" | "contents" | "summary";

const ICON_PATHS: Record<IconName, string[]> = {
  setting: ["M12 21s-6.5-5.6-6.5-10.5a6.5 6.5 0 0 1 13 0C18.5 15.4 12 21 12 21z", "M12 8.2a2.3 2.3 0 1 0 0 4.6 2.3 2.3 0 0 0 0-4.6z"],
  land: ["M12 3.5 3 8.2l9 4.7 9-4.7-9-4.7z", "M3 12.6l9 4.7 9-4.7", "M3 16.8l9 4.7 9-4.7"],
  terrain: ["M2.5 19.5 9 8.5l3.6 5.6 2.4-3.4 6.5 8.8z", "M7.6 11l1.4 1.6 1.4-1.4"],
  climate: ["M7 15.5a4 4 0 1 1 .9-7.9 5.2 5.2 0 0 1 9.9 1.3 3.3 3.3 0 0 1-.6 6.6z", "M8.5 18.5l-1 2", "M12.5 18.5l-1 2", "M16.5 18.5l-1 2"],
  vegetation: ["M5 19.5c0-8.3 5.7-14.5 14.5-14.5 0 8.6-6.2 14.5-14.5 14.5z", "M5 19.5l7.5-7.5"],
  water: ["M12 3.2s-6.2 7-6.2 11.1a6.2 6.2 0 0 0 12.4 0C18.2 10.2 12 3.2 12 3.2z", "M9 14.6a3 3 0 0 0 3 3"],
  synthesis: ["M9 4.6a5 5 0 1 0 0 10 5 5 0 0 0 0-10z", "M15 4.6a5 5 0 1 0 0 10 5 5 0 0 0 0-10z", "M12 9.6a5 5 0 1 0 0 10 5 5 0 0 0 0-10z"],
  planning: ["M9 3.5h6v3H9z", "M7 5H5v15.5h14V5h-2", "M8.8 13.2l2.2 2.2 4.4-4.4"],
  annex: ["M7 3h7.5L19 7.5V21H7z", "M14.5 3v4.5H19", "M10 12.5h6", "M10 16.5h6"],
  key: ["M9.2 18h5.6", "M10.2 21h3.6", "M12 3a6 6 0 0 0-3.6 10.8c.6.5 1 1.2 1 2V16h5.2v-.2c0-.8.4-1.5 1-2A6 6 0 0 0 12 3z"],
  decision: ["M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z", "M8.4 12.3l2.5 2.5 4.9-5"],
  data: ["M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z", "M12 11v5.2", "M12 7.6v.2"],
  insight: ["M10.8 4a6.8 6.8 0 1 0 0 13.6 6.8 6.8 0 0 0 0-13.6z", "M20 20l-4.4-4.4"],
  area: ["M4 4h16v16H4z", "M4 9.3h16", "M9.3 4v16"],
  calendar: ["M4 6h16v14H4z", "M4 10h16", "M8 3.5v4", "M16 3.5v4"],
  well: ["M5 9h14", "M7 9v11.5h10V9", "M9.5 5.5h5", "M12 5.5V9", "M10 14.5h4"],
  contents: ["M8 6.5h12", "M8 12h12", "M8 17.5h12", "M4 6.5h.1", "M4 12h.1", "M4 17.5h.1"],
  summary: ["M5 4h14v16H5z", "M8.5 8.5h7", "M8.5 12h7", "M8.5 15.5h4"],
};

function Icon({ name, size = 18, className }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg className={`report-icon${className ? ` ${className}` : ""}`} viewBox="0 0 24 24" width={size} height={size} fill="none" stroke="currentColor" strokeWidth={1.6} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      {ICON_PATHS[name].map((d, index) => <path key={index} d={d} />)}
    </svg>
  );
}

function BrandLogo({ src, name, className }: { src: string; name: string; className: string }) {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  return failedSrc === src
    ? <span className="report-brand-wordmark">{name}</span>
    : <img className={`report-brand-logo ${className}`} src={src} alt={name} onError={() => setFailedSrc(src)} />;
}

/* Cover illustration: stacked analysis layers (served from /public). Hidden if the file is missing. */
const COVER_ART_SRC = "/report-cover-art.webp";
function CoverArt() {
  const [failed, setFailed] = useState(false);
  if (failed) return null;
  return (
    <figure className="report-cover-art" aria-hidden="true">
      <img src={COVER_ART_SRC} alt="" onError={() => setFailed(true)} />
    </figure>
  );
}

/* ---------- Pure helpers (formatting & interpretation; no recalculated indicators) ---------- */

function basisPhrase(value: string) {
  const lower = String(value || "").toLowerCase();
  if (lower === "observed") return "Satellite observation";
  if (lower === "reanalysis") return "Climate reanalysis";
  if (lower === "regional") return "Regional station record";
  if (lower === "observed_rule_based") return "Satellite observation + terrain/spectral model";
  return "Terrain / spectral model";
}

function fmt(value: any, digits = 2): string {
  if (value == null || value === "") return "Not available";
  if (typeof value === "number" && Number.isFinite(value)) return reportNumber(value, digits);
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

function num(value: any): number | null {
  const n = typeof value === "number" ? value : value == null || value === "" ? NaN : Number(value);
  return Number.isFinite(n) ? n : null;
}

function rowsOf(value: any): Row[] {
  return Array.isArray(value) ? value.filter(item => item && typeof item === "object") : [];
}

function total(values: Array<number | null | undefined>): number {
  return values.reduce<number>((sum, value) => sum + (typeof value === "number" && Number.isFinite(value) ? value : 0), 0);
}

function average(values: Array<number | null | undefined>): number | null {
  const valid = values.filter((value): value is number => typeof value === "number" && Number.isFinite(value));
  return valid.length ? valid.reduce((a, b) => a + b, 0) / valid.length : null;
}

function share(part: number | null | undefined, whole: number | null | undefined): number | null {
  return part != null && whole != null && whole > 0 ? (part / whole) * 100 : null;
}

function pctText(value: number | null | undefined, digits = 1): string {
  return value == null || !Number.isFinite(value) ? "—" : `${fmt(value, digits)}%`;
}

function yearSpan(years: any): string | undefined {
  const list = (Array.isArray(years) ? years : []).map(Number).filter(Number.isFinite).sort((a, b) => a - b);
  if (!list.length) return undefined;
  return list[0] === list.at(-1) ? String(list[0]) : `${list[0]}–${list.at(-1)}`;
}

function plural(count: number | null | undefined, singular: string, pluralForm = `${singular}s`): string {
  return count === 1 ? singular : pluralForm;
}

/** Area text with a unit shift: m² below AREA_M2_BELOW_KM2, km² above; never a misleading "0 km²". */
const AREA_M2_BELOW_KM2 = 0.5;
export function areaText(value: number | null | undefined, digits = 2, signed = false): string {
  if (value == null || !Number.isFinite(value)) return "Not available";
  if (value === 0) return "0 km²";
  const sign = signed && value > 0 ? "+" : "";
  // Below half a square kilometre the km² figure loses its meaning ("0.03 km²"), so switch to m².
  if (Math.abs(value) < AREA_M2_BELOW_KM2) {
    const m2 = value * 1_000_000;
    if (Math.abs(m2) < 1) return `${value < 0 ? "-" : sign}<1 m²`;
    return `${sign}${reportNumber(Math.abs(m2) >= 1000 ? Math.round(m2 / 10) * 10 : Math.round(m2), 0)} m²`;
  }
  return `${sign}${fmt(value, digits)} km²`;
}

/** One unit for a whole chart axis or table column: m² when its largest area is below AREA_M2_BELOW_KM2. */
export function areaScale(values: Array<number | null | undefined>): { unit: "km²" | "m²"; factor: number } {
  const finite = values.map(value => Math.abs(Number(value))).filter(Number.isFinite);
  const largest = finite.length ? Math.max(...finite) : 0;
  return largest > 0 && largest < AREA_M2_BELOW_KM2 ? { unit: "m²", factor: 1_000_000 } : { unit: "km²", factor: 1 };
}
/** Copies rows with the named area keys multiplied by factor (no-op for km²). */
function scaleAreaRows<T extends Row>(rows: T[], keys: string[], factor: number): T[] {
  if (factor === 1) return rows;
  return rows.map(row => {
    const out: Row = { ...row };
    for (const key of keys) if (typeof row[key] === "number" && Number.isFinite(row[key])) out[key] = row[key] * factor;
    return out as T;
  });
}
/** Axis tick text: whole numbers for m², one decimal for km². */
const areaTick = (unit: string) => (value: number) => fmt(value, unit === "m²" ? 0 : 1);

function pctSmall(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  if (value > 0 && value < 0.1) return "<0.1%";
  return pctText(value);
}

/** "fine texture" -> "fine-texture soils"; "Rocky and Non-Soil" -> "rocky and non-soil ground". */
function soilPhrase(name: string): string {
  const lower = name.toLowerCase();
  return /soil/.test(lower) ? `${lower} ground` : `${lower} soils`;
}

function humanise(text: any): string {
  const value = String(text ?? "").replace(/[_-]+/g, " ").trim();
  return value ? value.charAt(0).toUpperCase() + value.slice(1) : "";
}

function lowerFirst(text: string): string {
  return /^[A-Z][a-z]/.test(text) ? text.charAt(0).toLowerCase() + text.slice(1) : text;
}

function slopeBounds(label: any): { lower: number; upper: number } {
  const text = String(label ?? "");
  const nums = (text.match(/\d+(\.\d+)?/g) ?? []).map(Number);
  if (/^\s*>/.test(text)) return { lower: nums[0] ?? 0, upper: Infinity };
  if (/^\s*</.test(text)) return { lower: 0, upper: nums[0] ?? 0 };
  return { lower: nums[0] ?? 0, upper: nums[1] ?? nums[0] ?? 0 };
}

function slopeContext(label: any): string {
  const { lower } = slopeBounds(label);
  if (lower >= 30) return "Very steep (≥30%)";
  if (lower >= 15) return "Steep (15–30%)";
  if (lower >= 8) return "Moderately sloping";
  if (lower >= 3) return "Gently sloping";
  return "Level to very gentle";
}

function textureBehaviour(name: string): string {
  if (/rock|lithic|non.?soil|stony|bedrock/i.test(name)) return "Shallow, stony profile with limited storage and rapid runoff";
  if (/fine|clay/i.test(name)) return "Holds moisture well; water percolates slowly";
  if (/medium|loam/i.test(name)) return "Water percolates at a moderate rate; holds some moisture";
  if (/coarse|sand/i.test(name)) return "Water percolates quickly; holds little moisture";
  return "Behaviour depends on local profile depth and texture";
}

function aquiferContext(name: string): string {
  if (/basalt|granite|gneiss|schist|charnockite|crystalline|quartzite/i.test(name)) {
    return `${name} is a hard-rock formation: groundwater storage depends on weathering and fracture zones that regional maps do not resolve, so well yields can vary sharply over short distances.`;
  }
  if (/alluv|sand|gravel/i.test(name)) {
    return `${name} has primary porosity and generally favours shallow recharge, though thickness and clay layering vary locally.`;
  }
  return `${name} defines the regional hydrogeological setting; local storage and yield require borehole verification.`;
}

function chapterForRules(ruleIds?: string[]): string | undefined {
  const prefix = ruleIds?.[0]?.split("-")[0];
  return prefix ? FINDING_CHAPTERS[prefix] : undefined;
}

function chapterTitle(id?: string): string | undefined {
  return CHAPTERS.find(([chapterId]) => chapterId === id)?.[1];
}

function cleanEvidence(text: any): string {
  return String(text ?? "").replace(/^[A-Z]{2,4}-\d+\s*·\s*/, "").trim();
}

function geometryExtent(geometry: any): { minLon: number; minLat: number; maxLon: number; maxLat: number } | null {
  let minLon = Infinity, minLat = Infinity, maxLon = -Infinity, maxLat = -Infinity;
  const visit = (coords: any) => {
    if (!Array.isArray(coords)) return;
    if (typeof coords[0] === "number" && typeof coords[1] === "number") {
      minLon = Math.min(minLon, coords[0]); maxLon = Math.max(maxLon, coords[0]);
      minLat = Math.min(minLat, coords[1]); maxLat = Math.max(maxLat, coords[1]);
      return;
    }
    coords.forEach(visit);
  };
  const walk = (geo: any) => {
    if (!geo) return;
    if (geo.type === "FeatureCollection") rowsOf(geo.features).forEach(feature => walk(feature.geometry));
    else if (geo.type === "Feature") walk(geo.geometry);
    else if (geo.type === "GeometryCollection") rowsOf(geo.geometries).forEach(walk);
    else visit(geo.coordinates);
  };
  walk(geometry);
  return Number.isFinite(minLon) ? { minLon, minLat, maxLon, maxLat } : null;
}

function coord(value: number, positive: string, negative: string) {
  return `${Math.abs(value).toFixed(4)}° ${value >= 0 ? positive : negative}`;
}

type AdminLevel = { level: string; label: string; names: string[] };

function adminLevels(areas?: Record<string, string[]>): AdminLevel[] {
  return Object.entries(areas ?? {})
    .filter(([, names]) => Array.isArray(names) && names.length)
    .map(([level, names]) => ({ level, label: humanise(level), names: [...new Set(names.map(String))] }));
}

function adminLocationLine(levels: AdminLevel[]): string {
  const matchers: Array<(level: string) => boolean> = [
    level => /sub.?district|tehsil|taluk|block|mandal/i.test(level),
    level => /district/i.test(level) && !/sub/i.test(level),
    level => /state|province/i.test(level),
    level => /country/i.test(level),
  ];
  return matchers.map(match => levels.find(item => match(item.level))?.names.join(", ")).filter(Boolean).join(", ");
}

function ReportTooltip({ active, payload, label, decode, formatLabel }: { active?: boolean; payload?: any[]; label?: ReactNode; decode?: (value: number) => number; formatLabel?: (label: number) => ReactNode }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="report-chart-tooltip">
      <b>{formatLabel && typeof label === "number" ? formatLabel(label) : label}</b>
      {payload.map((item: any) => (
        <div key={item.dataKey} style={{ color: item.color }}>
          {item.name}: {fmt(decode && typeof item.value === "number" ? decode(item.value) : item.value, 2)}
        </div>
      ))}
    </div>
  );
}

/* ---------- Editorial Policy Blocks ---------- */

function ChapterOpener({ num: label, title, scope, icon }: { num: string; title: string; scope: string; icon?: IconName }) {
  return (
    <header className="report-chapter-opener">
      <p className="report-chapter-number">{icon && <span className="report-chapter-icon"><Icon name={icon} size={16} /></span>}{label}</p>
      <h3>{title}</h3>
      <p className="report-chapter-scope">{scope}</p>
    </header>
  );
}

function KeyMessagesBox({ messages }: { messages: Array<string | null | undefined | false> }) {
  const shown = messages.filter((msg): msg is string => typeof msg === "string" && msg.trim().length > 0);
  if (!shown.length) return null;
  return (
    <aside className="report-box report-box-key" aria-label="Key messages">
      <div className="report-box-head"><Icon name="key" size={15} />Key messages</div>
      <ul className="report-key-list report-runner-text">
        {shown.slice(0, 4).map((msg, idx) => <li key={idx}>{msg}</li>)}
      </ul>
    </aside>
  );
}

function DecisionsBox({ lines }: { lines: Array<string | null | undefined | false> }) {
  const shown = lines.filter((line): line is string => typeof line === "string" && line.trim().length > 0);
  if (!shown.length) return null;
  return (
    <aside className="report-box report-box-decisions" aria-label="What this means for decisions">
      <div className="report-box-head"><Icon name="decision" size={15} />What this means for decisions</div>
      <ul className="report-decision-list report-runner-text">
        {shown.map((line, idx) => <li key={idx}>{line}</li>)}
      </ul>
    </aside>
  );
}

function DataNoteBox({ text, title = "Data note" }: { text: string; title?: string }) {
  return (
    <aside className="report-box report-box-data" aria-label={title}>
      <div className="report-box-head"><Icon name="data" size={15} />{title}</div>
      <p className="report-runner-text">{text}</p>
    </aside>
  );
}

/** Decisions and data note side by side at the end of a chapter (saves a near-empty trailing page). */
function ChapterClose({ children }: { children: ReactNode }) {
  return <div className="report-chapter-close">{children}</div>;
}

/** Three-level insight: what the data show → what it means → why a decision-maker should care. */
function InsightBlock({ observation, interpretation, relevance }: { observation?: ReactNode; interpretation?: ReactNode; relevance?: ReactNode }) {
  if (!observation) return null;
  return (
    <section className="report-insight" aria-label="Analytical insight">
      <dl>
        <div><dt><Icon name="insight" size={14} />Observation</dt><dd>{observation}</dd></div>
        {interpretation && <div><dt><Icon name="key" size={14} />Interpretation</dt><dd>{interpretation}</dd></div>}
        {relevance && <div><dt><Icon name="decision" size={14} />Planning relevance</dt><dd>{relevance}</dd></div>}
      </dl>
    </section>
  );
}

const ASSOCIATION_STATUS: Record<string, { label: string; tone: string }> = {
  established: { label: "Association supported", tone: "ok" },
  weak: { label: "Partial association", tone: "partial" },
  not_established: { label: "Not supported by the data", tone: "no" },
  insufficient_data: { label: "Insufficient data to test", tone: "na" },
  not_assessed: { label: "Not yet tested", tone: "na" },
};
const ASSOCIATION_TEST: Record<string, string> = {
  temporal: "Tested over time (monthly series)",
  interannual: "Tested over time (year to year)",
  spatial: "Tested spatially (pixel overlay)",
  none: "Not tested",
};

/** One cross-indicator association: evidence → inference → site meaning → what would strengthen it. */
function AssociationCard({ row }: { row: Association }) {
  const status = ASSOCIATION_STATUS[row.status ?? ""] ?? { label: "Described only", tone: "na" };
  const nextLabel = row.status === "established" || row.status === "weak" ? "Next step" : row.test === "temporal" ? "Why not mapped, and what would map it" : "What is needed to test it";
  return (
    <article className="report-association">
      <header>
        <h5>{row.combination}</h5>
        <span className={`report-assoc-status is-${status.tone}`}>{status.label}</span>
      </header>
      <p className="report-assoc-meta">
        {ASSOCIATION_TEST[row.test ?? "none"] ?? "Described only"} · {row.evidence_type} · Confidence: {humanise(row.confidence) || "—"}
      </p>
      <dl>
        <div><dt><Icon name="data" size={14} />What the data show</dt><dd>{row.what_data_show}</dd></div>
        {row.inference && <div><dt><Icon name="insight" size={14} />What we can infer</dt><dd>{row.inference}</dd></div>}
        {row.site_implication && <div><dt><Icon name="setting" size={14} />What it means for the site</dt><dd>{row.site_implication}</dd></div>}
        {row.requirement && <div><dt><Icon name="decision" size={14} />{nextLabel}</dt><dd>{row.requirement}</dd></div>}
      </dl>
      {row.method && <p className="report-assoc-method"><b>Method:</b> {row.method}</p>}
    </article>
  );
}

function ChartReading({ children }: { children?: ReactNode }) {
  if (!children) return null;
  return <p className="report-chart-reading">{children}</p>;
}

function FigureNotes({ note, source, sourceUrl, extraCredit }: {
  note?: string; source?: string; sourceUrl?: string; extraCredit?: ReactNode;
}) {
  if (!note && !source) return null;
  return (
    <div className="report-figure-meta">
      {note && <p className="report-figure-note"><strong>Note:</strong> {note}</p>}
      {source && (
        <p className="report-figure-source">
          <strong>Source:</strong>{" "}
          {sourceUrl ? <a href={sourceUrl} target="_blank" rel="noreferrer">{source}</a> : source}
          {extraCredit && <> · {extraCredit}</>}
        </p>
      )}
    </div>
  );
}

function ReportNav({ actions }: { actions?: ReactNode }) {
  const [active, setActive] = useState("");
  useEffect(() => {
    const targets = NAV_ITEMS.map(([id]) => document.getElementById(id)).filter((item): item is HTMLElement => !!item);
    if (!targets.length || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(entries => {
      const visible = entries.filter(entry => entry.isIntersecting).sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
      if (visible[0]) setActive(visible[0].target.id);
    }, { rootMargin: "-72px 0px -60% 0px" });
    targets.forEach(target => observer.observe(target));
    return () => observer.disconnect();
  }, []);
  return (
    <nav className="report-sticky-nav" aria-label="Report sections">
      {NAV_ITEMS.map(([id, label]) => (
        <a key={id} href={`#${id}`} className={active === id ? "is-active" : undefined} aria-current={active === id ? "location" : undefined}>{label}</a>
      ))}
      <a href="#report-top" className="report-back-top" aria-label="Back to top">Top ↑</a>
      {actions}
    </nav>
  );
}

/* ---------- Core Data & Visualization Components ---------- */

function MetricGrid({ title, values }: { title?: string; values: Array<[string, any, string?]> }) {
  const shown = values.filter(([, value]) => value !== undefined);
  if (!shown.length) return null;
  return (
    <>
      {title && <h5>{title}</h5>}
      <div className="report-metrics">
        {shown.map(([label, value, unit]) => (
          <div className="report-metric-line" key={label}>
            <span>{label}</span>
            <strong>{fmt(value)}{value != null && unit ? `${UNIT_SPACE}${unit}` : ""}</strong>
          </div>
        ))}
      </div>
    </>
  );
}

type GlanceItem = { label: string; value?: string | null; note?: string | null; icon?: IconName };

function GlanceStrip({ items }: { items: GlanceItem[] }) {
  const shown = items.filter(item => item.value && !/Not available/.test(item.value));
  if (!shown.length) return null;
  return (
    <dl className="report-glance-strip">
      {shown.map(item => (
        <div key={item.label}>
          <dt>{item.icon && <Icon name={item.icon} size={15} />}{item.label}</dt>
          <dd><strong>{item.value}</strong>{item.note && <span>{item.note}</span>}</dd>
        </div>
      ))}
    </dl>
  );
}

function MiniChart({ title, rows, xKey, yKey, xLabel, yLabel, unit, color = "#2c806b", kind = "line", colorBy, panelHeight, note, source, sourceUrl, reading }: {
  title: string; rows: Row[]; xKey: string; yKey: string; xLabel: string; yLabel: string; unit?: string; color?: string;
  kind?: "line" | "bar"; colorBy?: { key: string; palette: Record<string, string> }; panelHeight?: number;
  note?: string; source?: string; sourceUrl?: string; reading?: ReactNode;
}) {
  const data = rows.filter(row => typeof row[yKey] === "number" && Number.isFinite(row[yKey]));
  if (!data.length) return null;
  return (
    <figure className="report-chart">
      <figcaption>{title}{unit ? ` (${unit})` : ""}</figcaption>
      <div className={`report-chart-plot${panelHeight ? ` report-panel-${panelHeight}` : ""}`}>
        <ResponsiveContainer>
          <ComposedChart data={data} margin={{ top: 12, right: 20, bottom: 14, left: 6 }}>
            <CartesianGrid stroke="#e4e9e5" vertical={false} />
            <XAxis dataKey={xKey} height={45} label={chartXAxisLabel(xLabel)} tick={{ fontSize: 11, fill: "#69756f" }} minTickGap={28} tickMargin={8} interval="preserveStartEnd" tickFormatter={(value: any) => typeof value === "number" ? String(value) : value} />
            <YAxis width={85} label={chartYAxisLabel(yLabel)} tick={{ fontSize: 11, fill: "#69756f" }} tickFormatter={(value: number) => fmt(value, 2)} />
            <Tooltip content={<ReportTooltip />} />
            <Line dataKey={yKey} name={unit ?? title} stroke={color} strokeWidth={2.5} dot={data.length < 36} activeDot={{ r: 5 }} connectNulls={false} hide={kind === "bar"} isAnimationActive={ANIMATE} />
            {kind === "bar" && (
              <Bar dataKey={yKey} name={unit ?? title} fill={color} maxBarSize={22} isAnimationActive={ANIMATE}>
                {colorBy && data.map((row, index) => <Cell key={index} fill={colorBy.palette[String(row[colorBy.key])] ?? color} />)}
              </Bar>
            )}
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      {colorBy && (
        <div className="report-chart-legend">
          {Object.entries(colorBy.palette).map(([key, swatch]) => <span key={key}><i style={{ background: swatch }} />{SEASON_SHORT[key] ? `${SEASON_SHORT[key]} (${key})` : key}</span>)}
        </div>
      )}
      <ChartReading>{reading}</ChartReading>
      <FigureNotes note={note} source={source} sourceUrl={sourceUrl} />
    </figure>
  );
}

function MonthlyRainfallTrend({ rows, note, source, sourceUrl }: { rows: Row[]; note?: string; source?: string; sourceUrl?: string }) {
  const data = withThreeMonthAverage(rows as Array<Row & { month: string }>, row => row.precipitation_mm as number | null);
  if (!data.some(row => typeof row.precipitation_mm === "number")) return null;
  return (
    <figure className="report-chart report-chart-wide">
      <figcaption>Monthly precipitation and 3-month moving average (mm)</figcaption>
      <div className="report-chart-plot report-panel-230">
        <ResponsiveContainer>
          <ComposedChart data={data} margin={{ top: 12, right: 16, bottom: 14, left: 4 }}>
            <CartesianGrid stroke="#dfe6e0" vertical={false} />
            <XAxis dataKey="month" height={45} label={chartXAxisLabel("Year-Month")} tick={{ fontSize: 11, fill: "#69756f" }} minTickGap={28} />
            <YAxis width={85} label={chartYAxisLabel("Precipitation (mm/month)")} tick={{ fontSize: 11, fill: "#69756f" }} tickFormatter={(value: number) => fmt(value, 0)} />
            <Tooltip content={<ReportTooltip />} />
            <Bar dataKey="precipitation_mm" name="Monthly rainfall (mm)" fill={CLIMATE_CHART_COLORS.rainfall} maxBarSize={18} isAnimationActive={ANIMATE} />
            <MovingAverageLine />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <div className="report-chart-legend">
        <span><i style={{ background: CLIMATE_CHART_COLORS.rainfall }} />Monthly precipitation</span>
        <span><i className="report-moving-average-swatch" />3-month moving average</span>
      </div>
      <FigureNotes note={note} source={source} sourceUrl={sourceUrl} />
    </figure>
  );
}

function MonthlyTemperatureTrend({ rows, note, source, sourceUrl }: { rows: Row[]; note?: string; source?: string; sourceUrl?: string }) {
  if (!rows.some(row => typeof row.temperature_c === "number")) return null;
  return (
    <figure className="report-chart">
      <figcaption>Monthly temperature: mean, maximum and minimum (°C)</figcaption>
      <div className="report-chart-plot report-panel-260">
        <ResponsiveContainer>
          <ComposedChart data={rows} margin={{ top: 12, right: 16, bottom: 14, left: 4 }}>
            <CartesianGrid stroke="#dfe6e0" vertical={false} />
            <XAxis dataKey="month" height={45} label={chartXAxisLabel("Year-Month")} tick={{ fontSize: 11, fill: "#69756f" }} minTickGap={28} />
            <YAxis width={85} label={chartYAxisLabel("Temperature (°C)")} tick={{ fontSize: 11, fill: "#69756f" }} tickFormatter={(value: number) => fmt(value, 0)} />
            <Tooltip content={<ReportTooltip />} />
            {CLIMATE_TEMPERATURE_SERIES.map(series => (
              <Line key={series.key} dataKey={series.key} name={series.label} stroke={series.color} strokeWidth={series.width} dot={false} connectNulls={false} isAnimationActive={false} />
            ))}
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <div className="report-chart-legend">
        {CLIMATE_TEMPERATURE_SERIES.map(series => <span key={series.key}><i style={{ background: series.color }} />{series.label}</span>)}
      </div>
      <FigureNotes note={note} source={source} sourceUrl={sourceUrl} />
    </figure>
  );
}

function ClimateMonthlyBoxPlot({ title, data, color, unit, panelWidth, note, source, sourceUrl }: {
  title: string; data: Row[]; color: string; unit: string; panelWidth: number; note?: string; source?: string; sourceUrl?: string;
}) {
  if (!data.length) return null;
  return (
    <figure className="report-chart">
      <figcaption>{title}</figcaption>
      <MonthlyBoxPlot data={data as any} color={color} unit={unit} referenceWidth={panelWidth} />
      <FigureNotes note={note} source={source} sourceUrl={sourceUrl} />
    </figure>
  );
}

type CalendarMonth = { month: string; rain: number | null; sm0: number | null; sm1: number | null; sm2: number | null };
type RainSoilAlignment = {
  rows: CalendarMonth[]; peakRain: number | null; peakSoil: Array<number | null>;
  lags: Array<number | null>; layers: number[]; period?: string; completeYears: boolean;
};

const SOIL_LAYER_TOKENS = [/(^|_)0_7(cm)?(_|$)/, /(^|_)7_28(cm)?(_|$)/, /(^|_)28_100(cm)?(_|$)/];

/** Finds a soil-moisture value for a depth layer in a monthly row, tolerating the key naming used by the climate service. */
function soilLayerValue(row: Row | undefined, layer: number): number | null {
  if (!row) return null;
  const direct = SOIL_MOISTURE_DEPTH_SERIES[layer]?.key;
  if (direct && num(row[direct]) != null) return num(row[direct]);
  const token = SOIL_LAYER_TOKENS[layer];
  for (const [key, value] of Object.entries(row)) {
    const normalised = key.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/_to_/g, "_");
    if (/soil|moist|^sm_|_sm_|surface|middle|deep/.test(normalised) && token.test(normalised) && num(value) != null) return num(value);
  }
  return null;
}

export function alignRainfallSoilMoisture(climateMonthly: Row[], soilMonthly: Row[], completeYears: number[]): RainSoilAlignment | null {
  const byMonth = (data: Row[]) => new Map(data.flatMap(row => {
    const month = String(row.month ?? "").slice(0, 7);
    return /^\d{4}-(0[1-9]|1[0-2])$/.test(month) &&
      (!completeYears.length || completeYears.includes(Number(month.slice(0, 4)))) ? [[month, row] as const] : [];
  }));
  const climate = byMonth(climateMonthly), soil = byMonth(soilMonthly);
  const months = [...new Set([...climate.keys(), ...soil.keys()])].sort();
  const base = months.map(month => {
    const climateRow = climate.get(month), soilRow = soil.get(month);
    const layer = (index: number) => soilLayerValue(climateRow, index) ?? soilLayerValue(soilRow, index);
    return { month, rain: num(climateRow?.precipitation_mm), sm0: layer(0), sm1: layer(1), sm2: layer(2) };
  });
  const rows = MONTH_NAMES.map((month, index) => {
    const selected = base.filter(row => Number(row.month.slice(5, 7)) === index + 1);
    return {
      month, rain: average(selected.map(row => row.rain)), sm0: average(selected.map(row => row.sm0)),
      sm1: average(selected.map(row => row.sm1)), sm2: average(selected.map(row => row.sm2)),
    };
  });
  const keys = ["sm0", "sm1", "sm2"] as const;
  const layers = keys.flatMap((key, index) => rows.some(row => row[key] != null) ? [index] : []);
  if (!layers.length || !rows.some(row => row.rain != null)) return null;
  const peak = (key: "rain" | typeof keys[number]) => {
    if (rows.some(row => row[key] == null)) return null;
    const maximum = Math.max(...rows.map(row => row[key]!));
    const peaks = rows.flatMap((row, index) => row[key] === maximum ? [index] : []);
    return peaks.length === 1 ? peaks[0] : null;
  };
  const peakRain = peak("rain"), peakSoil = keys.map(peak);
  return {
    rows, peakRain, peakSoil, layers,
    period: yearSpan(months.map(month => Number(month.slice(0, 4)))),
    completeYears: completeYears.length > 0,
    lags: peakSoil.map(index => index != null && peakRain != null ? (index - peakRain + 12) % 12 : null),
  };
}


/* Water-cycle calendar: one row per indicator, ordered along the flow of water. Each cell shows the
   calendar-month mean; its shade runs from pale to the indicator's own colour over that row's range. */
const WATER_CYCLE_ROWS: Array<{ key: string; label: string; unit: string; digits: number; color: [number, number, number] }> = [
  { key: "rain", label: "Rainfall", unit: "mm", digits: 0, color: [...WATER_CYCLE_COLORS.rain] },
  { key: "sm0", label: "Soil moisture 0–7 cm", unit: "m³/m³", digits: 2, color: [...WATER_CYCLE_COLORS.soil] },
  { key: "sm1", label: "Soil moisture 7–28 cm", unit: "m³/m³", digits: 2, color: [...WATER_CYCLE_COLORS.soil] },
  { key: "sm2", label: "Soil moisture 28–100 cm", unit: "m³/m³", digits: 2, color: [...WATER_CYCLE_COLORS.soil] },
  { key: "green_km2", label: "Green cover", unit: "km²", digits: 2, color: [...WATER_CYCLE_COLORS.green] },
  { key: "water_km2", label: "Surface water", unit: "km²", digits: 2, color: [...WATER_CYCLE_COLORS.water] },
  { key: "well_level_m", label: "Well level vs mean", unit: "m", digits: 1, color: [...WATER_CYCLE_COLORS.well] },
];
const CYCLE_PALE: [number, number, number] = [246, 248, 247];
function cycleShade(value: number, color: [number, number, number]): CSSProperties {
  const t = 0.08 + 0.92 * Math.max(0, Math.min(1, value));
  const mix = CYCLE_PALE.map((c, i) => Math.round(c + (color[i] - c) * t));
  const luminance = (0.2126 * mix[0] + 0.7152 * mix[1] + 0.0722 * mix[2]) / 255;
  return { background: `rgb(${mix.join(",")})`, color: luminance < 0.55 ? "#ffffff" : "#17324d" };
}

function WaterCycleFigure({ cycle }: { cycle: WaterCycle }) {
  const byKey = new Map(cycle.variables.map(v => [v.key, v]));
  const rows = WATER_CYCLE_ROWS.filter(row => byKey.has(row.key));
  if (rows.length < 2) return null;
  const months = cycle.months;
  const cellText = (key: string, value: unknown, digits: number) => {
    const n = num(value);
    if (n == null) return "";
    return key === "well_level_m" && n > 0 ? `+${fmt(n, digits)}` : fmt(n, digits);
  };
  const lagText = (v: WaterCycleVariable) => v.key === "rain" || v.lag_after_rain_peak_months == null ? "—"
    : v.lag_after_rain_peak_months === 0 ? "same month" : `+${v.lag_after_rain_peak_months} mo`;
  return (
    <figure className="report-chart report-chart-wide report-cycle">
      <figcaption>Water-cycle calendar: mean value of each indicator by calendar month</figcaption>
      <div className="report-cycle-scroll">
        <table className="report-cycle-grid">
          <thead>
            <tr>
              <th scope="col" className="report-cycle-label">Indicator (unit)</th>
              {months.map(m => <th key={String(m.month)} scope="col">{String(m.month)}</th>)}
              <th scope="col" className="report-cycle-stat">Highest</th>
              <th scope="col" className="report-cycle-stat">Lowest</th>
              <th scope="col" className="report-cycle-stat">Lag after rain</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(row => {
              const v = byKey.get(row.key)!;
              const isArea = row.unit === "km²";
              const scale = isArea ? areaScale(months.map(m => num(m[row.key]))) : { unit: row.unit, factor: 1 };
              const unit = scale.unit, digits = isArea && unit === "m²" ? 0 : row.digits;
              return (
                <tr key={row.key}>
                  <th scope="row" className="report-cycle-label">
                    <i className="report-cycle-key" style={{ background: `rgb(${row.color.join(",")})` }} />
                    {row.label} <span className="report-cycle-unit">({unit})</span>
                  </th>
                  {months.map((m, mi) => {
                    const scaled = num(m[`${row.key}_n`]);
                    const value = num(m[row.key]);
                    const text = cellText(row.key, value == null ? null : value * scale.factor, digits);
                    const title = `${row.label}, ${MONTH_FULL[mi]}: ${text ? `${text} ${unit}` : "not enough data"}`;
                    if (scaled == null || !text) return <td key={mi} className="report-cycle-cell is-empty" title={title} aria-label={title} />;
                    return (
                      <td key={mi} className={`report-cycle-cell${mi === v.peak_index ? " is-peak" : ""}`}
                        style={cycleShade(scaled, row.color)} title={title} aria-label={title}>{text}</td>
                    );
                  })}
                  <td className="report-cycle-stat">{v.peak_month.slice(0, 3)}</td>
                  <td className="report-cycle-stat">{v.trough_month.slice(0, 3)}</td>
                  <td className="report-cycle-stat">{lagText(v)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="report-chart-legend report-cycle-legend">
        <span>Darker shade = higher value within each row</span>
        <span><i className="report-cycle-swatch-peak" />Highest month</span>
        <span><i className="report-cycle-swatch-empty" />Not enough data</span>
      </div>
      <FigureNotes
        note={`${cycle.note ?? ""} Shading is relative within each row, so compare timing between rows; the numbers give the actual monthly means. Wells are read only a few times a year, so most well months are empty.`}
        source={`${SOURCES.era5Combined.label}; ${SOURCES.water.label}; ${SOURCES.ndvi.label}; ${SOURCES.groundwater.label}`}
      />
    </figure>
  );
}

/* Companion chart to the water-cycle calendar: 3-month rolling means scaled 0–1, with crop-season lanes below. */
function WaterCycleSeasonsFigure({ cycle }: { cycle: WaterCycle }) {
  const { series } = processWaterCycle(cycle.months);
  if (series.length < 2) return null;
  const water = cycle.months.map(m => num(m.water_km2)).filter((v): v is number => v != null);
  const waterMax = water.length ? Math.max(...water) : null;
  const smallWater = waterMax != null && waterMax > 0 && waterMax < 0.1
    ? ` Surface water values are very small (${fmt(Math.min(...water), 2)}–${fmt(waterMax, 2)} km²) and rounded, so its curve is approximate.` : "";
  return (
    <figure className="report-chart report-chart-wide report-cycle report-wcs-figure">
      <figcaption>Water-cycle indicators and crop seasons by calendar month</figcaption>
      <WaterCycleSeasonsChart months={cycle.months} />
      <FigureNotes
        note={`Each indicator is a 3-month rolling average scaled between its own lowest (0) and highest (1) month. Soil moisture line: 0–100 cm; shaded band: range of the 0–7, 7–28 and 28–100 cm layers. Gaps indicate insufficient data.${smallWater} Crop-season timelines are general national timelines; actual planting and harvest dates vary by region, state, district, crop and production system.`}
        source={`Indicator data as in the water-cycle calendar below; crop seasons adapted from ${LITERATURE.fewsNetIndia.cite.replace(", ", " (")})`}
      />
    </figure>
  );
}

/** Data-driven reading of how the crop seasons sit against the smoothed water cycle. */
function waterCycleSeasonInsight(cycle: WaterCycle): string {
  const { series } = processWaterCycle(cycle.months);
  if (series.length < 2) return "";
  const get = (key: string) => series.find(s => s.key === key);
  const rain = get("rain"), soil = get("sm_root"), green = get("green_km2"), water = get("water_km2"), wells = get("well_level_m");
  const level = (s: typeof rain, months: number[]) => {
    const v = meanOver(s?.scaled, months);
    return v == null ? null : v >= 0.66 ? "high" : v <= 0.33 ? "low" : "moderate";
  };
  const stage = (seasonKey: string, stageKey: string) => {
    const st = CROP_SEASONS.find(c => c.key === seasonKey)?.stages.find(x => x.stage === stageKey);
    return st ? stageMonths(st.from, st.to) : [];
  };
  const range = (months: number[]) => `${MONTH_FULL[months[0]]}–${MONTH_FULL[months[months.length - 1]]}`;
  const join = (items: Array<string | false | null | undefined>) => {
    const list = items.filter(Boolean) as string[];
    return list.length <= 1 ? list.join("") : `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}`;
  };
  const said = (name: string, l: string | null) => l && `${name} ${l}`;
  const out: string[] = [];
  const peaks = join(series.map(s => s.peak != null && `${s.key === "rain" ? "rainfall" : s.key === "sm_root" ? "soil moisture (0–100 cm)" : s.name.toLowerCase()} in ${MONTH_FULL[s.peak]}`));
  if (peaks) out.push(`On a 3-month rolling average, the peaks fall in sequence: ${peaks}.`);
  const kSow = stage("kharif", "sow"), kHarvest = stage("kharif", "harvest");
  const kSowL = join([said("rainfall", level(rain, kSow)), said("soil moisture", level(soil, kSow))]);
  const kHarL = join([said("soil moisture", level(soil, kHarvest)), said("green cover", level(green, kHarvest))]);
  if (kSowL || kHarL) out.push(`Kharif is sown in ${range(kSow)}${kSowL ? `, with ${kSowL}` : ""}, and harvested in ${range(kHarvest)}${kHarL ? `, when ${kHarL}` : ""}.`);
  const rSow = stage("rabi", "sow"), rGrow = stage("rabi", "grow");
  const rSowL = join([said("soil moisture", level(soil, rSow)), said("well levels", level(wells, rSow))]);
  const rGrowRain = level(rain, rGrow), rGrowSoil = level(soil, rGrow);
  if (rSowL || rGrowRain) out.push(`Rabi is sown in ${range(rSow)}${rSowL ? ` on the monsoon's residual water (${rSowL})` : ""}${rGrowRain ? ` and is mid-season through ${range(rGrow)}, with rainfall ${rGrowRain}${rGrowSoil ? ` and soil moisture ${rGrowSoil}` : ""}` : ""}${rGrowRain === "low" ? ", so it relies on stored soil water and irrigation" : ""}.`);
  const zaid = [...stage("zaid", "sow"), ...stage("zaid", "harvest")];
  const zL = join([said("rainfall", level(rain, zaid)), said("soil moisture", level(soil, zaid)), said("surface water", level(water, zaid)), said("well levels", level(wells, zaid))]);
  if (zL) out.push(`Zaid (${range(zaid)}) falls in the driest part of the cycle (${zL})${level(soil, zaid) === "low" ? ", so summer cropping depends on irrigation from wells and stored water" : ""}.`);
  out.push(`These season dates are general national timelines (${LITERATURE.fewsNetIndia.cite}); actual sowing and harvest dates vary from region to region, and by state, district, crop and production system.`);
  return out.join(" ");
}

/* Year-to-year departures from the period average, one row per indicator. Positive = more water than average. */
const ANOMALY_WET: [number, number, number] = [31, 97, 140];
const ANOMALY_DRY: [number, number, number] = [233, 18, 39];
const ANOMALY_MID: [number, number, number] = [241, 242, 240];
function anomalyShade(value: number, maxAbs: number): CSSProperties {
  const t = maxAbs > 0 ? Math.min(1, Math.abs(value) / maxAbs) : 0;
  const end = value >= 0 ? ANOMALY_WET : ANOMALY_DRY;
  const mix = ANOMALY_MID.map((c, i) => Math.round(c + (end[i] - c) * t));
  const luminance = (0.2126 * mix[0] + 0.7152 * mix[1] + 0.0722 * mix[2]) / 255;
  return { background: `rgb(${mix.join(",")})`, color: luminance < 0.55 ? "#ffffff" : "#17324d" };
}
const signed = (value: number, digits: number) => {
  const rounded = Number(Math.abs(value).toFixed(digits));
  return rounded === 0 ? fmt(0, digits) : `${value > 0 ? "+" : "−"}${fmt(rounded, digits)}`;
};
const anomalyText = (row: WaterAnomalyRow, value: number) => row.mode === "pct" ? `${signed(value, 0)}%` : signed(value, 1);
const isWellRow = (row: WaterAnomalyRow) => row.key.startsWith("well_");
const anomalyMean = (row: WaterAnomalyRow) => isWellRow(row) ? `${fmt(row.mean, 1)} m bgl` : `${fmt(row.mean, row.unit === "m³/m³" ? 3 : row.unit === "mm" ? 0 : 2)} ${row.unit}`;
const anomalyTrend = (row: WaterAnomalyRow) => row.trend_per_year == null ? "—"
  : row.mode === "pct" ? `${signed(row.trend_per_year, 1)}%/yr` : `${signed(row.trend_per_year, 2)} m/yr`;

function WaterAnomalyFigure({ data }: { data: WaterAnomalies }) {
  if (!data.rows.length || data.years.length < 3) return null;
  return (
    <figure className="report-chart report-chart-wide report-cycle report-anomaly">
      <figcaption>Year-to-year departures from the period average (positive = more water than average)</figcaption>
      <div className="report-cycle-scroll">
        <table className="report-cycle-grid">
          <thead>
            <tr>
              <th scope="col" className="report-cycle-label">Indicator (unit of departure)</th>
              {data.years.map(year => <th key={year} scope="col">{year}</th>)}
              <th scope="col" className="report-cycle-stat report-anomaly-mean">Average</th>
              <th scope="col" className="report-cycle-stat">Trend</th>
            </tr>
          </thead>
          <tbody>
            {data.rows.map(row => {
              const maxAbs = Math.max(...Object.values(row.anomalies).map(Math.abs));
              return (
                <tr key={row.key}>
                  <th scope="row" className="report-cycle-label">
                    {row.label} <span className="report-cycle-unit">({row.mode === "pct" ? "%" : "m"})</span>
                  </th>
                  {data.years.map(year => {
                    const anomaly = row.anomalies[String(year)];
                    const value = row.values[String(year)];
                    if (anomaly == null || value == null) {
                      const title = `${row.label}, ${year}: not enough data`;
                      return <td key={year} className="report-cycle-cell is-empty" title={title} aria-label={title} />;
                    }
                    const actual = isWellRow(row) ? `${fmt(value, 1)} m bgl` : `${fmt(value, row.unit === "m³/m³" ? 3 : row.unit === "mm" ? 0 : 2)} ${row.unit}`;
                    const title = `${row.label}, ${year}: ${actual} (${anomalyText(row, anomaly)}${row.mode === "pct" ? "" : " m"} vs average)`;
                    return <td key={year} className="report-cycle-cell" style={anomalyShade(anomaly, maxAbs)} title={title} aria-label={title}>{anomalyText(row, anomaly)}</td>;
                  })}
                  <td className="report-cycle-stat report-anomaly-mean">{anomalyMean(row)}</td>
                  <td className="report-cycle-stat">{anomalyTrend(row)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="report-chart-legend report-cycle-legend">
        <span className="report-anomaly-ramp"><i />Below average (less water) · near average · above average (more water)</span>
        <span><i className="report-cycle-swatch-empty" />Not enough data</span>
      </div>
      <FigureNotes
        note={`${data.note ?? ""} Shading is scaled within each row. Hover a cell for the actual value.`}
        source={`${SOURCES.era5Combined.label}; ${SOURCES.water.label}; ${SOURCES.ndvi.label}; ${SOURCES.groundwater.label}`}
      />
    </figure>
  );
}

function SoilMoistureHeatmapFigure({ soil }: { soil: Row }) {
  const seasonal = rowsOf(soil.seasonal), seasons = rowsOf(soil.seasons);
  if (!seasonal.length) return null;
  const layers = SOIL_MOISTURE_DEPTH_SERIES.map((layer, index) => ({ ...layer, depthCm: [7, 21, 72][index] }));
  return (
    <figure className="report-chart report-chart-wide">
      <figcaption>Seasonal soil moisture by depth layer (m³/m³)</figcaption>
      <SoilProfileChart data={seasonal as any} seasons={seasons as any} layers={layers as any} showHoverHint={false} />
      <FigureNotes
        note="Volumetric water content across non-overlapping depth intervals. Crossed cells indicate no data."
        source={SOURCES.era5Land.label}
        sourceUrl={SOURCES.era5Land.url}
      />
    </figure>
  );
}

function SoilMoistureDistributionFigures({ soil, panelWidth }: { soil: Row; panelWidth: number }) {
  const figures = SOIL_MOISTURE_DEPTH_SERIES.map(layer => {
    const rows = rowsOf(soil.monthly_distributions?.[layer.key]);
    if (!rows.length) return null;
    return (
      <figure className="report-chart" key={layer.key}>
        <figcaption>Monthly soil-moisture distribution · {layer.label} (m³/m³)</figcaption>
        <SoilMoistureBoxPlot data={rows as any} color={layer.color} layerLabel={layer.label} referenceWidth={panelWidth} />
        <FigureNotes source={SOURCES.era5Land.label} sourceUrl={SOURCES.era5Land.url} />
      </figure>
    );
  }).filter(Boolean);
  if (!figures.length) return null;
  return <div className="report-thumb-grid">{figures}</div>;
}

type GroundwaterAxis = ReturnType<typeof groundwaterAxis>;

function groundwaterTick(axis: GroundwaterAxis) {
  return ({ x, y, payload }: YAxisTickContentProps) =>
    axis.broken && payload.value === 0.1
      ? <path aria-label="Axis break" d={`M${Number(x) - 5},${Number(y) + 3} l4,-6 m2,6 l4,-6`} fill="none" stroke="#69756f" />
      : <text className="recharts-cartesian-axis-tick-value" x={x} y={y} dy="0.35em" textAnchor="end" fill="#69756f" fontSize={11}>{fmt(axis.decode(Number(payload.value)), 2)}</text>;
}

function GroundwaterElevationTrend({ rows, stations, axis }: { rows: Row[]; stations: Array<{ key: string; label: string; color: string }>; axis: GroundwaterAxis }) {
  if (!rows.some(row => ["aoi_elevation_idw", ...stations.map(station => station.key)].some(key => num(row[key]) != null))) return null;
  const plotted = rows.map(row => {
    const encoded: Row = { ...row, t: monthIndex(String(row.month)) };
    for (const key of ["aoi_elevation_idw", ...stations.map(station => station.key)]) {
      if (typeof row[key] === "number" && Number.isFinite(row[key])) encoded[key] = axis.encode(row[key]);
    }
    return encoded;
  });
  const lineStyle: Record<string, { name: string; stroke: string; strokeOpacity?: number; strokeWidth: number }> = {
    aoi_elevation_idw: { name: "AOI IDW average", stroke: "#172f43", strokeOpacity: 0.25, strokeWidth: 5 },
    ...Object.fromEntries(stations.map(station => [station.key, { name: station.label, stroke: station.color, strokeWidth: 1.2 }])),
  };
  // lines bridge gaps of up to 6 months between readings; longer gaps are left open
  const split = splitSeriesAtGaps(plotted, Object.keys(lineStyle), 6);
  const time = monthTimeAxis(rows.map(row => String(row.month)));
  return (
    <figure className="report-chart report-chart-wide">
      <figcaption>Monthly groundwater elevation (m AMSL)</figcaption>
      <div className="report-chart-plot report-panel-260">
        <ResponsiveContainer>
          <LineChart data={split.rows} margin={{ top: 12, right: 20, bottom: 14, left: 6 }}>
            <CartesianGrid stroke="#dfe6e0" vertical={false} />
            <XAxis dataKey="t" type="number" domain={time.domain} ticks={time.ticks} tickFormatter={monthLabel} interval={0} height={45} label={chartXAxisLabel("Year-Month")} tick={{ fontSize: 11, fill: "#69756f" }} />
            <YAxis width={85} label={chartYAxisLabel("Elevation (m AMSL)")} domain={axis.domain} ticks={axis.ticks} interval={0} allowDataOverflow tick={groundwaterTick(axis)} />
            <Tooltip content={<ReportTooltip decode={axis.decode} formatLabel={monthLabel} />} />
            {split.segments.map(segment => {
              const style = lineStyle[segment.base];
              // a reading with no neighbouring month gets a dot so it stays visible without a line
              const dot = segment.points === 1 ? { r: Math.max(2, style.strokeWidth / 2), fill: style.stroke, fillOpacity: style.strokeOpacity ?? 1, stroke: "none" } : false;
              return <Line key={segment.key} dataKey={segment.key} {...style} dot={dot} activeDot={false} connectNulls={false} isAnimationActive={false} />;
            })}
          </LineChart>
        </ResponsiveContainer>
      </div>
      <div className="report-chart-legend">
        <span><i style={{ background: "#172f43", opacity: 0.25, height: 5 }} />AOI IDW average</span>
        {stations.map(station => <span key={station.key}><i style={{ background: station.color }} />{station.label}</span>)}
      </div>
      <FigureNotes
        note={`The AOI line is an inverse-distance-weighted estimate from available monitoring wells; station records may have gaps.${axis.broken ? " An axis break compresses the unused lower elevation range." : ""}`}
        source={SOURCES.groundwater.label}
        sourceUrl={SOURCES.groundwater.url}
      />
    </figure>
  );
}

function GroundwaterSeasonalElevation({ rows, axis }: { rows: Row[]; axis: GroundwaterAxis }) {
  if (!rows.length) return null;
  const plotted = rows.map(row => ({ ...row, value: typeof row.value === "number" && Number.isFinite(row.value) ? axis.encode(row.value) : null }));
  return (
    <figure className="report-chart report-chart-wide">
      <figcaption>Seasonal groundwater elevation (m AMSL)</figcaption>
      <div className="report-chart-plot report-panel-220">
        <ResponsiveContainer>
          <BarChart data={plotted} margin={{ top: 12, right: 20, bottom: 14, left: 8 }}>
            <CartesianGrid stroke="#dfe6e0" vertical={false} />
            <XAxis dataKey="label" height={45} label={chartXAxisLabel("Year-Season")} tick={{ fontSize: 11, fill: "#69756f" }} minTickGap={24} />
            <YAxis width={85} label={chartYAxisLabel("Elevation (m AMSL)")} domain={axis.domain} ticks={axis.ticks} interval={0} allowDataOverflow tick={groundwaterTick(axis)} />
            <Tooltip content={<ReportTooltip decode={axis.decode} />} />
            <Bar dataKey="value" name="Groundwater elevation (m AMSL)" maxBarSize={36} isAnimationActive={ANIMATE}>
              {rows.map((row, index) => <Cell key={index} fill={SEASON_PALETTES.groundwater[row.season as keyof typeof SEASON_PALETTES.groundwater]} />)}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
      <div className="report-chart-legend">
        {Object.entries(SEASON_PALETTES.groundwater).map(([season, color]) => <span key={season}><i style={{ background: color }} />{SEASON_SHORT[season] ? `${SEASON_SHORT[season]} (${season})` : season}</span>)}
      </div>
      <FigureNotes
        note={`Seasonal means of available monthly AOI groundwater elevation estimates.${axis.broken ? " An axis break compresses the unused lower elevation range." : ""}`}
        source={SOURCES.groundwater.label}
        sourceUrl={SOURCES.groundwater.url}
      />
    </figure>
  );
}

/* A month has "no value" when it was not observed (no imagery, all pixels cloud-masked or not downloaded);
   it is a true zero when it was observed and nothing was detected. The two are drawn differently. */
const NO_OBSERVATION_STATUSES = new Set(["not_downloaded", "no_imagery", "all_invalid", "invalid", "no_data"]);
function isUnobserved(row: Row, keyName: string) {
  const value = num(row[keyName]);
  const observed = num(row.observed_pct);
  return value == null || NO_OBSERVATION_STATUSES.has(String(row.status ?? "")) || (observed != null && observed <= 0);
}
function niceCeil(value: number) {
  if (!(value > 0)) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  const step = [1, 2, 2.5, 5, 10].find(f => f * power >= value) ?? 10;
  return step * power;
}

function MonthlyAreaTooltip({ active, payload, label, unit }: { active?: boolean; payload?: any[]; label?: ReactNode; unit: string }) {
  if (!active || !payload?.length) return null;
  const row: Row = payload[0]?.payload ?? {};
  const observed = num(row.observed_pct);
  return (
    <div className="report-chart-tooltip">
      <b>{label}</b>
      {row.no_observation
        ? <div>No valid observation{row.status ? ` (${String(row.status).replace(/_/g, " ")})` : ""}</div>
        : <>
            <div>{unit}: {fmt(row.chart_value, 2)}{num(row.chart_value) === 0 ? " (observed, none detected)" : ""}</div>
            {observed != null && <div>Clear-sky coverage: {fmt(observed, 0)}%</div>}
          </>}
      {payload.filter((item: any) => item.dataKey !== "chart_value" && item.dataKey !== "no_data_band" && num(item.value) != null)
        .map((item: any) => <div key={String(item.dataKey)} style={{ color: item.color }}>{item.name}: {fmt(item.value, 2)}</div>)}
    </div>
  );
}

function MonthlyAreaTrend({ title, rows, keyName, coveragePalette, unit, note, source, sourceUrl, reading }: {
  title: string; rows: Row[]; keyName: "vegetation_km2" | "water_km2";
  coveragePalette: Record<string, { label: string; color: string }>; unit: string;
  note?: string; source?: string; sourceUrl?: string; reading?: ReactNode;
}) {
  const scale = areaScale(rows.filter(row => !isUnobserved(row, keyName)).map(row => num(row[keyName])));
  const label = `${unit} (${scale.unit})`;
  const scaled = scaleAreaRows(rows, [keyName], scale.factor);
  const base: Row[] = withThreeMonthAverage(scaled as Array<Row & { month: string }>, (row: Row) => (isUnobserved(row, keyName) ? null : row[keyName]) as number | null);
  const observedValues = base.filter(row => !isUnobserved(row, keyName)).map(row => num(row[keyName]) ?? 0);
  if (!observedValues.length) return null;
  const top = niceCeil(Math.max(...observedValues));
  const data: Row[] = base.map((row): Row => {
    const missing = isUnobserved(row, keyName);
    return { ...row, no_observation: missing, chart_value: missing ? null : num(row[keyName]) };
  });
  // consecutive unobserved months become one continuous shaded window
  const gaps: Array<[string, string]> = [];
  data.forEach((row, index) => {
    if (!row.no_observation) return;
    if (index > 0 && data[index - 1].no_observation) gaps[gaps.length - 1][1] = String(row.month);
    else gaps.push([String(row.month), String(row.month)]);
  });
  const unobserved = data.filter(row => row.no_observation).length;
  const zeros = data.filter(row => row.chart_value === 0).length;
  const coverageColor = (value: any) => value == null || !Number.isFinite(value) ? coveragePalette.partial.color : value >= 90 ? coveragePalette.high.color : coveragePalette.partial.color;
  return (
    <figure className="report-chart report-chart-wide">
      <figcaption>{title} ({scale.unit})</figcaption>
      <div className="report-chart-plot report-panel-210">
        <ResponsiveContainer>
          <ComposedChart data={data} margin={{ top: 12, right: 20, bottom: 14, left: 6 }} barCategoryGap="12%">
            <CartesianGrid stroke="#dfe6e0" vertical={false} />
            <XAxis dataKey="month" height={45} label={chartXAxisLabel("Year-Month")} tick={{ fontSize: 11, fill: "#69756f" }} minTickGap={28} />
            <YAxis width={85} domain={[0, top]} allowDataOverflow label={chartYAxisLabel(label)} tick={{ fontSize: 11, fill: "#69756f" }} tickFormatter={areaTick(scale.unit)} />
            <Tooltip content={<MonthlyAreaTooltip unit={label} />} />
            {/* shaded window = run of months with no valid observation */}
            {gaps.map(([start, end]) => (
              <ReferenceArea key={start} x1={start} x2={end} fill={coveragePalette.none.color} fillOpacity={0.45} stroke="none" ifOverflow="hidden" />
            ))}
            {/* an observed zero is kept visible as a thin stub on the baseline; unobserved months draw nothing */}
            <Bar dataKey="chart_value" name={label} maxBarSize={18} minPointSize={(value: any) => (value === 0 ? 3 : 0)} isAnimationActive={ANIMATE}>
              {data.map((row, index) => <Cell key={index} fill={coverageColor(row.observed_pct)} />)}
            </Bar>
            <MovingAverageLine />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <div className="report-chart-legend">
        <span><i style={{ background: coveragePalette.high.color }} />{coveragePalette.high.label}</span>
        <span><i style={{ background: coveragePalette.partial.color }} />{coveragePalette.partial.label}</span>
        <span><i style={{ background: coveragePalette.none.color, opacity: 0.6, width: 18, height: 12 }} />No valid observation (cloud, no imagery)</span>
        <span><i className="report-zero-stub" style={{ background: coveragePalette.high.color }} />Observed, none detected (0)</span>
        <span><i className="report-moving-average-swatch" />3-month moving average</span>
      </div>
      <ChartReading>{reading}</ChartReading>
      <FigureNotes
        note={[note, `Shaded windows mark ${unobserved} month${unobserved === 1 ? "" : "s"} with no valid observation, so no value is plotted; a thin bar on the baseline marks ${zeros} month${zeros === 1 ? "" : "s"} that ${zeros === 1 ? "was" : "were"} observed with nothing detected. The moving average skips unobserved months.`].filter(Boolean).join(" ")}
        source={source} sourceUrl={sourceUrl}
      />
    </figure>
  );
}

const VEGETATION_PRESENT_KEYS = ["single_season_km2", "double_seasons_km2", "triple_seasons_km2", "all_year_km2"];
const WATER_PRESENT_KEYS = ["intensity_1_km2", "intensity_2_km2", "intensity_3_km2", "intensity_4_km2"];

/** Year for an annual map: the most recent year with mapped area in at least one season, stepping back a
 * year at a time (a dry or bare latest year would otherwise give an empty map). Falls back to the latest
 * year when no year has any. */
export function latestMappedYear(rows: Row[], presentKeys: string[]): number | undefined {
  const years = rows.filter(row => Number.isInteger(row.year)).sort((a, b) => b.year - a.year);
  const withValue = years.find(row => presentKeys.reduce((total, key) => total + (num(row[key]) ?? 0), 0) > 0);
  return (withValue ?? years[0])?.year;
}

function GroundwaterStationInventory({ rows, colors }: { rows: Row[]; colors: Map<string, string> }) {
  const stations: Row[] = Array.from(new Map(rows.map(row => [row.station_id, row])).values()).map((station): Row => {
    const records = rows.filter(row => row.station_id === station.station_id && row.qc_status === "qc_approved" && row.groundwater_mbgl != null);
    const months = records.map(row => String(row.month)).sort();
    return { ...station, years: months.length ? yearSpan([months[0].slice(0, 4), months.at(-1)!.slice(0, 4)]) : "—", records: records.length, color: colors.get(station.station_id) };
  }).sort((a, b) => (num(a.distance_km) ?? Infinity) - (num(b.distance_km) ?? Infinity)
    || String(a.station_name ?? a.station_code ?? "").localeCompare(String(b.station_name ?? b.station_code ?? "")));
  if (!stations.length) return null;
  return (
    <div className="report-table-wrap">
      <table className="report-table">
        <caption>Groundwater monitoring stations</caption>
        <thead>
          <tr>
          <th> </th>
          <th style={{ textAlign: "left" }}>Station</th>
          <th style={{ textAlign: "center" }}>Station_id</th>
          <th style={{ textAlign: "center" }}>Distance (km)</th>
          <th style={{ textAlign: "center" }}>Record years</th>
          <th  style={{ textAlign: "center" }}>Screened monthly records</th>
          </tr>
        </thead>
        
        <tbody>
          {stations.map((station: Row, index) => (
            <tr key={station.station_id ?? index}>
              <td  style={{ textAlign: "left" }}><i className="report-station-swatch" aria-label={`${station.station_name ?? station.station_code ?? "Station"} legend`} style={{ background: station.color }} /></td>
              <th>{station.station_name ?? station.station_code ?? "Station"}</th>
              <td  style={{ textAlign: "center" }}>{station.station_code ?? station.station_name ?? "Station"}</td>
              <td style={{ textAlign: "center" }}>{fmt(station.distance_km, 1)}</td>
              <td style={{ textAlign: "center" }}>{station.years}</td>
              <td style={{ textAlign: "center" }}>{station.records}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function usePreviewLegend(src?: string) {
  const [legend, setLegend] = useState<any>(null);
  const request = useReportValue<Promise<any>>();
  useEffect(() => {
    let live = true;
    if (!src) { setLegend(null); return; }
    request([src], () => {
      setLegend(null);
      return fetch(src).then(async response => {
        if (!response.ok) throw new Error("Legend unavailable");
        const value = JSON.parse(response.headers.get("X-Legend") || "null");
        await response.body?.cancel();
        return value;
      });
    }).then(value => { if (live) setLegend(value); }).catch(() => { if (live) setLegend(null); });
    return () => { live = false; };
  }, [src, request]);
  return legend;
}

function ElevationHistogramFigure({ title, data, src, statistics, note, source, sourceUrl }: {
  title: string; data: any[]; src?: string; statistics: Row; note?: string; source?: string; sourceUrl?: string;
}) {
  const legend = usePreviewLegend(src);
  if (!data.length) return null;
  return (
    <figure className="report-chart">
      <figcaption>{title}</figcaption>
      <Histogram data={data} unit="m" color="#b8b8b8" barColors={legend?.histogram_colors ?? []} markers={statisticMarkers(statistics)} />
      <FigureNotes note={note} source={source} sourceUrl={sourceUrl} />
    </figure>
  );
}

function TwiHistogramFigure({ title, data, src, thresholds }: { title: string; data: any[]; src?: string; thresholds: Row }) {
  const legend = usePreviewLegend(src) as WetnessLegend | null;
  if (!Array.isArray(data) || !data.length) return null;
  const colors = ["Low", "Moderate", "High", "Very high"].map(name => legend?.items.find(item => item.label === name)?.color ?? null);
  const limits = Array.isArray(thresholds?.thresholds) ? thresholds.thresholds : [];
  const stops = data.map(bin => wetnessBinStops(bin, limits, colors, thresholds?.uniform ? thresholds.median : undefined));
  const markers = limits.map((value: number, index: number) => ({ value, label: ["Low / moderate", "Moderate / high", "High / very high"][index] ?? `Threshold ${index + 1}`, color: ["#6baed6", "#2171b5", "#08306b"][index % 3] }));
  return (
    <figure className="report-chart">
      <figcaption>{title}</figcaption>
      <Histogram data={data} unit="TWI" color="#b8b8b8" barStops={stops} outline="#aebbc2" markers={markers} showAxisNote={false} />
      <FigureNotes note="Area-weighted distribution of Topographic Wetness Index values with class thresholds." source={SOURCES.dtm.label} sourceUrl={SOURCES.dtm.url} />
    </figure>
  );
}

function SlopeClassFigure({ data, src, maximum, note, source, sourceUrl, reading }: {
  data: Row[]; src?: string; maximum?: number; note?: string; source?: string; sourceUrl?: string; reading?: ReactNode;
}) {
  const legend = usePreviewLegend(src) as SlopeLegend | null;
  const scale = areaScale(data.map(row => num(row.area_km2)));
  const rows = scaleAreaRows(data, ["area_km2"], scale.factor).map(row => ({ ...row, color: slopeColor(String(row.class), maximum, legend) ?? "#b8b8b8" }));
  if (!rows.length) return null;
  return (
    <figure className="report-chart">
      <figcaption>Area by slope class ({scale.unit}, percent-slope classes)</figcaption>
      <div className="report-chart-plot report-panel-245">
        <ResponsiveContainer>
          <BarChart data={rows} margin={{ top: 12, right: 16, bottom: 20, left: 6 }}>
            <CartesianGrid stroke="#dfe6e0" vertical={false} />
            <XAxis dataKey="class" height={45} label={chartXAxisLabel("Slope class (%)")} tick={{ fontSize: 11, fill: "#69756f" }} interval={0} />
            <YAxis width={85} label={chartYAxisLabel(`AOI area (${scale.unit})`)} tick={{ fontSize: 11, fill: "#69756f" }} tickFormatter={areaTick(scale.unit)} />
            <Tooltip content={<ReportTooltip />} />
            <Bar dataKey="area_km2" name={`Area (${scale.unit})`} maxBarSize={36} isAnimationActive={ANIMATE}>
              {rows.map((row, index) => <Cell key={index} fill={row.color} />)}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
      <ChartReading>{reading}</ChartReading>
      <FigureNotes note={note} source={source} sourceUrl={sourceUrl} />
    </figure>
  );
}

function MiniStackedChart({ title, rows, xKey, series, percent = false, totalArea, panelHeight, note, source, sourceUrl, showLegend = true, markers }: {
  title: string; rows: Row[]; xKey: string; series: Array<{ key: string; label: string; color: string }>;
  percent?: boolean; totalArea?: number; panelHeight?: number; note?: string; source?: string; sourceUrl?: string;
  /** false when a shared legend elsewhere explains the series. */
  showLegend?: boolean;
  /** Symbol appended to the x-axis label of flagged categories (e.g. "†"), explained in the note. */
  markers?: Record<string, string>;
}) {
  const [hidden, setHidden] = useState<string[]>([]);
  // Only show series that actually carry data, so legends never list empty classes.
  const active = series.filter(item => rows.some(row => (num(row[item.key]) ?? 0) > 0));
  if (!rows.length || !active.length) return null;
  // the axis runs to the AOI area when given, otherwise to the tallest stack
  const scale = percent ? { unit: "km²" as const, factor: 1 }
    : areaScale([totalArea, ...rows.map(row => active.reduce((sum, item) => sum + (num(row[item.key]) ?? 0), 0))]);
  const data = scaleAreaRows(rows, active.map(item => item.key), scale.factor);
  const axisTotal = totalArea != null ? totalArea * scale.factor : undefined;
  return (
    <figure className="report-chart">
      <figcaption>{title}{percent ? "" : ` (${scale.unit})`}</figcaption>
      <div className={`report-chart-plot ${panelHeight ? `report-panel-${panelHeight}` : "report-chart-tall"}`}>
        <ResponsiveContainer>
          <BarChart data={data} margin={{ top: 12, right: 16, bottom: 14, left: 6 }} stackOffset={percent ? "expand" : undefined}>
            <CartesianGrid stroke="#e4e9e5" vertical={false} />
            <XAxis dataKey={xKey} height={45} label={chartXAxisLabel("Year")} tick={{ fontSize: 11, fill: "#69756f" }} tickFormatter={(value: any) => `${typeof value === "number" ? String(value) : value}${markers?.[String(value)] ?? ""}`} minTickGap={16} />
            <YAxis width={85} label={chartYAxisLabel(percent ? "Mapped area (%)" : `Area (${scale.unit})`)} domain={percent ? [0, 1] : undefined} allowDataOverflow={percent || (axisTotal != null && Number.isFinite(axisTotal) && axisTotal > 0)} tick={{ fontSize: 11, fill: "#69756f" }} tickFormatter={(value: number) => percent ? `${Math.round(value * 100)}%` : areaTick(scale.unit)(value)} {...(!percent ? intensityAxisProps(axisTotal) : {})} />
            <Tooltip content={<ReportTooltip />} />
            {active.map(item => <Bar key={item.key} dataKey={item.key} name={item.label} stackId="area" fill={item.color} maxBarSize={36} hide={hidden.includes(item.key)} isAnimationActive={ANIMATE} />)}
          </BarChart>
        </ResponsiveContainer>
      </div>
      {showLegend && <div className="report-chart-legend">
        {active.map(item => (
          <button type="button" key={item.key} aria-pressed={!hidden.includes(item.key)} onClick={() => setHidden(value => value.includes(item.key) ? value.filter(key => key !== item.key) : [...value, item.key])}>
            <i style={{ background: item.color }} />{item.label}
          </button>
        ))}
      </div>}
      <FigureNotes note={note} source={source} sourceUrl={sourceUrl} />
    </figure>
  );
}

function CompositionChart({ title, rows, note, source, sourceUrl }: {
  title: string; rows: Array<{ name: string; area: number; color: string }>; note?: string; source?: string; sourceUrl?: string;
}) {
  const sum = rows.reduce((acc, item) => acc + item.area, 0);
  if (!sum) return null;
  const scale = areaScale(rows.map(row => row.area));
  const data = rows.filter(row => row.area > 0).sort((a, b) => b.area - a.area).map(row => ({ ...row, area: row.area * scale.factor, share: row.area / sum * 100 }));
  return (
    <figure className="report-chart">
      <figcaption>{title} ({scale.unit})</figcaption>
      <div className="report-composition-plot" style={{ height: Math.max(210, data.length * 32 + 45) }}>
        <ResponsiveContainer>
          <BarChart data={data} layout="vertical" margin={{ top: 8, right: 20, bottom: 8, left: 8 }}>
            <CartesianGrid stroke="#e4e9e5" horizontal={false} />
            <XAxis type="number" height={45} label={chartXAxisLabel(`Area (${scale.unit})`)} tick={{ fontSize: 10, fill: "#69756f" }} tickFormatter={areaTick(scale.unit)} />
            <YAxis dataKey="name" type="category" width={150} label={chartYAxisLabel("Land-cover class")} tick={{ fontSize: 11, fill: "#3b464e" }} />
            <Tooltip content={<ReportTooltip />} />
            <Bar dataKey="area" name={`Area (${scale.unit})`} maxBarSize={18} isAnimationActive={ANIMATE}>
              {data.map(item => <Cell key={item.name} fill={item.color} />)}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
      <FigureNotes note={note} source={source} sourceUrl={sourceUrl} />
    </figure>
  );
}

function StackedShareBar({ title, rows, note, source, sourceUrl }: {
  title: string; rows: Array<{ name: string; area: number; color: string }>; note?: string; source?: string; sourceUrl?: string;
}) {
  const data = rows.filter(row => row.area > 0), sum = data.reduce((acc, row) => acc + row.area, 0);
  if (!data.length || sum <= 0) return null;
  return (
    <figure className="report-stacked-share">
      <figcaption>{title}</figcaption>
      <div className="report-stacked-track" role="img" aria-label={`${title}, 100 percent stacked by mapped area`}>
        {data.map(item => {
          const part = item.area / sum * 100;
          return <span key={item.name} title={`${item.name}: ${areaText(item.area, 2)} (${fmt(part, 1)}%)`} style={{ width: `${part}%`, background: item.color }}>{part >= 14 ? item.name : ""}</span>;
        })}
      </div>
      <ul>
        {data.map(item => (
          <li key={item.name}>
            <i style={{ background: item.color }} />
            <span>{humanise(item.name)}</span>
            <b>{areaText(item.area, 2)} · {fmt(item.area / sum * 100, 1)}%</b>
          </li>
        ))}
      </ul>
      <FigureNotes note={note} source={source} sourceUrl={sourceUrl} />
    </figure>
  );
}

function TransitionDiagram({ result }: { result: Row }) {
  const flows = rowsOf(result.transitions?.flows);
  if (!flows.length) return null;
  return (
    <figure className="report-chart report-chart-wide report-transition-chart">
      <figcaption>Land-cover transitions, proportional area ({(result.transition_years ?? []).join(" to ")})</figcaption>
      <AreaProfileSankey result={result} selectedClass={null} onSelectClass={() => {}} onHover={() => {}} tooltipId="report-transition-tooltip" hovered={null} active={false} />
      <FigureNotes
        note="Node heights and ribbon widths are proportional to classified area. Same-class ribbons represent persistence, not change."
        source={SOURCES.lulc.label}
        sourceUrl={SOURCES.lulc.url}
      />
    </figure>
  );
}

const NO_STATIONS: Row[] = [];

function useReportMapResources(geometry: any): MapResources {
  const [resources, setResources] = useState<MapResources & { geometry?: any }>({ context: null, basemap: null, osmBasemap: null, error: "" });
  const request = useReportValue<Promise<MapResources & { geometry: any }>>();
  useEffect(() => {
    if (!geometry) return;
    let active = true;
    window.__TERRAPULSE_REPORT_PENDING__ = (window.__TERRAPULSE_REPORT_PENDING__ ?? 0) + 1;
    request([geometry], () => Promise.all([get<Row>("/api/config"), post<ReportMapContext>("/api/reports/map-context", { geometry })])
      .then(([config, context]) => {
        const basemap = (config.basemaps ?? []).find((item: Row) => /satellite|imagery/i.test(`${item.id} ${item.name}`));
        if (!basemap) throw new Error("Satellite basemap configuration is unavailable.");
        const osmBasemap = (config.basemaps ?? []).find((item: Row) => /(^|[^a-z])osm([^a-z]|$)|openstreetmap/i.test(`${item.id} ${item.name}`));
        if (!osmBasemap) throw new Error("OpenStreetMap basemap configuration is unavailable.");
        return { geometry, context, basemap, osmBasemap, error: "" };
      }))
      .then(value => { if (active) setResources(value); })
      .catch(reason => { if (active) setResources({ geometry, context: null, basemap: null, osmBasemap: null, error: reason instanceof Error ? reason.message : "Map data is unavailable." }); })
      .finally(() => { window.__TERRAPULSE_REPORT_PENDING__ = Math.max(0, (window.__TERRAPULSE_REPORT_PENDING__ ?? 1) - 1); });
    return () => { active = false; };
  }, [geometry, request]);
  return resources.geometry === geometry ? resources : { context: null, basemap: null, osmBasemap: null, error: "" };
}

type DataRange = { min?: number | null; max?: number | null; unit?: string; digits?: number };

function MapLegend({ legend, dataRange }: { legend: any; dataRange?: DataRange }) {
  if (!legend || typeof legend !== "object") return null;
  if (legend.type === "ramp" && Array.isArray(legend.stops)) {
    // The rendered colour ramp may be stretched to the central range of values; when the data extend beyond it,
    // say so instead of implying the ramp ends are the data minimum and maximum.
    const digits = dataRange?.digits ?? 2;
    const tolerance = 10 ** -digits;
    const lo = num(legend.min), hi = num(legend.max), dataLo = num(dataRange?.min), dataHi = num(dataRange?.max);
    const clippedLow = lo != null && dataLo != null && dataLo < lo - tolerance;
    const clippedHigh = hi != null && dataHi != null && dataHi > hi + tolerance;
    const unit = legend.unit ?? dataRange?.unit ?? "";
    return (
      <>
        <div className="report-map-legend-note" aria-label={legend.title ?? "Map legend"}>
          <b>{legend.title}</b>
          <span>{clippedLow ? "≤ " : ""}{legend.minLabel ?? fmt(legend.min)} {unit}</span>
          <i className="report-map-ramp" style={{ background: `linear-gradient(90deg, ${legend.stops.map((stop: any) => `${stop[1]} ${stop[0] * 100}%`).join(",")})` }} />
          <span>{clippedHigh ? "≥ " : ""}{legend.maxLabel ?? fmt(legend.max)} {unit}</span>
        </div>
        {(clippedLow || clippedHigh) && (
          <p className="report-map-legend-range">
            Colours are stretched to the main range of values for contrast; the full range is {fmt(dataLo, digits)}–{fmt(dataHi, digits)}{unit ? ` ${unit}` : ""}. Values outside the stretch take the end colours.
          </p>
        )}
      </>
    );
  }
  const items = Array.isArray(legend.items) ? legend.items : [];
  if (!items.length) return legend.title ? <div className="report-map-legend-note">{legend.title}</div> : null;
  return (
    <div className="report-map-legend-note" aria-label={legend.title ?? "Map legend"}>
      {legend.title && <b>{legend.title}</b>}
      {items.map((item: Row) => <span key={item.label}><i
        className={item.lineStyle === "village" ? "report-village-boundary-key" : item.lineStyle === "hollow" ? "report-hollow-key" : item.lineStyle === "aoi" ? "report-aoi-key" : undefined}
        style={item.lineStyle ? undefined : { background: item.color ?? "#d5dad7" }}
      />{item.label}</span>)}
    </div>
  );
}

function InteractiveMap({ title, geometry, src, hillshadeSrc, contours, opacity = 1, stations = NO_STATIONS, vector, runoff, catchment, extraLegend, legendText, overview = false, missingLayer = false, note, source, sourceUrl, compact = false, dataRange, hideLegend = false, hideNotes = false, markers }: {
  dataRange?: DataRange;
  /** Shared legend / combined notes are drawn once for a group of maps (e.g. section 5.2). */
  hideLegend?: boolean; hideNotes?: boolean;
  markers?: ReportMapMarker[];
  title: string; geometry?: any; src?: string; hillshadeSrc?: string; contours?: Row; opacity?: number; stations?: Row[]; vector?: Row; runoff?: RunoffNetwork; catchment?: CatchmentFeature | null; extraLegend?: ReactNode;
  legendText?: string; overview?: boolean; missingLayer?: boolean; note?: string; source?: string; sourceUrl?: string; compact?: boolean;
}) {
  const resources = useContext(ReportMapResources);
  const [result, setResult] = useState<Awaited<ReturnType<typeof renderReportMap>> | null>(null);
  const [osmResult, setOsmResult] = useState<Awaited<ReturnType<typeof renderReportMap>> | null>(null);
  const [mapRenderErrors, setMapRenderErrors] = useState<{ osm: string; satellite: string }>({ osm: "", satellite: "" });
  const request = useReportValue<ReturnType<typeof renderReportMap>>();
  const stationPositions = JSON.stringify(stations.map(station => [station.longitude, station.latitude, !!station.inside_aoi, station.color]));
  const mappedStations = stations.filter(isMappableStation).length;
  const markerKey = JSON.stringify(markers ?? []);
  useEffect(() => {
    if (!geometry || !resources.context || !resources.basemap || (overview && !resources.osmBasemap) || missingLayer) return;
    let active = true;
    window.__TERRAPULSE_REPORT_PENDING__ = (window.__TERRAPULSE_REPORT_PENDING__ ?? 0) + 1;
    const context = resources.context, basemap = resources.basemap;
    const render = (mapBasemap: MapBasemap) => request(
      [geometry, context, mapBasemap, src, hillshadeSrc, contours, opacity, stationPositions, vector, runoff, catchment, overview, markerKey, renderReportMap],
      () => renderReportMap({ geometry, context, basemap: mapBasemap, src, hillshadeSrc, contours, opacity, stations, vector, runoff, catchment, overview, markers }),
    );
    setResult(null);
    setOsmResult(null);
    setMapRenderErrors({ osm: "", satellite: "" });
    const osmRender = overview && resources.osmBasemap ? render(resources.osmBasemap) : Promise.resolve(null);
    const outcome = <T,>(promise: Promise<T>) => promise.then(
      value => ({ value, error: "" }),
      reason => ({ value: null, error: reason instanceof Error ? reason.message : "Map tiles could not be loaded." }),
    );
    Promise.all([outcome(render(basemap)), outcome(osmRender)])
      .then(([satellite, osm]) => {
        if (active) {
          setResult(satellite.value);
          setOsmResult(osm.value);
          setMapRenderErrors({ satellite: satellite.error, osm: osm.error });
        }
      })
      .finally(() => { window.__TERRAPULSE_REPORT_PENDING__ = Math.max(0, (window.__TERRAPULSE_REPORT_PENDING__ ?? 1) - 1); });
    return () => { active = false; };
  }, [geometry, resources.context, resources.basemap, resources.osmBasemap, src, hillshadeSrc, contours, opacity, stationPositions, vector, runoff, catchment, overview, markerKey, missingLayer, request]);

  if (!geometry || missingLayer) return null;
  const { basemapCredit, satelliteCredit } = satelliteBasemapCredit(resources.basemap);
  const osmCredit = (resources.osmBasemap?.attribution ?? "")
    .replace(/&amp;/g, "&").replace(/&copy;/g, "©").replace(/<[^>]*>/g, "");
  const osmAttribution = /openstreetmap/i.test(`${resources.osmBasemap?.url} ${osmCredit}`)
    ? <a href={DATASETS.openstreetmap.url} target="_blank" rel="noreferrer">{osmCredit || "OpenStreetMap contributors"}</a>
    : <>{osmCredit || "Basemap"} (link unavailable)</>;

  return (
    <figure className={`report-map-figure${overview ? " report-map-figure-key" : ""}${compact ? " report-map-compact" : ""}`}>
      <figcaption>{title}</figcaption>
      {overview ? (
        <div className="report-overview-map-grid">
          {resources.context
            ? <LocatorMaps context={resources.context} vertical />
            : <div className="report-overview-map-insets-placeholder">Preparing location insets…</div>}
          <div className="report-overview-map-pair">
            <div className="report-overview-map-column">
              <b>OpenStreetMap</b>
              {osmResult ? (
                <StaticMapImage map={osmResult} alt="Area of interest on OpenStreetMap" />
              ) : <div className="report-static-map-image report-map-placeholder">{mapRenderErrors.osm || (resources.error ? "Map unavailable" : "Preparing map…")}</div>}
            </div>
            <div className="report-overview-map-column">
              <b>Satellite imagery</b>
              {result ? (
                <StaticMapImage map={result} alt="Area of interest on satellite imagery" />
              ) : <div className="report-static-map-image report-map-placeholder">{mapRenderErrors.satellite || (resources.error ? "Map unavailable" : "Preparing map…")}</div>}
            </div>
            {osmResult && result && <div className="report-overview-shared-furniture">
              <MapFurniture extentWidthM={osmResult.extentWidthM} mapWidthFraction={0.5} />
            </div>}
          </div>
        </div>
      ) : result ? (
        <div className="report-map-frame">
          <StaticMapImage map={result} alt={`${title}, static map`} />
          <MapFurniture extentWidthM={result.extentWidthM} />
        </div>
      ) : !overview && (
        <div className="report-map-frame report-map-placeholder">{mapRenderErrors.satellite || (resources.error ? "Map unavailable" : "Preparing map…")}</div>
      )}
      {result?.warnings?.map(warning => <p role="status" key={warning}>{warning}</p>)}
      {!hideLegend && result?.legend && <MapLegend legend={result.legend} dataRange={dataRange} />}
      {extraLegend}
      {vector && (
        <MapLegend legend={{
          title: "Mapped categories",
          items: Array.from(new Map((vector.features ?? []).filter((feature: Row) => feature.properties?.name && feature.properties?.color).map((feature: Row) => [feature.properties.name, { label: feature.properties.name, color: feature.properties.color }])).values()),
        }} />
      )}
      {!hideLegend && legendText && <small className="report-map-legend-note">{legendText}</small>}
      {overview && <MapLegend legend={{
        items: [
          { label: "Area of interest", lineStyle: "aoi" },
          { label: "Village boundaries", lineStyle: "village" },
        ],
      }} />}
      {!hideNotes && <FigureNotes
        note={note}
        source={source ?? (overview ? SOURCES.boundaries.label : "Administrative boundaries")}
        sourceUrl={sourceUrl ?? (!source ? SOURCES.boundaries.url : undefined)}
        extraCredit={overview
          ? <>Satellite imagery: {satelliteCredit} · {osmAttribution}</>
          : basemapCredit ? <>Basemap: {satelliteCredit}{stations.length ? ` · ${mappedStations} stations mapped` : ""}</> : undefined}
      />}
    </figure>
  );
}

/** A report map: the raster capture (basemap and data layers) with its vector SVG stacked on top. */
function StaticMapImage({ map, alt }: { map: { image: string; overlay?: string }; alt: string }) {
  if (!map.overlay) return <img className="report-static-map-image" src={map.image} width={1280} height={1280} alt={alt} />;
  return (
    <div className="report-static-map-image report-map-layers">
      <img src={map.image} width={1280} height={1280} alt={alt} />
      <img className="report-map-vector" src={map.overlay} width={1280} height={1280} alt="" aria-hidden="true" />
    </div>
  );
}

/** Plain-text and linked credit for the satellite basemap, shared by every map and combined source lines. */
function satelliteBasemapCredit(basemap?: MapBasemap | null): { basemapCredit: string; satelliteCredit: ReactNode } {
  const basemapCredit = (basemap?.attribution ?? "")
    .replace(/&amp;/g, "&").replace(/&copy;/g, "©").replace(/&mdash;/g, "—").replace(/<[^>]*>/g, "")
    .replace(/^Tiles\s*©\s*Esri\s*[—-]+\s*Source:\s*/i, "").replace(/,?\s+and the\s+/g, ", ")
    .split(/,\s*/).filter((item: string, index: number, list: string[]) => item && list.indexOf(item) === index).join(", ");
  const satelliteCredit = /esri|arcgisonline/i.test(`${basemap?.url} ${basemap?.attribution}`)
    ? <a href={DATASETS.esri_basemap.url} target="_blank" rel="noreferrer">{basemapCredit || "Esri"}</a>
    : <>{basemapCredit || "Satellite basemap"} (link unavailable)</>;
  return { basemapCredit, satelliteCredit };
}

/** One note and source line for a group of figures that share them (section 5.2). */
function CombinedFigureNotes({ note, sources }: { note: ReactNode; sources: Array<{ label: string; url?: string }> }) {
  const resources = useContext(ReportMapResources);
  const { basemapCredit, satelliteCredit } = satelliteBasemapCredit(resources.basemap);
  return (
    <div className="report-figure-meta report-combined-notes">
      <p className="report-figure-note"><strong>Note:</strong> {note}</p>
      <p className="report-figure-source">
        <strong>Source:</strong>{" "}
        {sources.map((item, index) => <span key={item.label}>{index > 0 && "; "}{item.url ? <a href={item.url} target="_blank" rel="noreferrer">{item.label}</a> : item.label}</span>)}
        {basemapCredit && <> · Basemap: {satelliteCredit}</>}
      </p>
    </div>
  );
}

/** Class legend shared by the vegetation- and crop-intensity maps and charts of section 5.2. */
function IntensitySharedLegend({ includeNotCropland }: { includeNotCropland: boolean }) {
  return (
    <div className="report-shared-legend">
      <MapLegend legend={{
        title: "Number of seasons classified as vegetated (0–4)",
        items: [
          ...VEGETATION_INTENSITY.map(item => ({ label: item.label, color: item.color })),
          ...(includeNotCropland ? [{ label: "Not cropland (crop map only): basemap shown", lineStyle: "hollow" }] : []),
        ],
      }} />
    </div>
  );
}

function RunoffReportMap({ geometry, network, analysisId, jobId }: {
  geometry?: Row; network: RunoffNetwork; analysisId?: string; jobId?: string;
}) {
  const request = useReportValue<Promise<CatchmentFeature>>();
  const [result, setResult] = useState<{ key: string; network: RunoffNetwork; catchment: CatchmentFeature | null; error: string } | null>(null);
  const key = JSON.stringify([analysisId, jobId]);
  useEffect(() => {
    if (!analysisId || !jobId || !network.features.length) return;
    let active = true;
    window.__TERRAPULSE_REPORT_PENDING__ = (window.__TERRAPULSE_REPORT_PENDING__ ?? 0) + 1;
    request([analysisId, jobId, network], () =>
      post<CatchmentFeature>(`/api/terrain/analyses/${analysisId}/runoff/${jobId}/catchment/largest`)
        .then(value => {
          if (!network.features.some(feature => feature.properties.id === value.properties?.feature_id) ||
              !Number.isFinite(value.properties?.area_km2) || value.properties.area_km2 <= 0 ||
              !["Polygon", "MultiPolygon"].includes(value.geometry?.type) ||
              value.properties?.full_corridor?.type !== "LineString")
            throw new Error("The returned catchment geometry is invalid.");
          return value;
        }))
      .then(catchment => { if (active) setResult({ key, network, catchment, error: "" }); })
      .catch(reason => { if (active) setResult({ key, network, catchment: null, error: reason instanceof Error ? reason.message : "Catchment delineation failed." }); })
      .finally(() => { window.__TERRAPULSE_REPORT_PENDING__ = Math.max(0, (window.__TERRAPULSE_REPORT_PENDING__ ?? 1) - 1); });
    return () => { active = false; };
  }, [analysisId, jobId, network, key, request]);
  const current = result?.key === key && result.network === network ? result : null;
  const loading = !!analysisId && !!jobId && !!network.features.length && !current;
  const error = !network.features.length ? "No runoff corridors are available."
    : !analysisId || !jobId ? "The saved runoff job identifier is unavailable."
    : current?.error;
  const catchment = current?.catchment ?? null;
  const range = runoffAreaRange(network);
  if (loading) return <figure className="report-map-figure report-map-compact"><figcaption>Modelled potential runoff corridors</figcaption><div className="report-map-frame report-map-placeholder" role="status">Delineating largest catchment…</div></figure>;
  return <InteractiveMap
      title="Modelled potential runoff corridors" geometry={geometry} runoff={network} catchment={catchment}
      opacity={0.34}
      extraLegend={<>
        {range && <MapLegend legend={{ type: "ramp", title: "Upstream area (log scale)", min: range.min, max: range.max,
          minLabel: areaText(range.min), maxLabel: areaText(range.max), unit: "",
          stops: range.min === range.max ? [[0, RUNOFF_HIGH_COLOR], [1, RUNOFF_HIGH_COLOR]] : [[0, RUNOFF_LOW_COLOR], [1, RUNOFF_HIGH_COLOR]] }} />}
        <div className="report-map-legend-note" aria-label="Runoff symbols"><span>» Flow direction</span><span>○ Confluence</span>
          {catchment && <><span><i style={{ background: "#f5a43a" }} />Largest upstream catchment</span>
            <span><i style={{ background: "#ffe44d" }} />Selected corridor</span>
            <span><i style={{ background: "#b65e13" }} />Natural boundary</span>
            <span><i style={{ background: "#b606d9" }} />AOI-clipped boundary (dashed)</span></>}
        </div>
        {error && <p role="status">Largest catchment unavailable: {error}</p>}
      </>}
      note={`Terrain-derived D8 flow paths, not observed streams.${catchment ? ` The highlighted corridor has the largest contributing catchment (${areaText(catchment.properties.area_km2)}), including area outside the AOI; only the portion within the map frame is shown.` : ""}${catchment?.properties.raster_edge_clipped ? " Catchment reaches the raster or NoData edge." : ""}`}
      source={SOURCES.dtm.label} sourceUrl={SOURCES.dtm.url} compact
    />;
}

function InterpretationTable({ title, rows }: { title: string; rows: Row[] }) {
  return <div className="report-table-wrap"><table className="report-table">
    <caption>{title}</caption>
    <thead><tr><th>Class</th><th>Interpretation</th></tr></thead>
    <tbody>{rows.length ? rows.map((row, index) => <tr key={`${row.name}-${index}`}>
      <th scope="row">{row.name ?? "Unnamed class"}</th>
      <td>{typeof row.interpretation === "string" && row.interpretation.trim() ? row.interpretation : "Interpretation unavailable"}</td>
    </tr>) : <tr><td colSpan={2}>No mapped classes are available for this area.</td></tr>}</tbody>
  </table></div>;
}

function mappedProfileRows(rows: Row[]) {
  return rows.filter(row => Number(row.area_sq_km) > 0 || Number(row.percentage_of_aoi) > 0);
}

function AquiferInterpretationTable({ principals }: { principals: Row[] }) {
  const rows = mappedProfileRows(principals).flatMap(principal => {
    const majors = mappedProfileRows(rowsOf(principal.major_aquifers));
    return (majors.length ? majors : [null]).map(major => ({ principal, major }));
  });
  return <div className="report-table-wrap"><table className="report-table report-table-text report-aquifer-table">
    <caption>Aquifer definitions</caption>
    <thead><tr><th>Principal aquifer</th><th>Major aquifer</th><th>Interpretation</th></tr></thead>
    <tbody>{rows.length ? rows.map(({ principal, major }, index) => {
      const majorInterpretation = typeof major?.interpretation === "string" ? major.interpretation.trim() : "";
      const principalInterpretation = typeof principal.interpretation === "string" ? principal.interpretation.trim() : "";
      return <tr key={`${principal.name}-${major?.name}-${index}`}>
        <th scope="row">{principal.name ?? "Unnamed aquifer"}</th>
        <td>{major?.name ?? "Not available"}</td>
        <td>{majorInterpretation || principalInterpretation || "Interpretation unavailable"}</td>
      </tr>;
    }) : <tr><td colSpan={3}>No mapped classes are available for this area.</td></tr>}</tbody>
  </table></div>;
}

function LocatorMaps({ context, vertical = false }: { context: ReportMapContext; vertical?: boolean }) {
  return (
    <div className={`report-locators${vertical ? " report-locators-vertical" : ""}`}>
      {(["state", "district", "subdistrict"] as const).map(level => <LocatorMap key={level} level={level} features={context.insets[level] ?? []} />)}
    </div>
  );
}

function LocatorMap({ level, features }: { level: string; features: Row[] }) {
  const image = useReportValue<string>();
  if (!features.length) return <div><b>{level}</b><p>Boundary unavailable</p></div>;
  try {
    return (
      <div>
        <b>{level}</b>
        <small>{features.filter(feature => feature.properties?.selected).map(feature => feature.properties?.name).filter(Boolean).join(", ")}</small>
        <img src={image([features, renderLocator], () => renderLocator(features))} alt={`${level} locator map, intersecting areas highlighted`} />
      </div>
    );
  } catch (reason) {
    return <div><b>{level}</b><p role="alert">{reason instanceof Error ? reason.message : "Locator map unavailable."}</p></div>;
  }
}

function AoiMap({ geometry, title = "Area of interest and administrative setting", overview = true }: { geometry: any; title?: string; overview?: boolean }) {
  return <InteractiveMap title={title} geometry={geometry} overview={overview} note="Inset locator maps highlight intersecting state, district and subdistrict boundaries." />;
}

function GroundwaterStationMap({ geometry, stations, insideCount }: { geometry: any; stations: Row[]; insideCount: number }) {
  return (
    <InteractiveMap
      title="Groundwater monitoring stations around the area"
      geometry={geometry}
      stations={stations}
      opacity={0.34}
      note={insideCount > 0
        ? `${insideCount} station${insideCount === 1 ? "" : "s"} fall inside the boundary; regional wells are shown for context.`
        : "No stations fall inside the boundary; the nearest regional wells are shown for context."}
      source={SOURCES.groundwater.label}
      sourceUrl={SOURCES.groundwater.url}
    />
  );
}

function MapFigure({ title, src, hillshadeSrc, contours, alt, legend, geometry, note, source, sourceUrl, compact = false, dataRange, hideLegend, hideNotes, markers }: {
  title: string; src?: string; hillshadeSrc?: string; contours?: Row; alt: string; legend?: string; geometry?: any; note?: string; source?: string; sourceUrl?: string; compact?: boolean; dataRange?: DataRange;
  hideLegend?: boolean; hideNotes?: boolean; markers?: ReportMapMarker[];
}) {
  if (!src) return null;
  return <><InteractiveMap title={title} geometry={geometry} src={src} hillshadeSrc={hillshadeSrc} contours={contours} opacity={0.34} legendText={legend} missingLayer={!src} note={note} source={source} sourceUrl={sourceUrl} compact={compact} dataRange={dataRange} hideLegend={hideLegend} hideNotes={hideNotes} markers={markers} /><span className="sr-only">{alt}</span></>;
}

function VectorProfileMap({ title, analysisId, dataset, view = "principal", aoiGeometry, note, source, sourceUrl, compact = false }: {
  title: string; analysisId?: string; dataset: "soil" | "aquifer"; view?: "principal" | "major"; aoiGeometry?: any; note?: string; source?: string; sourceUrl?: string; compact?: boolean;
}) {
  const [collection, setCollection] = useState<Row | null>(null);
  const request = useReportValue<Promise<Row>>();
  useEffect(() => {
    if (!analysisId) { setCollection(null); return; }
    let active = true;
    window.__TERRAPULSE_REPORT_PENDING__ = (window.__TERRAPULSE_REPORT_PENDING__ ?? 0) + 1;
    request([analysisId, dataset, view], () => get<Row>(`/api/area-profiles/${analysisId}/vector-profile/${dataset}?view=${view}`)).then(value => { if (active) setCollection(value); })
      .catch(() => { if (active) setCollection(null); })
      .finally(() => { window.__TERRAPULSE_REPORT_PENDING__ = Math.max(0, (window.__TERRAPULSE_REPORT_PENDING__ ?? 1) - 1); });
    return () => { active = false; };
  }, [analysisId, dataset, view, request]);
  const features = rowsOf(collection?.features);
  const positions = features.flatMap(feature => {
    const geo = feature.geometry;
    if (!geo) return [];
    const groups = geo.type === "Polygon" ? [geo.coordinates] : geo.type === "MultiPolygon" ? geo.coordinates : [];
    return groups.flat(2).filter((point: any) => Array.isArray(point) && Number.isFinite(point[0]) && Number.isFinite(point[1]));
  });
  if (!positions.length) return <InteractiveMap title={title} geometry={aoiGeometry} missingLayer />;
  return <InteractiveMap title={title} geometry={aoiGeometry ?? collection} vector={collection ?? undefined} opacity={0.34} note={note} source={source} sourceUrl={sourceUrl} compact={compact} />;
}

/* ---------- 7.2 Where water collects and which structures fit ---------- */

type LandscapeWater = {
  aoi_km2: number; cell_m: number; preview_url: string;
  wetness_km2: { dry: number; moist: number; wet: number };
  slope_km2: { level: number; gentle: number; sloping: number };
  soil_km2: { drains: number; medium: number; holds: number; rocky: number };
  soil_classes: Array<{ name: string; water_holding: string }>;
  no_data_km2: number; excluded_km2: { water: number; built: number };
  combinations: Array<{ wet: number; slope: number; soil: number; area_km2: number; share_pct: number; color: string }>;
  other_combinations_km2: number;
  candidates: {
    storage: { area_km2: number; share_pct: number; where: string | null };
    recharge: { area_km2: number; share_pct: number; where: string | null };
    check: { length_km: number; where: string | null };
  };
  spots: Array<{ n: number; kind: "recharge" | "storage" | "runoff_source"; patch_km2: number; where: string; lon?: number; lat?: number }>;
  palette: Record<string, string>; candidate_colors: Record<string, string>;
  has_landcover: boolean; landcover_year?: number | null; has_corridors: boolean;
};

const LW_INK = { wet: "#1b8fc4", slope: "#cf3c86", soil: "#a37b00" } as const;

/** Plain-language key: which blend means what for water, and what it suits. */
const LW_KEY: Array<{ id: string; colour: string; title: string; story: string; use: string; match: (r: { wet: number; slope: number; soil: number }) => boolean }> = [
  { id: "flat_clay", colour: "Pale yellow", title: "Flat land on soil that holds moisture", story: "Rain percolates slowly, so the soil holds moisture for longer.", use: "Good for crops; conserve soil moisture.", match: r => r.wet === 0 && r.slope === 0 && r.soil === 1 },
  { id: "clay_hollow", colour: "Green", title: "Low spots on clay soil that holds water", story: "Runoff collects here and stays at the surface instead of percolating.", use: "Best places for farm ponds and tanks.", match: r => r.wet > 0 && r.slope === 0 && r.soil === 1 },
  { id: "loam_hollow", colour: "Teal", title: "Low spots on soil where water percolates", story: "Runoff collects here and percolates down towards groundwater.", use: "Best places for recharge pits and percolation tanks.", match: r => r.wet > 0 && r.slope === 0 && r.soil < 1 },
  { id: "clay_slope", colour: "Orange", title: "Slopes on soil that holds moisture", story: "Rain drains quickly downslope towards lower ground.", use: "Slow the water down: bunds, trenches, plants.", match: r => r.wet === 0 && r.slope > 0 && r.soil === 1 },
  { id: "loam_slope", colour: "Pink", title: "Slopes on soil where water percolates", story: "Some rain percolates; the rest drains downslope.", use: "Contour trenches and tree planting.", match: r => r.wet === 0 && r.slope > 0 && r.soil < 1 },
  { id: "runoff_line", colour: "Violet", title: "Runoff lines on slopes", story: "Water gathers into channels as it flows downhill.", use: "Check dams and gully plugs.", match: r => r.wet > 0 && r.slope > 0 },
];

const LW_SPOT_TEXT: Record<string, (where: string) => ReactNode> = {
  recharge: where => <><b>Wet ground on soil where water percolates, {where}.</b> Runoff gathers here and can percolate to groundwater, so it is the area's best natural recharge zone.</>,
  storage: where => <><b>Low spots on clay soil that holds water, {where}.</b> Runoff collects and stays at the surface rather than draining away or percolating; these hollows suit storage ponds.</>,
  runoff_source: where => <><b>Sloping ground {where}.</b> Rain drains quickly towards the low spots, so this is where to slow water down, not where to store it.</>,
};

function LwTriangle({ palette }: { palette: Record<string, string> }) {
  // 9-cell triangle: corners = one layer, edges = two-way mixes, centre dot = all three; arrows point to "more"
  const S = 300, H = S * Math.sqrt(3) / 2, ox = 70, oy = 60;
  const P = (i: number, j: number): [number, number] => [ox + S / 2 - i * S / 6 + j * S / 3, oy + i * H / 3];
  const tri = (pts: Array<[number, number]>, fill: string, key: string) =>
    <polygon key={key} points={pts.map(p => p.join(",")).join(" ")} fill={fill} stroke="#fff" strokeWidth={3} strokeLinejoin="round" />;
  const pale = "#eeeae6";
  const [tx, ty] = P(0, 0), [blx, bly] = P(3, 0), [brx, bry] = P(3, 3), cx = ox + S / 2, cy = oy + 2 * H / 3;
  const arrow = (x1: number, y1: number, x2: number, y2: number, colour: string, id: string) =>
    <line x1={x1} y1={y1} x2={x2} y2={y2} stroke={colour} strokeWidth={2.4} markerEnd={`url(#lw-${id})`} />;
  return (
    <svg className="report-lw-triangle" viewBox="-10 0 460 450" role="img" aria-label="Colour key: blue wetter, pink steeper, yellow slower percolation (soil holds moisture); mixes show combinations">
      <defs>{Object.entries(LW_INK).map(([id, colour]) => (
        <marker key={id} id={`lw-${id}`} viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill={colour} /></marker>
      ))}</defs>
      {tri([P(0, 0), P(1, 0), P(1, 1)], palette.wet_2, "a")}
      {tri([P(1, 0), P(2, 0), P(2, 1)], palette.runoff_line, "b")}
      {tri([P(1, 1), P(2, 1), P(2, 2)], palette.clay_hollow, "c")}
      {tri([P(2, 0), P(3, 0), P(3, 1)], palette.slope_2, "d")}
      {tri([P(2, 1), P(3, 1), P(3, 2)], palette.clay_slope, "e")}
      {tri([P(2, 2), P(3, 2), P(3, 3)], palette.soil_2, "f")}
      {tri([P(1, 0), P(1, 1), P(2, 1)], pale, "g")}
      {tri([P(2, 0), P(2, 1), P(3, 1)], pale, "h")}
      {tri([P(2, 1), P(2, 2), P(3, 2)], pale, "i")}
      <circle cx={cx} cy={cy} r={13} fill={palette.all_three} stroke="#fff" strokeWidth={2.5} />
      {arrow(cx, cy - 30, tx, ty + 20, LW_INK.wet, "wet")}
      {arrow(cx - 25, cy + 15, blx + 35, bly - 18, LW_INK.slope, "slope")}
      {arrow(cx + 25, cy + 15, brx - 35, bry - 18, LW_INK.soil, "soil")}
      <text x={tx} y={ty - 26} textAnchor="middle" className="is-head" fill={LW_INK.wet}>Wetter</text>
      <text x={blx + 10} y={bly + 38} textAnchor="middle" className="is-head" fill={LW_INK.slope}>Steeper</text>
      <text x={brx - 10} y={bry + 38} textAnchor="middle" className="is-head" fill={LW_INK.soil}>Holds<tspan x={brx - 10} dy="32">moisture</tspan></text>
    </svg>
  );
}

/** Small 7.2 layer map without a basemap: the PNG fills, the AOI outline is an SVG path on top. */
function LwThumb({ src, geometry, alt }: { src: string; geometry?: any; alt: string }) {
  const [image, setImage] = useState<{ url: string; bounds: [[number, number], [number, number]] } | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!geometry) return;
    let active = true, url = "";
    window.__TERRAPULSE_REPORT_PENDING__ = (window.__TERRAPULSE_REPORT_PENDING__ ?? 0) + 1;
    fetch(src)
      .then(async response => {
        const bounds = JSON.parse(response.headers.get("X-Bounds") || "null");
        if (!response.ok || !Array.isArray(bounds) || bounds.length !== 2) throw new Error("no bounds");
        url = URL.createObjectURL(await response.blob());
        if (active) setImage({ url, bounds: bounds as [[number, number], [number, number]] });
      })
      .catch(() => { if (active) setFailed(true); })
      .finally(() => { window.__TERRAPULSE_REPORT_PENDING__ = Math.max(0, (window.__TERRAPULSE_REPORT_PENDING__ ?? 1) - 1); });
    return () => { active = false; if (url) URL.revokeObjectURL(url); };
  }, [src, geometry]);
  // No AOI to draw (older summary) or the fetch failed: the server burned the outline in.
  if (!geometry || failed) return <img src={src.replace("&marks=0", "")} alt={alt} />;
  if (!image) return <div className="report-lw-thumb-placeholder" aria-busy="true" />;
  const mercY = (lat: number) => Math.log(Math.tan(Math.PI / 4 + lat * Math.PI / 360));
  const [[south, west], [north, east]] = image.bounds;
  const spanX = (east - west) * Math.PI / 180, spanY = mercY(north) - mercY(south);
  const scale = 1000 / Math.max(spanX, spanY);
  const width = spanX * scale, height = spanY * scale;
  const point = ([lon, lat]: number[]) =>
    `${(((lon - west) * Math.PI / 180) * scale).toFixed(2)},${((mercY(north) - mercY(lat)) * scale).toFixed(2)}`;
  const rings: number[][][] = [];
  const collect = (g: any) => {
    if (!g) return;
    if (g.type === "FeatureCollection") g.features.forEach((f: any) => collect(f.geometry));
    else if (g.type === "Feature") collect(g.geometry);
    else if (g.type === "Polygon") rings.push(...g.coordinates);
    else if (g.type === "MultiPolygon") g.coordinates.forEach((polygon: number[][][]) => rings.push(...polygon));
  };
  collect(geometry);
  const d = rings.map(ring => `M${ring.map(point).join("L")}Z`).join("");
  return (
    <svg className="report-lw-thumb" viewBox={`0 0 ${width.toFixed(2)} ${height.toFixed(2)}`} role="img" aria-label={alt}>
      <image href={image.url} x={0} y={0} width={width} height={height} preserveAspectRatio="none" />
      <path d={d} fill="none" stroke="#28323c" strokeWidth={2} strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

function LandscapeWaterSection({ lw, sectionNum, hardRock, geometry }: { lw: LandscapeWater; sectionNum: string; hardRock: boolean; geometry?: any }) {
  const area = lw.aoi_km2 || 1;
  const pct = (value: number) => pctText(share(value, area), 0);
  // Draw the AOI outline and the numbered places as vectors on top of the PNG, so they stay sharp.
  // Older summaries have no spot coordinates; the server then burns them into the PNG as before.
  const vectorMarks = lw.spots.every(spot => Number.isFinite(spot.lon) && Number.isFinite(spot.lat));
  const map = (layer: string) => `${lw.preview_url}?layer=${layer}${vectorMarks ? "&marks=0" : ""}`;
  const markers = vectorMarks ? lw.spots.map(spot => ({ lon: spot.lon as number, lat: spot.lat as number, label: String(spot.n) })) : undefined;
  const present = LW_KEY.filter(key => lw.combinations.some(row => key.match(row)));
  const absent = LW_KEY.filter(key => !present.includes(key));
  const soilHolds = lw.soil_km2.holds, soilDrains = lw.soil_km2.medium + lw.soil_km2.drains;
  const ramp = (prefix: string, from: string, to: string) => (
    <div className="report-lw-ramp">
      {[0, 1, 2].map(i => <i key={i} style={{ background: lw.palette[`${prefix}_${i}`] }} />)}
      <span>{from} <b style={{ color: LW_INK[prefix as keyof typeof LW_INK] }}>→</b> {to}</span>
    </div>
  );
  const c = lw.candidates;
  // When most of the soil map here is "rocky or non-soil", the combined map is mostly one grey: say why.
  const rockyShare = share(lw.soil_km2.rocky, area) ?? 0;
  const rockyNote = rockyShare >= 50
    ? `The soil map gives no texture class for ${rockyShare >= 99.5 ? "this whole area" : `${pctText(rockyShare, 0)} of this area`}: it is mapped as rocky or non-soil (a class that also covers built-up land and water). How fast water percolates cannot be judged there, so ${rockyShare >= 99.5 ? "the map is" : "those parts are"} shown in plain grey; wetness and slope are still shown in their own maps above. `
    : "";
  return <>
    <h4>{sectionNum} Where water collects and which structures fit</h4>
    <p className="report-runner-text">
      Whether a pond, a recharge pit or a check dam will work depends on three questions: where rainwater drains to, how fast it moves, and whether it percolates into the ground or stays at the surface. This section answers each question for the area, combines the answers on one map, and ends with the places worth checking on the ground.
    </p>

    <h5>Three things that decide where water goes</h5>
    <figure className="report-chart report-chart-wide report-lw-trio">
      <figcaption>Where water collects, how steep the ground is, and how fast water percolates into the soil</figcaption>
      <div className="report-lw-trio-grid">
        <div>
          <h6>Where does water collect?</h6>
          <LwThumb src={`${map("wet")}&trim=1`} geometry={vectorMarks ? geometry : undefined} alt="Wetness map: darker blue where runoff collects" />
          {ramp("wet", "drier", "wetter")}
          <p>Darker blue marks hollows and channels where runoff gathers: {areaText(lw.wetness_km2.wet)} is very wet and {areaText(lw.wetness_km2.moist)} moderately wet.</p>
        </div>
        <div>
          <h6>How steep is the ground?</h6>
          <LwThumb src={`${map("slope")}&trim=1`} geometry={vectorMarks ? geometry : undefined} alt="Slope map: darker pink on steeper ground" />
          {ramp("slope", "flat", "steeper")}
          <p>{pct(lw.slope_km2.level)} of the area is flat (under 3% slope){lw.slope_km2.level / area > 0.7 ? ", so water moves slowly" : ""}; {pct(lw.slope_km2.gentle + lw.slope_km2.sloping)} has gentle or steeper slopes where rain drains away faster.</p>
        </div>
        <div>
          <h6>How fast does water percolate?</h6>
          <LwThumb src={`${map("soil")}&trim=1`} geometry={vectorMarks ? geometry : undefined} alt="Soil percolation map: darker yellow where water percolates slowly and the soil holds moisture" />
          {ramp("soil", "percolates", "holds moisture")}
          <p>{soilHolds >= soilDrains ? `Most of the area (${pct(soilHolds)}) has clay-rich soil where water percolates slowly and moisture is held` : `${pct(soilHolds)} of the area has clay-rich soil where water percolates slowly and moisture is held`}{soilDrains > 0 ? `; ${pct(soilDrains)} has lighter soil where water percolates more easily` : ""}{lw.soil_km2.rocky > 0 ? `; ${pct(lw.soil_km2.rocky)} is rocky or shallow` : ""}.</p>
        </div>
      </div>
      <FigureNotes
        note={`Each map shows one layer; darker colour means more. Wetness uses the Topographic Wetness Index (very wet = very high class, moderately wet = high class); soil textures are grouped by how fast water percolates through them. Slope, soil texture and wetness are among the layers most used for siting water-harvesting structures (${LITERATURE.silva.cite}; ${LITERATURE.ahmedErbil.cite}).`}
        source={`${SOURCES.dtm.label}; ${SOURCES.soil.label}`}
      />
    </figure>

    <h5>How the three combine</h5>
    <p className="report-runner-text">On the combined map the three layers mix like paint. Where two are strong, their colours blend, and each blend tells a different water story.</p>
    <div className="report-lw-combo">
      <MapFigure
        geometry={geometry}
        title="Where water collects, how steep the ground is, and how fast water percolates"
        src={map("combined")}
        markers={markers}
        alt="Combined wetness, slope and soil map with numbered places"
        note={`${lw.spots.length ? "Numbers on the map match the numbered places described below. " : ""}${rockyNote}Grey areas have no terrain or soil data (for example open water).`}
        source={`${SOURCES.dtm.label}; ${SOURCES.soil.label}`}
        sourceUrl={SOURCES.dtm.url}
      />
      <aside className="report-lw-read" aria-label="How to read the combined map">
        <div className="report-lw-howto">
          <h6>How to read this map</h6>
          <div className="report-lw-howto-grid">
            <LwTriangle palette={lw.palette} />
            <ol>
              <li><b style={{ color: LW_INK.wet }}>Blue</b> means wet ground.</li>
              <li><b style={{ color: LW_INK.slope }}>Pink</b> means sloping ground.</li>
              <li><b style={{ color: LW_INK.soil }}>Yellow</b> means clay-rich soil: water percolates slowly and moisture is held.</li>
              <li>Where two meet, the colours mix. Find the colour below.</li>
            </ol>
          </div>
        </div>
        <h6>What each colour means</h6>
        <ul className="report-lw-key">
          {present.map(key => (
            <li key={key.id}>
              <i style={{ background: lw.palette[key.id] }} />
              <div><b>{key.colour}: {key.title}</b><span>{key.story} <em>{key.use}</em></span></div>
            </li>
          ))}
        </ul>
        <p className="report-lw-absent">Lighter shades of each colour mean moderately wet or gently sloping ground.</p>
        {absent.length > 0 && <p className="report-lw-absent">Not found in this area: {absent.map(key => key.colour.toLowerCase()).join(", ")}.</p>}
      </aside>
    </div>

    {lw.spots.length > 0 && <>
      <h5>{lw.spots.length === 1 ? "One place" : `${["", "One", "Two", "Three"][lw.spots.length]} places`} that tell the story of this area</h5>
      <ol className="report-lw-spots">
        {lw.spots.map(spot => <li key={spot.n}><b>Place {spot.n}.</b> {LW_SPOT_TEXT[spot.kind]?.(spot.where)}</li>)}
      </ol>
    </>}

    <h5>Candidate zones for water-harvesting structures</h5>
    <p className="report-runner-text">
      Applying simple screening rules to the same three layers{lw.has_landcover ? `, and leaving out built-up land and existing water bodies mapped in ${lw.landcover_year ?? "the latest land-cover year"},` : ""} gives three kinds of candidate zone. The slope limits follow the Integrated Mission for Sustainable Development guidelines ({LITERATURE.imsd.cite}), and each structure type has its own rules, as in established GIS screening methods ({LITERATURE.mbilinyi.cite}; {LITERATURE.shashikumar.cite}). The zones show where to look first on the ground, not where to build.
    </p>
    <div className="report-lw-combo">
      <MapFigure
        geometry={geometry}
        title="Candidate zones for water-harvesting structures"
        src={map("candidates")}
        markers={markers}
        alt="Candidate zones for recharge, storage and check structures"
        note={`Screening zones, not engineering sites.${lw.has_corridors ? " Thin grey-blue lines are all modelled runoff paths; red lines are the main ones." : ""}`}
        source={`${SOURCES.dtm.label}; ${SOURCES.soil.label}${lw.has_landcover ? `; ${SOURCES.lulc.label}` : ""}`}
        sourceUrl={SOURCES.dtm.url}
      />
      <div className="report-lw-read">
        <ul className="report-lw-cands">
          <li><i style={{ background: lw.candidate_colors.recharge }} /><div><b>Recharge pits and percolation tanks · {areaText(c.recharge.area_km2)}</b><span>Wet ground on soil where water percolates, almost flat{c.recharge.where ? `, mostly ${c.recharge.where}` : ""}.</span></div></li>
          <li><i style={{ background: lw.candidate_colors.storage }} /><div><b>Farm ponds and storage tanks · {areaText(c.storage.area_km2)}</b><span>The wettest low spots on clay soil that holds water at the surface, on flat ground{c.storage.where ? `, mostly ${c.storage.where}` : ""}.</span></div></li>
          {lw.has_corridors && <li><i className="is-line" style={{ background: lw.candidate_colors.check }} /><div><b>Check dams and nala bunds · {fmt(c.check.length_km, 1)} km of channel</b><span>Main runoff paths with enough fall for a small structure{c.check.where ? `, mostly ${c.check.where}` : ""}.</span></div></li>}
          {lw.has_landcover && <>
            <li><i style={{ background: "#9ec7e6" }} /><div><span>Existing water{lw.landcover_year ? ` (${lw.landcover_year})` : ""}, left out · {areaText(lw.excluded_km2.water)}</span></div></li>
            <li><i style={{ background: "#bdbdbd" }} /><div><span>Built-up land{lw.landcover_year ? ` (${lw.landcover_year})` : ""}, left out · {areaText(lw.excluded_km2.built)}</span></div></li>
          </>}
        </ul>
        <DataNoteBox
          title="Before building"
          text={`${hardRock ? `The rock below is hard rock, so water recharges only where it is weathered or cracked (${LITERATURE.doke.cite}). ` : ""}Each recharge site needs a percolation test, and each pond site a check that water really ponds after monsoon rain; check dams need a channel survey, as slope rules alone can miss unsuitable sites (${LITERATURE.suhara.cite}). Land ownership and existing structures also need confirming (${LITERATURE.cgwbManual.cite}).`}
        />
      </div>
    </div>

    <div className="report-table-wrap">
      <table className="report-table report-table-text">
        <caption>Candidate zones by structure type, screening rule and first field check</caption>
        <thead><tr><th>Structure type</th><th>Screening rule</th><th>Extent</th><th>Share of area</th><th>Verify first</th></tr></thead>
        <tbody>
          <tr><th><i className="report-swatch" style={{ background: lw.candidate_colors.storage }} />Farm ponds, storage tanks</th><td>Very wet, slope under 3%, clay soil that holds water at the surface</td><td>{areaText(c.storage.area_km2)}</td><td>{pctText(c.storage.share_pct)}</td><td>Ponding after monsoon rain; land ownership; inlet from the nearest runoff path</td></tr>
          <tr><th><i className="report-swatch" style={{ background: lw.candidate_colors.recharge }} />Recharge pits, percolation tanks</th><td>Moist or wet, slope under 5%, soil where water percolates fast or moderately</td><td>{areaText(c.recharge.area_km2)}</td><td>{pctText(c.recharge.share_pct)}</td><td>Percolation test; depth to weathered rock; distance to wells</td></tr>
          {lw.has_corridors && <tr><th><i className="report-swatch" style={{ background: lw.candidate_colors.check }} />Check dams, nala bunds, gully plugs</th><td>Main modelled runoff paths, slope 1–15%</td><td>{fmt(c.check.length_km, 1)} km</td><td>—</td><td>Walk the channel in the monsoon; bed and bank stability; existing structures</td></tr>}
        </tbody>
      </table>
    </div>

    <div className="report-table-wrap">
      <table className="report-table report-table-text">
        <caption>Area of each colour on the combined map</caption>
        <thead><tr><th>Colour</th><th>Wetness</th><th>Slope</th><th>Soil</th><th>Area</th><th>Share of area</th></tr></thead>
        <tbody>
          {lw.combinations.map((row, index) => (
            <tr key={index}>
              <th><i className="report-swatch" style={{ background: row.color }} />{LW_KEY.find(key => key.match(row))?.title ?? (row.soil < 1 ? "Flat land on soil where water percolates" : "Flat land on soil that holds moisture")}</th>
              <td>{["Not wet", "Moderately wet", "Very wet"][row.wet === 0 ? 0 : row.wet < 1 ? 1 : 2]}</td>
              <td>{["Under 3%", "3–8%", "8% or more"][row.slope === 0 ? 0 : row.slope < 1 ? 1 : 2]}</td>
              <td>{row.soil === 1 ? "Slow percolation" : row.soil >= 0.5 ? "Moderate percolation" : "Fast percolation"}</td>
              <td>{areaText(row.area_km2)}</td><td>{pctText(row.share_pct)}</td>
            </tr>
          ))}
          {lw.other_combinations_km2 > 0 && <tr><th>Other small combinations</th><td colSpan={3}>—</td><td>{areaText(lw.other_combinations_km2)}</td><td>{pct(lw.other_combinations_km2)}</td></tr>}
          {lw.no_data_km2 > 0 && <tr><th><i className="report-swatch" style={{ background: "#e1e4e2" }} />No terrain or soil data</th><td colSpan={3}>—</td><td>{areaText(lw.no_data_km2)}</td><td>{pct(lw.no_data_km2)}</td></tr>}
        </tbody>
      </table>
    </div>
    <p className="report-table-note">
      Layers: 15 m terrain model (slope, Topographic Wetness Index), regional soil polygons grouped by how fast water percolates ({lw.soil_classes.map(s => `${s.name}: ${({ holds: "slow", medium: "moderate", drains: "fast", rocky: "rocky or shallow" } as Record<string, string>)[s.water_holding] ?? s.water_holding}`).join("; ")}). Thresholds are screening values from watershed practice and need local field calibration.
    </p>
  </>;
}

/* ---------- Main Report Component ---------- */

export default function SummaryReport({ batchId, revision, printAfterLoad = false }: { batchId?: string | null; revision?: string; printAfterLoad?: boolean }) {
  const reportRef = useRef<HTMLElement | null>(null);
  const [report, setReport] = useState<Report | null>(null);
  const [figureIndex, setFigureIndex] = useState<Array<{ id: string; num: string; title: string }>>([]);
  const [tableIndex, setTableIndex] = useState<Array<{ id: string; num: string; title: string }>>([]);
  const request = useReportValue<Promise<Report>>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [progress, setProgress] = useState<ReportProgress | null>(null);
  const [exportingPdf, setExportingPdf] = useState(false);
  const [printing, setPrinting] = useState(false);
  const [exportMessage, setExportMessage] = useState("");
  const printMode = window.location.pathname === "/report/print";
  const requestedWidth = Number(new URLSearchParams(window.location.search).get("chart_width"));
  const chartWidth = Number.isInteger(requestedWidth) && requestedWidth >= 120 && requestedWidth <= 3000 ? requestedWidth : undefined;
  const siteName = new URLSearchParams(window.location.search).get("site_name")?.trim() || "";
  const mapResources = useReportMapResources(report?.aoi?.geometry);

  const downloadBlob = (blob: Blob, filename: string) => {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const exportPdf = async () => {
    if (!batchId || exportingPdf) return;
    setExportingPdf(true);
    setExportMessage("");
    try {
      const { blob, filename } = await downloadReportPdf({ batch_id: batchId, ...(chartWidth ? { chart_width: chartWidth } : {}), ...(siteName ? { site_name: siteName } : {}) });
      downloadBlob(blob, filename || "TerraPulse-Landscape-Assessment.pdf");
      setExportMessage("PDF download started.");
    } catch (reason) {
      setExportMessage(reason instanceof Error ? reason.message : "The PDF could not be generated.");
    } finally {
      setExportingPdf(false);
    }
  };

  const printReport = async () => {
    setPrinting(true); setExportMessage("");
    document.documentElement.classList.add("report-print-emulation");
    try {
      openIndexLists();
      await new Promise(resolve => window.setTimeout(resolve, 400));
      await waitForReportAssets();
      window.print();
    } catch (reason) {
      setExportMessage(reason instanceof Error ? reason.message : "The report could not be prepared for printing.");
    } finally {
      document.documentElement.classList.remove("report-print-emulation");
      setPrinting(false);
    }
  };

  const load = useCallback((force = false) => {
    if (!batchId) return;
    let active = true;
    request([batchId, revision], () => {
      setReport(null); setLoading(true); setError(""); window.__TERRAPULSE_REPORT_READY__ = false; window.__TERRAPULSE_REPORT_ERROR__ = null; window.__TERRAPULSE_REPORT_PENDING__ = 0;
      return post<Report>("/api/reports", { batch_id: batchId });
    }, force).then(result => { if (active) setReport(result); }).catch(reason => {
      const message = reason instanceof Error ? reason.message : "The report could not be assembled.";
      if (active) { setError(message); window.__TERRAPULSE_REPORT_ERROR__ = message; }
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [batchId, revision, request]);

  useEffect(() => {
    if (!batchId) { setReport(null); return; }
    return load();
  }, [batchId, load]);

  // While the backend assembles the report, poll which step it is on. Polling starts after a short
  // delay so fast (cached) reports never poll; failures are ignored, the plain message stays.
  useEffect(() => {
    if (!loading || !batchId) { setProgress(null); return; }
    let active = true;
    let timer = 0;
    const poll = () => {
      Promise.resolve()
        .then(() => get<ReportProgress>(`/api/reports/${encodeURIComponent(batchId)}/progress`))
        .then(next => { if (active) setProgress(next?.active ? next : null); })
        .catch(() => undefined)
        .finally(() => { if (active) timer = window.setTimeout(poll, 600); });
    };
    timer = window.setTimeout(poll, 300);
    return () => { active = false; window.clearTimeout(timer); };
  }, [loading, batchId]);

  // Lists of figures / tables are collapsible on screen but must always be expanded on paper.
  useEffect(() => {
    window.addEventListener("beforeprint", openIndexLists);
    if (printMode && report) openIndexLists();
    return () => window.removeEventListener("beforeprint", openIndexLists);
  }, [printMode, report]);

  useEffect(() => {
    const root = reportRef.current;
    if (!root || !report) return;
    const updateIndex = () => {
      const chapterCounters = new Map<string, { fig: number; tbl: number }>();
      const figures: Array<{ id: string; num: string; title: string }> = [];
      const tables: Array<{ id: string; num: string; title: string }> = [];
      const counterFor = (key: string) => {
        const counts = chapterCounters.get(key) ?? { fig: 0, tbl: 0 };
        chapterCounters.set(key, counts);
        return counts;
      };

      root.querySelectorAll<HTMLElement>("figure.report-chart, figure.report-map-figure, figure.report-stacked-share").forEach(figure => {
        if (figure.closest(".report-overview")) return;
        const chapterEl = figure.closest<HTMLElement>("[data-chapter-num]");
        if (!chapterEl) return;
        const chNum = chapterEl.dataset.chapterNum ?? "";
        const counts = counterFor(chNum);
        counts.fig += 1;
        const label = `${chNum}.${counts.fig}`;
        figure.id = `report-figure-${chNum}-${counts.fig}`;
        figure.dataset.figureNum = label;
        figure.dataset.figureLabel = `Figure ${label}`;
        const caption = figure.querySelector("figcaption");
        if (caption) caption.dataset.figureLabel = `Figure ${label}`;
        figures.push({ id: figure.id, num: `Figure ${label}`, title: caption?.textContent?.trim() || `Figure ${label}` });
      });

      root.querySelectorAll<HTMLTableElement>("table.report-table").forEach(table => {
        const chapterEl = table.closest<HTMLElement>("[data-chapter-num]");
        if (!chapterEl) return;
        const chNum = chapterEl.dataset.chapterNum ?? "";
        const counts = counterFor(chNum);
        counts.tbl += 1;
        const label = `${chNum}.${counts.tbl}`;
        table.id = `report-table-${chNum}-${counts.tbl}`;
        table.dataset.tableNum = label;
        const cap = table.querySelector("caption");
        if (cap) cap.dataset.tablePrefix = `Table ${label} · `;
        tables.push({ id: table.id, num: `Table ${label}`, title: cap?.textContent?.trim() || `Table ${label}` });
      });

      setFigureIndex(prev => JSON.stringify(prev) === JSON.stringify(figures) ? prev : figures);
      setTableIndex(prev => JSON.stringify(prev) === JSON.stringify(tables) ? prev : tables);
    };
    updateIndex();
    const observer = new MutationObserver(updateIndex);
    observer.observe(root, { childList: true, subtree: true });
    return () => observer.disconnect();
  }, [report]);

  useEffect(() => {
    if (!printMode || !report) return;
    let active = true;
    void (async () => {
      try {
        openIndexLists();
        await waitForReportAssets();
        if (active) { window.__TERRAPULSE_REPORT_READY__ = true; if (printAfterLoad) window.setTimeout(() => window.print(), 150); }
      } catch (reason) {
        if (active) window.__TERRAPULSE_REPORT_ERROR__ = reason instanceof Error ? reason.message : "Report images could not be decoded.";
      }
    })();
    return () => { active = false; window.__TERRAPULSE_REPORT_READY__ = false; };
  }, [printMode, printAfterLoad, report]);

  /* =================================================================
     Derived values. These re-shape existing analysis outputs for
     presentation; no environmental indicator is recalculated.
     ================================================================= */
  const area = report?.modules.area_profile?.data ?? {};
  const terrain = report?.modules.terrain?.data ?? {};
  const climate = report?.modules.climate?.data ?? {};
  const soil = climate.soil_moisture ?? {};
  const vegetation = report?.modules.vegetation?.data ?? {};
  const water = report?.modules.water?.data ?? {};
  const groundwater = report?.modules.groundwater?.data ?? {};

  const aoiArea = Number(report?.aoi?.area_km2) || 0;
  const periodText = report ? `${report.period.requested_start_year}–${report.period.requested_end_year}` : "";
  const completeYears = report?.period.complete_calendar_years ?? [];
  const completeAnnualRows = (rows: Row[]) => completeYears.length ? rows.filter(row => completeYears.includes(Number(row.year))) : rows;
  const generatedDate = report?.generated_at ? new Date(report.generated_at).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" }) : "";

  /* --- Setting --- */
  const admin = adminLevels(report?.aoi?.administrative_areas);
  const locationLine = adminLocationLine(admin);
  const locationNames = admin.flatMap(item => item.names).filter((name, index, names) => names.indexOf(name) === index);
  const extent = geometryExtent(report?.aoi?.geometry);
  const placeLabel = siteName || locationLine || "the assessment area";

  /* --- Land cover --- */
  const annualLulc = rowsOf(area.annual);
  const classes = rowsOf(area.classes);
  const observedLandCover = annualLulc.flatMap(year => rowsOf(year.classes))
    .filter(row => Number(row.area_km2) > 0 || Number(row.pixel_count) > 0);
  const classesInAoi = classes.filter(row => observedLandCover.some(observed =>
    row.code != null && observed.code != null ? String(row.code) === String(observed.code) : row.name === observed.name));
  const lastLulc = annualLulc.at(-1);
  const firstLulc = completeAnnualRows(annualLulc)[0] ?? annualLulc[0];
  const activeLulcClasses = rowsOf(lastLulc?.classes).filter(r => (Number(r.area_km2) || 0) > 0);
  const hasMultipleLulc = activeLulcClasses.length > 1;
  const lulcTotal = total(activeLulcClasses.map(r => Number(r.area_km2) || 0));
  const lulcShare = (row?: Row) => row ? num(row.share_of_aoi_percent) ?? share(Number(row.area_km2) || 0, lulcTotal) : null;
  const dominantLulc = [...activeLulcClasses].sort((a, b) => (Number(b.area_km2) || 0) - (Number(a.area_km2) || 0))[0];
  const dominantLulcShare = lulcShare(dominantLulc);
  const classArea = (yearRow: Row | undefined, cls: Row) => {
    const match = rowsOf(yearRow?.classes).find(item => (item.code != null && Number(item.code) === Number(cls.code)) || item.name === cls.name);
    return Number(match?.area_km2) || 0;
  };
  const lulcChangeRows = firstLulc && lastLulc && firstLulc !== lastLulc
    ? classes.map(cls => {
      const first = classArea(firstLulc, cls), last = classArea(lastLulc, cls);
      return { name: String(cls.name), color: cls.color ?? "#7b8780", first, last, change: last - first };
    }).filter(row => row.first >= 0.005 || row.last >= 0.005).sort((a, b) => b.last - a.last)
    : [];
  const largestChange = [...lulcChangeRows].sort((a, b) => Math.abs(b.change) - Math.abs(a.change))[0];
  const builtChange = lulcChangeRows.find(row => /built/i.test(row.name));
  const lulcWater = activeLulcClasses.find(row => /water/i.test(String(row.name)));

  /* --- Soils & aquifers --- */
  const soilTextureChartRows = [
    ...rowsOf(area.soil_profile?.categories).map(row => ({ name: String(row.name), area: Number(row.area_sq_km) || 0, color: row.color ?? "#929b96" })),
    ...(["null_or_missing", "unmapped"] as const).map(key => ({ name: humanise(key), area: Number(area.soil_profile?.[key]?.area_sq_km) || 0, color: area.soil_profile?.[key]?.color ?? "#cbd1cd" })),
  ].filter(r => r.area > 0);
  const hasMultipleSoils = soilTextureChartRows.length > 1;
  const mappedSoilRows = soilTextureChartRows.filter(row => !/unmapped|missing|null/i.test(row.name));
  const soilTotal = total(soilTextureChartRows.map(r => r.area));
  const dominantSoil = [...mappedSoilRows].sort((a, b) => b.area - a.area)[0];

  const aquiferChartRows = [
    ...(area.aquifer_profile?.principal_aquifers?.map((principal: Row) => ({
      name: String(principal.name),
      area: Number(principal.area_sq_km) || rowsOf(principal.major_aquifers).reduce((s, m) => s + (Number(m.area_sq_km) || 0), 0),
      color: principal.color ?? "#718096",
    })) ?? []),
    ...(["unclassified", "null_or_missing", "unmapped"] as const).map(key => ({ name: humanise(key), area: Number(area.aquifer_profile?.[key]?.area_sq_km) || 0, color: area.aquifer_profile?.[key]?.color ?? "#cbd1cd" })),
  ].filter(r => r.area > 0);
  const hasMultipleAquifers = aquiferChartRows.length > 1;
  const aquiferTotal = total(aquiferChartRows.map(r => r.area));
  const dominantAquifer = [...aquiferChartRows].filter(r => !/unmapped|missing|null|unclassified/i.test(r.name)).sort((a, b) => b.area - a.area)[0];

  /* --- Terrain --- */
  const terrainSummary = terrain.summary ?? {};
  const slopeClasses = rowsOf(terrainSummary.slope_classes);
  const slopeRows = slopeClasses.map(row => ({ label: String(row.class), area: Number(row.area_km2) || 0, ...slopeBounds(row.class) }));
  const steepArea = total(slopeRows.filter(r => r.lower >= 15).map(r => r.area));
  const gentleArea = total(slopeRows.filter(r => r.upper <= 8).map(r => r.area));
  const steepShare = share(steepArea, aoiArea);
  const gentleShare = share(gentleArea, aoiArea);
  const terrainIsGentle = slopeRows.length > 0 && (steepShare ?? 0) < 10;
  const elevMin = num(terrainSummary.elevation?.min), elevMax = num(terrainSummary.elevation?.max);
  const relief = elevMin != null && elevMax != null ? elevMax - elevMin : null;
  const corridorCount = num(terrain.runoff?.features?.length);

  /* --- Climate --- */
  const climateMonthly = rowsOf(climate.monthly);
  const climateAnnual = rowsOf(climate.annual);
  const soilMonthly = rowsOf(soil.monthly);
  const annualRain = num(climate.summary?.annual_mean_mm);

  const monthlyRainTable = (() => {
    const clim = rowsOf(climate.monthly_climatology);
    let rows: Array<{ month: string; mean_mm: number | null }>;
    if (clim.length === 12) {
      rows = clim.map((r, i) => ({ month: String(r.month ?? MONTH_NAMES[i]), mean_mm: num(r.rainfall_mm) }));
    } else {
      const completeM = climateMonthly.filter(r => !completeYears.length || completeYears.includes(Number(String(r.month).slice(0, 4))));
      rows = Array.from({ length: 12 }, (_, i) => {
        const mm = String(i + 1).padStart(2, "0");
        return { month: MONTH_NAMES[i], mean_mm: average(completeM.filter(r => String(r.month).endsWith(`-${mm}`)).map(r => num(r.precipitation_mm))) };
      });
    }
    if (!rows.some(r => r.mean_mm != null)) return [];
    // Shares use the reported mean annual total as denominator so they match the executive findings.
    const denominator = annualRain ?? total(rows.map(r => r.mean_mm));
    return rows.map((r, idx) => ({ ...r, idx, share_pct: share(r.mean_mm, denominator) }));
  })();
  const wettest = monthlyRainTable.reduce<(typeof monthlyRainTable)[number] | undefined>((best, cur) => (cur.mean_mm ?? -1) > (best?.mean_mm ?? -1) ? cur : best, undefined);
  const monsoonShare = monthlyRainTable.length ? total(monthlyRainTable.filter(r => r.idx >= 5 && r.idx <= 8).map(r => r.share_pct)) : null;
  const dryShare = monthlyRainTable.length ? total(monthlyRainTable.filter(r => r.idx >= 10 || r.idx <= 3).map(r => r.share_pct)) : null;
  const rainSoil = alignRainfallSoilMoisture(climateMonthly, soilMonthly, completeYears);
  const completeYearCount = num(climate.summary?.complete_rainfall_years) ?? completeYears.length;

  /* --- Vegetation --- */
  const vegSeasonal = rowsOf(vegetation.seasonal).filter(r => r.vegetation_km2 != null);
  const vegMeanSeasonArea = average(vegSeasonal.map(r => num(r.vegetation_km2)));
  const vegSeasonalScale = areaScale(vegSeasonal.map(r => num(r.vegetation_km2)));
  const vegSeasonMeans = ["WN", "SM", "MO", "PM"].map(season => {
    const vals = vegSeasonal.filter(r => r.season === season).map(r => Number(r.vegetation_km2)).filter(Number.isFinite);
    return { season, mean: average(vals), min: vals.length ? Math.min(...vals) : null, max: vals.length ? Math.max(...vals) : null };
  });
  const vegPeakSeason = vegSeasonMeans.reduce<(typeof vegSeasonMeans)[number] | null>((best, cur) => cur.mean != null && (!best || cur.mean > (best.mean ?? -Infinity)) ? cur : best, null);
  const vegLowSeason = vegSeasonMeans.reduce<(typeof vegSeasonMeans)[number] | null>((best, cur) => cur.mean != null && (!best || cur.mean < (best.mean ?? Infinity)) ? cur : best, null);
  const vegMonthly = rowsOf(vegetation.monthly);
  const vegPartialMonths = vegMonthly.filter(r => { const v = num(r.observed_pct); return v == null || v < 90; }).length;
  const vegMonsoonCloudCaveat = vegLowSeason?.season === "MO" && vegPartialMonths > 0;

  /* --- Surface water --- */
  const waterSeasonal = rowsOf(water.seasonal).filter(r => r.water_km2 != null);
  const waterMeanSeasonArea = average(waterSeasonal.map(r => num(r.water_km2)));
  const waterShare = share(waterMeanSeasonArea, aoiArea);
  const hasWaterData = waterMeanSeasonArea != null;
  const waterIsMaterial = hasWaterData && (waterShare ?? 0) >= 1;
  const waterSeasonMeans = ["WN", "SM", "MO", "PM"].map(season => ({ season, mean: average(waterSeasonal.filter(r => r.season === season).map(r => num(r.water_km2))) })).filter(r => r.mean != null);
  const waterPeak = [...waterSeasonMeans].sort((a, b) => (b.mean ?? 0) - (a.mean ?? 0))[0];
  const waterLow = [...waterSeasonMeans].sort((a, b) => (a.mean ?? 0) - (b.mean ?? 0))[0];
  const waterMonthlyObs = rowsOf(water.monthly).filter(r => r.water_km2 != null).length;
  const waterIntensitySeries = (Array.isArray(WATER_INTENSITY) ? WATER_INTENSITY : []) as unknown as Array<{ key: string; label: string; color: string }>;

  /* --- Groundwater --- */
  const gwRows = rowsOf(report?.groundwater?.stations ?? groundwater.stations);
  const gwUnique = Array.from(new Map(
    [...gwRows].sort((a, b) => String(a.month ?? "").localeCompare(String(b.month ?? ""))).map(row => [row.station_id, row])
  ).values());
  const gwStationColors = new Map<string, string>(gwUnique.map((station, index) => [station.station_id, groundwaterStationColor(index)]));
  const gwInsideCount = gwUnique.filter(row => row.inside_aoi).length;
  const validGroundwaterRows = gwRows.filter(row => row.station_status === "active" && row.qc_status === "qc_approved");
  // nearest station first, so the chart legend reads in the same order as the station table
  const gwStations = Array.from(new Map(validGroundwaterRows.map(row => [row.station_id, row])).values())
    .sort((a, b) => (num(a.distance_km) ?? Infinity) - (num(b.distance_km) ?? Infinity)
      || String(a.station_name ?? a.station_code ?? "").localeCompare(String(b.station_name ?? b.station_code ?? "")));
  const gwStationSeries = gwStations.map((station, index) => ({
    key: `station_${index}`,
    label: String(station.station_name ?? station.station_code ?? station.station_id),
    color: gwStationColors.get(station.station_id)!,
    stationId: station.station_id,
  }));
  const gwStationCount = num(report?.groundwater?.regional_stations_with_valid_records) ?? gwStations.length;
  const gwRecordCount = num(report?.groundwater?.valid_station_months) ?? validGroundwaterRows.length;
  const gwPeriod = yearSpan(validGroundwaterRows.map(row => Number(String(row.month).slice(0, 4))));
  const gwNearest = num([...gwUnique].sort((a, b) => (num(a.distance_km) ?? Infinity) - (num(b.distance_km) ?? Infinity))[0]?.distance_km);
  const gwRegionalDepth = rowsOf(report?.groundwater?.monthly_regional_depth);
  const groundwaterMonthly = rowsOf(groundwater.monthly);
  const gwDepthRows = [...new Set([
    ...validGroundwaterRows.map(row => String(row.month)),
    ...groundwaterMonthly.map(row => String(row.month)),
  ])].sort().map(month => {
    const row: Row = { month };
    gwStationSeries.forEach(series => {
      const values = validGroundwaterRows.filter(item => item.station_id === series.stationId && String(item.month) === month && typeof item.groundwater_elevation_m === "number").map(item => item.groundwater_elevation_m);
      row[series.key] = average(values);
    });
    row.aoi_elevation_idw = num(groundwaterMonthly.find(item => String(item.month) === month)?.groundwater_elevation_idw);
    return row;
  });
  const gwSeasonElevationRows = [{ season: "WN", months: [1, 2] }, { season: "SM", months: [3, 4, 5] }, { season: "MO", months: [6, 7, 8, 9] }, { season: "PM", months: [10, 11, 12] }].flatMap(({ season, months }) =>
    [...new Set(groundwaterMonthly.map(row => Number(String(row.month).slice(0, 4))))].sort((a, b) => a - b).map(year => {
      const values = groundwaterMonthly
        .filter(row => Number(String(row.month).slice(0, 4)) === year && months.includes(Number(String(row.month).slice(5, 7))))
        .map(row => num(row.groundwater_elevation_idw));
      return { year, season, label: `${year} ${season}`, value: average(values) };
    }).filter(row => row.value != null)
  ).sort((a, b) => a.year - b.year || ["WN", "SM", "MO", "PM"].indexOf(a.season) - ["WN", "SM", "MO", "PM"].indexOf(b.season));
  const gwAxis = groundwaterAxis([
    ...gwDepthRows.flatMap(row => [num(row.aoi_elevation_idw), ...gwStationSeries.map(series => num(row[series.key]))]),
    ...gwSeasonElevationRows.map(row => row.value),
  ]);
  const gwSeasonMeans = ["WN", "SM", "MO", "PM"].map(season => ({ season, mean: average(gwSeasonElevationRows.filter(r => r.season === season).map(r => r.value)) })).filter(r => r.mean != null);
  // Groundwater elevation (m AMSL): higher = shallower water table.
  const gwHighSeason = [...gwSeasonMeans].sort((a, b) => (b.mean ?? 0) - (a.mean ?? 0))[0];
  const gwLowSeason = [...gwSeasonMeans].sort((a, b) => (a.mean ?? 0) - (b.mean ?? 0))[0];
  const gwSeasonSwing = gwHighSeason && gwLowSeason ? Math.abs((gwHighSeason.mean ?? 0) - (gwLowSeason.mean ?? 0)) : null;
  const gwRechargePattern = gwHighSeason ? ["MO", "PM"].includes(gwHighSeason.season) : false;
  const gwSparse = gwRecordCount != null && (gwRecordCount < 24 || gwStationCount < 3);
  const gwRegionalValues = gwRegionalDepth.map(row => num(row.mean_depth_m_bgl)).filter((v): v is number => v != null);

  /* --- Map sources --- */
  const vegMapYear = latestMappedYear(rowsOf(vegetation.annual), VEGETATION_PRESENT_KEYS);
  const waterMapYear = latestMappedYear(rowsOf(water.annual), WATER_PRESENT_KEYS);
  const coverMapSrc = report?.modules.area_profile?.analysis_id && lastLulc?.year ? `/api/area-profiles/${report.modules.area_profile.analysis_id}/preview?year=${lastLulc.year}` : undefined;
  const terrainMapSrc = (layer: string) => report?.modules.terrain?.analysis_id ? `/api/terrain/analyses/${report.modules.terrain.analysis_id}/preview?layer=${encodeURIComponent(layer)}` : undefined;
  const vegMapSrc = report?.modules.vegetation?.analysis_id && vegMapYear != null ? `/api/analyses/${report.modules.vegetation.analysis_id}/preview?layer=annual:${vegMapYear}` : undefined;
  const waterMapSrc = report?.modules.water?.analysis_id && waterMapYear != null ? `/api/analyses/${report.modules.water.analysis_id}/preview?layer=annual:${waterMapYear}` : undefined;

  /* --- Crop intensity (section 5.2): vegetation persistence on cells mapped as Crops --- */
  const crop = report?.crop_intensity ?? null;
  const cropSummary = crop?.summary;
  const cropByYear = new Map(rowsOf(crop?.annual).map(row => [row.year, row]));
  // Same years as the vegetation chart; a year without a crop row stays a gap.
  const cropRows = rowsOf(vegetation.annual).map(row => cropByYear.get(row.year) ?? { year: row.year });
  const hasCrop = !!cropSummary?.has_cropland && cropRows.some(row => (num(row.cropland_km2) ?? 0) > 0);
  const noCropland = !!crop && !cropSummary?.has_cropland;
  const cropMapRow = vegMapYear != null ? cropByYear.get(vegMapYear) : undefined;
  const cropMapSrc = hasCrop && crop?.preview_url && vegMapYear != null && (num(cropMapRow?.cropland_km2) ?? 0) > 0
    ? `${crop.preview_url}?year=${vegMapYear}` : undefined;
  const cropFallbackYears = (cropSummary?.fallback_years ?? []).filter(year => cropByYear.get(year)?.cropland_km2 != null);
  const cropFallbackMask = cropFallbackYears.length ? cropByYear.get(cropFallbackYears[0])?.mask_year as number | undefined : undefined;
  const cropMarkers = Object.fromEntries(cropFallbackYears.map(year => [String(year), " †"]));
  const cropland = num(cropSummary?.cropland_km2);
  const cropMulti = num(cropSummary?.multi_season_km2);
  const cropFallow = num(cropSummary?.fallow_km2);
  const cropMultiShare = share(cropMulti, cropland);
  const cropFallowShare = share(cropFallow, cropland);
  const vegMulti = num(cropSummary?.vegetation_multi_season_km2);
  const cropChange = cropSummary?.change;
  const cropChangeText = cropChange
    ? Math.abs(cropChange.cropland_km2) < 0.005
      ? `Cropland was essentially unchanged between ${cropChange.start_year} and ${cropChange.end_year}`
      : `Cropland ${cropChange.cropland_km2 > 0 ? "increased" : "decreased"} by ${areaText(Math.abs(cropChange.cropland_km2))} between ${cropChange.start_year} and ${cropChange.end_year}`
    : null;
  const cropMultiOnCropland = num(cropSummary?.multi_season_on_cropland_pct);

  /* --- Findings & priorities --- */
  const executiveFindings = (report?.findings ?? []).slice(0, (report?.findings ?? []).some(finding => finding.rule_id === "CRP-01") ? 9 : 8).map(finding => ({
    basis: basisPhrase(finding.evidence_type),
    confidence: humanise(finding.confidence),
    confidenceReason: finding.confidence_reason ?? "",
    ruleId: finding.rule_id,
    text: finding.observation,
    chapter: FINDING_CHAPTERS[finding.rule_id.split("-")[0]],
  })).filter(finding => finding.text);

  type Priority = { sector: string; issue: string; response?: string; basis: string; chapter?: string; verify: string };
  const backendPriorities: Priority[] = (report?.sector_priorities ?? []).filter(item => item.rule_ids?.length).map(item => ({
    sector: item.sector,
    issue: item.issue_and_location,
    response: item.suggested_response,
    basis: cleanEvidence(item.evidence),
    chapter: chapterForRules(item.rule_ids),
    verify: item.validation || "Field verification on site",
  }));
  const fallbackPriorities: Priority[] = [
    vegPeakSeason && vegLowSeason && {
      sector: "Agriculture", chapter: "ch-5", basis: "Seasonal NDVI vegetation area",
      issue: `Green cover swings from ${pctText(share(vegLowSeason.mean, aoiArea))} of the area in ${SEASON_SHORT[vegLowSeason.season].toLowerCase()} to ${pctText(share(vegPeakSeason.mean, aoiArea))} in ${SEASON_SHORT[vegPeakSeason.season].toLowerCase()}.`,
      verify: "Crop calendar, irrigation and forage availability on the ground",
    },
    monsoonShare != null && {
      sector: "Water resource management", chapter: "ch-4", basis: "Reanalysis monthly rainfall climatology",
      issue: `${pctText(monsoonShare, 0)} of mean annual rainfall falls between June and September.`,
      verify: "Local rain-gauge records and existing storage capacity",
    },
    corridorCount != null && corridorCount > 0 && {
      sector: "Watershed development", chapter: "ch-3", basis: "15 m terrain flow-accumulation model",
      issue: `${fmt(corridorCount, 0)} modelled runoff corridors organise surface drainage${terrainIsGentle ? " across gently sloping ground" : ""}.`,
      verify: "Walkover of mapped corridors, outlets and existing drainage structures",
    },
    gwUnique.length > 0 && {
      sector: "Groundwater management", chapter: "ch-6", basis: "Regional India-WRIS / CGWB station records",
      issue: gwInsideCount > 0 ? `${gwInsideCount} monitoring station(s) lie inside the boundary.` : `No monitoring station lies inside the boundary; the nearest is ${fmt(gwNearest, 1)} km away.`,
      verify: "Depth-to-water measurements in wells inside the area",
    },
    slopeRows.length > 0 && {
      sector: "Land and ecosystem management", chapter: "ch-3", basis: "15 m terrain slope classes",
      issue: `${pctText(steepShare)} of the area lies on slopes of 15% or more.`,
      verify: "Field slope, erosion and land-cover condition checks",
    },
  ].filter(Boolean) as Priority[];
  const priorities = backendPriorities.length ? backendPriorities : fallbackPriorities;

  /* --- Indicative landscape units (rule framework, joint areas not computed) --- */
  const slopeGroups = [
    { key: "gentle", label: "Gentle ground", rule: "Slope <15%", steep: false },
    { key: "steep", label: "Steep ground", rule: "Slope ≥15%", steep: true },
  ];
  const landscapeUnits = mappedSoilRows.length
    ? mappedSoilRows.flatMap(soilRow => slopeGroups.map(group => ({
      key: `${group.key}-${soilRow.name}`,
      name: `${group.label} on ${soilRow.name.toLowerCase()}`,
      slopeRule: group.rule,
      soilRule: soilRow.name,
      behaviour: `${textureBehaviour(soilRow.name)}; ${group.steep ? "steeper gradients raise runoff velocity and erosion exposure" : "low gradients favour percolation and ponding in hollows"}.`,
    })))
    : [];

  const has72 = !!report?.landscape_water || landscapeUnits.length > 0;

  /* --- Cross-indicator associations --- */
  const associations = report?.integrated_assessment ?? [];
  const supportedAssociations = associations.filter(row => row.status === "established" || row.status === "weak");
  const untestedAssociations = associations.filter(row => row.status === "not_assessed" || row.status === "insufficient_data");

  /* --- Executive synthesis --- */
  const overallSentences = [
    dominantLulc && `${dominantLulc.name} is the dominant land cover (${pctText(dominantLulcShare)} of the area in ${lastLulc?.year ?? "the latest year"})${dominantSoil ? `, largely on ${soilPhrase(dominantSoil.name)}` : ""}${dominantAquifer ? ` over ${dominantAquifer.name.toLowerCase()} aquifers` : ""}.`,
    relief != null && slopeRows.length > 0 && `The terrain is ${terrainIsGentle ? "gently sloping" : "strongly sloping"}, with ${fmt(relief, 0)} m of relief and ${pctText(steepShare)} of the area on slopes of 15% or more${corridorCount ? `; ${fmt(corridorCount, 0)} modelled corridors carry surface runoff` : ""}.`,
    annualRain != null && `Rainfall averages ${fmt(annualRain, 0)} mm a year${monsoonShare != null ? `, ${pctText(monsoonShare, 0)} of it between June and September` : ""}, so water availability is strongly seasonal.`,
    vegPeakSeason && vegLowSeason && `Satellite-derived green cover averages ${pctText(share(vegMeanSeasonArea, aoiArea), 0)} of the area per season, from ${pctText(share(vegLowSeason.mean, aoiArea), 0)} in ${SEASON_PHRASE[vegLowSeason.season]} to ${pctText(share(vegPeakSeason.mean, aoiArea), 0)} in ${SEASON_PHRASE[vegPeakSeason.season]}${hasCrop && cropMultiShare != null ? `; ${pctText(cropMultiShare, 0)} of cropland stays green in two or more seasons` : ""}.`,
    gwUnique.length > 0 && (gwInsideCount > 0
      ? `Groundwater is monitored at ${gwInsideCount} station(s) inside the boundary and further regional wells nearby.`
      : `Groundwater conditions can only be inferred from ${fmt(gwUnique.length, 0)} regional ${plural(gwUnique.length, "well")} outside the boundary.`),
  ].filter((sentence): sentence is string => typeof sentence === "string");

  const glanceItems: GlanceItem[] = [
    { icon: "area", label: "Assessment area", value: `${areaText(report?.aoi?.area_km2)}`, note: periodText },
    { icon: "terrain", label: "Elevation range", value: elevMin != null && elevMax != null ? `${fmt(elevMin, 0)}–${fmt(elevMax, 0)} m` : null, note: steepShare != null ? `${pctText(steepShare, 0)} on slopes ≥15%` : null },
    { icon: "climate", label: "Mean annual rainfall", value: annualRain != null ? `${fmt(annualRain, 0)} mm` : null, note: monsoonShare != null ? `${pctText(monsoonShare, 0)} falls Jun–Sep` : null },
    { icon: "land", label: "Dominant land cover", value: dominantLulc ? String(dominantLulc.name) : null, note: dominantLulcShare != null ? `${pctText(dominantLulcShare, 0)} of area, ${lastLulc?.year}` : null },
    { icon: "vegetation", label: "Seasonal green cover", value: vegMeanSeasonArea != null ? pctText(share(vegMeanSeasonArea, aoiArea), 0) : null, note: "of area, mean per season" },
    { icon: "well", label: "Groundwater monitoring", value: gwUnique.length ? `${fmt(gwUnique.length, 0)} ${plural(gwUnique.length, "well")}` : null, note: gwInsideCount ? `${gwInsideCount} inside the area` : gwNearest != null ? `nearest ${fmt(gwNearest, 1)} km away` : "outside the area" },
  ];

  if (!batchId) {
    return (
      <div className="summary-report report-empty">
        <p className="report-kicker">TerraPulse · Environmental Assessment</p>
        <h2>Select an area and period to generate the assessment</h2>
        <p className="report-runner-text">The report synthesises saved land, terrain, climate, vegetation and water analyses into a decision-ready document.</p>
      </div>
    );
  }

  // references.json decides each reference's name and link; documents (literature) cited by the soil and
  // aquifer modules are listed with the methods literature rather than as data sources
  const resolvedReferences = (report?.references ?? []).map(reference => ({ reference, match: findSource(reference.id ?? reference.name) }));
  const dataReferences = resolvedReferences.filter(({ match }) => match?.kind !== "literature")
    .map(({ reference, match }) => ({ key: reference.id ?? reference.name, name: match?.name ?? reference.name, url: reference.url || match?.url }));
  const methodReferences = [
    ...(report?.water_cycle && report.water_cycle.variables.length > 1 ? [{ key: "fewsNetIndia", text: LITERATURE.fewsNetIndia.text, url: LITERATURE.fewsNetIndia.url }] : []),
    ...(report?.landscape_water ? Object.entries(LITERATURE).filter(([id]) => !MODULE_LITERATURE_IDS.has(id) && id !== "fewsNetIndia")
      .map(([key, ref]) => ({ key, text: ref.text, url: "url" in ref ? ref.url : undefined })) : []),
    ...resolvedReferences.flatMap(({ match }) => match?.kind === "literature" ? [{ key: match.id, text: match.text, url: match.url }] : []),
  ].filter((ref, index, all) => all.findIndex(other => other.key === ref.key) === index)
    .sort((a, b) => a.text.localeCompare(b.text));

  const exportActions = (
    <div className="report-export-actions">
      <button type="button" onClick={() => void exportPdf()} disabled={!batchId || exportingPdf}>
        {exportingPdf ? "Preparing PDF…" : "Download PDF"}
      </button>
      <button type="button" onClick={() => void printReport()} disabled={!report || printing}>
        {printing ? "Preparing print…" : "Print report"}
      </button>
      {exportMessage && <p role={exportMessage.includes("started") ? "status" : "alert"}>{exportMessage}</p>}
    </div>
  );

  return (
    <ReportMapResources.Provider value={mapResources}>
      <article ref={reportRef} id="report-top" className={`summary-report${printMode ? " is-print-route" : ""}`} style={{ "--report-panel-width": chartWidth ?? 600 } as CSSProperties}>
        {/* before the report loads there is no section bar, so the export buttons sit above the content */}
        {!printMode && !report && exportActions}

        {loading && (
          <div className="report-message report-progress" role="status">
            <span>Assembling regional assessment…</span>
            {progress && (
              <span className="report-progress-detail">
                <span className="report-progress-label">Step {progress.step} of {progress.total}: {progress.label}</span>
                <span className="report-progress-bar" aria-hidden="true">
                  <span style={{ width: `${Math.round(100 * Math.max(0, progress.step - 1) / Math.max(1, progress.total))}%` }} />
                </span>
                <span className="report-progress-time">{Math.round(progress.elapsed_s)} s</span>
              </span>
            )}
          </div>
        )}
        {error && <div className="report-message is-error" role="alert"><span>{error}</span><button type="button" onClick={() => void load(true)}>Retry</button></div>}

        {report && <>
          {!printMode && <ReportNav actions={exportActions} />}

          {/* ==================== COVER ==================== */}
          <section className="report-overview report-cover" aria-labelledby="report-overview-title">
            <header className="report-cover-brand">
              <BrandLogo src={BRAND_LOGOS.sattva.src} name={BRAND_LOGOS.sattva.name} className="report-sattva-logo" />
              <span className="report-cover-brand-rule" aria-hidden="true" />
              <BrandLogo src={BRAND_LOGOS.terrapulse.src} name={BRAND_LOGOS.terrapulse.name} className="report-terrapulse-logo" />
              <span className="report-brand-copy">
                <span className="report-brand-name"><span>Terra</span><span>Pulse</span></span>
                <span className="report-brand-tagline">A satellite lens on environmental change</span>
              </span>
            </header>

            <div className="report-cover-hero">
            <div className="report-cover-text">
            <div className="report-cover-body">
              <p className="report-kicker">Environmental assessment report</p>
              <h1 id="report-overview-title">{siteName || "Environmental assessment"}</h1>
              {locationLine && <p className="report-cover-place"><Icon name="setting" size={18} />{locationLine}</p>}
              <p className="report-deck">Understanding spatial and environmental conditions, natural resources and development considerations through geospatial analysis.</p>
            </div>

            <div className="report-cover-figures">
              <p className="report-cover-label">Key figures</p>
              <GlanceStrip items={glanceItems} />
            </div>
            </div>
            <CoverArt />
            </div>

            <footer className="report-cover-foot">
              <dl className="report-cover-meta">
                <div><dt><Icon name="calendar" size={14} />Assessment period</dt><dd>{periodText}</dd></div>
                <div><dt><Icon name="area" size={14} />Assessment area</dt><dd>{areaText(report.aoi?.area_km2)}</dd></div>
                {generatedDate && <div><dt><Icon name="summary" size={14} />Report generated</dt><dd>{generatedDate}</dd></div>}
              </dl>
              <p className="report-overview-note">
                This report establishes an environmental baseline from satellite observation, terrain modelling, climate reanalysis and regional monitoring records. It supports regional screening and planning; findings should be verified through field surveys before implementation.
              </p>
            </footer>
          </section>

          {/* ==================== CONTENTS ==================== */}
          <nav className="report-chapter-nav" aria-label="Report contents">
            <h2><Icon name="contents" size={22} />Contents</h2>
            <a href="#report-executive"><span>Executive summary</span><small data-toc-page="executive" /></a>
            {CHAPTERS.map(([id, title]) => (
              <a key={id} href={`#report-${id}`}><span>{title}</span><small data-toc-page={id} /></a>
            ))}
            <div className="report-index">
              <details open={printMode || undefined}><summary><h3>List of figures ({figureIndex.length})</h3></summary>
                <ul>
                  {figureIndex.map(item => (
                    <li key={item.id}><a href={`#${item.id}`}><b>{item.num}{" "}</b><span>{item.title}</span></a></li>
                  ))}
                </ul>
              </details>
            </div>
            <div className="report-index">
              <details open={printMode || undefined}><summary><h3>List of tables ({tableIndex.length})</h3></summary>
                <ul>
                  {tableIndex.map(item => (
                    <li key={item.id}><a href={`#${item.id}`}><b>{item.num}{" "}</b><span>{item.title}</span></a></li>
                  ))}
                </ul>
              </details>
            </div>
          </nav>

          {/* ==================== EXECUTIVE SUMMARY ==================== */}
          <section className="report-executive-overview" id="report-executive" data-chapter-num="ES">
            <p className="report-kicker"><Icon name="summary" size={16} />Executive summary</p>
            <h2>{placeLabel === "the assessment area" ? "Assessment overview" : `${siteName || "Regional"} at a glance`}</h2>
            <p className="report-exec-lead">
              This assessment covers <b>{areaText(report.aoi?.area_km2)}</b>{siteName ? <> at <b>{siteName}</b></> : null}{locationLine ? ` in ${locationLine}` : ""} for <b>{periodText}</b>. It brings together land cover, soils, terrain, climate, vegetation and water records to describe the region, identify constraints and opportunities, and point to where field verification is needed.
            </p>

            <h3>Key findings</h3>
            {executiveFindings.length ? (
              <div className="report-table-wrap">
                <table className="report-table report-table-text">
                  <caption>Summary of key findings from the analysis</caption>
                  <thead>
                    <tr><th>Finding</th><th>Evidence basis</th><th>Confidence</th><th>See</th></tr>
                  </thead>
                  <tbody>
                    {executiveFindings.map((finding, index) => (
                      <tr key={`${finding.ruleId}-${index}`}>
                        <th>{finding.text}</th>
                        <td>{finding.basis}</td>
                        <td className="report-confidence-cell">
                          <b>{finding.confidence || "—"}</b>
                          {finding.confidenceReason && <small>{finding.confidenceReason}</small>}
                        </td>
                        <td>{finding.chapter ? <a href={`#report-${finding.chapter}`}>{chapterTitle(finding.chapter)}</a> : "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="report-runner-text report-muted">No rule-based findings were generated for this run.</p>}

            {overallSentences.length > 0 && <>
              <h3>Overall assessment</h3>
              <p className="report-exec-synthesis">
                {overallSentences.join(" ")} These are screening-level observations; Chapter 8 lists the field checks needed before investment.
              </p>
            </>}

            {priorities.length > 0 && <>
              <h3>Planning considerations</h3>
              <ul className="report-exec-considerations report-runner-text">
                {priorities.map(item => (
                  <li key={item.sector}><b>{item.sector}:</b> {item.issue}{item.response ? ` ${item.response}` : ""}</li>
                ))}
              </ul>
            </>}

            <h3>Scope and analytical limits</h3>
            <ul className="report-limits-list report-runner-text">
              {gwUnique.length > 0 && gwInsideCount === 0 && <li>Groundwater monitoring wells lie outside the boundary and cannot establish local water-table depths directly.</li>}
              <li>Gridded climate reanalysis (~11–25 km) reflects regional weather patterns rather than local rain-gauge measurements{completeYearCount ? `; ${completeYearCount} complete years describe seasonality, not long-term climate trends` : ""}.</li>
              <li>Seasonal vegetation indices track green photosynthetic cover rather than a ground-validated crop or habitat map.</li>
              <li>Terrain wetness and runoff corridors represent topographic drainage potential rather than gauged surface flow.</li>
            </ul>
          </section>

          {/* ==================== CHAPTER 1 ==================== */}
          <section className="report-chapter report-about" id="report-ch-1" data-chapter-num="1">
            <ChapterOpener
              num="Chapter 1"
              icon="setting"
              title="Regional setting, purpose and analytical approach"
              scope="Establishes where the area is, who the assessment is for, and how different kinds of evidence are used."
            />

            <KeyMessagesBox messages={[
              `The assessment covers ${areaText(report.aoi?.area_km2)}${siteName ? ` at ${siteName}` : ""}${locationLine ? ` in ${locationLine}` : ""} for ${periodText}.`,
              "Six environmental themes are assessed individually and then combined in an integrated assessment and planning considerations.",
              "Satellite observations, terrain models, climate reanalysis and regional monitoring records are distinguished throughout because they carry different levels of certainty.",
            ]} />

            <h4>1.1 Purpose and readers</h4>
            <p className="report-runner-text">
              This assessment supports policy-makers, district and local authorities, planners, NGOs and technical teams evaluating land and water conditions. It translates multi-year spatial and hydro-climatic records into plain-language findings and planning considerations, and clarifies where local verification is needed before investment.
            </p>

            <h4>1.2 Regional profile</h4>
            <div className="report-table-wrap">
              <table className="report-table report-table-text report-profile-table">
                <caption>Regional profile of the assessment area</caption>
                <tbody>
                  <tr><th>Assessment area</th><td>{areaText(report.aoi?.area_km2)}</td></tr>
                  {extent && <tr><th>Geographic extent</th><td>{coord(extent.minLat, "N", "S")} to {coord(extent.maxLat, "N", "S")}; {coord(extent.minLon, "E", "W")} to {coord(extent.maxLon, "E", "W")}</td></tr>}
                  {extent && <tr><th>Approximate centre</th><td>{coord((extent.minLat + extent.maxLat) / 2, "N", "S")}, {coord((extent.minLon + extent.maxLon) / 2, "E", "W")}</td></tr>}
                  {elevMin != null && elevMax != null && <tr><th>Elevation range</th><td>{fmt(elevMin, 0)}–{fmt(elevMax, 0)} m (mean {fmt(terrainSummary.elevation?.mean, 0)} m)</td></tr>}
                  {admin.map(level => <tr key={level.level}><th>{level.label}</th><td>{level.names.join(", ")}</td></tr>)}
                  <tr><th>Assessment period</th><td>{periodText}{completeYears.length ? ` (${completeYears.length} complete calendar years: ${yearSpan(completeYears)})` : ""}</td></tr>
                </tbody>
              </table>
            </div>
            <AoiMap geometry={report.aoi?.geometry} title="Location of the assessment area and administrative setting" />
            {(report.aoi?.administrative_warnings ?? []).length > 0 && (
              <p className="report-runner-text report-muted">{(report.aoi?.administrative_warnings ?? []).join(" ")}</p>
            )}

            <h4>1.3 Geographical characteristics</h4>
            <p className="report-runner-text">
              {[
                `The area${locationNames.length ? ` intersects ${locationNames.slice(0, 6).join(", ")}` : ""}, as shown on the location map above.`,
                relief != null && `Its surface is ${terrainIsGentle ? "gently undulating" : "markedly sloping"}, with ${fmt(relief, 0)} m between the lowest and highest ground.`,
                dominantLulc && `${dominantLulc.name} occupies most of the land (${pctText(dominantLulcShare)})${lulcWater && (share(Number(lulcWater.area_km2), lulcTotal) ?? 0) >= 1 ? `, with open water mapped over ${areaText(lulcWater.area_km2)}` : ""}.`,
                annualRain != null && `The climate is monsoonal: about ${pctText(monsoonShare, 0)} of the ${fmt(annualRain, 0)} mm mean annual rainfall arrives between June and September.`,
              ].filter(Boolean).join(" ")}
            </p>

            <h4>1.4 Analytical approach</h4>
            <p className="report-runner-text">
              Chapters 2–6 move from the physical base (land cover, soils, geology and terrain) to the dynamic climate, vegetation and water regimes. Chapter 7 combines these into an integrated regional assessment and Chapter 8 sets out planning considerations and information gaps.
            </p>
            <figure className="report-chart report-chart-wide report-framework">
              <figcaption>Structure of the regional assessment</figcaption>
              <div className="report-framework-flow">
                {[
                  ["Ch. 2", "Land, soils & geology"],
                  ["Ch. 3", "Terrain & drainage"],
                  ["Ch. 4", "Climate & soil moisture"],
                  ["Ch. 5", "Vegetation"],
                  ["Ch. 6", "Surface & groundwater"],
                  ["Ch. 7", "Integrated assessment"],
                  ["Ch. 8", "Planning considerations"],
                ].map(([ch, theme]) => (
                  <div key={ch} className="report-framework-node">
                    <b>{ch}</b>
                    <span>{theme}</span>
                  </div>
                ))}
              </div>
            </figure>

            <h5>Types of evidence used</h5>
            <dl className="report-evidence-definitions">
              <dt>Satellite observations</dt><dd>10 m optical land-cover classifications, vegetation indices and surface-water detections recorded over the area. Directly observed, but classified by rules.</dd>
              <dt>Terrain models</dt><dd>Elevation, slope, wetness and runoff corridors derived from a 15 m digital terrain model. Modelled potential, not measured flow.</dd>
              <dt>Climate reanalysis</dt><dd>Gridded rainfall, temperature and soil-moisture estimates (~11–25 km). Regional context, not local gauge records.</dd>
              <dt>Regional monitoring</dt><dd>Quality-screened groundwater depths from observation wells near the area. Point measurements, not area-wide values.</dd>
            </dl>

            <ChapterClose>
              <DecisionsBox lines={[
                "Datasets range from 10 m imagery to regional well networks; treat regional and modelled indicators as screening context rather than site measurements.",
                "Combining high-resolution land and terrain layers with seasonal climate records helps prioritise where field surveys will add the most value.",
              ]} />

              <DataNoteBox
                text={`All indicators cover ${periodText} using one boundary definition and the standard seasonal windows in Table 4.2. Methods and data limitations are documented in Annexes A and B.`}
              />

            </ChapterClose>
          </section>

          {/* ==================== CHAPTER 2 ==================== */}
          <section className="report-chapter" id="report-ch-2" data-chapter-num="2">
            <ChapterOpener
              num="Chapter 2"
              icon="land"
              title={dominantLulc
                ? `${dominantLulc.name} covers ${pctText(dominantLulcShare)} of the area${dominantSoil ? `, mostly on ${soilPhrase(dominantSoil.name)}` : ""}${dominantAquifer ? ` over ${dominantAquifer.name.toLowerCase()}` : ""}`
                : "Land cover, soil texture and underlying aquifer geology"}
              scope="Examines multi-year land-cover composition and change, surface soil texture and principal hydrogeological units."
            />

            <KeyMessagesBox messages={[
              dominantLulc && `${dominantLulc.name} covers ${areaText(dominantLulc.area_km2)} (${pctText(dominantLulcShare)} of the area) in ${lastLulc?.year ?? "the latest year"}${activeLulcClasses.length > 1 ? `; the next largest classes are ${[...activeLulcClasses].sort((a, b) => (Number(b.area_km2) || 0) - (Number(a.area_km2) || 0)).slice(1, 3).map(r => `${String(r.name).toLowerCase()} (${areaText(r.area_km2)})`).join(" and ")}` : ""}.`,
              largestChange && Math.abs(largestChange.change) >= 0.01 && `The largest change between ${firstLulc?.year} and ${lastLulc?.year} is in ${largestChange.name.toLowerCase()} (${areaText(largestChange.change, 2, true)})${builtChange && builtChange !== largestChange && Math.abs(builtChange.change) >= 0.01 ? `; built area changed by ${builtChange.change > 0 ? "+" : ""}${areaText(builtChange.change)}` : ""}.`,
              dominantSoil && `Soils are dominated by ${dominantSoil.name.toLowerCase()} (${areaText(dominantSoil.area)}, ${pctText(share(dominantSoil.area, soilTotal))} of mapped soil area).`,
              dominantAquifer && `${dominantAquifer.name} underlies ${areaText(dominantAquifer.area)} (${pctText(share(dominantAquifer.area, aquiferTotal))} of mapped geology).`,
            ]} />

            <h4>2.1 Land cover{yearSpan(area.years) ? ` ${yearSpan(area.years)}` : ""}</h4>
            <div className={hasMultipleLulc ? "report-map-row" : undefined}>
              <div className="report-map-copy">
                <p className="report-runner-text">
                  Annual 10 m satellite classification tracks the share of each land-cover class and transitions between classes across the assessment period.
                  {dominantLulc ? ` In ${lastLulc?.year}, ${String(dominantLulc.name).toLowerCase()} covers ${pctText(dominantLulcShare)} of the classified area.` : ""}
                  {builtChange && builtChange.change > 0.01 ? ` Built area expanded from ${areaText(builtChange.first)} to ${areaText(builtChange.last)} over the period.` : ""}
                </p>
                {lulcChangeRows.length > 0 && (
                <div className="report-table-wrap">
                  <table className="report-table">
                    <caption>Land-cover area by class, {firstLulc?.year} and {lastLulc?.year}</caption>
                    <thead>
                      <tr><th>Class</th><th>{firstLulc?.year} area</th><th>{lastLulc?.year} area</th><th>Change</th><th>Share {lastLulc?.year}</th></tr>
                    </thead>
                    <tbody>
                      {lulcChangeRows.map(row => (
                        <tr key={row.name}>
                          <th><i className="report-swatch" style={{ background: row.color }} />{row.name}</th>
                          <td>{areaText(row.first)}</td>
                          <td>{areaText(row.last)}</td>
                          <td className={row.change > 0.005 ? "report-change-up" : row.change < -0.005 ? "report-change-down" : undefined}>{areaText(row.change, 2, true)}</td>
                          <td>{pctText(share(row.last, lulcTotal))}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              </div>
              {hasMultipleLulc && <MapFigure
                geometry={report.aoi?.geometry}
                title={`Land cover, ${lastLulc?.year ?? "latest year"}`}
                src={coverMapSrc}
                alt="Land-cover class map for the assessment area"
                note="10 m gridded classification clipped to the assessment boundary."
                source={SOURCES.lulc.label}
                sourceUrl={SOURCES.lulc.url}
              />}
            </div>

            {hasMultipleLulc ? (
              <>
                <div className="report-panel-pair">
                  <MiniStackedChart
                    title="Annual land-cover share (%)"
                    rows={completeAnnualRows(annualLulc).map(row => {
                      const byCode = new Map(rowsOf(row.classes).map(item => [Number(item.code), Number(item.area_km2) || 0]));
                      const unclassified = Number(row.unclassified_area_km2) || 0;
                      const sum = classes.reduce((acc, item) => acc + (byCode.get(Number(item.code)) ?? 0), 0) + unclassified;
                      return {
                        year: row.year,
                        ...Object.fromEntries(classes.map(item => [`class_${item.code}`, sum ? (byCode.get(Number(item.code)) ?? 0) / sum * 100 : 0])),
                        unclassified_area_km2: sum ? unclassified / sum * 100 : 0,
                      };
                    })}
                    xKey="year"
                    percent
                    series={[
                      ...classes.map(row => ({ key: `class_${row.code}`, label: row.name, color: row.color })),
                      { key: "unclassified_area_km2", label: "Unclassified", color: "#d5dad7" },
                    ]}
                    panelHeight={240}
                    note="Complete calendar years shown."
                    source={SOURCES.lulc.label}
                    sourceUrl={SOURCES.lulc.url}
                  />
                  {lastLulc && (
                    <CompositionChart
                      title={`Land-cover area by class, ${lastLulc.year}`}
                      rows={activeLulcClasses.map(row => ({ name: row.name, area: Number(row.area_km2) || 0, color: row.color ?? "#7b8780" }))}
                      note={`Total classified area in ${lastLulc.year}.`}
                      source={SOURCES.lulc.label}
                      sourceUrl={SOURCES.lulc.url}
                    />
                  )}
                </div>

                <TransitionDiagram result={area} />
              </>
            ) : (
              <p className="report-single-class-note">
                The entire mapped area ({areaText(activeLulcClasses[0]?.area_km2 ?? aoiArea)}) is classified as <b>{activeLulcClasses[0]?.name ?? "a single land-cover class"}</b>; a spatial distribution map is omitted because there is no variation between classes.
              </p>
            )}

            <InsightBlock
              observation={dominantLulc ? <>
                {dominantLulc.name} accounts for {pctText(dominantLulcShare)} of the area in {lastLulc?.year}.
                {largestChange && Math.abs(largestChange.change) >= 0.01 ? ` The largest net change since ${firstLulc?.year} is ${largestChange.change > 0 ? "a gain" : "a loss"} of ${areaText(Math.abs(largestChange.change))} in ${largestChange.name.toLowerCase()}.` : ""}
              </> : undefined}
              interpretation={dominantLulc ? (
                /crop/i.test(String(dominantLulc.name))
                  ? `The landscape is predominantly agricultural${builtChange && builtChange.change > 0.05 ? ", with built-up land expanding into it" : ""}.`
                  : /built/i.test(String(dominantLulc.name))
                    ? "The landscape is predominantly built-up, with remaining open land under pressure."
                    : `The landscape is dominated by ${String(dominantLulc.name).toLowerCase()}, which shapes runoff, grazing and habitat conditions.`
              ) : undefined}
              relevance="Changes are observed from classified imagery, not attributed to causes; field confirmation of drivers (settlement growth, cropping shifts, reclassification noise) should precede land-use decisions."
            />

            <h4>2.2 Soils and geology</h4>
            <div className="report-two-col-text">
              <div>
                <h5>Soil texture</h5>
                <p className="report-runner-text">
                  Regional soil mapping classifies surface texture, which governs how much moisture soils hold and how quickly rain percolates.
                  {dominantSoil ? ` ${dominantSoil.name} dominates: ${lowerFirst(textureBehaviour(dominantSoil.name))}.` : ""}
                  {" "}Mapped classes are regional generalisations, not site-specific depth, fertility or engineering properties.
                </p>
              </div>
              <div>
                <h5>Geology and aquifers</h5>
                <p className="report-runner-text">
                  Hydrogeological units govern groundwater storage and recharge pathways beneath the soil mantle.
                  {dominantAquifer ? ` ${aquiferContext(dominantAquifer.name)}` : ""}
                </p>
              </div>
            </div>

            {(hasMultipleSoils || hasMultipleAquifers) && (
              <div className="report-panel-pair report-map-pair">
                {hasMultipleSoils && <VectorProfileMap
                  title="Soil texture"
                  aoiGeometry={report.aoi?.geometry}
                  analysisId={report.modules.area_profile?.analysis_id}
                  dataset="soil"
                  note="Regional vector soil polygons clipped to the boundary."
                  source={SOURCES.soil.label}
                  sourceUrl={SOURCES.soil.url}
                  compact
                />}
                {hasMultipleAquifers && <VectorProfileMap
                  title="Principal aquifer units"
                  aoiGeometry={report.aoi?.geometry}
                  analysisId={report.modules.area_profile?.analysis_id}
                  dataset="aquifer"
                  note="Major aquifer subdivisions are shown in Annex C."
                  source={SOURCES.aquifer.label}
                  sourceUrl={SOURCES.aquifer.url}
                  compact
                />}
              </div>
            )}

            <div className={hasMultipleSoils && hasMultipleAquifers ? "report-panel-pair" : undefined}>
              {hasMultipleSoils ? (
                <StackedShareBar
                  title="Soil texture composition"
                  rows={soilTextureChartRows}
                  note="Shares of mapped soil polygons within the boundary."
                  source={SOURCES.soil.label}
                  sourceUrl={SOURCES.soil.url}
                />
              ) : soilTextureChartRows.length ? (
                <p className="report-single-class-note">
                  A single soil texture category (<b>{soilTextureChartRows[0].name}</b>, {areaText(soilTextureChartRows[0].area)}) covers the mapped area; a separate soil map is omitted.
                </p>
              ) : <p className="report-single-class-note">Soil texture mapping is not available for this area.</p>}
              {hasMultipleAquifers ? (
                <StackedShareBar
                  title="Principal aquifer composition"
                  rows={aquiferChartRows}
                  note="Grouped by principal hydrogeological formation."
                  source={SOURCES.aquifer.label}
                  sourceUrl={SOURCES.aquifer.url}
                />
              ) : aquiferChartRows.length ? (
                <p className="report-single-class-note">
                  The mapped area is underlain by a single principal aquifer formation (<b>{aquiferChartRows[0].name}</b>, {areaText(aquiferChartRows[0].area)}); a separate aquifer map is omitted.
                </p>
              ) : <p className="report-single-class-note">Aquifer mapping is not available for this area.</p>}
            </div>

            <ChapterClose>
              <DecisionsBox lines={[
                dominantLulc && /crop/i.test(String(dominantLulc.name)) && "With cropland dominant, agricultural water demand and soil management are central to land and water planning in the area.",
                builtChange && builtChange.change > 0.05 && `Built-up expansion of ${areaText(builtChange.change)} since ${firstLulc?.year} warrants attention to drainage, runoff and loss of agricultural land at the urban edge.`,
                dominantSoil && /fine|clay/i.test(dominantSoil.name) && "Fine-textured soils hold moisture well but water percolates slowly; water-harvesting and drainage design should allow for surface ponding and limited percolation.",
                dominantAquifer && /basalt|granite|gneiss|schist|crystalline/i.test(dominantAquifer.name) && "Hard-rock aquifers make groundwater yield highly site-specific; borehole siting should rely on local hydrogeological survey rather than regional maps.",
              ]} />

              <DataNoteBox
                text={(() => {
                  const diffNote = soilTotal > 0 && aoiArea > 0 && Math.abs(soilTotal - aoiArea) / aoiArea > 0.01
                    ? ` Mapped soil and aquifer polygons cover ${areaText(soilTotal)} of the ${areaText(aoiArea)} assessment area because of boundary clipping.`
                    : "";
                  return `Land cover is mapped at 10 m resolution for ${yearSpan(area.years) ?? "the assessment period"}. Soil texture and aquifer layers come from regional vector surveys whose polygon boundaries are generalised at local scale.${diffNote}`;
                })()}
              />

            </ChapterClose>
          </section>

          {/* ==================== CHAPTER 3 ==================== */}
          <section className="report-chapter" id="report-ch-3" data-chapter-num="3">
            <ChapterOpener
              num="Chapter 3"
              icon="terrain"
              title={relief != null
                ? `${terrainIsGentle ? "Gently sloping" : "Strongly sloping"} terrain between ${fmt(elevMin, 0)} and ${fmt(elevMax, 0)} m${corridorCount ? `, drained by ${fmt(corridorCount, 0)} modelled runoff corridors` : ""}`
                : "Terrain, slope and drainage"}
              scope="Evaluates elevation, slope gradients, topographic wetness potential and modelled surface runoff corridors."
            />

            <KeyMessagesBox messages={[
              elevMin != null && `Elevation ranges from ${fmt(elevMin, 0)} m to ${fmt(elevMax, 0)} m (mean ${fmt(terrainSummary.elevation?.mean, 0)} m), a relief of ${fmt(relief, 0)} m.`,
              slopeRows.length > 0 && `${pctText(gentleShare)} of the area is below 8% slope; slopes of 15% or more cover ${areaText(steepArea)} (${pctText(steepShare)}).`,
              corridorCount != null && `${fmt(corridorCount, 0)} potential runoff corridors are delineated${terrain.runoff?.longest_corridor?.aoi_length_km != null ? `, the longest extending ${fmt(terrain.runoff.longest_corridor.aoi_length_km)} km within the boundary` : ""}.`,
            ]} />

            <h4>3.1 Elevation and slope</h4>
            <div className="report-two-col-text">
              <p className="report-runner-text">
                Elevation and slope from the 15 m digital terrain model (DTM) describe how the ground surface directs water.
                {relief != null ? ` With ${fmt(relief, 0)} m of relief, ${relief < 50 ? "height differences are modest and drainage gradients are low" : "height differences are substantial and drive faster runoff"}.` : ""}
                {slopeRows.length ? ` ${pctText(gentleShare)} of the area is level to gently sloping (below 8%), while ${pctText(steepShare)} is steep (15% or more).` : ""}
                {" "}Slope classes are expressed as percent gradient; the slope map legend uses degrees.
              </p>
              <MetricGrid values={[
                ["Minimum elevation", terrainSummary.elevation?.min, "m"],
                ["Mean elevation", terrainSummary.elevation?.mean, "m"],
                ["Maximum elevation", terrainSummary.elevation?.max, "m"],
                ["Mean slope", terrainSummary.slope?.mean, "°"],
              ]} />
            </div>
            <div className="report-panel-pair report-map-pair">
              <MapFigure
                geometry={report.aoi?.geometry}
                title="Elevation (m)"
                src={terrainMapSrc("elevation_m")}
                hillshadeSrc={terrainMapSrc("hillshade")}
                contours={terrain.contours}
                alt="Elevation raster map"
                legend={`EGM96 vertical datum · 15 m resolution${terrain.contours?.features?.length ? ` · ${fmt(terrainSummary.contour_interval_m)} m contours` : ""}`}
                source={SOURCES.dtm.label}
                sourceUrl={SOURCES.dtm.url}
                dataRange={{ min: terrainSummary.elevation?.min, max: terrainSummary.elevation?.max, unit: "m", digits: 2 }}
                compact
              />
              <MapFigure
                geometry={report.aoi?.geometry}
                title="Slope gradient"
                src={terrainMapSrc("slope_degrees")}
                alt="Slope gradient raster map"
                legend="Derived from 15 m DTM pixel gradients"
                source={SOURCES.dtm.label}
                sourceUrl={SOURCES.dtm.url}
                dataRange={{ min: terrainSummary.slope?.min, max: terrainSummary.slope?.max, unit: "degrees", digits: 2 }}
                compact
              />
            </div>
            <div className="report-panel-pair">
              <ElevationHistogramFigure
                title="Area-weighted elevation distribution"
                data={rowsOf(terrainSummary.elevation_histogram)}
                src={terrainMapSrc("elevation_m")}
                statistics={terrainSummary.elevation ?? {}}
                note="Markers show minimum, mean, median and maximum."
                source={SOURCES.dtm.label}
                sourceUrl={SOURCES.dtm.url}
              />
              <SlopeClassFigure
                data={slopeClasses}
                src={terrainMapSrc("slope_degrees")}
                maximum={terrainSummary.slope?.max}
                note="Six standard percent-slope classes."
                source={SOURCES.dtm.label}
                sourceUrl={SOURCES.dtm.url}
                reading={slopeRows.length ? (terrainIsGentle
                  ? "Most of the area falls in the lowest slope classes; steep ground is confined to local breaks of slope."
                  : "A substantial share of the area lies in the steep classes, where runoff is fast and soils are exposed to erosion.") : undefined}
              />
            </div>

            <h4>3.2 Where water collects and flows</h4>
            <p className="report-runner-text">
              The Topographic Wetness Index (TWI) highlights low, convergent hollows where water draining from upslope tends to accumulate; high classes show a topographic tendency to collect water, not confirmed waterlogging.
              {corridorCount != null ? ` Flow-accumulation modelling delineates ${fmt(corridorCount, 0)} potential runoff corridors${terrain.runoff?.longest_corridor?.aoi_length_km != null ? `, the longest ${fmt(terrain.runoff.longest_corridor.aoi_length_km)} km within the boundary` : ""}; these show where runoff would concentrate during intense rainfall, not observed perennial streams.` : " Runoff corridor modelling is not available for this run."}
              {" "}Read together, the two maps show where water is generated, where it travels, and where it may pond.
            </p>
            <div className="report-panel-pair report-map-pair">
              <MapFigure
                geometry={report.aoi?.geometry}
                title="Topographic Wetness Index (TWI) classes"
                src={terrainMapSrc("twi_class")}
                alt="Topographic wetness index map"
                legend="Low to very high modelled wetness potential"
                note="Frequency distribution in Annex C."
                source={SOURCES.dtm.label}
                sourceUrl={SOURCES.dtm.url}
                compact
              />
              {terrain.runoff && (
                <RunoffReportMap
                  geometry={report.aoi?.geometry}
                  network={terrain.runoff}
                  analysisId={report.modules.terrain?.analysis_id}
                  jobId={terrain.runoff_id}
                />
              )}
            </div>

            <h4>3.3 Slope classes and terrain context</h4>
            {slopeRows.length > 0 && (
              <div className="report-table-wrap">
                <table className="report-table">
                  <caption>Area by slope class and share of the assessment area</caption>
                  <thead>
                    <tr><th>Slope class (%)</th><th>Area</th><th>Share of area</th><th>Terrain context</th></tr>
                  </thead>
                  <tbody>
                    {slopeRows.map(row => (
                      <tr key={row.label}>
                        <th>{row.label}</th>
                        <td>{areaText(row.area)}</td>
                        <td>{pctText(share(row.area, aoiArea))}</td>
                        <td>{slopeContext(row.label)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            <InsightBlock
              observation={slopeRows.length ? `${pctText(gentleShare)} of the area lies below 8% slope and relief is ${fmt(relief, 0)} m; ${fmt(corridorCount, 0)} runoff corridors are modelled.` : undefined}
              interpretation={terrainIsGentle
                ? "Runoff across most of the area is likely to be slow and diffuse, concentrating along the modelled corridors and in high-TWI hollows rather than in steep channels."
                : "Steep ground generates fast runoff that concentrates rapidly in the modelled corridors, with higher erosion exposure where cover is disturbed."}
              relevance={terrainIsGentle
                ? "Drainage congestion and local ponding are likely to be more relevant screening concerns than slope erosion; corridor alignments should be checked before siting roads, embankments or buildings."
                : "Erosion control on steep, disturbed ground and the siting of structures along drainage lines are priority screening concerns."}
            />

            <ChapterClose>
              <DecisionsBox lines={[
                terrainIsGentle
                  ? `Steep ground (≥15%) covers only ${pctText(steepShare)} of the area, so slope is not a widespread development constraint; local breaks of slope still need erosion care.`
                  : `Slopes of 15% or more cover ${pctText(steepShare)} of the area, increasing runoff velocity and erosion exposure where cover is disturbed.`,
                "Mapped runoff corridors and high-TWI hollows indicate natural drainage lines relevant to siting check dams, culverts, drains or soil-conservation bunds, subject to field survey.",
              ]} />

              <DataNoteBox
                text="Terrain derivatives are computed from the 15 m Google GEM-15 DTM. Summary slope statistics are reported in degrees while slope classes are binned in percent. TWI and runoff networks represent static topographic potential without hydrological flow gauging."
              />

            </ChapterClose>
          </section>

          {/* ==================== CHAPTER 4 ==================== */}
          <section className="report-chapter" id="report-ch-4" data-chapter-num="4">
            <ChapterOpener
              num="Chapter 4"
              icon="climate"
              title={annualRain != null
                ? `Rainfall averages ${fmt(annualRain, 0)} mm a year${monsoonShare != null ? `, with ${pctText(monsoonShare, 0)} falling between June and September` : ""}`
                : "Climate and soil moisture"}
              scope="Analyses annual and monthly rainfall, temperature cycles, the standard seasonal windows and soil-moisture response by depth."
            />

            <KeyMessagesBox messages={[
              annualRain != null && `Mean annual rainfall is ${fmt(annualRain, 1)} mm across ${completeYearCount} complete calendar years.`,
              wettest && wettest.mean_mm != null && `${MONTH_FULL[wettest.idx]} is the wettest month (${fmt(wettest.mean_mm, 1)} mm), supplying ${pctText(wettest.share_pct)} of mean annual rainfall.`,
              climate.summary?.annual_mean_temperature_c != null && `Mean annual temperature is ${fmt(climate.summary.annual_mean_temperature_c, 1)} °C, from ${fmt(climate.summary?.coldest_month_c, 1)} °C (${climate.summary?.coldest_month ?? "coldest month"}) to ${fmt(climate.summary?.warmest_month_c, 1)} °C (${climate.summary?.warmest_month ?? "warmest month"}).`,
              soil.summary?.profile_average != null && `Volumetric soil moisture averages ${fmt(soil.summary.profile_average, 2)} m³/m³ across the 0–100 cm profile.`,
            ]} />

            <h4>4.1 Rainfall</h4>
            <p className="report-runner-text">
              {monsoonShare != null
                ? `Rainfall is concentrated in the southwest monsoon: June to September supply ${pctText(monsoonShare, 0)} of the mean annual total, while November to April together supply only ${pctText(dryShare, 0)}.`
                : "Monthly rainfall climatology is not available for this run."}
            </p>

            <div className="report-panel-pair">
              <ClimateMonthlyBoxPlot
                title="Monthly rainfall distribution (mm/month)"
                data={rowsOf(climate.monthly_climatology).map(row => ({ month: row.month, mean: row.rainfall_mm, min: row.min_mm, q1: row.q1_mm, median: row.median_mm, q3: row.q3_mm, max: row.max_mm, samples: row.samples, observations: row.observations, status_reason: row.status_reason }))}
                color={CLIMATE_CHART_COLORS.rainfall}
                unit="mm/month"
                panelWidth={chartWidth ?? 600}
                note="Box: interquartile range; whiskers: min/max across complete years."
                source={SOURCES.era5.label}
                sourceUrl={SOURCES.era5.url}
              />
              <MiniChart
                title="Annual rainfall totals"
                rows={climateAnnual}
                xKey="year"
                yKey="precipitation_total_mm"
                xLabel="Year"
                yLabel="Rainfall (mm/year)"
                unit="mm/year"
                color="#21618c"
                kind="bar"
                note="Complete calendar years only."
                source={SOURCES.era5.label}
                sourceUrl={SOURCES.era5.url}
              />
            </div>

            <MonthlyRainfallTrend
              rows={climateMonthly}
              note="Continuous monthly series with 3-month trailing moving average. The seasonal rainfall and soil-moisture cycle is compared with surface water and groundwater in Section 7.3."
              source={SOURCES.era5.label}
              sourceUrl={SOURCES.era5.url}
            />

            {monthlyRainTable.length > 0 && (
              <div className="report-table-wrap">
                <table className="report-table report-table-compact">
                  <caption>Mean monthly rainfall and share of mean annual total</caption>
                  <thead>
                    <tr><th />{monthlyRainTable.map(m => <th key={m.month}>{m.month}</th>)}</tr>
                  </thead>
                  <tbody>
                    <tr><th>mm</th>{monthlyRainTable.map(m => <td key={m.month}>{fmt(m.mean_mm, 1)}</td>)}</tr>
                    <tr><th>%</th>{monthlyRainTable.map(m => <td key={m.month} className={m.idx >= 5 && m.idx <= 8 ? "report-cell-emphasis" : undefined}>{fmt(m.share_pct, 1)}</td>)}</tr>
                  </tbody>
                </table>
              </div>
            )}

            <h4>4.2 Temperature</h4>
            <p className="report-runner-text">
              {climate.summary?.warmest_month
                ? `Air temperature at 2 m peaks before the monsoon in ${climate.summary.warmest_month} (${fmt(climate.summary.warmest_month_c, 1)} °C), falls as the rains arrive, and reaches its minimum in ${climate.summary.coldest_month} (${fmt(climate.summary.coldest_month_c, 1)} °C). The hot, dry pre-monsoon months combine peak evaporative demand with the lowest rainfall.`
                : "Monthly air temperature at 2 m height follows a pre-monsoon peak, monsoon cooling and a winter minimum."}
            </p>

            <div className="report-panel-pair">
              <MonthlyTemperatureTrend
                rows={climateMonthly}
                note="Monthly mean, mean daily maximum and mean daily minimum."
                source={SOURCES.era5Land.label}
                sourceUrl={SOURCES.era5Land.url}
              />
              <ClimateMonthlyBoxPlot
                title="Monthly temperature distribution (°C)"
                data={rowsOf(climate.temperature_climatology).map(row => ({ month: row.month, mean: row.temperature_c, min: row.min_c, q1: row.q1_c, median: row.median_c, q3: row.q3_c, max: row.max_c, samples: row.years, observations: row.observations, status_reason: row.status_reason }))}
                color={CLIMATE_CHART_COLORS.temperatureMean}
                unit="°C"
                panelWidth={chartWidth ?? 600}
                note="Climatological spread across complete years."
                source={SOURCES.era5Land.label}
                sourceUrl={SOURCES.era5Land.url}
              />
            </div>

            <h4>4.3 Standard seasonal windows</h4>
            <p className="report-runner-text">
              All seasonal indicators in this report use the same four-season calendar, aligned with the regional hydro-climatic regime.
            </p>
            <div className="report-table-wrap">
              <table className="report-table report-table-text">
                <caption>Standard seasonal definitions used across chapters</caption>
                <thead>
                  <tr><th>Code</th><th>Season</th><th>Calendar months</th><th>Mean rainfall share</th><th>Hydro-climatic regime</th></tr>
                </thead>
                <tbody>
                  {[
                    ["WN", "Winter", "January – February", [0, 1], "Cool, dry post-monsoon baseline"],
                    ["SM", "Summer (pre-monsoon)", "March – May", [2, 3, 4], "Peak temperatures and high evaporative demand"],
                    ["MO", "Monsoon", "June – September", [5, 6, 7, 8], "Primary rainfall and soil-moisture recharge window"],
                    ["PM", "Post-monsoon", "October – December", [9, 10, 11], "Receding moisture and winter transition"],
                  ].map(([code, name, months, idxs, regime]) => (
                    <tr key={code as string}>
                      <th>{code as string}</th><td>{name as string}</td><td>{months as string}</td>
                      <td>{monthlyRainTable.length ? pctText(total(monthlyRainTable.filter(m => (idxs as number[]).includes(m.idx)).map(m => m.share_pct))) : "—"}</td>
                      <td>{regime as string}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <h4>4.4 Soil moisture by depth</h4>
            <p className="report-runner-text">
              Volumetric soil moisture (m³/m³) is tracked in three non-overlapping layers (0–7 cm, 7–28 cm, 28–100 cm) and as a 0–100 cm profile aggregate. Deeper layers respond more slowly to rain and hold moisture longer.
            </p>
            <MetricGrid values={[
              ["Surface layer (0–7 cm)", soil.summary?.surface_average, "m³/m³"],
              ["Middle layer (7–28 cm)", soil.summary?.middle_layer_average, "m³/m³"],
              ["Deep layer (28–100 cm)", soil.summary?.deep_average, "m³/m³"],
              ["Full profile (0–100 cm)", soil.summary?.profile_average, "m³/m³"],
            ]} />
            <SoilMoistureHeatmapFigure soil={soil} />

            <InsightBlock
              observation={monsoonShare != null ? `${pctText(monsoonShare, 0)} of mean annual rainfall falls in June–September${wettest ? `, ${pctText(wettest.share_pct, 0)} in ${MONTH_FULL[wettest.idx]} alone` : ""}; November–April supply ${pctText(dryShare, 0)}.` : undefined}
              interpretation={`Water availability in the area is strongly seasonal. ${completeYearCount ? `With ${completeYearCount} complete years of record, the data describe the seasonal cycle and year-to-year variation, not a long-term climate trend.` : ""}`}
              relevance="Water security depends on capturing and storing monsoon rainfall to bridge the long dry season; storage, recharge and demand planning should be sized to the dry-season gap rather than the annual total."
            />

            <ChapterClose>
              <DecisionsBox lines={[
                "Concentration of rainfall in a narrow monsoon window increases the value of rainwater harvesting, recharge structures and soil-moisture conservation.",
                rainSoil?.lags[2] != null && rainSoil.lags[2] > 0
                  ? `Mean deep soil moisture peaks ${rainSoil.lags[2]} month(s) after mean rainfall (Section 7.3); field verification is needed before using this seasonal timing for planning.`
                  : "Assess seasonal soil-moisture persistence using complete monthly records and field verification.",
              ]} />

              <DataNoteBox
                text={`ERA5 (~25 km) and ERA5-Land (~11 km) are gridded reanalysis products coarser than the assessment area and do not substitute for local rain-gauge records. Incomplete end-year months are excluded from annual totals${completeYearCount ? `; ${completeYearCount} years of record are insufficient to establish long-term climate trends` : ""}. Monthly shares are expressed against the reported mean annual total.`}
              />

            </ChapterClose>
          </section>

          {/* ==================== CHAPTER 5 ==================== */}
          <section className="report-chapter" id="report-ch-5" data-chapter-num="5">
            <ChapterOpener
              num="Chapter 5"
              icon="vegetation"
              title={vegMeanSeasonArea != null && vegPeakSeason && vegLowSeason
                ? `Green cover averages ${pctText(share(vegMeanSeasonArea, aoiArea), 0)} of the area per season, highest in ${SEASON_SHORT[vegPeakSeason.season].toLowerCase()} and lowest in ${SEASON_SHORT[vegLowSeason.season].toLowerCase()}`
                : "Seasonal vegetation cover and persistence"}
              scope="Tracks monthly, seasonal and annual vegetation cover derived from satellite NDVI time series."
            />

            <KeyMessagesBox messages={[
              vegMeanSeasonArea != null && `Vegetation covers an average of ${areaText(vegMeanSeasonArea)} (${pctText(share(vegMeanSeasonArea, aoiArea))} of the area) per season.`,
              vegPeakSeason?.mean != null && vegLowSeason?.mean != null && `Cover is highest in ${SEASON_PHRASE[vegPeakSeason.season]} at ${areaText(vegPeakSeason.mean)} (${pctText(share(vegPeakSeason.mean, aoiArea))}) and lowest in ${SEASON_PHRASE[vegLowSeason.season]} at ${areaText(vegLowSeason.mean)} (${pctText(share(vegLowSeason.mean, aoiArea))}).`,
              vegMonsoonCloudCaveat && `${vegPartialMonths} monthly composites have incomplete clear-sky coverage, concentrated in the cloudy monsoon, so monsoon cover is likely under-estimated.`,
              hasCrop && cropMultiShare != null && `Within cropland, ${pctText(cropMultiShare, 0)} was green in two or more seasons in ${cropSummary?.map_year}${cropChangeText ? `; ${cropChangeText.charAt(0).toLowerCase()}${cropChangeText.slice(1)}` : ""}.`,
              "NDVI-based cover tracks green photosynthetic activity, not a ground-validated crop or habitat map.",
            ]} />

            <h4>5.1 Seasonal pattern</h4>
            <p className="report-runner-text">
              {vegPeakSeason && vegLowSeason
                ? `Satellite-derived green cover varies strongly through the year, from ${pctText(share(vegLowSeason.mean, aoiArea), 0)} of the area in ${SEASON_PHRASE[vegLowSeason.season]} to ${pctText(share(vegPeakSeason.mean, aoiArea), 0)} in ${SEASON_PHRASE[vegPeakSeason.season]}.${vegMonsoonCloudCaveat ? " The monsoon minimum is unexpected given the rainfall cycle and coincides with months of limited clear-sky observations (lighter bars in Figure 5.1)." : ""}`
                : "Seasonal vegetation records are not available for this run."}
            </p>
            <MonthlyAreaTrend
              title="Monthly vegetation area with observation coverage and 3-month average"
              rows={vegMonthly}
              keyName="vegetation_km2"
              coveragePalette={VEGETATION_MONTHLY_COVERAGE}
              unit="Vegetation area"
              note="Bar colours reflect valid clear-sky satellite coverage per month."
              source={SOURCES.ndvi.label}
              sourceUrl={SOURCES.ndvi.url}
            />
            <MiniChart
              title="Seasonal vegetation area by year and season"
              rows={scaleAreaRows(rowsOf(vegetation.seasonal), ["vegetation_km2"], vegSeasonalScale.factor).map(row => ({ ...row, label: `${row.year} ${row.season}` }))}
              xKey="label"
              yKey="vegetation_km2"
              xLabel="Year-Season"
              yLabel={`Vegetation area (${vegSeasonalScale.unit})`}
              unit={vegSeasonalScale.unit}
              color="#6f9f72"
              kind="bar"
              colorBy={{ key: "season", palette: SEASON_PALETTES.vegetation }}
              panelHeight={220}
              note="Seasonal composites for WN, SM, MO and PM windows."
              source={SOURCES.ndvi.label}
              sourceUrl={SOURCES.ndvi.url}
            />

            {vegSeasonMeans.some(s => s.mean != null) && (
              <div className="report-table-wrap">
                <table className="report-table">
                  <caption>Seasonal vegetation area summary (area and share of area)</caption>
                  <thead>
                    <tr><th>Season</th><th>Mean area</th><th>Mean share</th><th>Minimum</th><th>Maximum</th></tr>
                  </thead>
                  <tbody>
                    {vegSeasonMeans.map(s => (
                      <tr key={s.season}>
                        <th>{SEASON_SHORT[s.season]} ({s.season})</th>
                        <td>{areaText(s.mean)}</td>
                        <td>{pctText(share(s.mean, aoiArea))}</td>
                        <td>{areaText(s.min)}</td>
                        <td>{areaText(s.max)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            <h4>5.2 Annual persistence</h4>
            <p className="report-runner-text">
              Annual persistence counts how many seasons each 10 m cell holds active green cover. Unlike the structural land cover in Chapter 2, it shows where vegetation is sustained through the year, which typically indicates irrigation, perennial vegetation or reliable soil moisture.
              {crop ? " Crop intensity limits the same count to cells mapped as Crops in that year's land cover, so it separates repeated cropping (double or triple seasons) from trees and other perennial cover that also stay green." : ""}
              {noCropland ? " No cells are mapped as Crops in the land cover, so crop intensity is not shown." : ""}
            </p>
            {(vegMapSrc || cropMapSrc) && (
              <div className="report-keep-together">
                <div className="report-panel-pair report-map-pair">
                  <MapFigure
                    geometry={report.aoi?.geometry}
                    title={`Vegetation intensity, ${vegMapYear ?? "latest year"}`}
                    src={vegMapSrc}
                    alt="Annual vegetation intensity map"
                    hideLegend
                    hideNotes
                    compact
                  />
                  <MapFigure
                    geometry={report.aoi?.geometry}
                    title={`Crop intensity, ${vegMapYear ?? "latest year"} (cropland only)`}
                    src={cropMapSrc}
                    alt="Annual crop intensity map, cropland only"
                    hideLegend
                    hideNotes
                    compact
                  />
                </div>
                <IntensitySharedLegend includeNotCropland={!!cropMapSrc} />
              </div>
            )}
            <div className="report-panel-pair">
              <MiniStackedChart
                title="Annual vegetation persistence by number of vegetated seasons"
                rows={rowsOf(vegetation.annual)}
                xKey="year"
                series={VEGETATION_INTENSITY.map(item => ({ ...item }))}
                totalArea={aoiArea}
                panelHeight={240}
                showLegend={false}
              />
              {hasCrop && (
                <MiniStackedChart
                  title="Annual crop intensity by number of vegetated seasons"
                  rows={cropRows}
                  xKey="year"
                  series={VEGETATION_INTENSITY.map(item => ({ ...item }))}
                  // Same y-axis as the vegetation chart (the larger of the two), so crop bars sit inside it.
                  totalArea={aoiArea}
                  panelHeight={240}
                  showLegend={false}
                  markers={cropMarkers}
                />
              )}
            </div>
            {(vegMapSrc || rowsOf(vegetation.annual).length > 0) && (
              <CombinedFigureNotes
                note={<>
                  {hasCrop && <>Crop intensity = vegetation intensity within cells mapped as Crops in that year&apos;s land cover.{cropFallbackYears.length && cropFallbackMask != null ? ` ${cropFallbackYears.join(", ")} ${cropFallbackYears.length === 1 ? "uses" : "use"} the ${cropFallbackMask} land-cover mask because later land cover is not yet available (marked † in the crop chart).` : ""}{" "}</>}
                  Stacked area of cells vegetated in 0–4 seasons per calendar year{hasCrop ? "; total bar height in the crop chart is cropland area" : ""}. Clear-sky observation diagnostics are shown in Annex C.
                </>}
                sources={hasCrop ? [SOURCES.ndvi, SOURCES.lulc] : [SOURCES.ndvi]}
              />
            )}
            {hasCrop && vegMapYear != null ? (
              <InsightBlock
                observation={`In ${cropSummary?.map_year}, ${areaText(vegMulti)} (${pctText(share(vegMulti, aoiArea), 0)}) of the area was vegetated in two or more seasons. Within cropland (${areaText(cropland)}), ${areaText(cropMulti)} (${pctText(cropMultiShare, 0)}) was green in two or more seasons and ${areaText(cropFallow)} (${pctText(cropFallowShare, 0)}) in none.${cropChangeText ? ` ${cropChangeText}.` : ""}`}
                interpretation={
                  <>
                    {cropMultiOnCropland != null && cropMultiOnCropland >= 50
                      ? "Most multi-season vegetation is on cropland, which suggests repeated cropping, likely supported by irrigation or residual soil moisture."
                      : "Most multi-season vegetation is not on cropland, which suggests perennial cover such as trees rather than repeated cropping."}
                    {cropSummary?.cropping_intensity_pct != null
                      ? ` Cultivated cropland stays green for an average of ${fmt(cropSummary.cropping_intensity_pct / 100, 1)} of the four seasons.`
                      : ""}
                    <br />
                    {"Note: NDVI seasons are not confirmed crop cycles, and a long-duration crop such as sugarcane can show as \"Triple seasons\" or \"All year\"."}
                  </>
                }
                relevance="Double- and triple-season cropland marks where water demand runs beyond the monsoon. Single-season and fallow cropland is where multi-season expansion would depend on new water. Confirm with field crop calendars and irrigation sources before targeting."
              />
            ) : (
              <InsightBlock
                observation={vegPeakSeason && vegLowSeason ? `Green cover ranges from ${pctText(share(vegLowSeason.mean, aoiArea), 0)} (${SEASON_SHORT[vegLowSeason.season].toLowerCase()}) to ${pctText(share(vegPeakSeason.mean, aoiArea), 0)} (${SEASON_SHORT[vegPeakSeason.season].toLowerCase()}) of the area.` : undefined}
                interpretation={vegMonsoonCloudCaveat
                  ? "Vegetation activity is strongly seasonal. The monsoon low is likely to reflect cloud-limited observations rather than a real loss of cover; the post-monsoon peak is the more reliable indicator of the growing season."
                  : "Vegetation activity is strongly seasonal and follows the rainfall and soil-moisture cycle."}
                relevance="Vegetation monitoring should compare like-for-like seasons across years, so that normal seasonal swings, or cloud-related gaps, are not mistaken for degradation."
              />
            )}

            <ChapterClose>
              <DecisionsBox lines={[
                vegLowSeason && !vegMonsoonCloudCaveat && `The drop in green cover during ${SEASON_PHRASE[vegLowSeason.season]} marks the period of greatest forage and moisture scarcity.`,
                vegMonsoonCloudCaveat && "Seasonal comparisons involving the monsoon should be read alongside observation coverage; field crop calendars will clarify actual monsoon cropping.",
                hasCrop
                  ? "Cropland vegetated in three or four seasons on the crop-intensity map may indicate irrigation access or reliable soil moisture and merits field confirmation; single-season and fallow cropland would need new water for a second crop."
                  : "Areas vegetated in three or four seasons may indicate irrigation access or reliable soil moisture and merit field confirmation.",
              ]} />

              <DataNoteBox
                text={`Vegetation metrics use consistent seasonal NDVI thresholds across ${yearSpan(vegetation.years) ?? "the assessment period"}. ${vegPartialMonths ? `${vegPartialMonths} monthly composites have partial or no valid clear-sky coverage${hasCrop ? "; monsoon cloud gaps also lower monsoon detections on cropland" : ""}.` : "Cloud cover can reduce valid observations in individual months."}${hasCrop ? ` Crop intensity uses the Crops land-cover class only${cropFallbackYears.length && cropFallbackMask != null ? `; ${cropFallbackYears.join(", ")} ${cropFallbackYears.length === 1 ? "uses" : "use"} the ${cropFallbackMask} land-cover mask` : ""}. Land cover is sampled onto the 10 m vegetation grid by nearest neighbour.` : ""}`}
              />

            </ChapterClose>
          </section>

          {/* ==================== CHAPTER 6 ==================== */}
          <section className="report-chapter" id="report-ch-6" data-chapter-num="6">
            <ChapterOpener
              num="Chapter 6"
              icon="water"
              title={!hasWaterData
                ? "Water resources: surface-water detection unavailable; groundwater context from monitoring wells"
                : waterIsMaterial
                  ? `Surface water averages ${areaText(waterMeanSeasonArea)} (${pctText(waterShare, 0)} of the area); groundwater evidence ${gwInsideCount ? "includes on-site wells" : "comes from regional wells"}`
                  : `Little open surface water is detected; groundwater evidence ${gwInsideCount ? "includes on-site wells" : "comes from regional wells"}`}
              scope="Assesses surface-water extent from satellite detection alongside groundwater depth records from monitoring wells."
            />

            <KeyMessagesBox messages={[
              hasWaterData && (waterIsMaterial
                ? `Open surface water averages ${areaText(waterMeanSeasonArea)} per season (${pctText(waterShare)} of the area)${waterPeak && waterLow && waterPeak !== waterLow ? `, from ${areaText(waterLow.mean)} in ${SEASON_SHORT[waterLow.season].toLowerCase()} to ${areaText(waterPeak.mean)} in ${SEASON_SHORT[waterPeak.season].toLowerCase()}` : ""}.`
                : `Open surface water is minimal, averaging ${areaText(waterMeanSeasonArea)} per season (${pctSmall(waterShare)} of the area).`),
              gwUnique.length > 0 && `${fmt(gwStationCount, 0)} monitoring ${plural(gwStationCount, "station provides", "stations provide")} ${fmt(gwRecordCount, 0)} quality-screened monthly ${plural(gwRecordCount, "record")}${gwPeriod ? ` (${gwPeriod})` : ""}.`,
              gwUnique.length > 0 && (gwInsideCount
                ? `${gwInsideCount} ${plural(gwInsideCount, "station lies", "stations lie")} inside the boundary.`
                : `No monitoring station lies inside the boundary (nearest ${fmt(gwNearest, 1)} km), so local groundwater levels cannot be stated directly.`),
              gwRegionalValues.length > 0 && `Regional mean depth to water ranged from ${fmt(Math.min(...gwRegionalValues), 1)} to ${fmt(Math.max(...gwRegionalValues), 1)} m below ground.`,
            ]} />

            <h4>6.1 Surface water</h4>
            <div className={waterMapSrc && waterIsMaterial ? "report-map-row" : undefined}>
              <div className="report-map-copy">
                <p className="report-runner-text">
                  {!hasWaterData
                    ? "Satellite surface-water detection is not available for this run."
                    : waterIsMaterial
                      ? `Satellite detection records open water over ${pctText(waterShare, 0)} of the area on average${lulcWater ? `, consistent with the ${areaText(lulcWater.area_km2)} mapped as water in the ${lastLulc?.year} land cover` : ""}. Persistence through the dry seasons indicates a reservoir or tank rather than ephemeral ponding; narrow channels and small farm ponds below ~10 m are not reliably captured.`
                      : `Satellite detection registers little open water across seasons and years (seasonal mean ${areaText(waterMeanSeasonArea)}); short-lived monsoon ponding appears as isolated monthly peaks in the chart below, and a persistence map is therefore omitted. Ephemeral storm runoff in narrow corridors (Chapter 3) and small farm ponds below sensor resolution (~10 m) are not captured as persistent open water.`}
                </p>
              </div>
              {waterIsMaterial && <MapFigure
                geometry={report.aoi?.geometry}
                title={`Surface-water persistence, ${waterMapYear ?? "latest year"}`}
                src={waterMapSrc}
                alt="Annual surface-water intensity map"
                legend="Number of seasons with detected water (0–4)"
                source={SOURCES.water.label}
                sourceUrl={SOURCES.water.url}
              />}
            </div>
            <MonthlyAreaTrend
              title="Monthly surface-water area with observation coverage and 3-month average"
              rows={rowsOf(water.monthly)}
              keyName="water_km2"
              coveragePalette={WATER_MONTHLY_COVERAGE}
              unit="Surface-water area"
              note="Bar colours reflect valid satellite coverage per month."
              source={SOURCES.water.label}
              sourceUrl={SOURCES.water.url}
            />
            {waterIsMaterial && waterIntensitySeries.length > 0 && (
              <MiniStackedChart
                title="Annual surface-water persistence by number of seasons with water"
                rows={rowsOf(water.annual)}
                xKey="year"
                series={waterIntensitySeries.map(item => ({ ...item }))}
                totalArea={aoiArea}
                panelHeight={220}
                source={SOURCES.water.label}
                sourceUrl={SOURCES.water.url}
              />
            )}
            {hasWaterData && (
              <div className="report-table-wrap">
                <table className="report-table report-table-text">
                  <caption>Surface-water detection summary across the assessment period</caption>
                  <thead>
                    <tr><th>Metric</th><th>Value</th><th>Interpretation</th></tr>
                  </thead>
                  <tbody>
                    <tr><th>Mean seasonal surface-water area</th><td>{areaText(waterMeanSeasonArea)} ({pctSmall(waterShare)})</td><td>{waterIsMaterial ? "Open water is a material part of the landscape" : "No substantial persistent open water detected"}</td></tr>
                    {waterIsMaterial && waterSeasonMeans.map(item => (
                      <tr key={item.season}><th>{SEASON_SHORT[item.season]} mean</th><td>{areaText(item.mean)}</td><td>{item === waterPeak ? "Seasonal maximum" : item === waterLow ? "Seasonal minimum" : "—"}</td></tr>
                    ))}
                    <tr><th>Months with valid observations</th><td>{waterMonthlyObs}</td><td>Screened for cloud-free satellite coverage</td></tr>
                    <tr><th>Period</th><td>{yearSpan(water.years) ?? "—"}</td><td>Dynamic World availability</td></tr>
                  </tbody>
                </table>
              </div>
            )}

            <h4>6.2 Groundwater monitoring</h4>
            {gwUnique.length > 0 ? <>
              <div className="report-map-row">
                <div className="report-map-copy">
                  <p className="report-runner-text">
                    {gwInsideCount
                      ? `${gwInsideCount} monitoring well(s) lie inside the boundary and further regional wells lie nearby.`
                      : `Groundwater evidence comes from ${gwUnique.length} regional observation ${plural(gwUnique.length, "well")} outside the boundary, the nearest ${fmt(gwNearest, 1)} km away.`}
                    {" "}Records are point measurements; they show regional groundwater behaviour but not water-table depth at any particular location inside the area.
                    {gwRegionalValues.length ? ` Depth to water in these wells ranged from ${fmt(Math.min(...gwRegionalValues), 1)} to ${fmt(Math.max(...gwRegionalValues), 1)} m below ground.` : ""}
                  </p>
                  <GroundwaterStationInventory rows={gwRows} colors={gwStationColors} />
                </div>
                <GroundwaterStationMap geometry={report.aoi?.geometry} stations={gwUnique.map(station => ({ ...station, color: gwStationColors.get(station.station_id) }))} insideCount={gwInsideCount} />
              </div>

              <h4>6.3 Groundwater levels</h4>
              <p className="report-runner-text">
                Groundwater elevation above mean sea level (m AMSL) puts wells at different ground heights on a common scale; higher values mean a shallower water table. Station colours match the inventory and map above. The area line is an inverse-distance-weighted estimate, not a measurement inside the boundary.
              </p>
              <GroundwaterElevationTrend rows={gwDepthRows} stations={gwStationSeries} axis={gwAxis} />
              <GroundwaterSeasonalElevation rows={gwSeasonElevationRows} axis={gwAxis} />

              <InsightBlock
                observation={gwHighSeason && gwLowSeason && gwHighSeason !== gwLowSeason
                  ? `Across ${gwStationCount === 1 ? "the single regional well" : "regional wells"}, groundwater elevation is on average highest in ${SEASON_SHORT[gwHighSeason.season].toLowerCase()} (${fmt(gwHighSeason.mean, 1)} m AMSL) and lowest in ${SEASON_SHORT[gwLowSeason.season].toLowerCase()} (${fmt(gwLowSeason.mean, 1)} m AMSL), a difference of about ${fmt(gwSeasonSwing, 1)} m.`
                  : undefined}
                interpretation={gwHighSeason && gwLowSeason ? (gwRechargePattern
                  ? "The water table is highest after the rains, consistent with monsoon recharge followed by dry-season drawdown in the regional aquifer."
                  : `The water table is not highest after the monsoon, which is unusual for a recharge-driven aquifer; it may reflect pumping, record timing or a declining trend.${gwSparse ? ` With ${fmt(gwRecordCount, 0)} monthly ${plural(gwRecordCount, "record")} from ${fmt(gwStationCount, 0)} ${plural(gwStationCount, "well")}, the pattern is indicative only.` : ""}`) : undefined}
                relevance={gwInsideCount ? "On-site wells allow local trends to be tracked; extending monitoring will strengthen sustainable-yield estimates." : "Because these wells lie outside the area, local wells are needed before estimating sustainable yield or recharge inside the boundary."}
              />
            </> : <p className="report-single-class-note">No groundwater monitoring records are available for this area.</p>}

            <ChapterClose>
              <DecisionsBox lines={[
                hasWaterData && (waterIsMaterial
                  ? "Existing open water bodies are a significant local resource; their seasonal extent and catchment condition merit protection and monitoring."
                  : "With little open water, local supply depends on seasonal rainwater capture or groundwater extraction."),
                gwUnique.length > 0 && gwInsideCount === 0 && "Because no observation wells lie inside the boundary, groundwater planning requires local well or borehole measurements before estimating sustainable yield.",
              ]} />

              <DataNoteBox
                text="Surface-water detection uses Google Dynamic World probabilities at 10 m resolution, which can miss narrow seasonal streams and small check dams. Groundwater series reflect regional stations with discontinuous records; the interpolated area estimate (m AMSL) is not a direct measurement at every location."
              />

            </ChapterClose>
          </section>

          {/* ==================== CHAPTER 7 ==================== */}
          <section className="report-chapter" id="report-ch-7" data-chapter-num="7">
            <ChapterOpener
              num="Chapter 7"
              icon="synthesis"
              title="Integrated regional assessment: how terrain, soils, climate, vegetation and water fit together"
              scope="Brings core spatial layers together at a common scale, defines indicative landscape units and documents cross-indicator relationships."
            />

            <KeyMessagesBox messages={[
              dominantLulc && `${dominantLulc.name}${dominantSoil ? ` on ${soilPhrase(dominantSoil.name)}` : ""}${relief != null ? ` across ${terrainIsGentle ? "gently sloping" : "strongly sloping"} ground` : ""} characterises most of the area.`,
              monsoonShare != null && vegPeakSeason && `Monsoon rainfall (${pctText(monsoonShare, 0)} of the annual total) drives soil-moisture recharge and the seasonal green-cover cycle, which peaks in ${SEASON_SHORT[vegPeakSeason.season].toLowerCase()}.`,
              "Combining 10 m land cover, 15 m terrain, regional soil polygons and coarse climate grids requires caution along unit boundaries.",
            ]} />

            <h4>7.1 Landscape at a glance</h4>
            <p className="report-runner-text">
              Land cover, slope, soil texture and principal aquifers are shown at the same map scale so that spatial alignment, for example between gentle terrain, finer soils and cropland, can be read directly.
            </p>
            <div className="report-glance-grid">
              {hasMultipleLulc && (
                <MapFigure
                  geometry={report.aoi?.geometry}
                  title={`Land cover (${lastLulc?.year ?? "latest"})`}
                  src={coverMapSrc}
                  alt="Land cover overview map"
                  source={SOURCES.lulc.label}
                  sourceUrl={SOURCES.lulc.url}
                  compact
                />
              )}
              <MapFigure
                geometry={report.aoi?.geometry}
                title="Slope gradient"
                src={terrainMapSrc("slope_degrees")}
                alt="Slope overview map"
                source={SOURCES.dtm.label}
                sourceUrl={SOURCES.dtm.url}
                dataRange={{ min: terrainSummary.slope?.min, max: terrainSummary.slope?.max, unit: "degrees", digits: 2 }}
                compact
              />
              {hasMultipleSoils && (
                <VectorProfileMap
                  title="Soil texture"
                  aoiGeometry={report.aoi?.geometry}
                  analysisId={report.modules.area_profile?.analysis_id}
                  dataset="soil"
                  source={SOURCES.soil.label}
                  sourceUrl={SOURCES.soil.url}
                  compact
                />
              )}
              {hasMultipleAquifers ? (
                <VectorProfileMap
                  title="Principal aquifers"
                  aoiGeometry={report.aoi?.geometry}
                  analysisId={report.modules.area_profile?.analysis_id}
                  dataset="aquifer"
                  source={SOURCES.aquifer.label}
                  sourceUrl={SOURCES.aquifer.url}
                  compact
                />
              ) : (
                <MapFigure
                  geometry={report.aoi?.geometry}
                  title="Topographic wetness"
                  src={terrainMapSrc("twi_class")}
                  alt="Topographic wetness overview map"
                  source={SOURCES.dtm.label}
                  sourceUrl={SOURCES.dtm.url}
                  compact
                />
              )}
            </div>

            {report.landscape_water ? (
              <LandscapeWaterSection
                lw={report.landscape_water}
                sectionNum="7.2"
                geometry={report.aoi?.geometry}
                hardRock={!!dominantAquifer && /basalt|granite|gneiss|schist|charnockite|crystalline|quartzite/i.test(dominantAquifer.name)}
              />
            ) : landscapeUnits.length > 0 ? <>
              <h4>7.2 Indicative landscape units</h4>
              <p className="report-runner-text">
                Combining slope (below or above 15%) with the soil textures mapped in this area defines indicative landscape units for place-based planning. In this area {pctText(share(aoiArea - steepArea, aoiArea), 0)} of the land is below 15% slope and {pctText(steepShare, 0)} above it{dominantSoil ? `, and ${pctText(share(dominantSoil.area, soilTotal), 0)} of mapped soil is ${dominantSoil.name.toLowerCase()}` : ""}{(steepShare ?? 0) < 30 ? ", so the gentle units dominate" : (steepShare ?? 0) > 70 ? ", so the steep units dominate" : ", so both gentle and steep units are extensive"}.
              </p>
              <div className="report-table-wrap">
                <table className="report-table report-table-text">
                  <caption>Indicative landscape units combining slope and soil texture</caption>
                  <thead>
                    <tr><th>Landscape unit</th><th>Slope rule</th><th>Soil rule</th><th>Indicative hydrological behaviour</th></tr>
                  </thead>
                  <tbody>
                    {landscapeUnits.map(unit => (
                      <tr key={unit.key}><th>{unit.name}</th><td>{unit.slopeRule}</td><td>{unit.soilRule}</td><td>{unit.behaviour}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="report-table-note">Joint slope–soil areas are not computed in this run; units are a screening framework, not a mapped classification.</p>
            </> : null}

            <h4>{has72 ? "7.3" : "7.2"} Water cycle and cross-indicator associations</h4>
            <p className="report-runner-text">
              Rainfall and soil moisture come from reanalysis grids larger than the area, and groundwater from regional wells, so none of them varies within the area. They are therefore compared with surface water and green cover over time: first as an average seasonal cycle, then as monthly and year-to-year tests. Each card separates what the data show from what can be inferred and what it means on the ground.
            </p>

            {report.water_cycle && report.water_cycle.variables.length > 1 && <>
              <h5>Rainfall, soil moisture, surface water and groundwater compared</h5>
              {waterCycleSeasonInsight(report.water_cycle) && <p className="report-runner-text">{waterCycleSeasonInsight(report.water_cycle)}</p>}
              <WaterCycleSeasonsFigure cycle={report.water_cycle} />
              <p className="report-runner-text">
                {(() => {
                  const vars = report.water_cycle!.variables;
                  const find = (key: string) => vars.find(v => v.key === key);
                  const rain = find("rain"), deep = find("sm2") ?? find("sm1"), waterV = find("water_km2"), well = find("well_level_m"), green = find("green_km2");
                  const lag = (v?: WaterCycleVariable) => v?.lag_after_rain_peak_months == null ? "" : v.lag_after_rain_peak_months === 0 ? " (same month)" : ` (${v.lag_after_rain_peak_months} month${v.lag_after_rain_peak_months === 1 ? "" : "s"} after rainfall)`;
                  const parts = [
                    rain && `Rainfall peaks in ${rain.peak_month}`,
                    deep && `deep soil moisture in ${deep.peak_month}${lag(deep)}`,
                    green && `green cover in ${green.peak_month}${lag(green)}`,
                    waterV && `surface-water area in ${waterV.peak_month}${lag(waterV)}`,
                    well && `well levels are highest in ${well.peak_month}${lag(well)}`,
                  ].filter(Boolean);
                  const lows = [deep && `deep soil moisture bottoms out in ${deep.trough_month}`, waterV && `surface water in ${waterV.trough_month}`, well && `wells are deepest in ${well.trough_month}`].filter(Boolean);
                  return `In the monthly means themselves (calendar below), ${parts.join("; ").replace(/^Rainfall/, "rainfall")}.${lows.length ? ` At the other end of the cycle, ${lows.join(", ")}.` : ""} The gap between the rainfall peak and each later peak shows how long the landscape stores the monsoon.`;
                })()}
              </p>
              <WaterCycleFigure cycle={report.water_cycle} />
            </>}

            {report.water_anomalies && report.water_anomalies.rows.length > 0 && report.water_anomalies.years.length >= 3 && <>
              <h5>Year-to-year departures from the average</h5>
              <p className="report-runner-text">
                {(() => {
                  const rows = report.water_anomalies!.rows;
                  const find = (key: string) => rows.find(r => r.key === key);
                  const rain = find("rain"), wellPre = find("well_pre"), waterRow = find("water_km2");
                  const parts: string[] = [];
                  if (rain) {
                    parts.push(`Annual rainfall averaged ${fmt(rain.mean, 0)} mm; the wettest year was ${rain.highest_year} (${anomalyText(rain, rain.anomalies[String(rain.highest_year)])}) and the driest ${rain.lowest_year} (${anomalyText(rain, rain.anomalies[String(rain.lowest_year)])}).`);
                    if (rain.trend_per_year != null) parts.push(`Across ${rain.n_years} years the rainfall trend is ${anomalyTrend(rain)}, ${Math.abs(rain.trend_per_year) < 1 ? "effectively flat" : rain.trend_per_year > 0 ? "an increase" : "a decrease"}; a record this short shows variability, not a climate trend.`);
                  }
                  if (waterRow) parts.push(`Surface water was most extensive in ${waterRow.highest_year} and least in ${waterRow.lowest_year}.`);
                  if (wellPre && wellPre.trend_per_year != null) parts.push(`Pre-monsoon well levels ${wellPre.trend_per_year < -0.05 ? "fell" : wellPre.trend_per_year > 0.05 ? "rose" : "stayed broadly stable"} (${anomalyTrend(wellPre)}).`);
                  parts.push("Reading down a column shows whether a wet or dry year carried through to soil, vegetation, open water and wells.");
                  return parts.join(" ");
                })()}
              </p>
              <WaterAnomalyFigure data={report.water_anomalies} />
            </>}

            <h5>Tested associations</h5>
            {associations.length > 0 ? (
              <div className="report-association-list">
                {associations.map(row => <AssociationCard key={row.combination} row={row} />)}
              </div>
            ) : (
              <p className="report-runner-text report-muted">No cross-indicator associations could be evaluated in this run. Relationships described in this chapter are qualitative and have not been tested.</p>
            )}

            <h4>{has72 ? "7.4" : "7.3"} Key uncertainties</h4>
            <ul className="report-limits-list report-runner-text">
              <li><b>Spatial resolution mismatch:</b> overlaying 10 m land cover, 15 m terrain and coarse regional soil and climate grids introduces boundary uncertainty.</li>
              {gwInsideCount === 0 && gwUnique.length > 0 && <li><b>Subsurface data gap:</b> without on-site wells, surface runoff corridors cannot be linked directly to local aquifer recharge.</li>}
              <li><b>Association, not causation:</b> rank correlations show which indicators move together over time; most of them share the monsoon as a common driver, so moving together does not prove that one feeds the other.</li>
              <li><b>Indicative thresholds:</b> landscape units and vegetation masks rely on standard cut-offs rather than local field calibration.</li>
            </ul>

            <ChapterClose>
              <DecisionsBox lines={[
                "Matching soil conservation, water harvesting and agricultural support to landscape units helps align interventions with local terrain and soil constraints.",
                supportedAssociations.length
                  ? `The data support ${supportedAssociations.map(row => row.combination.toLowerCase()).join(" and ")}; use these links to target field checks, not as proof of cause.`
                  : "None of the tested cross-indicator links is supported strongly enough to guide targeting on its own.",
                untestedAssociations.length > 0 && `${untestedAssociations.map(row => row.combination).join(" and ")} could not be tested with the current data; see the steps in each card.`,
              ]} />

              <DataNoteBox
                text="Synthesis integrates indicators across differing native resolutions (10 m Sentinel-2 / Dynamic World, 15 m DTM, regional vector polygons and 11–25 km reanalysis)."
              />

            </ChapterClose>
          </section>

          {/* ==================== CHAPTER 8 ==================== */}
          <section className="report-chapter" id="report-ch-8" data-chapter-num="8">
            <ChapterOpener
              num="Chapter 8"
              icon="planning"
              title="Planning considerations and priority information gaps"
              scope="Translates findings into sector planning considerations with their evidence base and the field verification each requires."
            />

            <KeyMessagesBox messages={[
              "Planning considerations are evidence-backed options for local verification, not prescriptive targets or mandates.",
              `Seasonal water capture${terrainIsGentle ? ", drainage along runoff corridors" : ", slope erosion control"} and local groundwater monitoring are the main cross-cutting themes.`,
              "Field verification of land cover, soil boundaries, runoff corridors and well depths is required before project design.",
            ]} />

            <h4>8.1 Sector planning considerations</h4>
            <p className="report-runner-text">
              Each planning sector is paired with the supporting observation, the chapter where the evidence is presented, and the first verification step.
            </p>
            {priorities.length > 0 ? (
              <div className="report-table-wrap">
                <table className="report-table report-table-text">
                  <caption>Sector planning considerations and field verification priorities</caption>
                  <thead>
                    <tr><th>Sector</th><th>Supporting observation</th><th>Evidence base</th><th>What to verify first</th></tr>
                  </thead>
                  <tbody>
                    {priorities.map(row => (
                      <tr key={row.sector}>
                        <th>{row.sector}</th>
                        <td>{row.issue}{row.response ? <span className="report-cell-sub">{row.response}</span> : null}</td>
                        <td>{row.basis}{row.chapter ? <span className="report-cell-sub"><a href={`#report-${row.chapter}`}>{chapterTitle(row.chapter)}</a></span> : null}</td>
                        <td>{row.verify}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="report-runner-text report-muted">Sector priorities were not generated for this run.</p>}

            <h4>8.2 Priority information gaps</h4>
            <ul className="report-limits-list report-runner-text">
              {gwInsideCount === 0 && <li><b>Local groundwater observations:</b> establish baseline water-level measurements from boreholes or dug wells inside the assessment boundary.</li>}
              <li><b>Field land-cover and soil validation:</b> ground-truth the 10 m land-cover classes and regional soil texture boundaries.</li>
              <li><b>Sub-daily rainfall intensity:</b> obtain local rain-gauge records to assess storm intensity, which reanalysis grids cannot resolve.</li>
              <li><b>Drainage and ponding checks:</b> inspect high-TWI hollows and runoff corridors during monsoon events to confirm where water collects.</li>
              {vegMonsoonCloudCaveat && <li><b>Monsoon vegetation cover:</b> supplement optical NDVI with radar or field crop surveys where cloud limits monsoon observations.</li>}
            </ul>

            <ChapterClose>
              <DecisionsBox lines={[
                "Use the verification column of the sector table as a pre-feasibility checklist before committing capital works.",
                "Pairing local well measurements with the seasonal vegetation and rainfall baselines in this report will substantially strengthen future assessments.",
              ]} />

              <DataNoteBox
                text="Considerations synthesise findings across Chapters 2–7. They are proportionate to screening-level evidence; no prescriptive targets, timelines or engineering designs are implied."
              />

            </ChapterClose>
          </section>

          {/* ==================== ANNEXES ==================== */}
          <section className="report-chapter report-methods" id="report-annex" data-chapter-num="A">
            <p className="report-chapter-number"><span className="report-chapter-icon"><Icon name="annex" size={16} /></span>Annexes</p>
            <h3>Methods, data limitations and supporting figures</h3>

            <h4>Annex A. Data sources and methods</h4>
            <div className="report-table-wrap">
              <table className="report-table report-table-text">
                <caption>Data providers, evidence types, resolutions and methods</caption>
                <thead>
                  <tr><th>Theme</th><th>Provider / dataset</th><th>Evidence type</th><th>Resolution</th><th>Period</th><th>Method</th></tr>
                </thead>
                <tbody>
                  <tr><th>Land cover</th><td><a href={SOURCES.lulc.url} target="_blank" rel="noreferrer">{SOURCES.lulc.label}</a></td><td>Satellite observation (classified)</td><td>10 m</td><td>{yearSpan(area.years) ?? "Not available"}</td><td>Supervised optical classification</td></tr>
                  <tr><th>Administrative boundaries</th><td><a href={DATASETS.survey_of_india.url} target="_blank" rel="noreferrer">{DATASETS.survey_of_india.name}</a></td><td>Administrative boundary reference</td><td>Vector</td><td>Static</td><td>Boundary overlay and administrative-unit locators</td></tr>
                  <tr><th>Soils &amp; aquifers</th><td><a href={SOURCES.aquifer.url} target="_blank" rel="noreferrer">India-WRIS / CGWB</a></td><td>Mapped survey (regional)</td><td>Polygon</td><td>Static</td><td>Vector clip &amp; area tabulation</td></tr>
                  <tr><th>Terrain &amp; runoff</th><td><a href={SOURCES.dtm.url} target="_blank" rel="noreferrer">Google GEM-15 DTM</a></td><td>Modelled (derived)</td><td>15 m</td><td>Static</td><td>D8 flow accumulation, slope &amp; TWI</td></tr>
                  <tr><th>Rainfall &amp; temperature</th><td><a href={SOURCES.era5.url} target="_blank" rel="noreferrer">Copernicus ERA5 / ERA5-Land</a></td><td>Reanalysis</td><td>~25 / 11 km</td><td>{periodText}</td><td>Area-weighted gridded reanalysis</td></tr>
                  <tr><th>Soil moisture</th><td><a href={SOURCES.era5Land.url} target="_blank" rel="noreferrer">Copernicus ERA5-Land</a></td><td>Reanalysis</td><td>~11 km</td><td>{periodText}</td><td>Volumetric water content by depth</td></tr>
                  <tr><th>Vegetation</th><td><a href={SOURCES.ndvi.url} target="_blank" rel="noreferrer">Sentinel-2 / TerraPulse NDVI</a></td><td>Derived indicator</td><td>10 m</td><td>{yearSpan(vegetation.years) ?? "Not available"}</td><td>Seasonal NDVI thresholding</td></tr>
                  {hasCrop && <tr><th>Crop intensity</th><td><a href={SOURCES.ndvi.url} target="_blank" rel="noreferrer">Sentinel-2 / TerraPulse NDVI</a> × <a href={SOURCES.lulc.url} target="_blank" rel="noreferrer">ESRI 10 m Land Cover</a></td><td>Derived indicator</td><td>10 m</td><td>{yearSpan(cropRows.filter(row => row.cropland_km2 != null).map(row => row.year)) ?? "Not available"}{cropFallbackYears.length && cropFallbackMask != null ? ` (${cropFallbackYears.join(", ")} ${cropFallbackYears.length === 1 ? "uses" : "use"} ${cropFallbackMask} mask)` : ""}</td><td>Seasonal NDVI persistence masked to Crops class</td></tr>}
                  <tr><th>Surface water</th><td><a href={SOURCES.water.url} target="_blank" rel="noreferrer">Google Dynamic World</a></td><td>Satellite observation (classified)</td><td>10 m</td><td>{yearSpan(water.years) ?? "Not available"}</td><td>Seasonal water probability composite</td></tr>
                  <tr><th>Groundwater depth</th><td><a href={SOURCES.groundwater.url} target="_blank" rel="noreferrer">India-WRIS / CGWB network</a></td><td>Direct measurement (regional points)</td><td>Point</td><td>{gwPeriod ?? "Not available"}</td><td>Screened depth below ground (m bgl)</td></tr>
                  {rowsOf(groundwater.monthly).length > 0 && <tr><th>Groundwater elevation</th><td><a href={SOURCES.groundwater.url} target="_blank" rel="noreferrer">India-WRIS / CGWB network</a></td><td>Interpolated surface</td><td>Point → surface</td><td>{gwPeriod ?? "Not available"}</td><td>Inverse-distance-weighted interpolation (m AMSL)</td></tr>}
                </tbody>
              </table>
            </div>

            <h4>Annex B. Methodological notes and data limitations</h4>
            <aside className="report-box report-box-data report-disclaimer" aria-label="Use of this report">
              <div className="report-box-head">Use of this report</div>
              <p className="report-runner-text">This report is intended for regional screening and planning support. Findings should be verified through appropriate field surveys and detailed technical assessments before implementation. It does not constitute an engineering, agricultural-suitability or legal determination.</p>
            </aside>
            <ul className="report-flag-list">
              {report.data_quality.flags.map((flag, index) => (
                <li key={`${flag.id}-${index}`}>
                  <b>Note {index + 1}</b>
                  <span>{flag.message}</span>
                </li>
              ))}
              <li>
                <b>Spatial scale</b>
                <span>Combining 10 m land cover, 15 m terrain, regional vector polygons and 11–25 km climate reanalysis introduces boundary uncertainty at local scale.</span>
              </li>
              <li>
                <b>Thresholding</b>
                <span>Indicative landscape units and seasonal vegetation masks rely on standard analytical thresholds without site-specific field calibration.</span>
              </li>
            </ul>

            {(report.confidence_rules ?? []).length > 0 && <>
              <h5>How confidence is rated</h5>
              <p className="report-runner-text">
                Each key finding in the executive summary carries a confidence rating set by the amount and quality of data behind it in this run, not by expert judgement. The rules below are applied automatically; the reason shown beside each rating states which limit was met or missed. A rating describes the record, not the accuracy of the underlying dataset: High climate confidence means a complete record of reanalysis estimates, not a local measurement. A chapter takes the lowest rating among its findings.
              </p>
              <div className="report-table-wrap">
                <table className="report-table report-table-text report-confidence-rules">
                  <caption>Confidence rules for key findings</caption>
                  <thead>
                    <tr><th>Finding</th><th>Based on</th><th>High</th><th>Moderate</th><th>Low</th></tr>
                  </thead>
                  <tbody>
                    {(report.confidence_rules ?? []).map(rule => (
                      <tr key={rule.rules}>
                        <th>{rule.finding}<span className="report-cell-sub">{rule.rules}</span></th>
                        <td>{rule.basis}</td><td>{rule.top}</td><td>{rule.moderate}</td><td>{rule.low}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>}

            {report.landscape_water && <>
              <h5>How candidate zones for water structures are identified</h5>
              <p className="report-runner-text">
                Section 7.2 screens the area with simple yes/no rules on three layers: wetness (Topographic Wetness Index classes), slope (from the 15 m terrain model) and how fast water percolates through the soil (texture grouped into fast, moderate and slow percolation; rocky or shallow soil is left out). Unlike weighted-overlay scores, which are the most common approach in published studies ({LITERATURE.ahmedReview.cite}; {LITERATURE.silva.cite}), the rules are applied per structure type, so each zone can be traced back to the conditions that put it there ({LITERATURE.mbilinyi.cite}). The slope limits sit inside the national guidance for each structure ({LITERATURE.imsd.cite}){report.landscape_water.has_landcover ? "; existing water bodies and built-up land are removed using the land-cover map" : ""}.
              </p>
              <div className="report-table-wrap">
                <table className="report-table report-table-text">
                  <caption>Screening rules for candidate zones and the guidance behind them</caption>
                  <thead><tr><th>Structure type</th><th>Wetness</th><th>Slope</th><th>Soil</th><th>Basis</th></tr></thead>
                  <tbody>
                    <tr><th>Farm ponds, storage tanks</th><td>Very wet</td><td>Under 3%</td><td>Slow percolation (holds water at the surface)</td><td>Farm ponds on 0–5% slope with low-permeability soil ({LITERATURE.imsd.cite}; {LITERATURE.shashikumar.cite})</td></tr>
                    <tr><th>Recharge pits, percolation tanks</th><td>Moderately or very wet</td><td>Under 5%</td><td>Fast or moderate percolation</td><td>Percolation ponds on gentle slopes with permeable soil ({LITERATURE.imsd.cite}); recharge priority from groundwater levels ({LITERATURE.cgwbPlan.cite})</td></tr>
                    {report.landscape_water.has_corridors && <tr><th>Check dams, nala bunds, gully plugs</th><td>Main modelled runoff paths</td><td>1–15%</td><td>Any</td><td>Check dams on slopes under 15% ({LITERATURE.imsd.cite}); field survey of each channel ({LITERATURE.suhara.cite})</td></tr>}
                  </tbody>
                </table>
              </div>
              <p className="report-runner-text">
                The zones have not been checked against existing structures for this area. Where locations of existing ponds or check dams are available, the share falling inside the candidate zones is a simple test of the rules, as done by Mahmoud et al. (2015).
              </p>
            </>}

            {report.data_quality.not_assessed.length > 0 && (
              <>
                <h5>Themes not assessed in this run</h5>
                <ul className="report-flag-list">
                  {report.data_quality.not_assessed.map(item => (
                    <li key={item.module}>
                      <b>{MODULE_TITLES[item.module] ?? humanise(item.module)}</b>
                      <span>{item.reason}</span>
                    </li>
                  ))}
                </ul>
              </>
            )}

            <h4>Annex C. Class definitions and supporting figures</h4>
            <InterpretationTable title="Land-cover class definitions (observed during the assessment period)" rows={classesInAoi} />
            <InterpretationTable title="Soil type definitions" rows={mappedProfileRows(rowsOf(area.soil_type_profile?.categories))} />
            <InterpretationTable title="Soil texture definitions" rows={mappedProfileRows(rowsOf(area.soil_profile?.categories))} />
            <AquiferInterpretationTable principals={rowsOf(area.aquifer_profile?.principal_aquifers)} />

            <div className="report-annex-thumbs">
              {hasMultipleAquifers && (
                <VectorProfileMap
                  title="Major aquifer subdivisions"
                  aoiGeometry={report.aoi?.geometry}
                  analysisId={report.modules.area_profile?.analysis_id}
                  dataset="aquifer"
                  view="major"
                  source={SOURCES.aquifer.label}
                  sourceUrl={SOURCES.aquifer.url}
                  compact
                />
              )}
              <TwiHistogramFigure
                title="Area-weighted Topographic Wetness Index distribution"
                data={rowsOf(terrainSummary.twi_histogram)}
                src={terrainMapSrc("twi_class")}
                thresholds={terrainSummary.twi_thresholds ?? {}}
              />
              {terrain.runoff && (
                <figure className="report-chart">
                  <figcaption>Runoff corridor length distribution</figcaption>
                  <RunoffHistogram network={terrain.runoff} status="ready" />
                  <FigureNotes source={SOURCES.dtm.label} sourceUrl={SOURCES.dtm.url} />
                </figure>
              )}
              <MiniChart
                title="Annual mean 2 m temperature"
                rows={climateAnnual}
                xKey="year"
                yKey="mean_2m_temperature_c"
                xLabel="Year"
                yLabel="Temperature (°C)"
                unit="°C"
                color={CLIMATE_CHART_COLORS.temperatureMean}
                source={SOURCES.era5Land.label}
                sourceUrl={SOURCES.era5Land.url}
              />
              <MiniChart
                title="Vegetation: mean clear-sky observations per pixel"
                rows={vegMonthly}
                xKey="month"
                yKey="mean_valid_obs"
                xLabel="Year-Month"
                yLabel="Observations per pixel"
                unit="obs/pixel"
                color="#78a744"
                source={SOURCES.ndvi.label}
                sourceUrl={SOURCES.ndvi.url}
              />
            </div>
            <SoilMoistureDistributionFigures soil={soil} panelWidth={chartWidth ?? 600} />

            <h4>Annex D. Glossary and abbreviations</h4>
            <dl className="report-evidence-definitions">
              <dt>Assessment area</dt><dd>The geographic boundary (area of interest, AOI) evaluated across all chapters.</dd>
              <dt>Drain, drainage</dt><dd>Water flowing away over the surface as runoff, along slopes and channels.</dd>
              <dt>DTM</dt><dd>Digital Terrain Model: bare-earth surface elevation above mean sea level.</dd>
              <dt>Holds moisture / holds water</dt><dd>Water kept in the soil (soil moisture) or kept at the surface (ponding), rather than draining or percolating away.</dd>
              <dt>m bgl</dt><dd>Metres below ground level: depth from the land surface to the water table, measured in a well.</dd>
              <dt>m AMSL</dt><dd>Metres above mean sea level: groundwater elevation, here interpolated between wells.</dd>
              <dt>NDVI</dt><dd>Normalized Difference Vegetation Index: spectral indicator of green photosynthetic activity.</dd>
              <dt>Percolation</dt><dd>Water moving down through soil and rock towards groundwater; recharge pits and percolation tanks rely on it.</dd>
              <dt>Reanalysis</dt><dd>Gridded climate estimates combining weather models with observations; regional rather than local values.</dd>
              <dt>TWI</dt><dd>Topographic Wetness Index: terrain-based indicator of where water tends to accumulate.</dd>
            </dl>

            <h4>Annex E. References</h4>
            <h5>Data sources</h5>
            <ol className="report-reference-list">
              {dataReferences.map((reference, index) => (
                <li key={`${reference.key}-${index}`}>
                  {reference.url ? <a href={reference.url} target="_blank" rel="noreferrer">{reference.name}</a> : <>{reference.name} (link unavailable)</>}
                </li>
              ))}
            </ol>
            {methodReferences.length > 0 && <>
              <h5>Methods, guidelines and literature</h5>
              <ol className="report-reference-list report-reference-list-literature" start={dataReferences.length + 1}>
                {methodReferences.map(ref => (
                  <li key={ref.key}>
                    {ref.text}{ref.url ? <> <a href={ref.url} target="_blank" rel="noreferrer">{ref.url.replace(/^https?:\/\//, "")}</a></> : null}
                  </li>
                ))}
              </ol>
            </>}
          </section>

          <footer className="report-footer">
            <span>TerraPulse Environmental Assessment{siteName ? ` · ${siteName}` : ""}</span>
            <span>Generated {generatedDate}</span>
          </footer>
        </>}
      </article>
    </ReportMapResources.Provider>
  );
}