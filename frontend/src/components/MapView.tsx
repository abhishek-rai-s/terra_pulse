import { Fragment, lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { MapContainer, TileLayer, GeoJSON, ImageOverlay, Pane, Polyline, Polygon, CircleMarker, Marker, Popup, Tooltip, useMap } from "react-leaflet";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { DrawState, DrawEvent, Pt, rectPolygon } from "../lib/drawing";
import { Box } from "../lib/bounds";
import { flowArrowCandidates, placeFlowSymbols, type FlowArrowCandidate, type FlowConfluenceCandidate, type PlacedFlowSymbol } from "../lib/flow-symbol-placement";
import { runoffAreaColor, runoffAreaRange, runoffAreaWidth } from "../lib/runoff";
import { formatMeasurement } from "../lib/format";
import type { BoundaryTileManifest } from "./AdministrativeBoundaryTiles";
import type { Feature, FeatureCollection, Geometry, LineString, MultiLineString, MultiPolygon, Point, Polygon as GeoJSONPolygon } from "geojson";

const AdministrativeBoundaryTiles = lazy(() => import("./AdministrativeBoundaryTiles"));
const ContourLabels = lazy(() => import("./ContourLabels"));

const toPt = (map: L.Map, e: MouseEvent | PointerEvent): Pt => { const cp = map.mouseEventToContainerPoint(e); const ll = map.containerPointToLatLng(cp); return { lat: ll.lat, lng: ll.lng, x: cp.x, y: cp.y }; };
const fromLeaflet = (e: L.LeafletMouseEvent): Pt => ({ lat: e.latlng.lat, lng: e.latlng.lng, x: e.containerPoint.x, y: e.containerPoint.y });
export interface SearchLocation { lat: number; lon: number; name: string; inside_region: boolean; exactCoordinate?: boolean }
export type ProfileVector = FeatureCollection<Geometry, { name: string; color: string; principal_name?: string | null; major_name?: string | null }>;
/** A display-only vector layer the user loaded from a file; it is not an AOI. */
export interface VectorOverlay {
  id: string; name: string; color: string; visible: boolean; featureCount: number;
  geometryTypes: ("point" | "line" | "polygon")[]; bounds: Box; simplified: boolean;
  data: FeatureCollection<Geometry, Record<string, unknown> | null>;
}

const escapeHtml = (value: string) => value.replace(/[&<>"']/g, char => `&#${char.charCodeAt(0)};`);
export function vectorOverlayPopup(layerName: string, properties: Record<string, unknown> | null | undefined) {
  const rows = Object.entries(properties ?? {}).filter(([, value]) => value != null && value !== "").slice(0, 40)
    .map(([key, value]) => `<tr><th scope="row">${escapeHtml(key)}</th><td>${escapeHtml(typeof value === "object" ? JSON.stringify(value) : String(value))}</td></tr>`);
  return `<div class="vector-overlay-popup"><strong>${escapeHtml(layerName)}</strong>${rows.length ? `<table>${rows.join("")}</table>` : `<p>No attributes</p>`}</div>`;
}

function VectorOverlayLayer({ layer, zIndex, interactive }: { layer: VectorOverlay; zIndex: number; interactive: boolean }) {
  const pane = `vector-overlay-${layer.id}`;
  // Canvas keeps large uploaded layers responsive; it must live in the same pane as the features.
  const renderer = useMemo(() => L.canvas({ pane, padding: 0.5 }), [pane]);
  return <Pane name={pane} style={{ zIndex, pointerEvents: interactive ? undefined : "none" }}>
    <GeoJSON key={`${layer.id}-${interactive}`} data={layer.data} interactive={interactive}
      {...{ renderer, bubblingMouseEvents: false } as object}
      style={feature => {
        const polygon = /Polygon/.test(feature?.geometry?.type ?? "");
        return { color: layer.color, weight: polygon ? 1.6 : 2.2, opacity: 0.95, fillColor: layer.color, fillOpacity: polygon ? 0.18 : 0 };
      }}
      pointToLayer={(_, latlng) => L.circleMarker(latlng, { renderer, radius: 5, color: "#ffffff", weight: 1.4, fillColor: layer.color, fillOpacity: 0.95, interactive, bubblingMouseEvents: false })}
      onEachFeature={(feature, leafletLayer) => { if (interactive) leafletLayer.bindPopup(() => vectorOverlayPopup(layer.name, feature.properties), { maxWidth: 320, maxHeight: 260 }); }} />
  </Pane>;
}

/** Keep navigation within configured bounds except when navigating to an outside coordinate. */
function Limits({ nav, region, searchLocation }: { nav: Box; region: Box; searchLocation: SearchLocation | null }) {
  const map = useMap();
  useEffect(() => {
    if (searchLocation?.exactCoordinate && !searchLocation.inside_region) {
      map.setMaxBounds();
      map.setMinZoom(1);
      return;
    }
    const lb = L.latLngBounds([nav[1], nav[0]], [nav[3], nav[2]]);
    if (searchLocation && !searchLocation.inside_region) {
      const dx = Math.max((region[2] - region[0]) * 0.2, 0.1);
      const dy = Math.max((region[3] - region[1]) * 0.2, 0.1);
      lb.extend([Math.max(-85, searchLocation.lat - dy), Math.max(-180, searchLocation.lon - dx)]);
      lb.extend([Math.min(85, searchLocation.lat + dy), Math.min(180, searchLocation.lon + dx)]);
    }
    map.setMaxBounds(lb); (map.options as any).maxBoundsViscosity = 1.0;
    map.setMinZoom(Math.max(1, map.getBoundsZoom(lb, false)));
  }, [map, nav, region, searchLocation]);
  useEffect(() => { map.fitBounds([[region[1], region[0]], [region[3], region[2]]]); }, [map]); // eslint-disable-line
  return null;
}
function AreaProfileMapClick({ enabled, onClick }: { enabled: boolean; onClick?: (point: { lat: number; lng: number }) => void }) {
  const map = useMap();
  useEffect(() => {
    if (!enabled || !onClick) return;
    const handleClick = (event: L.LeafletMouseEvent) => onClick({ lat: event.latlng.lat, lng: event.latlng.lng });
    map.on("click", handleClick);
    return () => { map.off("click", handleClick); };
  }, [enabled, map, onClick]);
  return null;
}
function SearchMarker({ location }: { location: SearchLocation }) {
  const map = useMap();
  useEffect(() => {
    const frame = requestAnimationFrame(() => map.flyTo([location.lat, location.lon], 13, { duration: 0.8 }));
    return () => cancelAnimationFrame(frame);
  }, [location, map]);
  return <CircleMarker center={[location.lat, location.lon]} radius={9} interactive={false} pathOptions={{ color: "#fff", weight: 3, fillColor: "#1c6b49", fillOpacity: 1 }}>
    <Tooltip direction="top" offset={[0, -8]}>{location.name}</Tooltip>
  </CircleMarker>;
}

/** Pointer events -> state-machine events. The map's own drag and double-click zoom are disabled while a tool is armed. */
function DrawController({ state, dispatch }: { state: DrawState; dispatch: (e: DrawEvent) => void }) {
  const map = useMap(); const st = useRef(state); st.current = state; const armed = state.tool !== "none";
  useEffect(() => {
    const c = map.getContainer();
    if (armed) { map.dragging.disable(); map.doubleClickZoom.disable(); c.style.cursor = "crosshair"; c.style.touchAction = "none"; }
    else { map.dragging.enable(); map.doubleClickZoom.enable(); c.style.cursor = ""; c.style.touchAction = ""; }
    return () => { map.dragging.enable(); map.doubleClickZoom.enable(); c.style.cursor = ""; c.style.touchAction = ""; };
  }, [armed, map]);
  useEffect(() => {
    const c = map.getContainer();
    const down = (e: PointerEvent) => { if (st.current.tool !== "rectangle" || e.button !== 0 || (e.target as HTMLElement).closest(".leaflet-control,.float")) return; c.setPointerCapture(e.pointerId); e.preventDefault(); dispatch({ t: "pointerDown", p: toPt(map, e) }); };
    const move = (e: PointerEvent) => dispatch({ t: "pointerMove", p: toPt(map, e) });
    const up = (e: PointerEvent) => { if (st.current.phase !== "dragging") return; try { c.releasePointerCapture(e.pointerId); } catch { /* released */ } dispatch({ t: "pointerUp", p: toPt(map, e) }); };
    const cancel = () => dispatch({ t: "pointerCancel" });
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") dispatch({ t: "cancel" }); if (e.key === "Enter" && st.current.tool === "polygon") dispatch({ t: "finish" }); };
    c.addEventListener("pointerdown", down); c.addEventListener("pointermove", move); c.addEventListener("pointerup", up); c.addEventListener("pointercancel", cancel);
    window.addEventListener("blur", cancel); window.addEventListener("keydown", key);
    const click = (e: L.LeafletMouseEvent) => dispatch({ t: "click", p: fromLeaflet(e) }); const dbl = (e: L.LeafletMouseEvent) => dispatch({ t: "dblClick", p: fromLeaflet(e) });
    map.on("click", click); map.on("dblclick", dbl);
    return () => { c.removeEventListener("pointerdown", down); c.removeEventListener("pointermove", move); c.removeEventListener("pointerup", up); c.removeEventListener("pointercancel", cancel);
      window.removeEventListener("blur", cancel); window.removeEventListener("keydown", key); map.off("click", click); map.off("dblclick", dbl); };
  }, [map, dispatch]);
  return null;
}
function Expose({ onMap }: { onMap: (m: L.Map) => void }) { const m = useMap(); useEffect(() => onMap(m), [m]); return null; } // eslint-disable-line
function ClearRunoffOnMapClick({ enabled, onClear }: { enabled: boolean; onClear?: () => void }) {
  const map = useMap();
  useEffect(() => {
    if (!enabled || !onClear) return;
    map.on("click", onClear);
    return () => { map.off("click", onClear); };
  }, [enabled, map, onClear]);
  return null;
}
function InvalidateOnResize() {
  const map = useMap();
  useEffect(() => {
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => map.invalidateSize({ pan: false }));
    });
    observer.observe(map.getContainer());
    return () => { observer.disconnect(); cancelAnimationFrame(frame); };
  }, [map]);
  return null;
}
function ComparePaneClip({ position, layers }: { position: number; layers: ComparisonLayer[] }) {
  const map = useMap();
  const signature = layers.map(layer => `${layer.id}:${layer.left ? 1 : 0}${layer.right ? 1 : 0}`).join("|");
  useLayoutEffect(() => {
    let zoomAnimating = false;
    let zoomFrame = 0;
    let updateFrame = 0;
    const updateImages = () => {
      const mapBounds = map.getContainer().getBoundingClientRect();
      const dividerX = mapBounds.left + mapBounds.width * position / 100;
      const clipImage = (paneName: string, side: "left" | "right", enabled: boolean) => {
        const image = map.getPane(paneName)?.querySelector("img");
        if (!image) return;
        if (!enabled) {
          image.style.clipPath = "none";
          return;
        }
        const percent = comparisonImageClipPercent(dividerX, image.getBoundingClientRect());
        image.style.clipPath = side === "left"
          ? `inset(0 ${100 - percent}% 0 0)`
          : `inset(0 0 0 ${percent}%)`;
      };
      for (const layer of layers) {
        clipImage(`compare-${layer.id}-left`, "left", layer.id === "area_profile" || !!layer.right);
        clipImage(`compare-${layer.id}-right`, "right", layer.id === "area_profile" || !!layer.left);
      }
    };
    const scheduleUpdate = () => {
      cancelAnimationFrame(updateFrame);
      updateFrame = requestAnimationFrame(updateImages);
    };
    const observeImages = new MutationObserver(scheduleUpdate);
    const observedPanes = new Set<HTMLElement>();
    const observePanes = () => {
      for (const name of layers.flatMap(layer => [`compare-${layer.id}-left`, `compare-${layer.id}-right`])) {
        const pane = map.getPane(name);
        if (!pane || observedPanes.has(pane)) continue;
        observedPanes.add(pane);
        observeImages.observe(pane, { childList: true, subtree: true });
        pane.addEventListener("load", scheduleUpdate, true);
      }
      scheduleUpdate();
    };
    const paneObserver = new MutationObserver(observePanes);
    paneObserver.observe(map.getContainer(), { childList: true, subtree: true });
    observePanes();
    const observer = new ResizeObserver(scheduleUpdate);
    observer.observe(map.getContainer());
    const onZoomAnimation = () => {
      zoomAnimating = true;
      cancelAnimationFrame(zoomFrame);
      const updateDuringZoom = () => {
        updateImages();
        if (zoomAnimating) zoomFrame = requestAnimationFrame(updateDuringZoom);
      };
      zoomFrame = requestAnimationFrame(updateDuringZoom);
    };
    const onZoomEnd = () => {
      zoomAnimating = false;
      cancelAnimationFrame(zoomFrame);
      updateImages();
    };
    map.on("move zoom viewreset", scheduleUpdate);
    map.on("zoomanim", onZoomAnimation);
    map.on("zoomend", onZoomEnd);
    updateImages();
    return () => {
      cancelAnimationFrame(updateFrame);
      cancelAnimationFrame(zoomFrame);
      observer.disconnect();
      observeImages.disconnect();
      paneObserver.disconnect();
      for (const pane of observedPanes) {
        pane.removeEventListener("load", scheduleUpdate, true);
        const image = pane.querySelector("img");
        if (image) image.style.clipPath = "";
      }
      map.off("move zoom viewreset", scheduleUpdate);
      map.off("zoomanim", onZoomAnimation);
      map.off("zoomend", onZoomEnd);
    };
  }, [map, position, signature]); // eslint-disable-line
  return null;
}

