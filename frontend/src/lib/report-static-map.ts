import { flowArrowCandidates, placeFlowSymbols } from "./flow-symbol-placement";
import { runoffAreaColor, runoffAreaRange, runoffAreaWidth } from "./runoff";
import type { CatchmentFeature, RunoffNetwork } from "../components/MapView";
import { SvgContext } from "./svg-context";

type Row = Record<string, any>;
export type ReportMapContext = {
  bounds: [number, number, number, number];
  outlines: Record<string, Row[]>;
  insets: Record<string, Row[]>;
  warnings: string[];
};
type Basemap = { url: string; attribution: string; max_zoom?: number; subdomains?: string };
export type ReportMapMarker = { lon: number; lat: number; label: string };
type Point = [number, number];

const WIDTH = 1280, HEIGHT = 1280, TILE = 256;
const EQUATOR_M = 40075016.686;
export function isMappableStation(station: Row): boolean {
  return Number.isFinite(station.longitude) && Number.isFinite(station.latitude)
    && Math.abs(station.longitude) <= 180 && Math.abs(station.latitude) <= 85.05112878;
}
function mercator(lon: number, lat: number): Point {
  const clamped = Math.max(-85.05112878, Math.min(85.05112878, lat));
  const sin = Math.sin(clamped * Math.PI / 180);
  return [(lon + 180) / 360, (1 - Math.log((1 + sin) / (1 - sin)) / (2 * Math.PI)) / 2];
}

function frame(bounds: ReportMapContext["bounds"], stations: Row[] = []) {
  let [west, south, east, north] = bounds;
  for (const station of stations) {
    if (isMappableStation(station)) {
      west = Math.min(west, station.longitude); east = Math.max(east, station.longitude);
      south = Math.min(south, station.latitude); north = Math.max(north, station.latitude);
    }
  }
  const [left, top] = mercator(west, north), [right, bottom] = mercator(east, south);
  const cx = (left + right) / 2, cy = (top + bottom) / 2;
  const width = Math.max(right - left, (bottom - top) * WIDTH / HEIGHT, 0.000001) * (stations.length ? 1.05 : 1);
  const height = width * HEIGHT / WIDTH;
  return { left: cx - width / 2, top: cy - height / 2, width, height };
}

function loadImage(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.crossOrigin = "anonymous";
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("A map image could not be loaded."));
    image.src = src;
  });
}

