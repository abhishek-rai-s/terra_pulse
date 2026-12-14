import { DATASETS } from "./lib/references";
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import type { CSSProperties, FormEvent } from "react";
import L from "leaflet";
import { get, post, upload, preview, terrainPreview, areaProfilePreview, searchPlaces, ApiError } from "./api";
import Logo from "./components/Logo";
import MapView, { CoverageLayer, Overlay, SearchLocation, TerrainOverlay } from "./components/MapView";
import type { CatchmentFeature, GroundwaterStationPoint, ProfileVector, RunoffFeature, RunoffNetwork, VectorOverlay } from "./components/MapView";
import VectorOverlayControls from "./components/VectorOverlayControls";
import RunoffControls from "./components/RunoffControls";
import { BOUNDARY_LEVELS, BOUNDARY_STYLES, CSS_LINE_TYPES } from "./boundaryStyles";
import type { BoundaryTileManifest } from "./components/AdministrativeBoundaryTiles";
import ResultsPanel from "./components/ResultsPanel";
import AnalysisPanelBoundary from "./components/AnalysisPanelBoundary";
import type { GroundwaterMapData, GroundwaterProgress, GroundwaterRefresh, GroundwaterRefreshResponse } from "./components/GroundwaterPanel";
import DownloadDialog from "./components/DownloadDialog";
import ReportNameDialog from "./components/ReportNameDialog";
import WorkspaceStatusBar from "./components/WorkspaceStatusBar";
import type { MapViewSummary } from "./components/WorkspaceStatusBar";
import { reduce, initial, Tool } from "./lib/drawing";
import { Box, boxPolygon } from "./lib/bounds";
import { comparisonLeftCandidates, findAvailablePeriod } from "./lib/comparison";
import { chartDecimalPlaces, chartNumber, formatMeasurement, storeChip } from "./lib/format";
import { parseCoordinateSearch } from "./lib/coordinates";

const KINDS: [string, string][] = [["class", "Monthly"], ["season", "Season"], ["annual", "Annual"]];
const DONE = ["completed", "failed", "interrupted"];
const ANALYSES = [
  { id: "area_profile", label: "Site Profile" },
  { id: "terrain", label: "Terrain" },
  { id: "vegetation", label: "Vegetation" },
  { id: "water", label: "Surface water" },
  { id: "groundwater", label: "Groundwater" },
] as const;
type AnalysisSelection = typeof ANALYSES[number]["id"];
const ALL_ANALYSES: AnalysisSelection[] = ANALYSES.map(item => item.id);
type AnalysisBatch = {
  id: string;
  run_id: string | null;
  status: "queued" | "running" | "completed" | "failed" | "cancelled";
  step: number;
  sequence_version: number;
  terrain_id: string | null;
  runoff_id: string | null;
  vegetation_id: string | null;
  water_id: string | null;
  area_profile_id: string | null;
  errors: string[];
  last_error: string | null;
};
type RunTiming = {
  runId: string;
  clickedAt: string;
  clickedPerf: number;
  responseReceivedAt: string;
  responsePerf: number;
  reported: boolean;
};
export function batchProgress(batch: Pick<AnalysisBatch, "step" | "status"> & { sequence_version?: number }, analysis?: {
  status?: string; stage?: string; progress?: { done: number; total: number };
} | null) {
  let fraction = 0;
  const progress = analysis?.progress;
  if (batch.status === "running" && analysis?.status === "running" && progress && progress.total > 0) {
    const completed = Math.max(0, Math.min(1, (progress.done - 1) / progress.total));
    const legacy = batch.sequence_version === 1;
    if (batch.step === (legacy ? 0 : 1) && analysis.stage === "terrain") fraction = completed * 0.8;
    if (legacy ? batch.step === 2 || batch.step === 3 : batch.step === 3 || batch.step === 4) {
      if (analysis.stage === "cache" || analysis.stage === "cache_check") fraction = completed * 0.8;
      if (analysis.stage === "months") fraction = 0.8 + completed * 0.19;
    }
    if (batch.step === (legacy ? 4 : 0) && analysis.stage === "lulc_cells") fraction = completed * 0.99;
  }
  return batch.status === "completed" ? 100 : Math.min(99, Math.floor(100 * (batch.step + fraction) / 5));
}
export function fiveStageProgress(batch: Pick<AnalysisBatch, "step" | "status" | "sequence_version">,
  analysis: Parameters<typeof batchProgress>[1], groundwater: GroundwaterRefresh | null,
  selected: readonly AnalysisSelection[] = ALL_ANALYSES) {
  const stages: AnalysisSelection[] = batch.sequence_version === 1
    ? ["terrain", "terrain", "vegetation", "water", "area_profile"]
    : ["area_profile", "terrain", "terrain", "vegetation", "water"];
  const weights = stages.map(stage => selected.includes(stage) ? (stage === "terrain" ? 0.5 : 1) : 0);
  const done = batch.status === "completed" ? 5 : Math.min(batch.step, 5);
  const fraction = batch.status === "running" ? Math.max(0, batchProgress(batch, analysis) / 20 - batch.step) : 0;
  const batchUnits = weights.slice(0, done).reduce<number>((sum, weight) => sum + weight, 0) +
    (weights[done] ?? 0) * fraction;
  const groundwaterDone = selected.includes("groundwater") && groundwater != null && groundwater.status !== "loading";
  const gwProgress = groundwater?.status === "loading" ? groundwater.progress : undefined;
  const groundwaterFraction = selected.includes("groundwater") && gwProgress && gwProgress.total > 0
    ? Math.max(0, Math.min(1, gwProgress.done / gwProgress.total)) * 0.95 : 0;
  const completed = batch.sequence_version === 1
    ? Number(selected.includes("terrain") && done >= 2) + Number(selected.includes("vegetation") && done >= 3) + Number(selected.includes("water") && done >= 4) + Number(selected.includes("area_profile") && done >= 5)
    : Number(selected.includes("area_profile") && done >= 1) + Number(selected.includes("terrain") && done >= 3) + Number(selected.includes("vegetation") && done >= 4) + Number(selected.includes("water") && done >= 5);
  const maximum = batch.status === "queued" || batch.status === "running" || groundwater?.status === "loading" ? 99 : 100;
  return { percent: Math.min(maximum, Math.floor((batchUnits + Number(groundwaterDone) + groundwaterFraction) * 100 / selected.length)),
    completed: completed + Number(groundwaterDone) };
}
function mapLayer(product: string, kind: string, period: string) {
  if (product !== "water") return `${kind}:${period}`;
  if (kind === "annual") return `annual:${period}`;
  if (kind === "season") return `season:${period}`;
  return `class:${period}`;
}
function defaultComparisonPeriods(kind: string, periods: string[]): [string, string] {
  const latest = periods[periods.length - 1] ?? "";
  return [comparisonLeftCandidates(kind, periods, latest)[0] ?? latest, latest];
}
export function fitGroundwaterStations(map: Pick<L.Map, "invalidateSize" | "fitBounds"> | null, stations: GroundwaterStationPoint[]) {
  const points = stations.filter(station => Number.isFinite(station.latitude) && Number.isFinite(station.longitude))
    .map(station => L.latLng(station.latitude, station.longitude));
  if (!map || !points.length) return;
  map.invalidateSize({ pan: false });
  map.fitBounds(L.latLngBounds(points), { padding: [40, 40], maxZoom: 14 });
}

export function MapLayerLegend({ name, legend, visible, onChange }: {
  name: string;
  legend: any;
  visible: boolean;
  onChange: () => void;
}) {
  const unit = legend?.type === "ramp" && legend.unit ? ` (${legend.unit})` : "";
  const title = `${name}${unit}`;
  const limits = [legend?.min, legend?.max];
  const preciseLimits = limits.every(value => typeof value === "number" && Number.isFinite(value)) &&
    limits[0] !== limits[1] && formatMeasurement(limits[0]) === formatMeasurement(limits[1]);
  const formatLabel = (label: any) => typeof label === "number" && Number.isFinite(label)
    ? preciseLimits ? chartNumber(label, chartDecimalPlaces(limits)) : formatMeasurement(label) : label;
  return <>
    <label className="map-layer-toggle"><input type="checkbox" checked={visible} onChange={onChange} /><span>{title}</span></label>
    {visible && legend && <div className="layer-legend">
      {legend.type === "classes" ? legend.items.map((item: any) => <div key={item.label}><span className={item.color ? "sw" : "sw no-data"} style={{ background: item.color ?? "repeating-linear-gradient(45deg,#d5dad7,#d5dad7 2px,#fff 2px,#fff 4px)" }} />{item.label}</div>)
        : <><div className="grad" style={{ background: `linear-gradient(90deg, ${legend.stops.map((stop: any) => stop[1]).join(",")})` }} /><div className="lbls"><span>{formatLabel(legend.min)}</span><span>{formatLabel(legend.max)}</span></div></>}
      {legend.note && <div className="muted layer-legend-note">{legend.note}</div>}
    </div>}
  </>;
}

export function ContourToggle({ interval, visible, onChange }: {
  interval: number | null | undefined;
  visible: boolean;
  onChange: () => void;
}) {
  const label = interval === undefined ? "10 m contours"
    : interval === null ? "Contours (no elevation range)"
      : Number.isFinite(interval) && interval > 0 ? `${interval < 0.01 ? formatMeasurement(interval) : interval} m contours`
        : "Contours (interval unavailable)";
  return <label className="map-layer-toggle">
    <input type="checkbox" checked={visible} disabled={interval === null} onChange={onChange} /><span>{label}</span>
  </label>;
}