export function comparisonImageClipPercent(clientX: number, imageBounds: Pick<DOMRect, "left" | "width">): number {
  if (imageBounds.width <= 0) return 50;
  return Math.max(0, Math.min(100, (clientX - imageBounds.left) / imageBounds.width * 100));
}

export function comparisonPositionFromClientX(clientX: number, mapBounds: Pick<DOMRect, "left" | "width">): number {
  if (mapBounds.width <= 0) return 50;
  return Math.max(0, Math.min(100, (clientX - mapBounds.left) / mapBounds.width * 100));
}

function ComparisonDivider({ position, leftPeriod, rightPeriod, onPositionChange }: {
  position: number;
  leftPeriod: string;
  rightPeriod: string;
  onPositionChange: (position: number) => void;
}) {
  const map = useMap();
  const handle = useRef<HTMLButtonElement>(null);
  const updatePosition = (clientX: number) => {
    onPositionChange(comparisonPositionFromClientX(clientX, map.getContainer().getBoundingClientRect()));
  };
  useEffect(() => {
    const element = handle.current;
    if (!element) return;
    L.DomEvent.disableClickPropagation(element);
    return () => { L.DomEvent.off(element, "mousedown touchstart dblclick contextmenu", L.DomEvent.stopPropagation); };
  }, []);
  return <div className="map-comparison-divider" style={{ left: `${position}%` }}>
    <div className="map-comparison-line" />
    <button
      ref={handle}
      type="button"
      className="map-comparison-handle"
      role="slider"
      aria-label="Map comparison divider"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(position)}
      aria-valuetext={`Left ${leftPeriod}, right ${rightPeriod}`}
      onPointerDown={event => {
        event.stopPropagation();
        event.currentTarget.setPointerCapture(event.pointerId);
        updatePosition(event.clientX);
      }}
      onPointerMove={event => {
        if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
        event.stopPropagation();
        updatePosition(event.clientX);
      }}
      onPointerUp={event => {
        event.stopPropagation();
        if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
      }}
      onKeyDown={event => {
        if (event.key === "ArrowLeft") onPositionChange(Math.max(0, position - 2));
        if (event.key === "ArrowRight") onPositionChange(Math.min(100, position + 2));
      }}
    >
      <span aria-hidden="true">↔</span>
    </button>
  </div>;
}