function pathGeometry(ctx: CanvasRenderingContext2D, geometry: Row | undefined, project: (point: Point) => Point) {
  if (!geometry) return;
  if (geometry.type === "FeatureCollection") {
    geometry.features.forEach((feature: Row) => pathGeometry(ctx, feature, project)); return;
  }
  if (geometry.type === "Feature") { pathGeometry(ctx, geometry.geometry, project); return; }
  if (geometry.type === "GeometryCollection") {
    geometry.geometries.forEach((item: Row) => pathGeometry(ctx, item, project)); return;
  }
  const line = (points: Point[], close: boolean) => {
    points.forEach((point, index) => {
      const [x, y] = project(point);
      if (index === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    if (close) ctx.closePath();
  };
  const c = geometry.coordinates;
  if (geometry.type === "Polygon") c.forEach((ring: Point[]) => line(ring, true));
  else if (geometry.type === "MultiPolygon") c.forEach((polygon: Point[][]) => polygon.forEach(ring => line(ring, true)));
  else if (geometry.type === "LineString") line(c, false);
  else if (geometry.type === "MultiLineString") c.forEach((part: Point[]) => line(part, false));
}

function paint(ctx: CanvasRenderingContext2D, geometry: Row, project: (point: Point) => Point, stroke: string, width: number, fill?: string) {
  ctx.beginPath(); pathGeometry(ctx, geometry, project);
  if (fill) { ctx.fillStyle = fill; ctx.fill("evenodd"); }
  ctx.strokeStyle = stroke; ctx.lineWidth = width; ctx.stroke();
}

function paintVillageBoundary(ctx: CanvasRenderingContext2D, feature: Row, project: (point: Point) => Point) {
  ctx.beginPath();
  pathGeometry(ctx, feature, project);
  if (typeof ctx.setLineDash === "function") {
    ctx.setLineDash([18, 12]);
    ctx.lineDashOffset = 0;
  }
  ctx.strokeStyle = "#fff";
  ctx.lineWidth = 9;
  ctx.stroke();
  if (typeof ctx.setLineDash === "function") {
    ctx.setLineDash([18, 12]);
    ctx.lineDashOffset = 15;
  }
  ctx.strokeStyle = "#111";
  ctx.lineWidth = 5;
  ctx.stroke();
  if (typeof ctx.setLineDash === "function") ctx.setLineDash([]);
  ctx.lineDashOffset = 0;
}

function pointInRing(point: Point, ring: Point[]): boolean {
  let inside = false;
  for (let index = 0, previous = ring.length - 1; index < ring.length; previous = index++) {
    const [xi, yi] = ring[index], [xj, yj] = ring[previous];
    if ((yi > point[1]) !== (yj > point[1]) &&
        point[0] < (xj - xi) * (point[1] - yi) / ((yj - yi) || Number.EPSILON) + xi) inside = !inside;
  }
  return inside;
}

function clipToMap(ring: Point[]): Point[] {
  let result = ring;
  for (const [axis, limit, keepGreater] of [[0, 0, true], [0, WIDTH, false], [1, 0, true], [1, HEIGHT, false]] as const) {
    const input = result;
    result = [];
    if (!input.length) break;
    let previous = input[input.length - 1];
    let previousInside = keepGreater ? previous[axis] >= limit : previous[axis] <= limit;
    for (const current of input) {
      const currentInside = keepGreater ? current[axis] >= limit : current[axis] <= limit;
      if (currentInside !== previousInside) {
        const ratio = (limit - previous[axis]) / (current[axis] - previous[axis]);
        result.push([previous[0] + ratio * (current[0] - previous[0]), previous[1] + ratio * (current[1] - previous[1])]);
      }
      if (currentInside) result.push(current);
      previous = current;
      previousInside = currentInside;
    }
  }
  return result;
}

function ringCentroid(ring: Point[]) {
  let twiceArea = 0, x = 0, y = 0;
  for (let index = 0; index < ring.length; index++) {
    const [x1, y1] = ring[index], [x2, y2] = ring[(index + 1) % ring.length];
    const cross = x1 * y2 - x2 * y1;
    twiceArea += cross; x += (x1 + x2) * cross; y += (y1 + y2) * cross;
  }
  if (Math.abs(twiceArea) < 1e-8) return null;
  return { area: Math.abs(twiceArea) / 2, point: [x / (3 * twiceArea), y / (3 * twiceArea)] as Point };
}

function visibleVillage(feature: Row, project: (point: Point) => Point) {
  const geometry = feature.type === "Feature" ? feature.geometry : feature;
  if (!geometry) return null;
  const polygons = geometry.type === "Polygon" ? [geometry.coordinates]
    : geometry.type === "MultiPolygon" ? geometry.coordinates : [];
  let largest: { rings: Point[][]; clipped: Point[][]; center: Point; area: number } | null = null;
  for (const polygon of polygons) {
    const rings = (polygon as Point[][]).map(ring => ring.map(project));
    const clipped = rings.map(clipToMap);
    const exterior = ringCentroid(clipped[0] ?? []);
    if (!exterior) continue;
    let area = exterior.area, x = exterior.point[0] * area, y = exterior.point[1] * area;
    for (const hole of clipped.slice(1)) {
      const interior = ringCentroid(hole);
      if (!interior) continue;
      area -= interior.area; x -= interior.point[0] * interior.area; y -= interior.point[1] * interior.area;
    }
    if (area > 1e-8 && (!largest || area > largest.area))
      largest = { rings, clipped, center: [x / area, y / area], area };
  }
  return largest;
}

export async function renderReportMap(options: {
  geometry: Row; context: ReportMapContext; basemap: Basemap; src?: string; hillshadeSrc?: string;
  opacity: number; stations: Row[]; vector?: Row; contours?: Row; runoff?: RunoffNetwork; catchment?: CatchmentFeature | null; overview?: boolean;
  /** Numbered discs (navy with a white ring) drawn as vectors on top of everything. */
  markers?: ReportMapMarker[];
}): Promise<{ image: string; overlay: string; legend: any; extentWidthM: number; warnings: string[] }> {
  const { geometry, context, basemap, stations, vector, runoff, catchment, overview } = options;
  const canvas = document.createElement("canvas"); canvas.width = WIDTH; canvas.height = HEIGHT;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Map image rendering is unavailable.");
  const f = frame(context.bounds, stations);
  const project = ([lon, lat]: Point): Point => {
    const [x, y] = mercator(lon, lat);
    return [(x - f.left) / f.width * WIDTH, (y - f.top) / f.height * HEIGHT];
  };
  const zoom = Math.max(0, Math.min(basemap.max_zoom ?? 18, Math.floor(Math.log2(WIDTH / (TILE * f.width)))));
  const count = 2 ** zoom, minX = Math.floor(f.left * count), maxX = Math.floor((f.left + f.width) * count);
  const minY = Math.max(0, Math.floor(f.top * count)), maxY = Math.min(count - 1, Math.floor((f.top + f.height) * count));
  const tiles: Array<Promise<{ image: HTMLImageElement; x: number; y: number }>> = [];
  for (let x = minX; x <= maxX; x++) for (let y = minY; y <= maxY; y++) {
    const tileX = ((x % count) + count) % count;
    const subdomains = basemap.subdomains || "abc";
    const url = basemap.url.replace("{z}", String(zoom)).replace("{x}", String(tileX)).replace("{y}", String(y))
      .replace("{s}", subdomains[(tileX + y) % subdomains.length]).replace("{r}", "");
    tiles.push(loadImage(url).then(image => ({ image, x, y })));
  }
  const loaded = await Promise.all(tiles);
  ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, WIDTH, HEIGHT);
  ctx.save(); ctx.beginPath(); ctx.rect(0, 0, WIDTH, HEIGHT); ctx.clip();
  ctx.fillStyle = "#eef1ee"; ctx.fillRect(0, 0, WIDTH, HEIGHT);
  ctx.globalAlpha = options.opacity;
  for (const tile of loaded) {
    ctx.drawImage(tile.image, (tile.x / count - f.left) / f.width * WIDTH,
      (tile.y / count - f.top) / f.height * HEIGHT, WIDTH / (count * f.width) + 1, HEIGHT / (count * f.height) + 1);
  }
  ctx.globalAlpha = 1;
  let legend: any = null;
  const warnings: string[] = [];
  const drawPreview = async (src: string, hillshade: boolean) => {
    const response = await fetch(src);
    if (!response.ok) throw new Error("The thematic map layer is unavailable.");
    const raw = JSON.parse(response.headers.get("X-Bounds") || "null");
    const layerLegend = JSON.parse(response.headers.get("X-Legend") || "null");
    const b = Array.isArray(raw) && raw.length === 2 ? raw : Array.isArray(raw) && raw.length === 4 ? [[raw[1], raw[0]], [raw[3], raw[2]]] : null;
    if (!b || !Array.isArray(b[0]) || !Array.isArray(b[1]) || b[0].length !== 2 || b[1].length !== 2
        || !b.flat().every(Number.isFinite) || b[0][0] >= b[1][0] || b[0][1] >= b[1][1]) {
      throw new Error("The thematic map has no valid geographic bounds.");
    }
    const url = URL.createObjectURL(await response.blob());
    try {
      const image = await loadImage(url), [x1, y1] = project([b[0][1], b[1][0]]), [x2, y2] = project([b[1][1], b[0][0]]);
      ctx.save();
      try {
        if (hillshade) {
          ctx.globalCompositeOperation = "soft-light";
          ctx.filter = "brightness(0.707) contrast(6)";
        }
        ctx.drawImage(image, x1, y1, x2 - x1, y2 - y1);
      } finally { ctx.restore(); }
    } finally { URL.revokeObjectURL(url); }
    return layerLegend;
  };
  if (options.src) legend = await drawPreview(options.src, false);
  if (options.hillshadeSrc) {
    try { await drawPreview(options.hillshadeSrc, true); }
    catch (reason) {
      warnings.push(`Hillshade unavailable: ${reason instanceof Error ? reason.message : "The hillshade layer could not be loaded."}`);
    }
  }
  // Rasters end here. Everything below is a vector and goes to an SVG stacked over the raster image,
  // so outlines, lines, symbols and labels stay sharp at any size and in the PDF.
  ctx.restore();
  const vctx = new SvgContext(WIDTH, HEIGHT) as unknown as CanvasRenderingContext2D;
  if (options.contours) {
    vctx.save();
    try {
      vctx.globalAlpha = 0.85;
      paint(vctx, options.contours, project, "#ffffff", 8);
      vctx.globalAlpha = 0.75;
      paint(vctx, options.contours, project, "#5e470e", 4.4);
    } finally { vctx.restore(); }
  }
  if (vector) for (const feature of vector.features ?? []) paint(vctx, feature, project, "#ffffff", 1, feature.properties?.color || "#668866");
  if (runoff) {
    const scale = 4;
    const displayZoom = zoom - Math.log2(scale);
    const range = runoffAreaRange(runoff);
    if (catchment) {
      vctx.beginPath(); pathGeometry(vctx, catchment, project);
      vctx.fillStyle = "rgba(245,164,58,0.3)"; vctx.fill("evenodd");
      if (catchment.properties.natural_boundary)
        paint(vctx, catchment.properties.natural_boundary, project, "#b65e13", 1.3 * scale);
      if (catchment.properties.clipped_boundary) {
        vctx.setLineDash([6 * scale, 4 * scale]);
        paint(vctx, catchment.properties.clipped_boundary, project, "#b606d9", 2 * scale);
        vctx.setLineDash([]);
      }
    }
    for (const feature of runoff.features) {
      const value = feature.properties.contributing_area_km2;
      paint(vctx, feature, project, runoffAreaColor(value, range),
        runoffAreaWidth(value, runoff.threshold_km2, displayZoom) * scale * 0.55);
    }
    if (catchment) paint(vctx, catchment.properties.full_corridor, project, "#ffe44d", 2 * scale);
    const viewport = { minX: 0, minY: 0, maxX: WIDTH / scale, maxY: HEIGHT / scale };
    const arrows = runoff.features.flatMap(feature => {
      const paths = feature.geometry.type === "LineString" ? [feature.geometry.coordinates] : feature.geometry.coordinates;
      const value = feature.properties.contributing_area_km2;
      const size = Math.max(3.6, 1.7 * runoffAreaWidth(value, runoff.threshold_km2, displayZoom));
      return paths.flatMap((path, index) => flowArrowCandidates(path.map(coordinate => {
        const [x, y] = project([coordinate[0], coordinate[1]]);
        return { x: x / scale, y: y / scale };
      }), feature.properties.id, index, value, size, viewport));
    });
    const confluences = (runoff.confluences ?? []).map(feature => {
      const [x, y] = project([feature.geometry.coordinates[0], feature.geometry.coordinates[1]]);
      const value = feature.properties.downstream_value;
      return { id: String(feature.properties.downstream_index), x: x / scale, y: y / scale,
        radius: Math.max(1, 0.5 * runoffAreaWidth(value, runoff.threshold_km2, displayZoom) + 1.5),
        value, significance: feature.properties.significance, inflowingCells: feature.properties.inflowing_cells };
    });
    for (const symbol of placeFlowSymbols(arrows, confluences, viewport)) {
      const color = runoffAreaColor(symbol.value, range);
      if (symbol.kind === "confluence") {
        vctx.beginPath(); vctx.arc(symbol.x * scale, symbol.y * scale, symbol.radius * scale, 0, Math.PI * 2);
        vctx.fillStyle = "#fff"; vctx.fill();
        vctx.strokeStyle = color; vctx.lineWidth = Math.max(0.3, symbol.radius * 0.3) * scale; vctx.stroke();
      } else {
        const cosine = Math.cos(symbol.angle), sine = Math.sin(symbol.angle);
        const point = (x: number, y: number) => {
          const dx = (x - 8) * symbol.size / 8, dy = (y - 6) * symbol.size / 6;
          return [(symbol.x + dx * cosine - dy * sine) * scale, (symbol.y + dx * sine + dy * cosine) * scale] as Point;
        };
        vctx.beginPath();
        for (const offset of [2, 8]) {
          const start = point(offset, 2), middle = point(offset + 4, 6), end = point(offset, 10);
          vctx.moveTo(...start); vctx.lineTo(...middle); vctx.lineTo(...end);
        }
        vctx.lineCap = "round"; vctx.lineJoin = "round";
        vctx.strokeStyle = "#fff"; vctx.lineWidth = symbol.size * scale / 2; vctx.stroke();
        vctx.strokeStyle = color; vctx.lineWidth = symbol.size * scale / 4; vctx.stroke();
      }
    }
  }
  if (overview) {
    for (const level of ["subdistrict", "district", "state"]) {
      for (const feature of context.outlines[level] ?? []) paint(vctx, feature, project, "#ffffff", level === "state" ? 3 : 1.5);
    }
    for (const feature of context.outlines.village ?? []) paintVillageBoundary(vctx, feature, project);
    const villageNames = new Set<string>();
    const occupiedLabels: Array<{ left: number; top: number; right: number; bottom: number }> = [];
    for (const feature of context.outlines.village ?? []) {
      if (!feature.properties?.selected) continue;
      const name = String(feature.properties.name ?? "").trim();
      if (!name || villageNames.has(name)) continue;
      const visible = visibleVillage(feature, project);
      if (!visible) continue;

      vctx.save();
      vctx.font = "700 30px sans-serif";
      const maxLabelWidth = 300;
      const words = name.split(/\s+/);
      const lines: string[] = [];
      let line = "";
      for (const word of words) {
        const next = line ? `${line} ${word}` : word;
        const width = typeof vctx.measureText === "function" ? vctx.measureText(next).width : next.length * 11;
        if (line && width > maxLabelWidth) {
          lines.push(line);
          line = word;
        } else {
          line = next;
        }
      }
      if (line) lines.push(line);

      const lineHeight = 34;
      const labelWidth = Math.max(...lines.map(text =>
        typeof vctx.measureText === "function" ? vctx.measureText(text).width : text.length * 11)) + 18;
      const labelHeight = lines.length * lineHeight + 14;
      const ring = visible.clipped[0];
      const minY = Math.min(...ring.map(item => item[1])), maxY = Math.max(...ring.map(item => item[1]));
      const inside = (point: Point) => pointInRing(point, visible.rings[0]) &&
        !visible.rings.slice(1).some(hole => pointInRing(point, hole));
      const candidates: Point[] = [];
      if (inside(visible.center)) candidates.push(visible.center);
      const addScanline = (y: number) => {
        const crossings: number[] = [];
        for (const part of visible.clipped) {
          for (let index = 0, previous = part.length - 1; index < part.length; previous = index++) {
            const [x1, y1] = part[previous], [x2, y2] = part[index];
            if ((y1 > y) !== (y2 > y)) crossings.push(x1 + (y - y1) * (x2 - x1) / (y2 - y1));
          }
        }
        crossings.sort((a, b) => a - b);
        for (let index = 1; index < crossings.length; index++) {
          const left = crossings[index - 1], right = crossings[index];
          if (right <= left) continue;
          const safeLeft = Math.max(left + 0.001, labelWidth / 2 + 8);
          const safeRight = Math.min(right - 0.001, WIDTH - labelWidth / 2 - 8);
          const x = safeLeft <= safeRight
            ? Math.max(safeLeft, Math.min(safeRight, visible.center[0]))
            : (left + right) / 2;
          if (inside([x, y])) candidates.push([x, y]);
        }
      };
      addScanline(visible.center[1]);
      for (let yi = 1; yi <= 8; yi++) addScanline(minY + (maxY - minY) * yi / 9);
      if (!candidates.length) {
        for (let index = 0; index < ring.length && !candidates.length; index++)
          addScanline((ring[index][1] + ring[(index + 1) % ring.length][1]) / 2);
      }
      candidates.sort((a, b) => Math.hypot(a[0] - visible.center[0], a[1] - visible.center[1]) -
        Math.hypot(b[0] - visible.center[0], b[1] - visible.center[1]));

      let best: Point | null = null;
      let bestOverlap = Number.POSITIVE_INFINITY;
      for (const candidate of candidates) {
        const [x, y] = candidate;
        if (x < labelWidth / 2 + 8 || x > WIDTH - labelWidth / 2 - 8 ||
            y < labelHeight / 2 + 8 || y > HEIGHT - labelHeight / 2 - 8) continue;
        const rectangle = { left: x - labelWidth / 2, top: y - labelHeight / 2, right: x + labelWidth / 2, bottom: y + labelHeight / 2 };
        let overlap = 0;
        for (const occupied of occupiedLabels) {
          const horizontal = Math.max(0, Math.min(rectangle.right, occupied.right) - Math.max(rectangle.left, occupied.left));
          const vertical = Math.max(0, Math.min(rectangle.bottom, occupied.bottom) - Math.max(rectangle.top, occupied.top));
          overlap += horizontal * vertical;
        }
        if (overlap < bestOverlap) {
          bestOverlap = overlap;
          best = candidate;
        }
        if (overlap === 0) break;
      }
      if (!best) best = candidates[0] ?? null;
      if (!best) { vctx.restore(); continue; }
      villageNames.add(name);
      const [x, y] = best;
      const rectangle = { left: x - labelWidth / 2, top: y - labelHeight / 2, right: x + labelWidth / 2, bottom: y + labelHeight / 2 };
      occupiedLabels.push(rectangle);

      vctx.textAlign = "center";
      vctx.textBaseline = "middle";
      vctx.lineJoin = "round";
      vctx.strokeStyle = "rgba(255,255,255,0.95)";
      vctx.lineWidth = 12;
      const startY = y - ((lines.length - 1) * lineHeight) / 2;
      for (let index = 0; index < lines.length; index++) {
        const labelY = startY + index * lineHeight;
        if (typeof vctx.strokeText === "function") vctx.strokeText(lines[index], x, labelY);
        vctx.fillStyle = "#17324d";
        vctx.fillText(lines[index], x, labelY);
      }
      vctx.restore();
    }
  }
  paint(vctx, geometry, project, "#ffdb45", 4);  // outline only: a fill would tint the data layer underneath
  for (const station of stations) {
    if (!isMappableStation(station)) continue;
    const [x, y] = project([station.longitude, station.latitude]);
    vctx.beginPath(); vctx.arc(x, y, 14, 0, Math.PI * 2);
    vctx.fillStyle = station.color ?? (station.inside_aoi ? "#176b45" : "#c27736"); vctx.fill();
    vctx.strokeStyle = "#fff"; vctx.lineWidth = 3; vctx.stroke();
  }
  for (const marker of options.markers ?? []) {
    if (!Number.isFinite(marker.lon) || !Number.isFinite(marker.lat)) continue;
    const radius = 24, ring = 5, pad = radius + ring + 2;
    const [px, py] = project([marker.lon, marker.lat]);
    const x = Math.min(Math.max(px, pad), WIDTH - pad), y = Math.min(Math.max(py, pad), HEIGHT - pad);
    vctx.beginPath(); vctx.arc(x, y, radius + ring, 0, Math.PI * 2); vctx.fillStyle = "#fff"; vctx.fill();
    vctx.beginPath(); vctx.arc(x, y, radius, 0, Math.PI * 2); vctx.fillStyle = "#17324d"; vctx.fill();
    vctx.save();
    vctx.font = "700 30px sans-serif"; vctx.textAlign = "center"; vctx.textBaseline = "middle";
    vctx.fillStyle = "#fff"; vctx.fillText(marker.label, x, y + 1);
    vctx.restore();
  }
  // Map furniture (scale bar, north arrow) is rendered by the separate
  // <MapFurniture/> overlay at a fixed physical size, driven by this extent.
  const centerY = f.top + f.height / 2;
  const centerLat = Math.atan(Math.sinh(Math.PI * (1 - 2 * centerY))) * 180 / Math.PI;
  const extentWidthM = EQUATOR_M * Math.cos(centerLat * Math.PI / 180) * f.width;
  // High-quality JPEG keeps satellite captures far smaller than PNG (PDR file-size target).
  return { image: canvas.toDataURL("image/jpeg", 0.88), overlay: (vctx as unknown as SvgContext).toDataURL(), legend, extentWidthM, warnings };
}

export function renderLocator(features: Row[]): string {
  const svg = new SvgContext(400, 260), ctx = svg as unknown as CanvasRenderingContext2D;
  if (!features.length) throw new Error("Locator boundaries are unavailable.");
  const points: Point[] = [];
  const collect = (value: any) => {
    if (Array.isArray(value) && typeof value[0] === "number" && typeof value[1] === "number") points.push(mercator(value[0], value[1]));
    else if (Array.isArray(value)) value.forEach(collect);
  };
  for (const feature of features) collect(feature.geometry?.coordinates);
  if (!points.length) throw new Error("Locator boundaries are empty.");
  let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
  for (const [x, y] of points) {
    left = Math.min(left, x); right = Math.max(right, x);
    top = Math.min(top, y); bottom = Math.max(bottom, y);
  }
  const width = right - left, height = bottom - top;
  const scale = Math.min(370 / (width || 1), 230 / (height || 1));
  const project = ([lon, lat]: Point): Point => {
    const [x, y] = mercator(lon, lat);
    return [15 + (370 - width * scale) / 2 + (x - left) * scale, 15 + (230 - height * scale) / 2 + (y - top) * scale];
  };
  ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, 400, 260);
  for (const feature of features) paint(ctx, feature, project, "#9ba6a0", 1, feature.properties?.selected ? "#397962" : "#f7f9f7");
  return svg.toDataURL();
}