export default function App() {
  const [cfg, setCfg] = useState<any>(null); const [fatal, setFatal] = useState(""); const [store, setStore] = useState<any>(null);
  const [draw, dispatch] = useReducer(reduce, initial);
  const [geom, setGeom] = useState<any>(null); const [info, setInfo] = useState<any>(null); const [aoiErr, setAoiErr] = useState("");
  const [y0, setY0] = useState<number | "">(""); const [y1, setY1] = useState<number | "">("");
  const [vegetationAnalysis, setVegetationAnalysis] = useState<any>(null);
  const [waterAnalysis, setWaterAnalysis] = useState<any>(null);
  const [terrainAnalysis, setTerrainAnalysis] = useState<any>(null);
  const [areaProfileAnalysis, setAreaProfileAnalysis] = useState<any>(null);
  const [areaProfileYear, setAreaProfileYear] = useState<number | null>(null);
  const [areaProfileClass, setAreaProfileClass] = useState<number | null>(null);
  const [areaProfileOverlay, setAreaProfileOverlay] = useState<Overlay | null>(null);
  const [areaProfileLegend, setAreaProfileLegend] = useState<any>(null);
  const [areaProfileVisible, setAreaProfileVisible] = useState(false);
  const [profileVectorVisibility, setProfileVectorVisibility] = useState({ soil: false, aquifer: false });
  const [profileVectors, setProfileVectors] = useState<Partial<Record<"soil" | "aquifer", { id: string; data: ProfileVector }>>>({});
  const [profileVectorErrors, setProfileVectorErrors] = useState<Partial<Record<"soil" | "aquifer", string>>>({});
  const [groundwaterMapData, setGroundwaterMapData] = useState<GroundwaterMapData | null>(null);
  const [groundwaterRefresh, setGroundwaterRefresh] = useState<GroundwaterRefresh | null>(null);
  const groundwaterRequestId = useRef(0);
  const [groundwaterStationsVisible, setGroundwaterStationsVisible] = useState(false);
  const onGroundwaterMapDataChange = useCallback((value: GroundwaterMapData | null) => setGroundwaterMapData(value), []);
  const [areaProfileError, setAreaProfileError] = useState("");
  const areaProfileIdentifyRequest = useRef(0);
  const [analysisBatch, setAnalysisBatch] = useState<AnalysisBatch | null>(null);
  const [selectedAnalyses, setSelectedAnalyses] = useState<AnalysisSelection[]>(ALL_ANALYSES);
  const [runAnalyses, setRunAnalyses] = useState<AnalysisSelection[]>(ALL_ANALYSES);
  const [analysisChoicesOpen, setAnalysisChoicesOpen] = useState(false);
  const [terrainOverlays, setTerrainOverlays] = useState<TerrainOverlay[]>([]);
  const [terrainOverlayAnalysisId, setTerrainOverlayAnalysisId] = useState<string | null>(null);
  const [terrainVisibility, setTerrainVisibility] = useState<Record<string, boolean>>({ elevation_m: false });
  const [terrainContoursVisible, setTerrainContoursVisible] = useState(false);
  const [terrainRefresh, setTerrainRefresh] = useState(0);
  const [runoffRequest, setRunoffRequest] = useState<{ analysisId: string; revision: number; jobId?: string } | null>(null);
  const [runoff, setRunoff] = useState<RunoffNetwork | null>(null);
  const [runoffJob, setRunoffJob] = useState("");
  const [runoffVisible, setRunoffVisible] = useState(false);
  const [flowSymbolsVisible, setFlowSymbolsVisible] = useState(false);
  const [selectedRunoff, setSelectedRunoff] = useState<RunoffFeature | null>(null);
  const [catchmentRequest, setCatchmentRequest] = useState<{ analysisId: string; jobId: string; featureId: string; revision: number } | null>(null);
  const [catchment, setCatchment] = useState<CatchmentFeature | null>(null);
  const [catchmentLoading, setCatchmentLoading] = useState(false);
  const [catchmentError, setCatchmentError] = useState("");
  const [runoffStatus, setRunoffStatus] = useState<"idle" | "starting" | "loading" | "queued" | "ready" | "error">("idle");
  const [runoffError, setRunoffError] = useState("");
  const [terrainError, setTerrainError] = useState("");
  const [contourLabelError, setContourLabelError] = useState("");
  const [analysisProduct, setAnalysisProduct] = useState<"vegetation" | "water">("vegetation");
  const a = analysisProduct === "water" ? waterAnalysis : vegetationAnalysis;
  const layersLoaded = useRef(false);
  const runTiming = useRef<RunTiming | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [runErr, setRunErr] = useState("");
  const [basemapId, setBasemapId] = useState(""); const [layers, setLayers] = useState<any>(null);
  const [showBasemaps, setShowBasemaps] = useState(false);
  const [kind, setKind] = useState("class"); const [sel, setSel] = useState(""); const [opacity, setOpacity] = useState(0.85);
  const [mapDisplayMode, setMapDisplayMode] = useState<"timeline" | "compare">("timeline");
  const [showPeriodControls, setShowPeriodControls] = useState(false);
  const [compareLeftPeriod, setCompareLeftPeriod] = useState(""); const [compareRightPeriod, setCompareRightPeriod] = useState("");
  const [comparePosition, setComparePosition] = useState(50);
  const [compareOverlays, setCompareOverlays] = useState<Record<string, { left: Overlay | null; right: Overlay | null }> | null>(null);
  const [compareLegends, setCompareLegends] = useState<Record<string, { left: any | null; right: any | null }> | null>(null);
  const [compareError, setCompareError] = useState("");
  const [showOpacity, setShowOpacity] = useState(false);
  const [vegetationVisible, setVegetationVisible] = useState(true);
  const [waterVisible, setWaterVisible] = useState(true);
  const [boundariesVisible, setBoundariesVisible] = useState(false);
  const [coverageVisible, setCoverageVisible] = useState(true);
  const [coverage, setCoverage] = useState<CoverageLayer | null>(null);
  const [coverageMessage, setCoverageMessage] = useState("");
  const [boundaryBusy, setBoundaryBusy] = useState(false);
  const [boundaryError, setBoundaryError] = useState("");
  const [boundaryTileManifest, setBoundaryTileManifest] = useState<BoundaryTileManifest | null>(null);
  const [boundaryMode, setBoundaryMode] = useState<"disabled" | "loading" | "tiles" | "error">("disabled");
  const [playing, setPlaying] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<SearchLocation[]>([]);
  const [searchPanelOpen, setSearchPanelOpen] = useState(false);
  const [searchLocation, setSearchLocation] = useState<SearchLocation | null>(null);
  const [searchStatus, setSearchStatus] = useState("");
  const [searchError, setSearchError] = useState("");
  const [searchBusy, setSearchBusy] = useState(false);
  const [markerVisible, setMarkerVisible] = useState(false);
  const [vegetationOverlay, setVegetationOverlay] = useState<Overlay | null>(null);
  const [waterOverlay, setWaterOverlay] = useState<Overlay | null>(null);
  const [vegetationLegend, setVegetationLegend] = useState<any>(null);
  const [waterLegend, setWaterLegend] = useState<any>(null);
  const [ovErr, setOvErr] = useState("");
  const [climateSelection, setClimateSelection] = useState<{ geometry: any; startYear: number | ""; endYear: number | "" } | null>(null);
  const [helpOpen, setHelpOpen] = useState(false);
  const [mapView, setMapView] = useState<MapViewSummary | null>(null);
  const [mapInstance, setMapInstance] = useState<L.Map | null>(null);
  const map = useRef<L.Map | null>(null); const main = useRef<HTMLElement | null>(null); const searchRequest = useRef(0); const markerTimer = useRef<number | null>(null);
  const [downloadOpen, setDownloadOpen] = useState(false);
  const [reportNameOpen, setReportNameOpen] = useState(false);
  const closeReportName = useCallback(() => setReportNameOpen(false), []);
  const [panelWidth, setPanelWidth] = useState(45); const resizing = useRef(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const [vectorOverlays, setVectorOverlays] = useState<VectorOverlay[]>([]);
  const searchPanel = useRef<HTMLDivElement>(null);
  const helpPanel = useRef<HTMLDivElement>(null);
  const basemapToggle = useRef<HTMLButtonElement>(null);
  const basemapPopover = useRef<HTMLDivElement>(null);
  const opacityToggle = useRef<HTMLButtonElement>(null);
  const opacityPopover = useRef<HTMLDivElement>(null);
  const analysisChoices = useRef<HTMLDivElement>(null);

  useEffect(() => { get("/api/config").then(c => { setCfg(c); setStore(c.store); setBasemapId(c.default_basemap); setY0(Math.max(c.start_year, c.water_start_year ?? c.start_year)); setY1(new Date().getFullYear()); }).catch(e => setFatal(e.message)); }, []);
  useEffect(() => { const h = setInterval(() => get("/api/store/status").then(setStore).catch(() => {}), 8000); return () => clearInterval(h); }, []);
  useEffect(() => {
    if (!analysisChoicesOpen) return;
    const closeOnOutsideClick = (event: PointerEvent) => {
      if (!analysisChoices.current?.contains(event.target as Node)) setAnalysisChoicesOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setAnalysisChoicesOpen(false);
    };
    document.addEventListener("pointerdown", closeOnOutsideClick);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnOutsideClick);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [analysisChoicesOpen]);
  useEffect(() => {
    if (!helpOpen) return;
    const closeOnOutsideClick = (event: PointerEvent) => {
      if (!helpPanel.current?.contains(event.target as Node)) setHelpOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setHelpOpen(false);
    };
    document.addEventListener("pointerdown", closeOnOutsideClick);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnOutsideClick);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [helpOpen]);
  useEffect(() => {
    if (!showBasemaps) return;
    const closeOnOutsideClick = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!basemapToggle.current?.contains(target) && !basemapPopover.current?.contains(target)) setShowBasemaps(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setShowBasemaps(false);
    };
    document.addEventListener("pointerdown", closeOnOutsideClick);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnOutsideClick);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [showBasemaps]);
  useEffect(() => {
    if (!showOpacity) return;
    const closeOnOutsideClick = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!opacityToggle.current?.contains(target) && !opacityPopover.current?.contains(target)) setShowOpacity(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setShowOpacity(false);
    };
    document.addEventListener("pointerdown", closeOnOutsideClick);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnOutsideClick);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [showOpacity]);
  useEffect(() => {
    if (!searchPanelOpen) return;
    const closeOnOutsideClick = (event: PointerEvent) => {
      if (!searchPanel.current?.contains(event.target as Node)) setSearchPanelOpen(false);
    };
    document.addEventListener("pointerdown", closeOnOutsideClick);
    return () => document.removeEventListener("pointerdown", closeOnOutsideClick);
  }, [searchPanelOpen]);
  useEffect(() => {
    if (!mapInstance) return;
    const updateView = () => {
      const bounds = mapInstance.getBounds();
      const southWest = bounds.getSouthWest();
      const northEast = bounds.getNorthEast();
      setMapView({
        widthKm: southWest.distanceTo(L.latLng(southWest.lat, northEast.lng)) / 1000,
        heightKm: southWest.distanceTo(L.latLng(northEast.lat, southWest.lng)) / 1000,
        lat: mapInstance.getCenter().lat,
        lon: mapInstance.getCenter().lng,
      });
    };
    updateView();
    mapInstance.on("moveend", updateView);
    mapInstance.on("resize", updateView);
    return () => {
      mapInstance.off("moveend", updateView);
      mapInstance.off("resize", updateView);
    };
  }, [mapInstance]);
  useEffect(() => {
    if (!mapInstance) return;
    if (!boundariesVisible) {
      setBoundaryMode(boundaryTileManifest ? "tiles" : "disabled");
      setBoundaryBusy(false);
      return;
    }
    if (boundaryTileManifest) {
      setBoundaryMode("tiles");
      setBoundaryBusy(false);
      setBoundaryError("");
      return;
    }
    let disposed = false;
    setBoundaryMode("loading");
    setBoundaryBusy(true);
    setBoundaryError("");
    get<BoundaryTileManifest>("/api/boundaries/tiles/manifest")
      .then(manifest => {
        if (disposed) return;
        setBoundaryTileManifest(manifest);
        setBoundaryMode("tiles");
      })
      .catch(error => {
        if (disposed) return;
        setBoundaryMode("error");
        setBoundaryError(error instanceof Error ? error.message : "Could not load administrative boundaries.");
      })
      .finally(() => {
        if (!disposed) setBoundaryBusy(false);
      });
    return () => { disposed = true; };
  }, [mapInstance, boundariesVisible, boundaryTileManifest]);
  useEffect(() => {
    if (!mapInstance || !coverageVisible) {
      setCoverage(null);
      setCoverageMessage("");
      return;
    }
    setCoverageMessage("Loading coverage…");
    let disposed = false;
    let timer = 0;
    let requestId = 0;
    const loadCoverage = async (id: number) => {
      const bounds = mapInstance.getBounds();
      const params = new URLSearchParams({
        west: bounds.getWest().toFixed(6), south: bounds.getSouth().toFixed(6),
        east: bounds.getEast().toFixed(6), north: bounds.getNorth().toFixed(6),
      });
      if (!disposed && id === requestId) setCoverageMessage("Loading coverage…");
      try {
        const response = await get<CoverageLayer & { message?: string | null }>(`/api/coverage?${params}`);
        if (!disposed && id === requestId) {
          setCoverage(response);
          setCoverageMessage(response.features.some(feature => !feature.properties.cached_bounds)
            ? "Coverage zoom requires a backend restart." : response.message ?? "");
        }
      } catch (error) {
        if (!disposed && id === requestId) {
          setCoverage(null);
          setCoverageMessage(error instanceof Error ? error.message : "Could not load data coverage.");
        }
      }
    };
    const scheduleLoad = () => {
      const id = ++requestId;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => { void loadCoverage(id); }, 250);
    };
    mapInstance.on("moveend", scheduleLoad);
    scheduleLoad();
    return () => {
      disposed = true;
      window.clearTimeout(timer);
      mapInstance.off("moveend", scheduleLoad);
    };
  }, [mapInstance, coverageVisible, store?.last_processed_at, groundwaterRefresh?.status]);
  const firstSelectableYear = cfg ? Math.max(cfg.start_year, cfg.water_start_year ?? cfg.start_year) : 0;
  const selectableYears = cfg ? Array.from({ length: new Date().getFullYear() - firstSelectableYear + 1 }, (_, i) => firstSelectableYear + i) : [];

  // ---- area of interest
  const accept = useCallback(async (g: any, pre?: any) => {
    setAoiErr(""); setInfo(null);
    try { const v = pre ?? await post("/api/aoi/validate", { geometry: g }); setGeom(v.geometry); setInfo(v); } catch (e) { setGeom(null); setAoiErr((e as ApiError).message); }
  }, []);
  useEffect(() => { if (draw.result) { const g = draw.result; dispatch({ t: "consume" }); accept(g); } }, [draw.result, accept]);
  const tool = (t: Tool) => dispatch({ t: "selectTool", tool: draw.tool === t ? "none" : t });
  const clear = () => {
    setShowPeriodControls(false);
    runTiming.current = null;
    groundwaterRequestId.current++;
    if (analysisBatch?.run_id && groundwaterRefresh?.status === "loading") {
      void post(`/api/analysis-batches/${analysisBatch.id}/cancel`, {}).catch(error => {
        setRunErr(`Could not cancel groundwater: ${error instanceof Error ? error.message : "request failed"}`);
      });
    }
    setGroundwaterRefresh(null);
    setGroundwaterMapData(null);
    setSubmitting(false);
    void post<{ cancelled: number; requested: number }>("/api/jobs/cancel-all", {}).catch(error => {
      setRunErr(`Could not cancel background jobs: ${error instanceof Error ? error.message : "request failed"}`);
    });
    setGeom(null); setInfo(null); setAoiErr(""); setVegetationAnalysis(null); setWaterAnalysis(null); setTerrainAnalysis(null); setAreaProfileAnalysis(null); setAreaProfileYear(null); setAreaProfileClass(null); setAreaProfileOverlay(null); setAreaProfileError(""); setAnalysisBatch(null); setTerrainOverlays([]); setTerrainVisibility({ elevation_m: false }); setTerrainContoursVisible(false); setVegetationOverlay(null); setWaterOverlay(null); setVegetationLegend(null); setWaterLegend(null); setLayers(null); setClimateSelection(null); setPlaying(false); setMapDisplayMode("timeline"); setCompareOverlays(null); setCompareLegends(null); setCompareError(""); dispatch({ t: "selectTool", tool: "none" });
  };
  const zoomAoi = useCallback(() => {
    if (!info || !map.current) return;
    map.current.invalidateSize({ pan: false });
    map.current.fitBounds([[info.bbox[1], info.bbox[0]], [info.bbox[3], info.bbox[2]]], { padding: [40, 40] });
  }, [info]);
  const onFile = async (f?: File) => { if (!f) return; try { accept(null, await upload("/api/aoi/upload", f)); } catch (e) { setAoiErr((e as ApiError).message); } };
  const useView = () => { const b = map.current!.getBounds(); accept(boxPolygon([b.getWest(), b.getSouth(), b.getEast(), b.getNorth()])); };

  // ---- analysis lifecycle
  const run = async () => {
    const selected = [...selectedAnalyses];
    const clickedAt = new Date().toISOString();
    const clickedPerf = performance.now();
    runTiming.current = null;
    const groundwaterId = ++groundwaterRequestId.current;
    setGroundwaterRefresh(null);
    setGroundwaterMapData(null);
    setSubmitting(true);
    setRunAnalyses(selected);
    setAnalysisChoicesOpen(false);
    setShowPeriodControls(false);
    setCoverageVisible(false);
    setRunErr(""); setVegetationAnalysis(null); setWaterAnalysis(null); setTerrainAnalysis(null); setAreaProfileAnalysis(null); setAreaProfileYear(null); setAreaProfileClass(null); setAreaProfileOverlay(null); setAreaProfileError(""); setAnalysisBatch(null); setTerrainOverlays([]); setTerrainVisibility({ elevation_m: false }); setTerrainContoursVisible(false); setTerrainError(""); setContourLabelError(""); setAnalysisProduct("vegetation"); setVegetationOverlay(null); setWaterOverlay(null); setVegetationLegend(null); setWaterLegend(null); setLayers(null); setKind("class"); setSel(""); setPlaying(false); setMapDisplayMode("timeline"); setCompareOverlays(null); setCompareLegends(null); setCompareError(""); setVegetationVisible(true); setWaterVisible(true); setAreaProfileVisible(false);
    setClimateSelection({ geometry: geom, startYear: y0, endYear: y1 });
    const body = { geometry: geom, start_year: y0, end_year: y1 };
    try {
      const { id, run_id: runId } = await post<{ id: string; run_id: string }>("/api/analysis-batches", {
        ...body,
        selected_analyses: selected,
        client_started_at: clickedAt,
        aoi_area_km2: info?.area_km2,
      });
      if (groundwaterId !== groundwaterRequestId.current) {
        await post(`/api/analysis-batches/${id}/cancel`, {});
        return;
      }
      const responseReceivedAt = new Date().toISOString();
      runTiming.current = {
        runId,
        clickedAt,
        clickedPerf,
        responseReceivedAt,
        responsePerf: performance.now(),
        reported: false,
      };
      void post(`/api/run-logs/${encodeURIComponent(runId)}/response-received`, {
        received_at: responseReceivedAt,
      }).catch(error => {
        setRunErr(`Could not record run response timing: ${error instanceof Error ? error.message : "request failed"}`);
      });
      setAnalysisBatch({ id, run_id: runId, status: "queued", step: 0, sequence_version: 3, terrain_id: null, runoff_id: null,
        vegetation_id: null, water_id: null, area_profile_id: null, errors: [], last_error: null });
      if (selected.includes("groundwater") && groundwaterId === groundwaterRequestId.current) {
        setGroundwaterRefresh({ status: "loading" });
        void post<GroundwaterRefreshResponse>("/api/groundwater/refresh", {
          ...body, run_id: runId, ...(!selected.includes("terrain") ? { prepare_aoi_dem: true } : {}),
        }).then(response => {
          if (groundwaterId === groundwaterRequestId.current) setGroundwaterRefresh({ status: "success", response });
        }).catch(error => {
          if (groundwaterId === groundwaterRequestId.current) setGroundwaterRefresh({ status: "error", error: error instanceof Error ? error.message : "request failed" });
        });
      }
    } catch (reason) {
      setRunErr(`Could not start analyses: ${reason instanceof Error ? reason.message : "request failed"}`);
    } finally {
      if (groundwaterId === groundwaterRequestId.current) setSubmitting(false);
    }
  };
  useEffect(() => {
    if (!analysisBatch || !["queued", "running"].includes(analysisBatch.status)) return;
    let cancelled = false;
    const timer = setInterval(() => {
      void get<AnalysisBatch>(`/api/analysis-batches/${analysisBatch.id}`).then(value => {
        if (!cancelled) {
          setAnalysisBatch(value);
          setRunErr(current => current.startsWith("Could not update analysis progress:") ? "" : current);
        }
      }).catch(reason => {
        if (!cancelled) setRunErr(`Could not update analysis progress: ${reason instanceof Error ? reason.message : "request failed"}`);
      });
    }, 1000);
    return () => { cancelled = true; clearInterval(timer); };
  }, [analysisBatch?.id, analysisBatch?.status]);
  useEffect(() => {
    const runId = analysisBatch?.run_id;
    if (!runId || groundwaterRefresh?.status !== "loading") return;
    let cancelled = false;
    const timer = setInterval(() => {
      void get<GroundwaterProgress | null>(`/api/groundwater/refresh/${encodeURIComponent(runId)}/progress`)
        .then(progress => {
          if (!cancelled && progress) {
            setGroundwaterRefresh(current => current?.status === "loading" ? { ...current, progress } : current);
            setRunErr(current => current.startsWith("Could not update groundwater progress:") ? "" : current);
          }
        }).catch(reason => {
          if (!cancelled) setRunErr(`Could not update groundwater progress: ${reason instanceof Error ? reason.message : "request failed"}`);
        });
    }, 1000);
    return () => { cancelled = true; clearInterval(timer); };
  }, [analysisBatch?.run_id, groundwaterRefresh?.status]);
  useEffect(() => {
    if (!analysisBatch) return;
    let cancelled = false;
    const timers: ReturnType<typeof setTimeout>[] = [];
    const pending = [
      { id: analysisBatch.terrain_id, current: terrainAnalysis?.id, path: "/api/terrain/analyses", update: setTerrainAnalysis },
      { id: analysisBatch.vegetation_id, current: vegetationAnalysis?.id, path: "/api/analyses", update: setVegetationAnalysis },
      { id: analysisBatch.water_id, current: waterAnalysis?.id, path: "/api/analyses", update: setWaterAnalysis },
      { id: analysisBatch.area_profile_id, current: areaProfileAnalysis?.id, path: "/api/area-profiles", update: setAreaProfileAnalysis },
    ].filter(item => item.id && item.id !== item.current);
    pending.forEach(item => {
      const load = () => {
        void get(`${item.path}/${item.id}`).then(value => {
          if (!cancelled) item.update(value);
        }).catch(reason => {
          if (!cancelled) {
            setRunErr(reason instanceof Error ? reason.message : "Could not load analysis status.");
            timers.push(setTimeout(load, 2000));
          }
        });
      };
      load();
    });
    return () => { cancelled = true; timers.forEach(clearTimeout); };
  }, [analysisBatch?.terrain_id, analysisBatch?.vegetation_id, analysisBatch?.water_id, analysisBatch?.area_profile_id,
    terrainAnalysis?.id, vegetationAnalysis?.id, waterAnalysis?.id, areaProfileAnalysis?.id]);
  useEffect(() => {
    if (!areaProfileAnalysis?.id || !["queued", "running"].includes(areaProfileAnalysis.status)) return;
    let disposed = false;
    const refresh = () => {
      void get(`/api/area-profiles/${areaProfileAnalysis.id}`).then(value => {
        if (!disposed) setAreaProfileAnalysis(value);
      }).catch(reason => {
        if (!disposed) setAreaProfileError(reason instanceof Error ? reason.message : "Could not update Site Profile progress.");
      });
    };
    refresh();
    const timer = window.setInterval(refresh, 1000);
    return () => { disposed = true; window.clearInterval(timer); };
  }, [areaProfileAnalysis?.id, areaProfileAnalysis?.status]);
  useEffect(() => {
    const available = areaProfileAnalysis?.result?.years as number[] | undefined;
    if (!available?.length) return;
    const periodYear = Number(sel.slice(0, 4));
    setAreaProfileYear(Number.isFinite(periodYear) && sel ? periodYear : available[available.length - 1]);
  }, [areaProfileAnalysis?.result, sel]);
  useEffect(() => {
    setProfileVectorVisibility({ soil: false, aquifer: false });
    setProfileVectors({});
    setProfileVectorErrors({});
  }, [areaProfileAnalysis?.id]);
  useEffect(() => {
    const id = areaProfileAnalysis?.id;
    if (!id || areaProfileAnalysis?.status !== "completed") return;
    let cancelled = false;
    for (const dataset of ["soil", "aquifer"] as const) {
      if (!profileVectorVisibility[dataset] || profileVectors[dataset]?.id === id) continue;
      void get<ProfileVector>(`/api/area-profiles/${id}/vector-profile/${dataset}?view=${dataset === "aquifer" ? "major" : "principal"}`).then(data => {
        if (!cancelled) {
          setProfileVectors(current => ({ ...current, [dataset]: { id, data } }));
          setProfileVectorErrors(current => ({ ...current, [dataset]: "" }));
        }
      }).catch(error => {
        if (!cancelled) setProfileVectorErrors(current => ({ ...current, [dataset]: error instanceof Error ? error.message : `Could not load ${dataset} map.` }));
      });
    }
    return () => { cancelled = true; };
  }, [areaProfileAnalysis?.id, areaProfileAnalysis?.status, profileVectorVisibility, profileVectors]);
  const visibleProfileVectors = (["soil", "aquifer"] as const).flatMap(dataset => {
    const vector = profileVectors[dataset];
    if (!profileVectorVisibility[dataset] || !vector || vector.id !== areaProfileAnalysis?.id) return [];
    const data = dataset === "aquifer" ? {
      ...vector.data,
      features: vector.data.features.map(feature => {
        const principal = areaProfileAnalysis.result?.aquifer_profile?.principal_aquifers?.find(
          (item: any) => item.name === feature.properties.principal_name);
        const major = principal?.major_aquifers?.find((item: any) => item.name === (feature.properties.major_name ?? "Subtype not specified"));
        return { ...feature, properties: { ...feature.properties, color: major?.shade ?? feature.properties.color } };
      }),
    } : vector.data;
    return [{ id: `${dataset}-${vector.id}`, dataset, data, opacity }];
  });
  useEffect(() => {
    const id = areaProfileAnalysis?.id;
    if (!id || areaProfileAnalysis?.status !== "completed" || areaProfileYear == null || !areaProfileVisible ||
        mapDisplayMode !== "timeline" || !areaProfileAnalysis.result?.years.includes(areaProfileYear)) {
      setAreaProfileOverlay(null);
      setAreaProfileLegend(null);
      return;
    }
    let disposed = false;
    setAreaProfileOverlay(null);
    void areaProfilePreview(id, areaProfileYear, areaProfileClass).then(value => {
      if (disposed) { URL.revokeObjectURL(value.url); return; }
      setAreaProfileOverlay({ url: value.url, bounds: value.bounds, opacity });
      setAreaProfileLegend(value.legend);
      setAreaProfileError("");
    }).catch(reason => {
      if (disposed) return;
      setAreaProfileOverlay(null);
      setAreaProfileError(reason instanceof Error ? reason.message : "Could not load the Site Profile map.");
    });
    return () => { disposed = true; };
  }, [areaProfileAnalysis?.id, areaProfileAnalysis?.status, areaProfileYear, areaProfileClass, areaProfileVisible, opacity, mapDisplayMode]);
  useEffect(() => () => {
    if (areaProfileOverlay?.url) URL.revokeObjectURL(areaProfileOverlay.url);
  }, [areaProfileOverlay?.url]);
  useEffect(() => { setGroundwaterMapData(null); setGroundwaterStationsVisible(false); }, [geom]);
  useEffect(() => () => { areaProfileIdentifyRequest.current++; },
    [areaProfileAnalysis?.id, areaProfileYear, mapDisplayMode, compareLeftPeriod, compareRightPeriod]);
  const identifyAreaProfilePoint = useCallback(async (point: { lat: number; lng: number }) => {
    const request = ++areaProfileIdentifyRequest.current;
    if (!areaProfileAnalysis?.id || areaProfileYear == null) return;
    const comparisonYear = mapDisplayMode === "compare" && map.current
      ? Number((map.current.latLngToContainerPoint([point.lat, point.lng]).x < map.current.getSize().x * comparePosition / 100
        ? compareLeftPeriod : compareRightPeriod).slice(0, 4))
      : areaProfileYear;
    if (!areaProfileAnalysis.result?.years.includes(comparisonYear)) return;
    const params = new URLSearchParams({
      year: String(comparisonYear), lon: String(point.lng), lat: String(point.lat),
    });
    try {
      const value = await get<{ code: number | null }>(
        `/api/area-profiles/${areaProfileAnalysis.id}/class-at-point?${params}`
      );
      if (request !== areaProfileIdentifyRequest.current) return;
      setAreaProfileClass(value.code);
      setAreaProfileError("");
    } catch (reason) {
      if (request !== areaProfileIdentifyRequest.current) return;
      if (reason instanceof ApiError && reason.code === "outside_aoi") {
        setAreaProfileClass(null);
        setAreaProfileError("");
      } else {
        setAreaProfileError(reason instanceof Error ? reason.message : "Could not identify the land-cover class.");
      }
    }
  }, [areaProfileAnalysis?.id, areaProfileAnalysis?.result, areaProfileYear, mapDisplayMode, comparePosition, compareLeftPeriod, compareRightPeriod]);
  useEffect(() => {
    const pending = [
      { analysis: vegetationAnalysis, update: setVegetationAnalysis },
      { analysis: waterAnalysis, update: setWaterAnalysis },
      { analysis: terrainAnalysis, update: setTerrainAnalysis, terrain: true },
    ].filter(({ analysis }) => analysis && (!DONE.includes(analysis.status) || ["queued", "running"].includes(analysis.export?.status)));
    if (!pending.length) return;
    const h = setInterval(() => {
      pending.forEach(({ analysis, update, terrain }) => {
        const path = terrain ? `/api/terrain/analyses/${analysis.id}` : `/api/analyses/${analysis.id}`;
        void get(path).then(update).catch(reason => setRunErr(reason instanceof Error ? reason.message : "Could not update analysis status."));
      });
    }, 1000);
    return () => clearInterval(h);
  }, [vegetationAnalysis?.id, vegetationAnalysis?.status, vegetationAnalysis?.export?.status,
    waterAnalysis?.id, waterAnalysis?.status, waterAnalysis?.export?.status,
    terrainAnalysis?.id, terrainAnalysis?.status, terrainAnalysis?.export?.status]);
  useEffect(() => {
    if (a?.status === "completed") return;
    if (analysisProduct === "vegetation" && waterAnalysis?.status === "completed") setAnalysisProduct("water");
    else if (analysisProduct === "water" && vegetationAnalysis?.status === "completed") setAnalysisProduct("vegetation");
  }, [a?.status, analysisProduct, vegetationAnalysis?.status, waterAnalysis?.status]);
  useEffect(() => {
    if (a?.status !== "completed") return; get(`/api/analyses/${a.id}/layers`).then(l => {
      // Switching product tabs keeps the current map state once layers are loaded.
      if (layersLoaded.current) { setLayers(l); return; }
      layersLoaded.current = true;
      setLayers(l); setSel(current => current || l.months[l.months.length - 1] || "");
      const [left, right] = defaultComparisonPeriods("class", l.months);
      setCompareLeftPeriod(left); setCompareRightPeriod(right); setMapDisplayMode("timeline");
    }).catch(() => {});
  }, [a?.id, a?.status]);
  useEffect(() => { if (!vegetationAnalysis && !waterAnalysis) layersLoaded.current = false; }, [vegetationAnalysis, waterAnalysis]);
  const profileYears: number[] = areaProfileAnalysis?.result?.years ?? [];
  const defaultProfileYear = profileYears.includes(2025) ? 2025 : profileYears.length ? Math.max(...profileYears) : null;
  const lulcDefaultApplied = useRef(false);
  useEffect(() => {
    if (!areaProfileAnalysis) { lulcDefaultApplied.current = false; return; }
    if (lulcDefaultApplied.current || areaProfileAnalysis.status !== "completed" || defaultProfileYear == null) return;
    lulcDefaultApplied.current = true;
    setPlaying(false); setKind("annual"); setSel(String(defaultProfileYear));
    setVegetationVisible(false); setWaterVisible(false); setAreaProfileVisible(true);
  }, [areaProfileAnalysis?.id, areaProfileAnalysis?.status, defaultProfileYear]); // eslint-disable-line
  const mapLayers = layers ?? (areaProfileVisible && profileYears.length ? { years: [], months: [], seasons: [] } : null);
  const options: string[] = useMemo(
    () => !mapLayers ? [] : kind === "annual"
      ? [...new Set<number>([...mapLayers.years, ...(areaProfileVisible ? profileYears : [])])].sort((a, b) => a - b).map(String)
      : kind === "season" ? mapLayers.seasons : mapLayers.months,
    [layers, kind, areaProfileVisible, areaProfileAnalysis?.result?.years],
  );
  useEffect(() => { if (mapLayers && !options.includes(sel)) setSel(options[options.length - 1] ?? ""); }, [layers, options, sel]);
  useEffect(() => {
    if (!layers) return;
    const profileRight = kind === "annual" && areaProfileVisible && defaultProfileYear != null
      ? String(defaultProfileYear) : null;
    const [left, right] = profileRight && options.includes(profileRight)
      ? [comparisonLeftCandidates(kind, options, profileRight)[0] ?? profileRight, profileRight]
      : defaultComparisonPeriods(kind, options);
    setCompareLeftPeriod(left); setCompareRightPeriod(right);
  }, [kind, layers]); // eslint-disable-line
  useEffect(() => {
    if (mapDisplayMode !== "compare" || !a || a.status !== "completed" || !options.length ||
        (areaProfileVisible && kind === "annual")) return;
    let cancelled = false;
    const resolveDefaults = async () => {
      const isAvailable = async (period: string) => {
        try {
          const image = await preview(a.id, mapLayer(a.product, kind, period));
          URL.revokeObjectURL(image.url);
          return true;
        } catch (error) {
          if (error instanceof ApiError && error.code === "layer_not_found") return false;
          throw error;
        }
      };
      const right = await findAvailablePeriod([...options].reverse(), isAvailable);
      if (!right || cancelled) return;
      const left = await findAvailablePeriod(comparisonLeftCandidates(kind, options, right), isAvailable);
      if (cancelled) return;
      setCompareRightPeriod(right);
      setCompareLeftPeriod(left || right);
    };
    void resolveDefaults().catch(error => {
      if (!cancelled) setCompareError(error instanceof Error ? error.message : "Could not check comparison periods.");
    });
    return () => { cancelled = true; };
  }, [mapDisplayMode, a?.id, a?.status, kind, layers, areaProfileVisible]); // eslint-disable-line
  useEffect(() => {
    if (!playing) return;
    const frame = window.setTimeout(() => {
      const index = options.indexOf(sel);
      if (index < 0 || index >= options.length - 1) setPlaying(false);
      else setSel(options[index + 1]);
    }, 1000);
    return () => window.clearTimeout(frame);
  }, [playing, options, sel]);
  useEffect(() => {
    if (mapDisplayMode !== "timeline" || !sel || !options.includes(sel) ||
        ![vegetationAnalysis, waterAnalysis].some(analysis => analysis?.status === "completed")) return;
    let dead = false;
    setOvErr("");
    const products = [
      { product: "vegetation", analysis: vegetationAnalysis },
      { product: "water", analysis: waterAnalysis },
    ] as const;
    const errors: string[] = [];
    void Promise.all(products.map(async ({ product, analysis }) => {
      let image: Awaited<ReturnType<typeof preview>> | null = null;
      try {
        if (analysis?.status === "completed") image = await preview(analysis.id, mapLayer(product, kind, sel));
      } catch (error) {
        if (!(error instanceof ApiError && error.code === "layer_not_found")) {
          errors.push(`${product === "water" ? "Surface Water" : "Vegetation"}: ${error instanceof Error ? error.message : "Could not load the map layer."}`);
        }
      }
      if (dead) {
        if (image) URL.revokeObjectURL(image.url);
        return;
      }
      setOvErr(errors.join(" "));
      if (product === "vegetation") {
        setVegetationOverlay(image ? { ...image, opacity } : null);
        setVegetationLegend(image?.legend ?? null);
      } else {
        setWaterOverlay(image ? { ...image, opacity } : null);
        setWaterLegend(image?.legend ?? null);
      }
    }));
    return () => { dead = true; };
  }, [vegetationAnalysis?.id, vegetationAnalysis?.status, waterAnalysis?.id, waterAnalysis?.status,
    kind, sel, layers, mapDisplayMode, options]);
  useEffect(() => {
    if (terrainAnalysis?.status !== "completed" || !terrainAnalysis.result) {
      setTerrainOverlays([]);
      setTerrainOverlayAnalysisId(null);
      return;
    }
    let dead = false;
    const urls: string[] = [];
    setTerrainOverlays([]);
    setTerrainOverlayAnalysisId(null);
    setTerrainError("");
    const loadTerrainLayers = async () => {
      try {
        const catalog = await get<{ layers: Array<{ id: string; label: string }>; contours: boolean }>(
          `/api/terrain/analyses/${terrainAnalysis.id}/layers`,
        );
        const previews = await Promise.allSettled(catalog.layers.filter(layer =>
          layer.id !== "contributing_area_km2" && layer.id !== "twi").map(async layer => ({
          layer,
          image: await terrainPreview(terrainAnalysis.id, layer.id),
        })));
        const loaded = previews.flatMap(item => {
          if (item.status === "rejected") return [];
          urls.push(item.value.image.url);
          return [{ ...item.value, visible: true }];
        });
        if (dead) {
          urls.forEach(url => URL.revokeObjectURL(url));
          return;
        }
        setTerrainOverlays(loaded.map(({ layer, image, visible }) => ({
          id: layer.id, label: layer.label, overlay: { ...image, opacity }, legend: image.legend, visible,
        })));
        setTerrainOverlayAnalysisId(terrainAnalysis.id);
        if (previews.some(item => item.status === "rejected")) setTerrainError("Some terrain map layers could not be loaded.");
      } catch (error) {
        if (!dead) setTerrainError(error instanceof Error ? error.message : "Could not load terrain map layers.");
      }
    };
    void loadTerrainLayers();
    return () => {
      dead = true;
      urls.forEach(url => URL.revokeObjectURL(url));
    };
  }, [terrainAnalysis?.id, terrainAnalysis?.status, terrainAnalysis?.result?.summary?.twi_thresholds?.multiplier, terrainRefresh]);
  useEffect(() => {
    setRunoff(null);
    setSelectedRunoff(null);
    setCatchmentRequest(null);
    setCatchment(null);
    setCatchmentError("");
    setRunoffVisible(false);
    setFlowSymbolsVisible(false);
    setRunoffError("");
    setRunoffStatus("idle");
    setRunoffRequest(terrainAnalysis?.status === "completed" && terrainAnalysis.result && !analysisBatch
      ? { analysisId: terrainAnalysis.id, revision: 0 } : null);
  }, [terrainAnalysis?.id, terrainAnalysis?.status, analysisBatch?.id]);
  useEffect(() => {
    if (analysisBatch?.runoff_id && analysisBatch.terrain_id === terrainAnalysis?.id && terrainAnalysis?.status === "completed") {
      setRunoffRequest({ analysisId: terrainAnalysis.id, revision: 0, jobId: analysisBatch.runoff_id });
    }
  }, [analysisBatch?.runoff_id, analysisBatch?.terrain_id, terrainAnalysis?.id, terrainAnalysis?.status]);
  useEffect(() => {
    if (!runoffRequest || runoffRequest.analysisId !== terrainAnalysis?.id || terrainAnalysis?.status !== "completed") return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    setRunoff(null);
    setSelectedRunoff(null);
    setCatchmentRequest(null);
    setCatchment(null);
    setCatchmentError("");
    setRunoffError("");
    setRunoffStatus("starting");
    const run = async () => {
      try {
        let job_id = runoffRequest.jobId ?? (await post<{ job_id: string }>(
          `/api/terrain/analyses/${runoffRequest.analysisId}/runoff`, {},
        )).job_id;
        const poll = async () => {
          try {
            const response = await get<{ status: string; error: string | null; result?: RunoffNetwork }>(
              `/api/terrain/analyses/${runoffRequest.analysisId}/runoff/${job_id}`,
            );
            if (cancelled) return;
            if (response.status === "completed" && response.result) {
              if (!("longest_corridor" in response.result) || response.result.threshold_method !== "context_p90_v1" ||
                  response.result.network_method !== "longest_branch_aoi_v1" ||
                  !Array.isArray(response.result.confluences) ||
                  response.result.contributing_area_distribution?.binning !== "log_v1" ||
                  response.result.corridor_length_distribution?.binning !== "log_length_v1" ||
                  response.result.corridor_length_distribution?.length_basis !== "aoi_length_km" ||
                  response.result.corridor_length_distribution?.min_catchment_area_km2 === undefined ||
                  response.result.corridor_length_distribution?.max_catchment_area_km2 === undefined ||
                  "corridor_path_distribution" in response.result || "median_path_network" in response.result ||
                  "p90_path_network" in response.result) {
                const updated = await post<{ job_id: string }>(`/api/terrain/analyses/${runoffRequest.analysisId}/runoff`, {});
                if (cancelled) return;
                if (updated.job_id === job_id) throw new Error("The current runoff result is unavailable; restart the backend and worker, then retry.");
                job_id = updated.job_id;
                await poll();
                return;
              }
              setRunoff(response.result);
              setRunoffJob(job_id);
              setRunoffStatus("ready");
            } else if (response.status === "failed" || response.status === "cancelled") {
              setRunoffError(response.error || "Runoff extraction failed.");
              setRunoffStatus("error");
            } else if (response.status === "queued" || response.status === "running") {
              setRunoffStatus(response.status === "queued" ? "queued" : "loading");
              timer = setTimeout(() => { void poll(); }, 1200);
            } else {
              throw new Error("Runoff extraction returned an invalid status.");
            }
          } catch (reason) {
            if (!cancelled) {
              setRunoffError(reason instanceof Error ? reason.message : "Could not load runoff corridors.");
              setRunoffStatus("error");
            }
          }
        };
        if (!cancelled) await poll();
      } catch (reason) {
        if (!cancelled) {
          setRunoffError(reason instanceof Error ? reason.message : "Could not start runoff extraction.");
          setRunoffStatus("error");
        }
      }
    };
    void run();
    return () => { cancelled = true; if (timer) clearTimeout(timer); };
  }, [runoffRequest, terrainAnalysis?.id, terrainAnalysis?.status]);
  useEffect(() => {
    if (!catchmentRequest) {
      setCatchmentLoading(false);
      return;
    }
    let cancelled = false;
    setCatchment(null);
    setCatchmentError("");
    setCatchmentLoading(true);
    const { analysisId, jobId, featureId } = catchmentRequest;
    void post<CatchmentFeature>(`/api/terrain/analyses/${analysisId}/runoff/${jobId}/catchment`, { feature_id: featureId })
      .then(result => {
        if (!Number.isFinite(result.properties?.aoi_area_km2))
          throw new Error("Catchment area within the AOI is unavailable. Restart the backend and retry.");
        if (!Number.isFinite(result.properties?.area_km2) ||
            !Number.isInteger(result.properties?.upstream_corridors) ||
            typeof result.properties?.raster_edge_clipped !== "boolean" ||
            result.properties?.full_corridor?.type !== "LineString")
          throw new Error("Catchment details are unavailable. Restart the backend and retry.");
        if (!cancelled) setCatchment(result);
      })
      .catch(reason => { if (!cancelled) setCatchmentError(reason instanceof Error ? reason.message : "Could not delineate catchment."); })
      .finally(() => { if (!cancelled) setCatchmentLoading(false); });
    return () => { cancelled = true; };
  }, [catchmentRequest]);
  useEffect(() => {
    const completed = ([["vegetation", vegetationAnalysis], ["water", waterAnalysis]] as const)
      .filter(([, analysis]) => analysis?.status === "completed");
    if (mapDisplayMode !== "compare" || !completed.length || !options.includes(compareLeftPeriod) || !options.includes(compareRightPeriod)) {
      setCompareOverlays(null); setCompareLegends(null); setCompareError("");
      return;
    }
    let cancelled = false;
    const urls: string[] = [];
    setCompareOverlays(null); setCompareLegends(null); setCompareError("");
    const requests: Promise<{ product: string; left: PromiseSettledResult<Awaited<ReturnType<typeof preview>> | null>; right: PromiseSettledResult<Awaited<ReturnType<typeof preview>> | null> }>[] = completed.map(async ([product, analysis]) => {
      const [left, right] = await Promise.allSettled([
        preview(analysis!.id, mapLayer(product, kind, compareLeftPeriod)),
        preview(analysis!.id, mapLayer(product, kind, compareRightPeriod)),
      ]);
      return { product, left, right };
    });
    if (areaProfileVisible && areaProfileAnalysis?.status === "completed") {
      const loadProfile = (period: string) => {
        const year = Number(period.slice(0, 4));
        if (!areaProfileAnalysis.result?.years.includes(year)) return Promise.resolve(null);
        return areaProfilePreview(areaProfileAnalysis.id, year, areaProfileClass);
      };
      requests.push(Promise.allSettled([loadProfile(compareLeftPeriod), loadProfile(compareRightPeriod)])
        .then(([left, right]) => ({ product: "area_profile", left, right })));
    }
    Promise.all(requests).then(results => {
      const value = (result: PromiseSettledResult<any>) => result.status === "fulfilled" ? result.value : null;
      const loaded = results.map(({ product, left, right }) => ({ product, left: value(left), right: value(right), failure: [left, right].find((r): r is PromiseRejectedResult => r.status === "rejected") }));
      if (cancelled) { loaded.forEach(item => { if (item.left) URL.revokeObjectURL(item.left.url); if (item.right) URL.revokeObjectURL(item.right.url); }); return; }
      loaded.forEach(item => { if (item.left) urls.push(item.left.url); if (item.right) urls.push(item.right.url); });
      if (!loaded.some(item => item.left || item.right)) {
        setCompareError(loaded.find(item => item.failure)?.failure?.reason?.message ?? "Neither selected period has a map available for this AOI.");
        return;
      }
      const overlays: Record<string, { left: Overlay | null; right: Overlay | null }> = {};
      const legends: Record<string, { left: any | null; right: any | null }> = {};
      loaded.forEach(item => {
        overlays[item.product] = { left: item.left ? { ...item.left, opacity } : null, right: item.right ? { ...item.right, opacity } : null };
        legends[item.product] = { left: item.left?.legend ?? null, right: item.right?.legend ?? null };
      });
      setCompareOverlays(overlays); setCompareLegends(legends);
      const missing = loaded.filter(item => !item.left || !item.right).map(item => `${item.product === "water" ? "Surface Water" : item.product === "area_profile" ? "Land cover" : "Vegetation"} (${item.left ? "right" : "left"} period)`);
      if (missing.length) setCompareError(`No valid map for ${missing.join(", ")} in this AOI. Choose another period to compare.`);
    });
    return () => { cancelled = true; urls.forEach(url => URL.revokeObjectURL(url)); };
  }, [mapDisplayMode, vegetationAnalysis?.id, vegetationAnalysis?.status, waterAnalysis?.id, waterAnalysis?.status, areaProfileAnalysis?.id, areaProfileAnalysis?.status, areaProfileVisible, areaProfileClass, kind, compareLeftPeriod, compareRightPeriod, options]);
  const step = (d: number) => { const i = options.indexOf(sel) + d; if (i >= 0 && i < options.length) setSel(options[i]); };
  const togglePlayback = () => {
    if (playing) { setPlaying(false); return; }
    if (options.length < 2) return;
    if (options.indexOf(sel) >= options.length - 1) setSel(options[0]);
    setPlaying(true);
  };
  const selectSearchResult = (location: SearchLocation) => {
    setSearchLocation(location);
    setMarkerVisible(true);
    setSearchPanelOpen(false);
    setSearchStatus(location.inside_region
      ? "Location is inside the available data boundary."
      : "Outside available data boundary. Analysis is only available inside the red boundary.");
    if (markerTimer.current != null) window.clearTimeout(markerTimer.current);
    markerTimer.current = window.setTimeout(() => setMarkerVisible(false), 10000);
  };
  const submitLocationSearch = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const query = searchQuery.trim();
    const requestId = ++searchRequest.current;
    setSearchBusy(false); setSearchError(""); setSearchStatus(""); setSearchResults([]);
    setSearchPanelOpen(true);
    if (query.length < 2) { setSearchError("Enter at least 2 characters to search."); return; }
    const coordinates = parseCoordinateSearch(query);
    if (coordinates) {
      if ("error" in coordinates) { setSearchError(coordinates.error); return; }
      const { lat, lon } = coordinates;
      const [west, south, east, north] = cfg.region_bounds as Box;
      const inside_region = lon >= west && lon <= east && lat >= south && lat <= north;
      selectSearchResult({ lat, lon, name: query, inside_region, exactCoordinate: true });
      if (!inside_region) setSearchPanelOpen(true);
      return;
    }
    setSearchBusy(true);
    try {
      const response = await searchPlaces<{ results: SearchLocation[] }>(query);
      if (requestId !== searchRequest.current) return;
      setSearchResults(response.results);
      if (!response.results.length) setSearchError("No matching locations found. Try a more specific search.");
    } catch (error) {
      if (requestId === searchRequest.current) setSearchError((error as ApiError).message);
    } finally {
      if (requestId === searchRequest.current) setSearchBusy(false);
    }
  };

  const resizePanel = (clientX: number) => {
    const bounds = main.current?.getBoundingClientRect();
    if (bounds && bounds.width > 0) setPanelWidth(Math.max(22, Math.min(65, (bounds.right - clientX) / bounds.width * 100)));
  };
  const finishResize = () => { resizing.current = false; document.body.style.cursor = ""; document.body.style.userSelect = ""; };

  const basemap = useMemo(() => cfg?.basemaps.find((b: any) => b.id === basemapId) ?? cfg?.basemaps[0], [cfg, basemapId]);
  const zoomFallback = useMemo(() => basemap?.zoom_fallback ? cfg?.basemaps.find((b: any) => b.id === basemap.zoom_fallback) ?? null : null, [cfg, basemap]);
  const areaProfileBusy = !!(areaProfileAnalysis && ["queued", "running"].includes(areaProfileAnalysis.status));
  const busy = submitting || areaProfileBusy || groundwaterRefresh?.status === "loading" || !!(analysisBatch && ["queued", "running"].includes(analysisBatch.status)) || [vegetationAnalysis, waterAnalysis, terrainAnalysis].some(analysis => analysis && !DONE.includes(analysis.status));
  const canRun = !!geom && y0 !== "" && y1 !== "" && y0 <= y1 && !busy && store?.ready && cfg?.selective_analysis === true && selectedAnalyses.length > 0;
  const hasCompletedAnalysis = [vegetationAnalysis, waterAnalysis, terrainAnalysis, areaProfileAnalysis].some(analysis => analysis?.status === "completed" && !!analysis.result);
  const reportReady = analysisBatch?.status === "completed" && !busy;
  const showAnalysisPanel = !!analysisBatch || hasCompletedAnalysis;
  useEffect(() => {
    if (hasCompletedAnalysis) zoomAoi();
  }, [hasCompletedAnalysis, zoomAoi]);
  useEffect(() => {
    const timing = runTiming.current;
    if (!timing || timing.reported || timing.runId !== analysisBatch?.run_id ||
        analysisBatch.status !== "completed" || !showAnalysisPanel) return;
    let firstFrame = 0;
    let secondFrame = 0;
    const reportDisplayed = () => {
      if (document.visibilityState !== "visible") return;
      const results = document.querySelector(".results");
      const bounds = results?.getBoundingClientRect();
      if (!results || !bounds || bounds.width <= 0 || bounds.height <= 0) return;
      const style = window.getComputedStyle(results);
      if (style.display === "none" || style.visibility === "hidden" || Number(style.opacity) === 0) return;
      timing.reported = true;
      const displayedAt = new Date().toISOString();
      const displayedPerf = performance.now();
      void post(`/api/run-logs/${encodeURIComponent(timing.runId)}/displayed`, {
        displayed_at: displayedAt,
        response_received_at: timing.responseReceivedAt,
        click_to_display_seconds: Math.max(0, displayedPerf - timing.clickedPerf) / 1000,
        frontend_render_seconds: Math.max(0, displayedPerf - timing.responsePerf) / 1000,
      }).catch(error => {
        setRunErr(`Could not record run display timing: ${error instanceof Error ? error.message : "request failed"}`);
      });
    };
    const schedule = () => {
      cancelAnimationFrame(firstFrame);
      cancelAnimationFrame(secondFrame);
      firstFrame = requestAnimationFrame(() => {
        secondFrame = requestAnimationFrame(reportDisplayed);
      });
    };
    document.addEventListener("visibilitychange", schedule);
    schedule();
    return () => {
      document.removeEventListener("visibilitychange", schedule);
      cancelAnimationFrame(firstFrame);
      cancelAnimationFrame(secondFrame);
    };
  }, [analysisBatch?.id, analysisBatch?.run_id, analysisBatch?.status, showAnalysisPanel,
    vegetationAnalysis?.result, waterAnalysis?.result, terrainAnalysis?.result]);
  if (fatal) return <div style={{ padding: 32 }}><h2>Backend not reachable</h2><p className="err">{fatal}</p><p>Start it with <code>scripts\start-backend.ps1</code>, then reload.</p></div>;
  if (!cfg || !basemap) return <div style={{ padding: 32 }} className="muted">Loading…</div>;

  const productLabel = (product: string) => product === "water" ? "Surface Water" : product === "terrain" ? "Terrain" : "Vegetation";
  const legacyBatch = analysisBatch?.sequence_version === 1;
  const steps = legacyBatch ? ["Terrain", "Runoff", "Vegetation", "Surface Water", "Site Profile"] : ["Site Profile", "Terrain", "Runoff", "Vegetation", "Surface Water"];
  const displayStep = analysisBatch?.step ?? 0;
  const statusAnalysis = legacyBatch
    ? analysisBatch?.step === 0 ? terrainAnalysis : analysisBatch?.step === 2 ? vegetationAnalysis : analysisBatch?.step === 3 ? waterAnalysis : analysisBatch?.step === 4 ? areaProfileAnalysis : null
    : analysisBatch?.step === 0 ? areaProfileAnalysis : analysisBatch?.step === 1 ? terrainAnalysis : analysisBatch?.step === 3 ? vegetationAnalysis : analysisBatch?.step === 4 ? waterAnalysis : null;
  const pr = statusAnalysis?.progress;
  const progressVisible = busy;
  const groupedProgress = analysisBatch ? fiveStageProgress(analysisBatch, statusAnalysis, groundwaterRefresh, runAnalyses) : null;
  const pct = groupedProgress?.percent ?? 0;
  const groupedSteps: { id: AnalysisSelection; label: string; last: number }[] = legacyBatch
    ? [{ id: "terrain", label: "Terrain / Runoff", last: 1 }, { id: "vegetation", label: "Vegetation", last: 2 }, { id: "water", label: "Surface Water", last: 3 }, { id: "area_profile", label: "Site Profile", last: 4 }]
    : [{ id: "area_profile", label: "Site Profile", last: 0 }, { id: "terrain", label: "Terrain / Runoff", last: 2 }, { id: "vegetation", label: "Vegetation", last: 3 }, { id: "water", label: "Surface Water", last: 4 }];
  const batchErrors = analysisBatch?.errors ?? [];
  const activeProcesses = [
    analysisBatch?.status === "running" ? steps[displayStep] ?? "Finishing" : null,
    groundwaterRefresh?.status === "loading" ? "Groundwater" : null,
  ].filter(Boolean);
  const currentGroup = groupedSteps.findIndex(step => displayStep <= step.last);
  const queuedSteps = currentGroup < 0 || !analysisBatch || !["queued", "running"].includes(analysisBatch.status)
    ? [] : groupedSteps.slice(currentGroup + (analysisBatch.status === "running" ? 1 : 0)).filter(step => runAnalyses.includes(step.id)).map(step => step.label);
  const progressErrors = [...batchErrors, runErr, analysisBatch?.status === "failed" || analysisBatch?.status === "cancelled" ? analysisBatch.last_error : null].filter(Boolean);
  const downloadStatus = store ? storeChip(store) : null;

  return (<div className="shell">
    <header className="top">
      <div className="brand">
        <img className="sattva-logo" src="/Sattva_logo.png" alt="Sattva logo" />
        <span className="brand-separator" aria-hidden="true" />
        <Logo size={35} />
        <span className="brand-copy">
          <span className="brand-name"><span className="brand-terra">Terra</span><span className="brand-pulse">Pulse</span></span>
          <span className="brand-tagline">A satellite lens on environmental change</span>
        </span>
      </div>
      <div className="map-search" ref={searchPanel}>
        <form className="map-search-form" onSubmit={submitLocationSearch} role="search">
          <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.8" cy="10.8" r="6.3" /><path d="m15.5 15.5 5 5" /></svg>
          <input value={searchQuery} onChange={e => { searchRequest.current++; setSearchBusy(false); setSearchQuery(e.target.value); setSearchPanelOpen(false); setSearchResults([]); setSearchStatus(""); setSearchError(""); }} placeholder="Search places, addresses or lat, lon" aria-label="Search places, addresses or latitude, longitude" />
          <button type="submit" aria-label="Search locations" disabled={searchBusy}>
            {searchBusy ? <span className="search-spinner" aria-hidden="true" /> : "Search"}
          </button>
        </form>
        {searchPanelOpen && (searchError || searchStatus || searchResults.length > 0) && <div className="search-popover">
          {searchError && <div className="search-message err" role="alert">{searchError}</div>}
          {searchStatus && <div className={`search-message${searchLocation?.inside_region ? " inside" : " outside"}`} role="status">{searchStatus}</div>}
          {!!searchResults.length && <div className="search-results" role="listbox" aria-label="Location search results">
            {searchResults.map((result, index) => <button key={`${result.lat}:${result.lon}:${index}`} type="button" role="option" aria-selected={searchLocation?.lat === result.lat && searchLocation?.lon === result.lon} onClick={() => selectSearchResult(result)}>
              <span>{result.name}</span><small>{result.inside_region ? "Inside available region" : "Outside available region"}</small>
            </button>)}
            <a href={DATASETS.openstreetmap.url} target="_blank" rel="noreferrer">Search by OpenStreetMap</a>
          </div>}
        </div>}
      </div>
      <div className="header-actions">
        <div className="help-control" ref={helpPanel}>
          <button className="help-toggle" type="button" aria-label="Help & Information" aria-expanded={helpOpen} title="Help & Information" onClick={() => setHelpOpen(value => !value)}>?</button>
          {helpOpen && <section className="help-popover" role="dialog" aria-label="Help & Information">
            <div className="help-popover-heading"><h2>Help & Information</h2><button className="help-close" type="button" aria-label="Close help" onClick={() => setHelpOpen(false)}>×</button></div>
            <p>Check for Data Coverage to ensure your area has sufficient data. Select or upload an area, choose a time period, then run analysis. Use the map to adjust the view; charts and map layers update when analysis completes.</p>
            <a className="header-guide" href="https://docs.google.com/document/d/11uJXVzyp1X3YHjr-_PfxawMTfVlGvsKWOMcjBvXRuKQ/preview?tab=t.0" target="_blank" rel="noreferrer">Guide Book</a>
          </section>}
        </div>
      </div>
    </header>
    <aside className="controls-panel" aria-label="Controls">
        <section className="step area-step"><h3><b>1</b> Select Area</h3>
          <div className="area-workflow">
          <div className="area-selection">
          <div className="area-draw-tools" role="group" aria-label="Choose area on map">
            <button className={draw.tool === "rectangle" ? "selected" : ""} aria-label="Rectangle" title="Draw a rectangular area" aria-pressed={draw.tool === "rectangle"} onClick={() => tool("rectangle")}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><rect x="4" y="5" width="16" height="14" rx="1" /></svg><span>Rectangle</span>
            </button>
            <button className={draw.tool === "polygon" ? "selected" : ""} aria-label="Polygon" title="Draw a polygon" aria-pressed={draw.tool === "polygon"} onClick={() => tool("polygon")}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><path d="m5 18 2-11 9-2 4 9-8 6-7-2Z" /></svg><span>Polygon</span>
            </button>
            <button aria-label="Use map view" title="Use the current map view as the area" onClick={useView}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><path d="m3 6 6-3 6 3 6-3v15l-6 3-6-3-6 3V6Z" /><path d="M9 3v15m6-12v15" /></svg><span>Canvas Extent</span>
            </button>
            <button aria-label="Upload area" title="Upload GeoJSON, KML, or zipped shapefile" onClick={() => fileInput.current?.click()}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M12 16V4m-4 4 4-4 4 4M5 14v5h14v-5" /></svg><span>Upload</span>
            </button>
          </div>
          <input ref={fileInput} className="file-input-hidden" type="file" accept=".geojson,.json,.kml,.zip" aria-label="Upload GeoJSON, KML or zipped shapefile" onChange={e => { onFile(e.target.files?.[0]); e.target.value = ""; }} />
          </div>
          <div className="area-actions" role="group" aria-label="Selected area actions">
            <button className="area-action-button" aria-label="Zoom to area" title="Zoom to area" disabled={!info} onClick={zoomAoi}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m15.5 15.5 5 5M8 10.5h5M10.5 8v5" /></svg>
              <span>Zoom to AOI</span>
            </button>
            <button className="area-action-button" aria-label="Reset view" title="Reset map view" onClick={() => map.current?.fitBounds([[cfg.region_bounds[1], cfg.region_bounds[0]], [cfg.region_bounds[3], cfg.region_bounds[2]]])}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M4 12a8 8 0 1 0 2.35-5.65L4 8.5" /><path d="M4 4v4.5h4.5" /></svg>
              <span>Reset view</span>
            </button>
            <button className="area-action-button" aria-label="Clear area" title="Clear area" disabled={!geom && !info} onClick={clear}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 4v5m4-5v5" /></svg>
              <span>Clear area</span>
            </button>
          </div>
          </div>
        </section>
        <section className="step years-step"><h3><b>2</b> Time Period</h3>
          <div className="row year-selectors"><label className="field">From<select value={y0} onChange={e => { const v = Number(e.target.value); setY0(v); if (y1 !== "" && v > y1) setY1(v); }} disabled={!selectableYears.length}>{selectableYears.map(y => <option key={y}>{y}</option>)}</select></label>
            <label className="field">To<select value={y1} onChange={e => { const v = Number(e.target.value); setY1(v); if (y0 !== "" && v < y0) setY0(v); }} disabled={!selectableYears.length}>{selectableYears.map(y => <option key={y}>{y}</option>)}</select></label></div>
        </section>
        <section className="step analyse-step"><h3><b>3</b> Analysis</h3>
          <p className="analysis-products"> </p>
          <div className="analysis-run-control" ref={analysisChoices}>
            <div className="analysis-run-split">
              <button className="primary analysis-run-button" disabled={!canRun} onClick={run}>
                {!busy && <svg aria-hidden="true" viewBox="0 0 16 16"><path d="M5 3.5 12 8l-7 4.5v-9Z" /></svg>}
                {busy ? "Working…" : "Run analysis"}
              </button>
              <button type="button" className="primary analysis-choices-toggle" aria-label="Select analyses"
                aria-expanded={analysisChoicesOpen} aria-controls="analysis-choices" disabled={busy}
                onClick={() => setAnalysisChoicesOpen(value => !value)}>▾</button>
            </div>
            {analysisChoicesOpen && <div id="analysis-choices" className="analysis-choices" role="group" aria-label="Analyses to run">
              <label>
                <input type="checkbox" checked={selectedAnalyses.length === ALL_ANALYSES.length}
                  ref={node => { if (node) node.indeterminate = selectedAnalyses.length > 0 && selectedAnalyses.length < ALL_ANALYSES.length; }}
                  onChange={event => setSelectedAnalyses(event.target.checked ? ALL_ANALYSES : [])} />
                <span>Select all</span>
              </label>
              {ANALYSES.map(item => <label key={item.id}>
                <input type="checkbox" checked={selectedAnalyses.includes(item.id)} onChange={event => {
                  const checked = event.target.checked;
                  setSelectedAnalyses(current => checked
                    ? ANALYSES.filter(option => option.id === item.id || current.includes(option.id)).map(option => option.id)
                    : current.filter(id => id !== item.id));
                }} />
                <span>{item.label}</span>
              </label>)}
              <div className="analysis-choices-note">Select at least one analysis.</div>
            </div>}
          </div>
          {cfg.selective_analysis !== true && <p className="err" role="alert">Restart the backend and worker to enable analysis selection.</p>}
        </section>
        <section className="step download-step"><h3><b>4</b> Download</h3>
          <div className="download-options">
            <button className="download-link" onClick={() => setDownloadOpen(true)}
              disabled={![vegetationAnalysis, waterAnalysis, areaProfileAnalysis].some(item => item?.status === "completed") && !geom}
              title="Choose datasets and formats to download as a ZIP">Download</button>
            <button className="download-link full-report-link" type="button" disabled={!reportReady || !analysisBatch?.id}
              onClick={() => setReportNameOpen(true)}
              title={reportReady ? "Open the full interactive environmental report" : "Available after the selected analyses finish"}>Full report</button>
          </div>
        </section>
    </aside>
    <div className={`controls-statusbar${progressVisible ? " is-busy" : ""}`} role={runErr || batchErrors.length || analysisBatch?.status === "failed" || vegetationAnalysis?.status === "failed" || waterAnalysis?.status === "failed" || terrainAnalysis?.status === "failed" || areaProfileAnalysis?.status === "failed" || areaProfileError || aoiErr || draw.error ? "alert" : "status"} aria-live="polite">
      {progressVisible ? <>
        <div className="controls-progress" role="progressbar" aria-label="Analysis progress (estimated by step)" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}><i style={{ width: `${pct}%` }} /></div>
        <span className="controls-status-message">{!analysisBatch ? "Starting analyses…" : `${groupedProgress?.completed ?? 0}/${runAnalyses.length} finished · Ongoing process: ${activeProcesses.join(", ") || (analysisBatch.status === "queued" ? "Waiting for analysis worker" : "Finishing")}${analysisBatch.status === "running" && pr?.total ? ` · ${statusAnalysis.stage === "cache_check" ? "Checking cached data" : statusAnalysis.stage === "cache" ? "Preparing monthly products" : "Analyzing"} ${pr.done}/${pr.total}` : ""}${groundwaterRefresh?.status === "loading" && groundwaterRefresh.progress ? ` · Groundwater groups ${groundwaterRefresh.progress.done}/${groundwaterRefresh.progress.total}, API pages ${groundwaterRefresh.progress.pages}` : ""} · Queued: ${queuedSteps.join(", ") || "None"}`}</span>
        {progressErrors.length > 0 && <span className="controls-status-message is-error">{progressErrors.join(" · ")}</span>}
      </> : areaProfileError ? <span className="controls-status-message is-error">{areaProfileError}</span>
        : areaProfileAnalysis?.status === "failed" ? <span className="controls-status-message is-error">{areaProfileAnalysis.error ?? "Site Profile processing failed."}</span>
          : runErr ? <span className="controls-status-message is-error">{runErr}</span>
        : analysisBatch?.status === "failed" || analysisBatch?.status === "cancelled" || batchErrors.length ? <span className="controls-status-message is-error">{[...batchErrors, analysisBatch?.last_error].filter(Boolean).join(" · ") || "Analysis was cancelled."}</span>
        : vegetationAnalysis?.status === "failed" || waterAnalysis?.status === "failed" || terrainAnalysis?.status === "failed" || vegetationAnalysis?.status === "interrupted" || waterAnalysis?.status === "interrupted" || terrainAnalysis?.status === "interrupted" ? <span className={`controls-status-message${[vegetationAnalysis, waterAnalysis, terrainAnalysis].some(analysis => analysis?.status === "failed") ? " is-error" : " is-warning"}`}>{[vegetationAnalysis, waterAnalysis, terrainAnalysis].filter(analysis => analysis?.status === "failed" || analysis?.status === "interrupted").map(analysis => `${productLabel(analysis.product)}: ${analysis.error ?? analysis.status}`).join(" · ")}</span>
          : a?.export?.error ? <span className="controls-status-message is-error">{a.export.error}</span>
            : draw.error || aoiErr ? <span className="controls-status-message is-error">{draw.error || aoiErr}</span>
              : !store?.ready ? <span className="controls-status-message is-warning">{store?.problem ?? "Analysis storage is unavailable."}</span>
                : draw.tool === "polygon" ? <span className="controls-status-message">{draw.vertices.length} vertices. Click to add; double-click or press Enter to finish; Esc cancels.</span>
                  : draw.tool === "rectangle" ? <span className="controls-status-message">Press and drag on the map.</span>
                    : store?.failed_months?.length ? <span className="controls-status-message is-warning">{store.failed_months.length} cell-month product(s) failed; retry the analysis to try again.</span>
                        : <span className="controls-status-message is-empty">&nbsp;</span>}
      {groundwaterRefresh?.status === "error" && <span className="controls-status-message is-error" role="alert">Groundwater refresh failed: {groundwaterRefresh.error}</span>}
      {groundwaterRefresh?.status === "success" && groundwaterRefresh.response.failed_requests > 0 && <span className="controls-status-message is-warning" role="alert">Groundwater: {groundwaterRefresh.response.failed_requests} WRIS request group(s) failed.</span>}
      {info?.area_km2 != null && <strong className="controls-status-area">AOI area: {formatMeasurement(Number(info.area_km2))} km²</strong>}
    </div>
    <div className="body">
      <main ref={main} className={`main${showAnalysisPanel ? " has-results" : ""}`} style={{ "--analysis-panel-width": `${panelWidth}%` } as CSSProperties}>
        <div className="mapbox">
          <aside className="map-left-dock" aria-label="Map layers and legend">
            {layers && <section className="map-period-selector" aria-label="Map period">
              <label className="layer-period-label">
                <span>Map period</span>
                <select value={kind} onChange={event => { setPlaying(false); setKind(event.target.value); }} aria-label="Month, season, or year">
                  {KINDS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
              </label>
            </section>}
            <section className="layer-legend-panel" aria-label="Map layers and legend">
              <VectorOverlayControls overlays={vectorOverlays} onChange={setVectorOverlays}
                onZoom={([west, south, east, north]) => map.current?.fitBounds([[south, west], [north, east]], { padding: [24, 24], maxZoom: 15 })} />
              {layers && <>
                <div className="vegetation-legend-heading">
                  <span className="layer-group-title muted layer-legend-title">Analysis layers</span>
                  <button ref={opacityToggle} className="opacity-icon-toggle" type="button" aria-label="Analysis layer opacity" aria-expanded={showOpacity} title={`Layer opacity: ${Math.round(opacity * 100)}%`} onClick={() => setShowOpacity(value => !value)}>
                    <svg aria-hidden="true" viewBox="0 0 24 24"><defs><clipPath id="vegetation-opacity-icon-clip"><circle cx="12" cy="12" r="8.5" /></clipPath></defs><g clipPath="url(#vegetation-opacity-icon-clip)"><path d="M12 3.5v17m2.5-17v17m2.5-17v17m2.5-17v17m2.5-17v17" /></g><circle cx="12" cy="12" r="8.5" /></svg>
                  </button>
                  {showOpacity && <div ref={opacityPopover} className="opacity-popover" role="group" aria-label="Analysis layer opacity"><label htmlFor="layer-opacity-slider">Layer opacity <output>{Math.round(opacity * 100)}%</output></label><input id="layer-opacity-slider" type="range" min="0.2" max="1" step="0.05" value={opacity} onChange={event => setOpacity(Number(event.target.value))} /></div>}
                </div>
                {(mapDisplayMode === "timeline" ? vegetationOverlay : compareOverlays?.vegetation) && <div className="map-product-legend">
                  <MapLayerLegend name="Vegetation" visible={vegetationVisible} onChange={() => setVegetationVisible(value => !value)}
                    legend={mapDisplayMode === "timeline" ? vegetationLegend : compareLegends?.vegetation?.left ?? compareLegends?.vegetation?.right} />
                </div>}
                {(mapDisplayMode === "timeline" ? waterOverlay : compareOverlays?.water) && <div className="map-product-legend">
                  <MapLayerLegend name="Surface Water" visible={waterVisible} onChange={() => setWaterVisible(value => !value)}
                    legend={mapDisplayMode === "timeline" ? waterLegend : compareLegends?.water?.left ?? compareLegends?.water?.right} />
                </div>}
                {mapDisplayMode === "compare" && compareError && <span className="compare-error" role="alert">{compareError}</span>}
                {mapDisplayMode === "compare" && !compareLegends && !compareError && <span className="muted" role="status">Loading comparison maps…</span>}
                {ovErr && <span className="err" role="status">{ovErr}</span>}
              </>}
              {areaProfileAnalysis?.result && <div className="map-product-legend">
                <MapLayerLegend name="Annual Land cover" legend={mapDisplayMode === "timeline" ? areaProfileLegend : compareLegends?.area_profile?.left ?? compareLegends?.area_profile?.right}
                  visible={areaProfileVisible} onChange={() => {
                    if (!areaProfileVisible) {
                      setPlaying(false);
                      setKind("annual");
                      if (defaultProfileYear != null) {
                        const year = String(defaultProfileYear);
                        setSel(year);
                        const years = [...new Set<number>([...(layers?.years ?? []), ...profileYears])].sort((a, b) => a - b).map(String);
                        setCompareRightPeriod(year);
                        setCompareLeftPeriod(comparisonLeftCandidates("annual", years, year)[0] ?? year);
                      }
                    }
                    setAreaProfileVisible(!areaProfileVisible);
                  }} />
                {areaProfileVisible && mapDisplayMode === "timeline" && !areaProfileAnalysis.result.years.includes(areaProfileYear) && <span className="muted" role="status" style={{ fontSize: 11 }}> No land-cover map for this period.</span>}
                {areaProfileVisible && (areaProfileOverlay || compareOverlays?.area_profile) && <span className="muted" role="status" style={{ fontSize: 11 }}>Click inside the map to identify a land-cover class.</span>}
                {areaProfileError && <span className="err" role="alert">{areaProfileError}</span>}
              </div>}
              {areaProfileAnalysis?.result && (["soil", "aquifer"] as const).map(dataset => {
                const layer = visibleProfileVectors.find(item => item.dataset === dataset);
                const items = layer ? [...new Map(layer.data.features.map(feature => {
                  const properties = feature.properties;
                  const label = dataset === "aquifer" && properties.principal_name && properties.major_name
                    ? `${properties.principal_name} — ${properties.name}` : properties.name;
                  return [label, { label, color: properties.color }] as const;
                })).values()].sort((a, b) => a.label.localeCompare(b.label)) : [];
                return <div className="map-product-legend" key={dataset}>
                  <MapLayerLegend name={dataset === "soil" ? "Soil texture" : "Major aquifers"}
                    visible={profileVectorVisibility[dataset]} legend={layer ? { type: "classes", items } : null}
                    onChange={() => {
                      setProfileVectorErrors(current => ({ ...current, [dataset]: "" }));
                      setProfileVectorVisibility(current => ({ ...current, [dataset]: !current[dataset] }));
                    }} />
                  {profileVectorVisibility[dataset] && !layer && !profileVectorErrors[dataset] && <span className="muted" role="status">Loading map…</span>}
                  {profileVectorVisibility[dataset] && layer && !items.length && <span className="muted" role="status">No mapped features in this area.</span>}
                  {profileVectorVisibility[dataset] && profileVectorErrors[dataset] && <span className="err" role="alert">{profileVectorErrors[dataset]}</span>}
                </div>;
              })}
              {!!groundwaterMapData?.stations?.length && <div className="map-product-legend">
                <label className="map-layer-toggle"><input type="checkbox" checked={groundwaterStationsVisible}
                  onChange={event => {
                    setGroundwaterStationsVisible(event.target.checked);
                    if (event.target.checked) fitGroundwaterStations(map.current, groundwaterMapData.stations);
                  }} /><span>Groundwater Stations ({groundwaterMapData.stations.length})</span></label>
              </div>}
              {terrainAnalysis?.status === "completed" && <>
                {terrainOverlays.filter(layer => layer.id === "elevation_m" || layer.id === "slope_degrees").map(layer => <div className="map-product-legend" key={layer.id}>
                  <MapLayerLegend name={layer.label} legend={layer.legend}
                    visible={terrainVisibility[layer.id] ?? false}
                    onChange={() => setTerrainVisibility(current => ({ ...current, [layer.id]: !(current[layer.id] ?? false) }))} />
                </div>)}
                {terrainOverlays.filter(layer => layer.id === "twi_class").map(layer => <div className="map-product-legend" key={layer.id}>
                  <MapLayerLegend name="Potential Water Accumulation" legend={layer.legend}
                    visible={!!terrainVisibility.twi_class}
                    onChange={() => setTerrainVisibility(current => ({ ...current, twi_class: !current.twi_class }))} />
                </div>)}
                <RunoffControls key={terrainAnalysis.id} visible={runoffVisible}
                  onVisibilityChange={() => setRunoffVisible(value => !value)}
                  flowSymbolsVisible={flowSymbolsVisible}
                  onFlowSymbolsVisibilityChange={() => setFlowSymbolsVisible(value => !value)}
                  onRetry={() => setRunoffRequest(current => ({
                    analysisId: terrainAnalysis.id, revision: (current?.revision ?? 0) + 1,
                  }))}
                  network={runoff} status={runoffStatus} error={runoffError}
                  catchmentLoading={catchmentLoading} catchmentError={catchmentError}
                  onRetryCatchment={() => setCatchmentRequest(current => current && { ...current, revision: current.revision + 1 })} />
                {terrainAnalysis.result?.contours && <div className="map-product-legend">
                  <ContourToggle interval={terrainAnalysis.result.summary?.contour_interval_m}
                    visible={terrainContoursVisible} onChange={() => { setTerrainContoursVisible(value => !value); setContourLabelError(""); }} />
                </div>}
                {terrainError && <span className="err" role="status">{terrainError}</span>}
                {terrainContoursVisible && contourLabelError && <span className="err" role="status">{contourLabelError}</span>}
              </>}
              {terrainAnalysis?.status === "completed" && terrainOverlays.some(layer => layer.id === "hillshade") &&
                <div className="map-product-legend">
                  <label className="map-layer-toggle">
                    <input type="checkbox" checked={!!terrainVisibility.hillshade}
                      onChange={() => setTerrainVisibility(current => ({ ...current, hillshade: !current.hillshade }))} /><span>Hillshade</span>
                  </label>
                </div>}
              <div className="map-product-legend" role="region" aria-label="Administrative boundaries">
                <label className="map-layer-toggle"><input type="checkbox" checked={boundariesVisible} onChange={event => setBoundariesVisible(event.target.checked)} /><span>Administrative Boundaries</span></label>
                {boundariesVisible && <div className="boundary-levels layer-legend" aria-label="Administrative boundaries legend">{BOUNDARY_LEVELS.map(level => { const s = BOUNDARY_STYLES[level]; return <div key={level}><i className="boundary-line" style={{ borderTop: `${s.width}px ${CSS_LINE_TYPES[s.lineType]} ${s.color}`, opacity: s.opacity }} />{s.label}</div>; })}</div>}
                {(boundaryBusy || boundaryMode === "loading") && <span className="muted" role="status">Loading administrative boundaries…</span>}{boundaryError && <span className="err" role="alert">{boundaryError}</span>}
              </div>
            </section>
          </aside>
          <div className="map-canvas">
            <MapView nav={cfg.nav_bounds as Box} region={cfg.region_bounds as Box} basemap={basemap} zoomFallback={zoomFallback} onBasemapChange={setBasemapId} aoi={geom}
              profileVectors={visibleProfileVectors} vectorOverlays={vectorOverlays}
              vegetationOverlay={mapDisplayMode === "timeline" && vegetationVisible && vegetationOverlay ? { ...vegetationOverlay, opacity } : null}
              waterOverlay={mapDisplayMode === "timeline" && waterVisible && waterOverlay ? { ...waterOverlay, opacity } : null}
              areaProfileOverlay={mapDisplayMode === "timeline" && areaProfileVisible && areaProfileOverlay ? { ...areaProfileOverlay, opacity } : null}
              groundwaterStations={groundwaterStationsVisible ? groundwaterMapData?.stations ?? null : null}
              onAreaProfileClick={identifyAreaProfilePoint}
              terrainOverlays={terrainOverlays.map(layer => ({
                ...layer,
                visible: terrainVisibility[layer.id] ?? false,
                overlay: { ...layer.overlay, opacity: layer.id === "hillshade" ? 1 : opacity },
              }))}
              terrainContours={terrainAnalysis?.result?.contours ?? null} terrainContoursVisible={terrainContoursVisible}
              onContourLabelError={setContourLabelError}
              runoff={runoff} runoffVisible={runoffVisible} flowSymbolsVisible={flowSymbolsVisible} runoffKey={runoffJob}
              catchment={catchment}
              selectedRunoffId={selectedRunoff?.properties.id} onSelectRunoff={feature => {
                setSelectedRunoff(feature); setCatchment(null); setCatchmentError("");
                setCatchmentRequest(current => ({ analysisId: terrainAnalysis.id, jobId: runoffJob,
                  featureId: feature.properties.id, revision: (current?.revision ?? 0) + 1 }));
              }}
              onClearRunoff={() => { setSelectedRunoff(null); setCatchmentRequest(null); setCatchment(null); setCatchmentError(""); }}
              comparison={mapDisplayMode === "compare" && compareOverlays ? { position: comparePosition, layers: [
                ...(vegetationVisible && compareOverlays.vegetation ? [{ id: "vegetation", zIndex: 350, ...compareOverlays.vegetation }] : []),
                ...(waterVisible && compareOverlays.water ? [{ id: "water", zIndex: 355, ...compareOverlays.water }] : []),
                ...(areaProfileVisible && compareOverlays.area_profile ? [{ id: "area_profile", zIndex: 358, ...compareOverlays.area_profile }] : []),
              ].map(layer => ({ ...layer, left: layer.left && { ...layer.left, opacity }, right: layer.right && { ...layer.right, opacity } })) } : null}
              onComparisonPositionChange={setComparePosition} compareLeftPeriod={compareLeftPeriod} compareRightPeriod={compareRightPeriod}
              boundaryTiles={boundaryTileManifest} boundariesVisible={boundariesVisible} boundariesInteractive={draw.tool === "none"}
              onBoundaryTileError={message => setBoundaryError(message)} coverage={coverageVisible ? coverage : null} draw={draw} dispatch={dispatch}
              onMap={m => { map.current = m; setMapInstance(m); }} searchLocation={searchLocation} markerVisible={markerVisible} />
            <div className="float base-map-controls" aria-label="Base map settings">
              <button ref={basemapToggle} className="basemap-toggle" type="button" aria-label="Choose base map" aria-expanded={showBasemaps} title="Choose base map" onClick={() => { setShowOpacity(false); setShowBasemaps(value => !value); }}>
                <span className="basemap-icon">
                  <svg aria-hidden="true" viewBox="0 0 24 24" focusable="false">
                    <path d="m12 3 9 4.5-9 4.5-9-4.5L12 3Z" />
                    <path d="m3 12 9 4.5 9-4.5M3 16.5 12 21l9-4.5" />
                  </svg>
                </span>
              </button>
              {showBasemaps && <div ref={basemapPopover} className="basemap-popover" role="group" aria-label="Base map options">
                {cfg.basemaps.map((b: any) => <button key={b.id} type="button" className={b.id === basemapId ? "selected" : ""} aria-pressed={b.id === basemapId} onClick={() => { setBasemapId(b.id); setShowBasemaps(false); }}>{b.name}</button>)}
              </div>}
            </div>
            {mapLayers && <div className="map-period-controls">
              <button className="float map-period-toggle" type="button" aria-expanded={showPeriodControls} aria-controls="map-period-drawer"
                aria-label={`${showPeriodControls ? "Hide" : "Show"} timelapse and compare controls`} title="Timelapse / Compare"
                onClick={() => { if (showPeriodControls) setPlaying(false); setShowPeriodControls(value => !value); }}>
                <svg aria-hidden="true" viewBox="0 0 24 24">
                  <path d="M3 11a9 9 0 1 1 2.8 7.5M12 7v5l4 2" />
                  <path d="m0 9 3 4 3-4Z" fill="currentColor" stroke="none" />
                </svg>
              </button>
              <div id="map-period-drawer" className={`float timeline-controls${showPeriodControls ? " is-open" : ""}${mapDisplayMode === "compare" ? " is-slider" : ""}`}
                role="region" aria-label="Map period controls" aria-hidden={!showPeriodControls} inert={!showPeriodControls}>
              <div className="map-mode-group"><span className="map-mode-name">{mapDisplayMode === "timeline" ? "Timelaps" : "Slider"}</span><button className={`map-mode-switch${mapDisplayMode === "compare" ? " is-slider" : ""}`} type="button" role="switch" aria-checked={mapDisplayMode === "compare"} aria-label="Switch between Timelaps and Slider" onClick={() => { setPlaying(false); setMapDisplayMode(value => value === "timeline" ? "compare" : "timeline"); }}><i aria-hidden="true" /></button></div>
              {mapDisplayMode === "compare" && <div className="comparison-period-selects">
                <label><span>Left</span><select value={compareLeftPeriod} onChange={event => setCompareLeftPeriod(event.target.value)} aria-label="Left comparison period">{options.map(option => <option key={option} value={option}>{option}</option>)}</select></label>
                <label><span>Right</span><select value={compareRightPeriod} onChange={event => setCompareRightPeriod(event.target.value)} aria-label="Right comparison period">{options.map(option => <option key={option} value={option}>{option}</option>)}</select></label>
              </div>}
              <button className="timeline-step" onClick={() => step(-1)} disabled={options.indexOf(sel) <= 0} aria-label="Previous frame">◀</button>
              <select value={sel} onChange={e => { setPlaying(false); setSel(e.target.value); }} aria-label="Period">{options.map(o => <option key={o}>{o}</option>)}</select>
              <button className="timeline-step" onClick={() => step(1)} disabled={options.indexOf(sel) >= options.length - 1} aria-label="Next frame">▶</button>
              <button className="timeline-play" onClick={togglePlayback} disabled={options.length < 2} aria-label={playing ? "Pause timeline" : "Play timeline"} title="Advance one map per second">{playing ? "❚❚ Pause" : "▶ Play"}</button>
              </div>
            </div>}
          </div>
        </div>
        {showAnalysisPanel && <>
          <div className="analysis-resizer" role="separator" aria-label="Resize analysis panel" aria-orientation="vertical" aria-valuemin={22} aria-valuemax={65} aria-valuenow={Math.round(panelWidth)} tabIndex={0}
            onPointerDown={e => { if (window.matchMedia("(max-width: 900px)").matches) return; resizing.current = true; document.body.style.cursor = "col-resize"; document.body.style.userSelect = "none"; e.currentTarget.setPointerCapture(e.pointerId); }}
            onPointerMove={e => { if (resizing.current) resizePanel(e.clientX); }}
            onPointerUp={finishResize} onPointerCancel={finishResize} onLostPointerCapture={finishResize}
            onKeyDown={e => { if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); setPanelWidth(w => Math.max(22, Math.min(65, w + (e.key === "ArrowLeft" ? -2 : 2)))); } }} />
          <AnalysisPanelBoundary key={analysisBatch?.id ?? "results"}>
          <ResultsPanel a={vegetationAnalysis} waterAnalysis={waterAnalysis} terrainAnalysis={terrainAnalysis}
            areaProfileAnalysis={areaProfileAnalysis} areaProfileYear={areaProfileYear ?? undefined}
            selectedAreaProfileClass={areaProfileClass}
            onAreaProfileClassChange={setAreaProfileClass}
            runoff={runoffRequest?.analysisId === terrainAnalysis?.id ? runoff : null}
            runoffStatus={runoffRequest?.analysisId === terrainAnalysis?.id ? runoffStatus : "idle"}
            slopeLegend={terrainOverlayAnalysisId === terrainAnalysis?.id
              ? terrainOverlays.find(layer => layer.id === "slope_degrees")?.legend : null}
            elevationLegend={terrainOverlayAnalysisId === terrainAnalysis?.id
              ? terrainOverlays.find(layer => layer.id === "elevation_m")?.legend : null}
            wetnessLegend={terrainOverlayAnalysisId === terrainAnalysis?.id
              ? terrainOverlays.find(layer => layer.id === "twi_class")?.legend : null}
            onTerrainAnalysisChange={setTerrainAnalysis} onTerrainThresholdsChanged={() => setTerrainRefresh(value => value + 1)}
            onGroundwaterMapDataChange={onGroundwaterMapDataChange}
            groundwaterRefresh={groundwaterRefresh}
            groundwaterEnabled={runAnalyses.includes("groundwater") && groundwaterRefresh != null && groundwaterRefresh.status !== "loading"}
            activeProduct={analysisProduct} onProductChange={setAnalysisProduct}
            geometry={climateSelection?.geometry ?? geom} startYear={climateSelection?.startYear ?? y0} endYear={climateSelection?.endYear ?? y1}
            runId={analysisBatch?.run_id ?? undefined}
            />
          </AnalysisPanelBoundary>
        </>}
      </main>
    </div>
    {reportNameOpen && <ReportNameDialog geometry={climateSelection?.geometry ?? geom} onClose={closeReportName} onOpen={siteName => {
      if (!reportReady || !analysisBatch?.id) {
        setRunErr("The full report is no longer available. Wait for the selected analyses to finish before opening it.");
        closeReportName();
        return;
      }
      const plotWidth = main.current?.querySelector(".chart-expandable-plot")?.getBoundingClientRect().width
        || (main.current?.querySelector(".results")?.getBoundingClientRect().width ?? 0) - 32;
      const widthParam = plotWidth >= 120 ? `&chart_width=${Math.min(3000, Math.round(plotWidth))}` : "";
      const nameParam = siteName ? `&site_name=${encodeURIComponent(siteName)}` : "";
      window.open(`/report/view?batch_id=${encodeURIComponent(analysisBatch.id)}${widthParam}${nameParam}`, "_blank", "noopener,noreferrer");
      closeReportName();
    }} />}
    {downloadOpen && <DownloadDialog onClose={() => setDownloadOpen(false)} vegetation={vegetationAnalysis} water={waterAnalysis} areaProfile={areaProfileAnalysis}
      groundwaterAvailable={runAnalyses.includes("groundwater") && !!groundwaterRefresh && groundwaterRefresh.status !== "loading"}
      geometry={climateSelection?.geometry ?? geom} startYear={climateSelection?.startYear ?? y0} endYear={climateSelection?.endYear ?? y1}
      onAnalysisUpdate={(product, updated) => product === "water" ? setWaterAnalysis(updated) : setVegetationAnalysis(updated)} />}
    <WorkspaceStatusBar lastUpdated={store?.last_processed_at} view={mapView} downloadSummary={downloadStatus ? `${downloadStatus.text}${downloadStatus.detail ? ` · ${downloadStatus.detail}` : ""}` : undefined} coverageVisible={coverageVisible} coverageAggregated={!!coverage?.aggregated} onCoverageVisibleChange={setCoverageVisible} coverageMessage={coverageMessage} />
  </div>);
}