export interface Overlay { url: string; bounds: [[number, number], [number, number]]; opacity: number }
interface Basemap { id: string; url: string; subdomains: string; max_zoom: number; attribution: string; zoom_fallback?: string }

// MapContainer reads maxZoom only on mount, so keep the live map's limit in step with the basemap.
// With a fallback basemap the map may zoom past this basemap's own limit; doing so hands over to it.
function BasemapZoom({ maxZoom, fallback, onFallback }: { maxZoom: number; fallback?: Basemap | null; onFallback?: (id: string) => void }) {
  const map = useMap();
  const limit = fallback && onFallback ? Math.max(maxZoom, fallback.max_zoom) : maxZoom;
  const onFallbackRef = useRef(onFallback);
  onFallbackRef.current = onFallback;
  useEffect(() => { map.setMaxZoom(limit); }, [map, limit]);
  useEffect(() => {
    if (!fallback || !onFallback) return;
    const check = () => { if (map.getZoom() > maxZoom) onFallbackRef.current?.(fallback.id); };
    map.on("zoomend", check);
    return () => { map.off("zoomend", check); };
  }, [map, maxZoom, fallback, !!onFallback]);
  return null;
}
interface CoverageProperties {
  cell_id: string; year_count: number; years: number[];
  vegetation_years: number[]; water_years: number[]; lulc_years: number[]; groundwater_years: number[];
  months: number; aggregated: boolean; covered_cells: number; total_cells: number;
  coverage_pct: number; cached_bounds?: [number, number, number, number];
}
export type CoverageLayer = FeatureCollection<GeoJSONPolygon, CoverageProperties> & { aggregated?: boolean; resolution_km?: number };
const coverageColor = (years: number) => years >= 8 ? "#087f5b" : years >= 4 ? "#ef8624" : years >= 2 ? "#e4b04f" : "#b4a76b";
const coverageShareColor = (percent: number) => percent >= 80 ? "#087f5b" : percent >= 50 ? "#34a47b" : percent >= 20 ? "#f2b84b" : percent >= 5 ? "#f6e7a6" : "#f3f1de";
function CoverageGrid({ coverage, interactive }: { coverage: CoverageLayer; interactive: boolean }) {
  const map = useMap();
  return <GeoJSON key={`coverage-${interactive}-${coverage.aggregated}-${coverage.features.map(feature => `${feature.properties.cell_id}-${feature.properties.year_count}-${feature.properties.coverage_pct}-${feature.properties.cached_bounds?.join(",") ?? ""}-${feature.properties.vegetation_years?.join(",")}-${feature.properties.water_years?.join(",")}-${feature.properties.lulc_years?.join(",")}-${feature.properties.groundwater_years?.join(",")}`).join("|")}`}
    data={coverage} interactive={interactive} style={feature => ({
      color: coverage.aggregated ? "#68766d" : coverageColor(Number(feature?.properties?.year_count ?? 0)),
      weight: coverage.aggregated ? 0.8 : 0.7,
      opacity: coverage.aggregated ? 0.75 : 0.9,
      fillColor: coverage.aggregated ? coverageShareColor(Number(feature?.properties?.coverage_pct ?? 0)) : coverageColor(Number(feature?.properties?.year_count ?? 0)),
      fillOpacity: coverage.aggregated ? 0.68 : 0.34,
    })} onEachFeature={(feature, layer) => {
      const count = Number(feature.properties?.year_count ?? 0);
      if (feature.properties?.aggregated) {
        const covered = Number(feature.properties.covered_cells ?? 0);
        const total = Number(feature.properties.total_cells ?? 0);
        layer.bindTooltip(`${feature.properties.coverage_pct}% of cells cached (${covered}/${total})`, { sticky: true });
      } else {
        const vegetation = Array.isArray(feature.properties?.vegetation_years) ? feature.properties.vegetation_years : [];
        const water = Array.isArray(feature.properties?.water_years) ? feature.properties.water_years : [];
        const lulc = Array.isArray(feature.properties?.lulc_years) ? feature.properties.lulc_years : [];
        const groundwater = Array.isArray(feature.properties?.groundwater_years) ? feature.properties.groundwater_years : [];
        layer.bindTooltip(
          `<b>Average cache status: ${count} years</b><br/>Vegetation: ${vegetation.length} year${vegetation.length === 1 ? "" : "s"}<br/>Surface Water: ${water.length} year${water.length === 1 ? "" : "s"}<br/>Land Cover: ${lulc.length} year${lulc.length === 1 ? "" : "s"}<br/>Groundwater*: ${groundwater.length} year${groundwater.length === 1 ? "" : "s"}<br/>* District request coverage does not guarantee observations.`,
          { sticky: true },
        );
      }
      layer.on("dblclick", event => {
        if (!interactive || !feature.properties.cached_bounds) return;
        L.DomEvent.stopPropagation(event);
        const [west, south, east, north] = feature.properties.cached_bounds;
        map.fitBounds(L.latLngBounds([south, west], [north, east]), { padding: [40, 40] });
      });
    }} />;
}
interface ComparisonLayer { id: string; zIndex: number; left: Overlay | null; right: Overlay | null }
interface ComparisonOverlays { layers: ComparisonLayer[]; position: number }
export interface TerrainOverlay { id: string; label: string; overlay: Overlay; legend: any; visible: boolean }
interface RunoffProperties { id: string; downstream_index: number; contributing_area_km2: number; length_km: number; aoi_length_km: number }
export type RunoffFeature = Feature<LineString | MultiLineString, RunoffProperties>;
interface FlowConfluenceProperties {
  downstream_index: number;
  downstream_value: number;
  significance: number;
  inflowing_cells: number;
}
type FlowConfluenceFeature = Feature<Point, FlowConfluenceProperties>;
export type CatchmentFeature = Feature<GeoJSONPolygon | MultiPolygon, {
  feature_id: string; downstream_index: number; area_km2: number; aoi_area_km2: number;
  aoi_share_pct: number | null; mean_elevation_m: number | null; mean_slope_degrees: number | null;
  upstream_corridors: number; raster_edge_clipped: boolean;
  natural_boundary: Geometry | null; clipped_boundary: Geometry | null;
  full_corridor: LineString;
}>;
interface ContributingAreaDistribution {
  binning?: string;
  min: number; max: number; count: number;
  mean: number; q1: number; median: number; q3: number; p90: number;
  bins: Array<{ start: number; end: number; count: number }>;
}
interface CorridorLengthDistribution {
  binning: string;
  length_basis: string;
  corridor_count: number;
  min_length_km: number | null;
  max_length_km: number | null;
  min_catchment_area_km2: number | null;
  max_catchment_area_km2: number | null;
  bins: Array<{
    index: number;
    start_km: number;
    end_km: number;
    center_km: number;
    corridor_count: number;
    median_catchment_area_km2: number | null;
  }>;
}
export interface RunoffNetwork extends FeatureCollection<LineString | MultiLineString, RunoffProperties> {
  threshold_km2: number;
  threshold_method?: string;
  network_method?: string;
  contributing_area_distribution?: ContributingAreaDistribution;
  corridor_length_distribution?: CorridorLengthDistribution;
  qualified_cells: number;
  longest_corridor?: { aoi_length_km: number; upstream_aoi_area_km2: number } | null;
  confluences?: FlowConfluenceFeature[];
}
export type GroundwaterStationPoint = { station_id: string; station_code: string; color: string; station_name: string; agency: string; latitude: number; longitude: number; distance_km: number; first_year: number; last_year: number; monthly_records: number };
function GroundwaterStationDetails({ station }: { station: GroundwaterStationPoint }) {
  return <div className="groundwater-map-tooltip"><strong>{station.station_name}</strong><div>Station ID: {station.station_code}</div><div>Agency: {station.agency}</div><div>Distance: {station.distance_km.toFixed(2)} km</div><div>Year range: {station.first_year}–{station.last_year}</div><div>Monthly records: {station.monthly_records}</div></div>;
}

function GroundwaterStationLayer({ stations }: { stations: GroundwaterStationPoint[] }) {
  const map = useMap();
  const [expanded, setExpanded] = useState<string | null>(null);
  const groups = useMemo(() => {
    const result = new Map<string, GroundwaterStationPoint[]>();
    for (const station of stations) {
      const key = JSON.stringify([station.latitude, station.longitude]);
      result.set(key, [...(result.get(key) ?? []), station]);
    }
    return result;
  }, [stations]);
  useEffect(() => {
    const collapse = () => setExpanded(null);
    map.on("click zoomstart", collapse);
    return () => { map.off("click zoomstart", collapse); };
  }, [map]);
  useEffect(() => { setExpanded(null); }, [stations]);

  const marker = (station: GroundwaterStationPoint, center: L.LatLngExpression) =>
    <CircleMarker key={station.station_id} center={center} radius={5} bubblingMouseEvents={false} pathOptions={{ color: "#ffffff", weight: 1.5, fillColor: station.color, fillOpacity: 0.95 }}>
      <Tooltip direction="top"><GroundwaterStationDetails station={station} /></Tooltip>
      <Popup><GroundwaterStationDetails station={station} /></Popup>
    </CircleMarker>;

  return <Pane name="groundwaterStations" style={{ zIndex: 620 }}>{[...groups.entries()].map(([key, group]) => {
    const center = L.latLng(group[0].latitude, group[0].longitude);
    if (group.length === 1) return marker(group[0], center);
    if (expanded !== key) return <CircleMarker key={key} center={center} radius={7} bubblingMouseEvents={false}
      pathOptions={{ color: "#ffffff", weight: 1.5, fillColor: group[0].color, fillOpacity: 0.95 }}
      eventHandlers={{ click: () => setExpanded(key) }}>
      <Tooltip direction="top">{group.length} stations at this location; click to expand</Tooltip>
    </CircleMarker>;
    const origin = map.latLngToLayerPoint(center);
    const radius = Math.max(28, group.length * 5);
    return <Fragment key={key}>{group.map((station, index) => {
      const angle = 2 * Math.PI * index / group.length - Math.PI / 2;
      const position = map.layerPointToLatLng(origin.add(L.point(radius * Math.cos(angle), radius * Math.sin(angle))));
      return <Fragment key={station.station_id}>
        <Polyline positions={[center, position]} interactive={false} pathOptions={{ color: "#666", weight: 1 }} />
        {marker(station, position)}
      </Fragment>;
    })}</Fragment>;
  })}</Pane>;
}
interface Props { nav: Box; region: Box; basemap: Basemap; zoomFallback?: Basemap | null; onBasemapChange?: (id: string) => void; aoi: any | null; vegetationOverlay: Overlay | null; waterOverlay: Overlay | null; areaProfileOverlay?: Overlay | null; profileVectors?: { id: string; data: ProfileVector; opacity: number }[]; vectorOverlays?: VectorOverlay[]; groundwaterStations?: GroundwaterStationPoint[] | null; onAreaProfileClick?: (point: { lat: number; lng: number }) => void; terrainOverlays?: TerrainOverlay[]; terrainContours?: any | null; terrainContoursVisible?: boolean; onContourLabelError?: (message: string) => void; runoff?: RunoffNetwork | null; runoffVisible?: boolean; flowSymbolsVisible?: boolean; catchment?: CatchmentFeature | null; runoffKey?: string; selectedRunoffId?: string | null; onSelectRunoff?: (feature: RunoffFeature) => void; onClearRunoff?: () => void; comparison?: ComparisonOverlays | null; onComparisonPositionChange?: (position: number) => void; compareLeftPeriod?: string; compareRightPeriod?: string; boundaryTiles?: BoundaryTileManifest | null; boundariesVisible?: boolean; boundariesInteractive?: boolean; onBoundaryTileError?: (message: string) => void; coverage?: CoverageLayer | null; draw: DrawState; dispatch: (e: DrawEvent) => void; onMap: (m: L.Map) => void; searchLocation?: SearchLocation | null; markerVisible?: boolean }

interface PreparedFlowPath {
  feature: RunoffFeature;
  pathIndex: number;
  coordinates: number[][];
  bounds: L.LatLngBounds;
}

function prepareFlowPaths(network: RunoffNetwork): PreparedFlowPath[] {
  return network.features.flatMap(feature => {
    const paths = feature.geometry.type === "LineString"
      ? [feature.geometry.coordinates]
      : feature.geometry.coordinates;
    return paths.map((coordinates, pathIndex) => {
      let south = Infinity;
      let west = Infinity;
      let north = -Infinity;
      let east = -Infinity;
      for (const [lng, lat] of coordinates) {
        south = Math.min(south, lat);
        west = Math.min(west, lng);
        north = Math.max(north, lat);
        east = Math.max(east, lng);
      }
      return { feature, pathIndex, coordinates, bounds: L.latLngBounds([south, west], [north, east]) };
    });
  });
}

function arrowCandidatesForPath(
  feature: RunoffFeature,
  coordinates: number[][],
  pathIndex: number,
  threshold: number,
  map: L.Map,
  limits: { minX: number; minY: number; maxX: number; maxY: number },
): FlowArrowCandidate[] {
  const value = feature.properties.contributing_area_km2;
  const width = runoffAreaWidth(value, threshold, map.getZoom());
  const size = Math.max(3.6, 1.7 * width);
  const points = coordinates.map(([lng, lat]) => map.latLngToContainerPoint([lat, lng]));
  return flowArrowCandidates(points, feature.properties.id, pathIndex, value, size, limits);
}

function FlowSymbolLayer({ network, range }: { network: RunoffNetwork; range: { min: number; max: number } | null }) {
  const map = useMap();
  const [symbols, setSymbols] = useState<PlacedFlowSymbol[]>([]);
  const paths = useMemo(() => prepareFlowPaths(network), [network]);
  useEffect(() => {
    let frame = 0;
    const update = () => {
      const size = map.getSize();
      const margin = 80;
      const viewport = { minX: -margin, minY: -margin, maxX: size.x + margin, maxY: size.y + margin };
      const geographicViewport = L.latLngBounds(
        map.containerPointToLatLng([-margin, -margin]),
        map.containerPointToLatLng([size.x + margin, size.y + margin]),
      );
      const arrows = paths.filter(path => path.bounds.intersects(geographicViewport))
        .flatMap(path => arrowCandidatesForPath(
          path.feature, path.coordinates, path.pathIndex, network.threshold_km2, map, viewport,
        ));
      const confluences: FlowConfluenceCandidate[] = (network.confluences ?? [])
        .filter(feature => geographicViewport.contains([feature.geometry.coordinates[1], feature.geometry.coordinates[0]]))
        .map(feature => {
        const point = map.latLngToContainerPoint([feature.geometry.coordinates[1], feature.geometry.coordinates[0]]);
        const radius = Math.max(1, 0.5 * runoffAreaWidth(
          feature.properties.downstream_value, network.threshold_km2, map.getZoom(),
        ) + 1.5);
        return {
          id: String(feature.properties.downstream_index),
          x: point.x, y: point.y, radius,
          value: feature.properties.downstream_value,
          significance: feature.properties.significance,
          inflowingCells: feature.properties.inflowing_cells,
        };
      });
      setSymbols(placeFlowSymbols(arrows, confluences, viewport));
    };
    const schedule = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(update);
    };
    map.on("moveend zoomend resize viewreset", schedule);
    update();
    return () => {
      map.off("moveend zoomend resize viewreset", schedule);
      cancelAnimationFrame(frame);
    };
  }, [map, network, paths, range]);

  return <>{symbols.map(symbol => {
    const position = map.containerPointToLatLng([symbol.x, symbol.y]);
    const color = runoffAreaColor(symbol.value, range);
    if (symbol.kind === "confluence") return <CircleMarker key={`confluence-${symbol.id}`} center={position}
      radius={symbol.radius} interactive={false}
      pathOptions={{ color, weight: Math.max(0.3, symbol.radius * 0.3), fillColor: "#fff", fillOpacity: 1 }} />;
    const diameter = symbol.size * 2;
    const html = `<svg xmlns="http://www.w3.org/2000/svg" width="${diameter}" height="${diameter}" viewBox="0 0 16 12" style="transform:rotate(${symbol.angle}rad);overflow:visible"><path d="M2 2l4 4-4 4M8 2l4 4-4 4" fill="none" stroke="#fff" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/><path d="M2 2l4 4-4 4M8 2l4 4-4 4" fill="none" stroke="${color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
    return <Marker key={`arrow-${symbol.id}`} position={position} interactive={false}
      icon={L.divIcon({ className: "flow-direction-arrow", html, iconSize: [diameter, diameter], iconAnchor: [diameter / 2, diameter / 2] })} />;
  })}</>;
}

export default function MapView({ nav, region, basemap, zoomFallback = null, onBasemapChange, aoi, vegetationOverlay, waterOverlay, areaProfileOverlay = null, profileVectors = [], vectorOverlays = [], groundwaterStations = null, onAreaProfileClick, terrainOverlays = [], terrainContours = null, terrainContoursVisible = false, onContourLabelError, runoff = null, runoffVisible = true, flowSymbolsVisible = false, catchment = null, runoffKey = "", selectedRunoffId = null, onSelectRunoff, onClearRunoff, comparison = null, onComparisonPositionChange, compareLeftPeriod = "", compareRightPeriod = "", boundaryTiles = null, boundariesVisible = true, boundariesInteractive = true, onBoundaryTileError, coverage = null, draw, dispatch, onMap, searchLocation = null, markerVisible = true }: Props) {
  const ring = draw.vertices.map(v => [v.lat, v.lng] as [number, number]);
  const live = draw.hover && draw.phase === "drawing" ? [...ring, [draw.hover.lat, draw.hover.lng] as [number, number]] : ring;
  const rect = draw.phase === "dragging" && draw.start && draw.current ? rectPolygon(draw.start, draw.current).coordinates[0].map(([x, y]) => [y, x] as [number, number]) : null;
  const sub = basemap.subdomains ? basemap.subdomains.split("") : [];
  const runoffRange = useMemo(() => runoff ? runoffAreaRange(runoff) : null, [runoff]);
  const selectedRunoff = runoff?.features.find(feature => feature.properties.id === selectedRunoffId);
  return (
    <MapContainer center={[(region[1] + region[3]) / 2, (region[0] + region[2]) / 2]} zoom={9} maxZoom={basemap.max_zoom} zoomSnap={0.5} style={{ height: "100%" }}>
      <TileLayer key={basemap.id} attribution={basemap.attribution} url={basemap.url} subdomains={sub.length ? sub : "abc"} maxZoom={basemap.max_zoom} />
      <BasemapZoom maxZoom={basemap.max_zoom} fallback={zoomFallback} onFallback={onBasemapChange} />
      <Limits nav={nav} region={region} searchLocation={searchLocation} /><DrawController state={draw} dispatch={dispatch} /><Expose onMap={onMap} /><InvalidateOnResize />
      <ClearRunoffOnMapClick enabled={draw.tool === "none" && !!selectedRunoffId} onClear={onClearRunoff} />
      <AreaProfileMapClick enabled={draw.tool === "none" && (!!areaProfileOverlay || !!comparison?.layers.some(layer => layer.id === "area_profile" && (layer.left || layer.right)))} onClick={onAreaProfileClick} />
      
      
      {vegetationOverlay && <Pane name="vegetationRaster" style={{ zIndex: 400 }}><ImageOverlay key={vegetationOverlay.url} url={vegetationOverlay.url} bounds={vegetationOverlay.bounds} opacity={vegetationOverlay.opacity} /></Pane>}
      {waterOverlay && <Pane name="waterRaster" style={{ zIndex: 405 }}><ImageOverlay key={waterOverlay.url} url={waterOverlay.url} bounds={waterOverlay.bounds} opacity={waterOverlay.opacity} /></Pane>}
      {areaProfileOverlay && <Pane name="areaProfileRaster" style={{ zIndex: 408 }}><ImageOverlay key={areaProfileOverlay.url} url={areaProfileOverlay.url} bounds={areaProfileOverlay.bounds} opacity={areaProfileOverlay.opacity} /></Pane>}
      {profileVectors.map((layer, index) => <Pane key={layer.id} name={`profile-vector-${layer.id}`} style={{ zIndex: 409 + index, pointerEvents: "none" }}>
        <GeoJSON data={layer.data} interactive={false} style={feature => ({
          stroke: false, fillColor: feature?.properties?.color, fillOpacity: layer.opacity,
        })} />
      </Pane>)}
      {!!groundwaterStations?.length && <GroundwaterStationLayer stations={groundwaterStations} />}
      {terrainOverlays.filter(layer => layer.visible && layer.id !== "hillshade").map((layer, index) => <Pane key={layer.id} name={`terrain-${layer.id}`} style={{ zIndex: 412 + index }}>
        <ImageOverlay url={layer.overlay.url} bounds={layer.overlay.bounds} opacity={layer.overlay.opacity} />
      </Pane>)}
      {/* Center the 45° flat-ground illumination before enhancing contrast. */}
      {terrainOverlays.filter(layer => layer.visible && layer.id === "hillshade").map(layer => <Pane key={layer.id} name="terrain-hillshade" style={{ zIndex: 417, mixBlendMode: "soft-light", filter: "brightness(0.707) contrast(6)", pointerEvents: "none" }}>
        <ImageOverlay url={layer.overlay.url} bounds={layer.overlay.bounds} opacity={layer.overlay.opacity} />
      </Pane>)}
      {terrainContoursVisible && terrainContours && <Pane name="terrainContours" style={{ zIndex: 418 }}>
        <GeoJSON data={terrainContours} interactive={false} style={{ color: "#ffffff", weight: 2, opacity: 0.85 }} />
        <GeoJSON data={terrainContours} style={{ color: "#5e470e", weight: 1.1, opacity: 0.75 }} />
      </Pane>}
      {terrainContoursVisible && terrainContours && <Pane name="terrainContourLabels" style={{ zIndex: 419, pointerEvents: "none" }}>
        <Suspense fallback={null}><ContourLabels contours={terrainContours} onError={onContourLabelError} /></Suspense>
      </Pane>}
      <Pane name="terrainCatchmentTooltip" style={{ zIndex: 1300, pointerEvents: "none" }} />
      {runoffVisible && catchment && selectedRunoff && catchment.properties.feature_id === selectedRunoff.properties.id && <Pane name="terrainCatchment" style={{ zIndex: 416 }}>
        <GeoJSON key={`${runoffKey}-${catchment.properties.feature_id}-fill`} data={catchment} interactive={draw.tool === "none"}
          style={{ stroke: false, fillColor: "#f5a43a", fillOpacity: 0.3 }}>
          <Tooltip pane="terrainCatchmentTooltip" className="catchment-tooltip" sticky direction="top">
            <table aria-label="Corridor and catchment">
              <thead><tr><th scope="col"></th><th scope="col">Total</th><th scope="col">Within AOI</th></tr></thead>
              <tbody>
                <tr><th scope="row">Corridor ID</th><td colSpan={2}>{catchment.properties.feature_id}</td></tr>
                <tr><th scope="row">Corridor length</th><td>{formatMeasurement(selectedRunoff.properties.length_km, 3)} km</td>
                  <td>{formatMeasurement(selectedRunoff.properties.aoi_length_km, 3)} km</td></tr>
                <tr><th scope="row">Catchment area</th><td>{formatMeasurement(catchment.properties.area_km2, 3)} km²</td>
                  <td>{formatMeasurement(catchment.properties.aoi_area_km2, 3)} km²</td></tr>
                <tr><th scope="row">Upstream mapped corridors</th><td colSpan={2}>{catchment.properties.upstream_corridors}</td></tr>
                <tr><th scope="row">Share of analysis AOI</th><td colSpan={2}>{catchment.properties.aoi_share_pct == null ? "Unavailable" : `${formatMeasurement(catchment.properties.aoi_share_pct)}%`}</td></tr>
                <tr><th scope="row">Mean elevation</th><td colSpan={2}>{catchment.properties.mean_elevation_m == null ? "Unavailable" : `${formatMeasurement(catchment.properties.mean_elevation_m, 1)} m`}</td></tr>
                <tr><th scope="row">Mean slope</th><td colSpan={2}>{catchment.properties.mean_slope_degrees == null ? "Unavailable" : `${formatMeasurement(catchment.properties.mean_slope_degrees, 1)}°`}</td></tr>
              </tbody>
            </table>

            {catchment.properties.raster_edge_clipped && <p>Boundary reaches the raster or NoData edge</p>}
          </Tooltip>
        </GeoJSON>
        {catchment.properties.natural_boundary && <GeoJSON key={`${runoffKey}-${catchment.properties.feature_id}-natural`}
          data={catchment.properties.natural_boundary} interactive={false}
          style={{ color: "#b65e13", weight: 2, opacity: 0.9 }} />}
        {catchment.properties.clipped_boundary && <GeoJSON key={`${runoffKey}-${catchment.properties.feature_id}-clipped`}
          data={catchment.properties.clipped_boundary} interactive={false}
          style={{ color: "#b606d9", weight: 3, opacity: 1, dashArray: "6 4" }} />}
      </Pane>}
      {runoff && runoffVisible && <Pane name="terrainRunoff" style={{ zIndex: 420 }}>
        <GeoJSON key={`${runoffKey}-${draw.tool === "none"}`} data={runoff} interactive={draw.tool === "none"}
          style={feature => ({
            color: runoffAreaColor(feature?.properties?.contributing_area_km2, runoffRange),
            weight: runoffAreaWidth(feature?.properties?.contributing_area_km2, runoff.threshold_km2),
            opacity: 0.95,
          })}
          onEachFeature={(feature, layer) => {
            layer.on("click", event => {
              L.DomEvent.stopPropagation(event);
              onSelectRunoff?.(feature as RunoffFeature);
            });
          }} />
      </Pane>}
      {runoff && runoffVisible && flowSymbolsVisible && <Pane name="terrainFlowSymbols" style={{ zIndex: 422, pointerEvents: "none" }}>
        <FlowSymbolLayer network={runoff} range={runoffRange} />
      </Pane>}
      {runoffVisible && selectedRunoff && <Pane name="terrainSelectedRunoff" style={{ zIndex: 421, pointerEvents: "none" }}>
        <GeoJSON key={`${runoffKey}-${selectedRunoffId}-${catchment ? "full" : "visible"}-line`}
          data={catchment?.properties.feature_id === selectedRunoffId ? catchment.properties.full_corridor : selectedRunoff.geometry}
          interactive={false} style={{ color: "#ffe44d", weight: 3, opacity: 0.95 }} />
      </Pane>}
      {vectorOverlays.filter(layer => layer.visible).map(layer => <VectorOverlayLayer key={layer.id} layer={layer}
        zIndex={430 + vectorOverlays.indexOf(layer)} interactive={draw.tool === "none"} />)}
      {/* Vector overlays draw on a <canvas>, which swallows pointer events for everything beneath it,
          so the coverage grid needs its own pane above them for its hover tooltips to fire. */}
      {coverage && <Pane name="dataCoverage" style={{ zIndex: 430 + vectorOverlays.length }}>
        <CoverageGrid coverage={coverage} interactive={draw.tool === "none"} />
      </Pane>}
      {comparison && <>
        {comparison.layers.map(layer => <Fragment key={layer.id}>
          {layer.left && <Pane name={`compare-${layer.id}-left`} style={{ zIndex: layer.zIndex }}><ImageOverlay key={layer.left.url} url={layer.left.url} bounds={layer.left.bounds} opacity={layer.left.opacity} /></Pane>}
          {layer.right && <Pane name={`compare-${layer.id}-right`} style={{ zIndex: layer.zIndex }}><ImageOverlay key={layer.right.url} url={layer.right.url} bounds={layer.right.bounds} opacity={layer.right.opacity} /></Pane>}
        </Fragment>)}
        {comparison.layers.length > 0 && <ComparePaneClip position={comparison.position} layers={comparison.layers} />}
        {comparison.layers.some(layer => layer.left && layer.right) && onComparisonPositionChange && <ComparisonDivider position={comparison.position} leftPeriod={compareLeftPeriod} rightPeriod={compareRightPeriod} onPositionChange={onComparisonPositionChange} />}
      </>}
      {boundaryTiles && <Pane name="adminBoundaries" style={{ zIndex: 410, pointerEvents: "none" }}>
        <Suspense fallback={null}>
          <AdministrativeBoundaryTiles manifest={boundaryTiles} visible={boundariesVisible} interactive={boundariesInteractive} onError={message => onBoundaryTileError?.(message)} />
        </Suspense>
      </Pane>}
      <Pane name="adminDrawing" style={{ zIndex: 420 }}>
        {aoi && <GeoJSON key={JSON.stringify(aoi).length + ":" + JSON.stringify(aoi).slice(-24)} data={aoi} style={{ color: "#0f3d2a", weight: 2.2, fill: false }} />}
        {rect && <Polygon positions={rect} pathOptions={{ color: "#c26a00", weight: 2, fillOpacity: 0.1 }} />}
        {draw.tool === "polygon" && live.length > 1 && (live.length > 2 ? <Polygon positions={live} pathOptions={{ color: "#c26a00", weight: 2, fillOpacity: 0.1, dashArray: "4 4" }} /> : <Polyline positions={live} pathOptions={{ color: "#c26a00", weight: 2 }} />)}
        {draw.vertices.map((v, i) => <CircleMarker key={i} center={[v.lat, v.lng]} radius={4} pathOptions={{ color: "#c26a00", fillOpacity: 1 }} />)}
      </Pane>
      {searchLocation && markerVisible && <SearchMarker location={searchLocation} />}
    </MapContainer>
  );
}
