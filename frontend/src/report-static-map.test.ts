import { afterEach, describe, expect, it, vi } from "vitest";
import { renderReportMap } from "./lib/report-static-map";
import { pickScaleBar } from "./components/MapFurniture";
import type { CatchmentFeature, RunoffNetwork } from "./components/MapView";

/** The vector layer of a rendered map, parsed: outlines, lines, symbols and labels live here. */
function vectors(result: { overlay: string }) {
  const svg = new DOMParser().parseFromString(decodeURIComponent(result.overlay.split(",").slice(1).join(",")), "image/svg+xml");
  const paths = Array.from(svg.querySelectorAll("path"));
  const strokes = paths.filter(path => path.getAttribute("stroke"));
  return {
    svg,
    fills: paths.filter(path => path.getAttribute("fill") !== "none").map(path => path.getAttribute("fill")!),
    strokes: strokes.map(path => ({
      color: path.getAttribute("stroke")!, width: Number(path.getAttribute("stroke-width")),
      alpha: Number(path.getAttribute("opacity") ?? 1), dash: path.getAttribute("stroke-dasharray"),
    })),
    circles: paths.filter(path => /A/.test(path.getAttribute("d") ?? "")).map(path => {
      const [, x, y] = /^M([-\d.]+) ([-\d.]+)A([-\d.]+)/.exec(path.getAttribute("d")!)!;
      const r = Number(/A([-\d.]+)/.exec(path.getAttribute("d")!)![1]);
      return [Number(x) - r, Number(y)] as [number, number];
    }),
    labels: Array.from(svg.querySelectorAll("text")).filter(text => text.getAttribute("fill") !== "none")
      .map(text => ({ text: text.textContent, x: Number(text.getAttribute("x")), y: Number(text.getAttribute("y")), style: text.getAttribute("style") ?? "" })),
  };
}

describe("static report map", () => {
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

  it("draws contributing-area colors, flow symbols, and the selected full catchment", async () => {
    const strokes: string[] = [], widths: Record<string, number> = {}, fills: string[] = [];
    const ctx = {
      save: vi.fn(), restore: vi.fn(), beginPath: vi.fn(), rect: vi.fn(), clip: vi.fn(),
      fillRect: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), closePath: vi.fn(),
      fill: vi.fn(() => fills.push(ctx.fillStyle)), stroke: vi.fn(() => { strokes.push(ctx.strokeStyle); widths[ctx.strokeStyle] = ctx.lineWidth; }),
      setLineDash: vi.fn(), arc: vi.fn(), drawImage: vi.fn(), strokeStyle: "", fillStyle: "", lineWidth: 0,
    };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/png;base64,test");
    class FakeImage {
      crossOrigin = ""; onload: (() => void) | null = null;
      set src(_value: string) { queueMicrotask(() => this.onload?.()); }
    }
    vi.stubGlobal("Image", FakeImage);
    const line = (id: string, value: number, y: number) => ({
      type: "Feature" as const, geometry: { type: "LineString" as const, coordinates: [[75.002, y], [75.018, y]] },
      properties: { id, contributing_area_km2: value, downstream_index: value, length_km: 1, aoi_length_km: 1 },
    });
    const network: RunoffNetwork = { type: "FeatureCollection", threshold_km2: 1, qualified_cells: 10,
      features: [line("small", 1, 20.005), line("large", 10, 20.015)],
      confluences: [{ type: "Feature", geometry: { type: "Point", coordinates: [75.019, 20.018] },
        properties: { downstream_index: 10, downstream_value: 10, significance: 1, inflowing_cells: 2 } }],
    };
    const catchment: CatchmentFeature = { type: "Feature",
      geometry: { type: "Polygon", coordinates: [[[75,20],[75.03,20],[75.03,20.03],[75,20.03],[75,20]]] },
      properties: { feature_id: "large", downstream_index: 10, area_km2: 10, aoi_area_km2: 2,
        aoi_share_pct: 50, mean_elevation_m: null, mean_slope_degrees: null, upstream_corridors: 2,
        raster_edge_clipped: false, full_corridor: { type: "LineString", coordinates: [[75,20], [75.03,20.03]] },
        natural_boundary: { type: "LineString", coordinates: [[75,20],[75.03,20]] },
        clipped_boundary: { type: "LineString", coordinates: [[75,20.03],[75.03,20.03]] } },
    };
    const options = { geometry: catchment.geometry, catchment, runoff: network,
      context: { bounds: [75,20,75.02,20.02] as [number, number, number, number], outlines: {}, insets: {}, warnings: [] },
      basemap: { url: "/tiles/{z}/{x}/{y}", attribution: "Test" }, opacity: 1, stations: [] };
    const result = await renderReportMap(options);
    const withoutCatchment = await renderReportMap({ ...options, catchment: null, runoff: undefined });
    expect(result.extentWidthM).toBe(withoutCatchment.extentWidthM);
    const drawn = vectors(result);
    expect(drawn.fills).toContain("rgba(245,164,58,0.3)");
    expect(drawn.strokes.map(stroke => stroke.color)).toEqual(expect.arrayContaining(["#62b9d1", "#084081", "#b65e13", "#b606d9", "#ffe44d", "#fff"]));
    expect(drawn.strokes.find(stroke => stroke.color === "#62b9d1")!.width).toBeLessThan(4);
    expect(drawn.strokes.find(stroke => stroke.color === "#ffe44d")!.width).toBe(8);
    expect(drawn.strokes.some(stroke => stroke.dash === "24 16")).toBe(true);
    expect(drawn.circles.length).toBeGreaterThan(0);
    // Vectors never touch the raster canvas.
    expect(strokes).toEqual([]);
    expect(fills).toEqual([]);
  });

  it.each([
    { name: "regional stations", bounds: [74.99,19.99,75.02,20.02], stations: [{ longitude: 75.1, latitude: 20.05, inside_aoi: false }] },
    { name: "a wide AOI frame", bounds: [74.99,19.99,75.06,20.02], stations: [] },
    { name: "a tall AOI frame", bounds: [74.99,19.99,75.02,20.06], stations: [] },
  ])("renders a square image without baked-in furniture for $name", async ({ bounds, stations }) => {
    const draws: Array<{ src: string; bounds: [number, number, number, number] }> = [];
    const circles: Array<[number, number]> = [];
    const ctx = {
      save: vi.fn(), restore: vi.fn(), beginPath: vi.fn(), rect: vi.fn(), clip: vi.fn(),
      fillRect: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), closePath: vi.fn(), fill: vi.fn(),
      stroke: vi.fn(), fillText: vi.fn(),
      arc: vi.fn((x: number, y: number) => circles.push([x, y])),
      drawImage: vi.fn((image: HTMLImageElement, x, y, width, height) => draws.push({ src: image.src, bounds: [x, y, width, height] })),
    };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockImplementation(function (this: HTMLCanvasElement) {
      expect(this.width).toBe(1280);
      expect(this.height).toBe(this.width);
      return "data:image/png;base64,test";
    });
    class FakeImage {
      crossOrigin = ""; onload: (() => void) | null = null; onerror: (() => void) | null = null;
      private source = "";
      get src() { return this.source; }
      set src(value: string) { this.source = value; queueMicrotask(() => this.onload?.()); }
    }
    vi.stubGlobal("Image", FakeImage);
    vi.stubGlobal("URL", { createObjectURL: vi.fn(() => "blob:test"), revokeObjectURL: vi.fn() });
    vi.stubGlobal("fetch", vi.fn(async () => new Response(new Blob(["image"]), {
      status: 200, headers: { "X-Bounds": JSON.stringify(stations.length ? [[20.002, 75.002], [20.004, 75.004]] : bounds) },
    })));
    const geometry = { type: "Polygon", coordinates: [[[75,20],[75.01,20],[75.01,20.01],[75,20.01],[75,20]]] };
    const context = { bounds: bounds as [number, number, number, number], outlines: {}, insets: {}, warnings: [] };
    const result = await renderReportMap({
      geometry, context, basemap: { url: "/tiles/{z}/{x}/{y}", attribution: "Test" }, opacity: 1,
      src: "/preview", stations,
    });
    const overlay = draws.find(draw => draw.src === "blob:test")!.bounds;
    expect(result.image).toMatch(/^data:image\//);
    // Furniture is drawn by <MapFurniture/>, never baked into the capture (P2, P3).
    expect(draws.some(draw => draw.src.endsWith(".svg"))).toBe(false);
    expect(ctx.fillText).not.toHaveBeenCalled();
    expect(vectors(result).labels).toEqual([]);
    expect(result.extentWidthM).toBeGreaterThan(0);
    expect(overlay[2]).toBeGreaterThan(0);
    expect(overlay[3]).toBeGreaterThan(0);
    if (stations.length) {
      expect(overlay[2]).toBeLessThan(80);
      expect(overlay[3]).toBeLessThan(80);
      expect(circles).toEqual([]);
      const station = vectors(result).circles[0];
      expect(station[0]).toBeGreaterThan(0);
      expect(station[0]).toBeLessThan(1280);
      expect(station[1]).toBeGreaterThan(0);
      expect(station[1]).toBeLessThan(1280);
    } else {
      expect(overlay[0]).toBeGreaterThanOrEqual(-0.001);
      expect(overlay[1]).toBeGreaterThanOrEqual(-0.001);
      expect(overlay[0] + overlay[2]).toBeLessThanOrEqual(1280.001);
      expect(overlay[1] + overlay[3]).toBeLessThanOrEqual(1280.001);
      expect(Math.max(overlay[2] / 1280, overlay[3] / 1280)).toBeCloseTo(1);
    }
  });

  it.each([false, true])("composites hillshade after elevation and reports failures (failure=%s)", async fails => {
    const draws: Array<{ src: string; bounds: number[]; blend: string; filter: string }> = [];
    const strokes: Array<{ color: string; width: number; alpha: number; imageCount: number }> = [];
    const states: Array<{ blend: string; filter: string }> = [];
    const ctx = {
      globalCompositeOperation: "source-over", filter: "none", strokeStyle: "", lineWidth: 0, globalAlpha: 1,
      save: vi.fn(() => states.push({ blend: ctx.globalCompositeOperation, filter: ctx.filter })),
      restore: vi.fn(() => { const state = states.pop()!; ctx.globalCompositeOperation = state.blend; ctx.filter = state.filter; }),
      beginPath: vi.fn(), rect: vi.fn(), clip: vi.fn(), fillRect: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(),
      closePath: vi.fn(), fill: vi.fn(), stroke: vi.fn(() => strokes.push({
        color: ctx.strokeStyle, width: ctx.lineWidth, alpha: ctx.globalAlpha, imageCount: draws.length,
      })), setLineDash: vi.fn(), arc: vi.fn(),
      drawImage: vi.fn((image: HTMLImageElement, ...bounds: number[]) =>
        draws.push({ src: image.src, bounds, blend: ctx.globalCompositeOperation, filter: ctx.filter })),
    };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/png;base64,test");
    class FakeImage {
      crossOrigin = ""; onload: (() => void) | null = null; private source = "";
      get src() { return this.source; }
      set src(value: string) { this.source = value; queueMicrotask(() => this.onload?.()); }
    }
    vi.stubGlobal("Image", FakeImage);
    let imageId = 0;
    vi.stubGlobal("URL", { createObjectURL: vi.fn(() => `blob:${++imageId}`), revokeObjectURL: vi.fn() });
    const fetchPreview = vi.fn(async (url: string) => {
      if (url === "/shade" && fails) return new Response(null, { status: 503 });
      return new Response(new Blob(["image"]), { status: 200, headers: {
        "X-Bounds": JSON.stringify(url === "/shade" ? [75.002, 20.002, 75.008, 20.008] : [75, 20, 75.01, 20.01]),
        "X-Legend": JSON.stringify(url === "/shade" ? null : { title: "Elevation" }),
      } });
    });
    vi.stubGlobal("fetch", fetchPreview);
    const geometry = { type: "Polygon", coordinates: [[[75,20],[75.01,20],[75.01,20.01],[75,20.01],[75,20]]] };
    const options = { geometry, context: { bounds: [75,20,75.01,20.01] as [number, number, number, number], outlines: {}, insets: {}, warnings: [] },
      basemap: { url: "/tiles/{z}/{x}/{y}", attribution: "Test" }, opacity: 1, stations: [], src: "/elevation" };
    const contours = { type: "FeatureCollection", features: [{ type: "Feature", properties: { elevation_m: 520 },
      geometry: { type: "LineString", coordinates: [[75.002,20.002],[75.008,20.008]] } }] };
    const result = await renderReportMap({ ...options, hillshadeSrc: "/shade", contours });
    // Contours are vectors on the SVG layer, which is stacked above every raster.
    expect(strokes).toEqual([]);
    expect(vectors(result).strokes.slice(0, 2)).toEqual([
      { color: "#ffffff", width: 8, alpha: 0.85, dash: null },
      { color: "#5e470e", width: 4.4, alpha: 0.75, dash: null },
    ]);
    expect(fetchPreview.mock.calls.map(([url]) => url)).toEqual(["/elevation", "/shade"]);
    expect(result.legend).toEqual({ title: "Elevation" });
    const previews = draws.filter(draw => draw.src.startsWith("blob:"));
    expect(previews[0]).toMatchObject({ src: "blob:1", blend: "source-over", filter: "none" });
    if (fails) {
      expect(previews).toHaveLength(1);
      expect(result.warnings[0]).toMatch(/Hillshade unavailable/);
    } else {
      expect(previews[1]).toMatchObject({ src: "blob:2", blend: "soft-light", filter: "brightness(0.707) contrast(6)" });
      expect(previews[1].bounds[0]).toBeGreaterThan(previews[0].bounds[0]);
      expect(previews[1].bounds[2]).toBeLessThan(previews[0].bounds[2]);
      expect(result.warnings).toEqual([]);
    }
    expect(ctx.globalCompositeOperation).toBe("source-over");
    expect(ctx.filter).toBe("none");
    fetchPreview.mockClear();
    await renderReportMap(options);
    expect(fetchPreview.mock.calls.map(([url]) => url)).toEqual(["/elevation"]);
  });

  it("reports a ground extent consistent with the frame width", async () => {
    const ctx = {
      save: vi.fn(), restore: vi.fn(), beginPath: vi.fn(), rect: vi.fn(), clip: vi.fn(),
      fillRect: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), closePath: vi.fn(), fill: vi.fn(),
      stroke: vi.fn(), fillText: vi.fn(), arc: vi.fn(), drawImage: vi.fn(),
    };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/png;base64,test");
    class FakeImage {
      crossOrigin = ""; onload: (() => void) | null = null; onerror: (() => void) | null = null;
      private source = "";
      get src() { return this.source; }
      set src(value: string) { this.source = value; queueMicrotask(() => this.onload?.()); }
    }
    vi.stubGlobal("Image", FakeImage);
    const geometry = { type: "Polygon", coordinates: [[[75,0],[75.01,0],[75.01,0.01],[75,0.01],[75,0]]] };
    // A 0.1°-wide square frame on the equator spans about 11.1 km.
    const context = { bounds: [75, -0.05, 75.1, 0.05] as [number, number, number, number], outlines: {}, insets: {}, warnings: [] };
    const result = await renderReportMap({
      geometry, context, basemap: { url: "/tiles/{z}/{x}/{y}", attribution: "Test" }, opacity: 1, stations: [],
    });
    expect(result.extentWidthM).toBeGreaterThan(10500);
    expect(result.extentWidthM).toBeLessThan(11700);
  });

  it("uses the supplied station colors instead of depth-based map colors", async () => {
    const fills: string[] = [];
    const ctx = {
      save: vi.fn(), restore: vi.fn(), beginPath: vi.fn(), rect: vi.fn(), clip: vi.fn(),
      fillRect: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), closePath: vi.fn(),
      fill: vi.fn(() => fills.push(ctx.fillStyle)), fillStyle: "", stroke: vi.fn(),
      arc: vi.fn(), drawImage: vi.fn(),
    };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/png;base64,test");
    class FakeImage {
      crossOrigin = ""; onload: (() => void) | null = null;
      set src(_value: string) { queueMicrotask(() => this.onload?.()); }
    }
    vi.stubGlobal("Image", FakeImage);
    const geometry = { type: "Polygon", coordinates: [[[75,20],[75.01,20],[75.01,20.01],[75,20.01],[75,20]]] };
    const result = await renderReportMap({
      geometry,
      context: { bounds: [74.99,19.99,75.02,20.02], outlines: {}, insets: {}, warnings: [] },
      basemap: { url: "/tiles/{z}/{x}/{y}", attribution: "Test" }, opacity: 1,
      stations: [
        { longitude: 75.001, latitude: 20.001, color: "#123456", groundwater_mbgl: 10 },
        { longitude: 75.002, latitude: 20.002, color: "#abcdef", groundwater_mbgl: 20 },
      ],
    });
    expect(fills).toEqual([]);
    expect(vectors(result).fills.slice(-2)).toEqual(["#123456", "#abcdef"]);
  });

  it("draws village boundaries in contrasting dashes and uses larger village labels", async () => {
    const ctx = {
      save: vi.fn(), restore: vi.fn(), beginPath: vi.fn(), rect: vi.fn(), clip: vi.fn(),
      fillRect: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), closePath: vi.fn(), fill: vi.fn(),
      stroke: vi.fn(), fillText: vi.fn(), strokeText: vi.fn(), setLineDash: vi.fn(), arc: vi.fn(),
      drawImage: vi.fn(), font: "", textAlign: "", textBaseline: "", lineJoin: "",
      strokeStyle: "", fillStyle: "", lineWidth: 1, lineDashOffset: 0,
    };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/png;base64,test");
    class FakeImage {
      crossOrigin = ""; onload: (() => void) | null = null; onerror: (() => void) | null = null;
      set src(_value: string) { queueMicrotask(() => this.onload?.()); }
    }
    vi.stubGlobal("Image", FakeImage);
    const village = {
      type: "Feature",
      properties: { name: "Test Village", selected: true },
      geometry: { type: "Polygon", coordinates: [[[75,20],[75.01,20],[75.01,20.01],[75,20.01],[75,20]]] },
    };
    const result = await renderReportMap({
      geometry: village.geometry,
      context: { bounds: [74.99,19.99,75.02,20.02], outlines: { village: [village] }, insets: {}, warnings: [] },
      basemap: { url: "/tiles/{z}/{x}/{y}", attribution: "Test" }, opacity: 1, stations: [], overview: true,
    });

    const drawn = vectors(result);
    expect(drawn.strokes.filter(stroke => stroke.dash === "18 12")).toHaveLength(2);
    expect(drawn.strokes).toHaveLength(3);
    expect(drawn.labels).toEqual([expect.objectContaining({ text: "Test Village" })]);
    expect(drawn.labels[0].style).toContain("30px");
  });

  it("centres labels on the visible village area, including multipolygons", async () => {
    const ctx = {
      save: vi.fn(), restore: vi.fn(), beginPath: vi.fn(), rect: vi.fn(), clip: vi.fn(),
      fillRect: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), closePath: vi.fn(), fill: vi.fn(),
      stroke: vi.fn(), fillText: vi.fn(), strokeText: vi.fn(), setLineDash: vi.fn(), drawImage: vi.fn(),
    };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/png;base64,test");
    class FakeImage {
      crossOrigin = ""; onload: (() => void) | null = null;
      set src(_value: string) { queueMicrotask(() => this.onload?.()); }
    }
    vi.stubGlobal("Image", FakeImage);
    const rectangle = (west: number, east: number) => [[west, -2], [east, -2], [east, 2], [west, 2], [west, -2]];
    const villages = [
      { type: "Feature", properties: { name: "Partial", selected: true },
        geometry: { type: "Polygon", coordinates: [rectangle(6, 30)] } },
      { type: "Feature", properties: { name: "Islands", selected: true },
        geometry: { type: "MultiPolygon", coordinates: [[rectangle(20, 50)], [rectangle(1, 4)]] } },
      { type: "Feature", properties: { name: "Outside", selected: true },
        geometry: { type: "Polygon", coordinates: [rectangle(20, 30)] } },
    ];
    const first = await renderReportMap({
      geometry: villages[0].geometry,
      context: { bounds: [0, -5, 10, 5], outlines: { village: villages }, insets: {}, warnings: [] },
      basemap: { url: "/tiles/{z}/{x}/{y}", attribution: "Test" }, opacity: 1, stations: [], overview: true,
    });
    const labels = vectors(first).labels;
    expect(labels.map(label => label.text)).toEqual(["Partial", "Islands"]);
    expect(labels[0].x).toBeGreaterThan(1020);
    expect(labels[0].x).toBeLessThan(1030);
    expect(labels[0].y).toBeCloseTo(640, 0);
    expect(labels[1].x).toBeGreaterThan(315);
    expect(labels[1].x).toBeLessThan(325);
    expect(labels[1].y).toBeCloseTo(640, 0);

    const withHole = { type: "Feature", properties: { name: "Donut", selected: true },
      geometry: { type: "Polygon", coordinates: [rectangle(0, 10), rectangle(4, 6).map(([x, y]) => [x, y / 2])] } };
    const second = await renderReportMap({
      geometry: withHole.geometry,
      context: { bounds: [0, -5, 10, 5], outlines: { village: [withHole] }, insets: {}, warnings: [] },
      basemap: { url: "/tiles/{z}/{x}/{y}", attribution: "Test" }, opacity: 1, stations: [], overview: true,
    });
    const { x, y } = vectors(second).labels[0];
    const mercatorY = (lat: number) => {
      const sin = Math.sin(lat * Math.PI / 180);
      return (1 - Math.log((1 + sin) / (1 - sin)) / (2 * Math.PI)) / 2;
    };
    const frameWidth = mercatorY(-5) - mercatorY(5);
    const left = 185 / 360 - frameWidth / 2;
    const top = (mercatorY(5) + mercatorY(-5) - frameWidth) / 2;
    const pixelX = (lon: number) => ((lon + 180) / 360 - left) / frameWidth * 1280;
    const pixelY = (lat: number) => (mercatorY(lat) - top) / frameWidth * 1280;
    expect(x > pixelX(4) && x < pixelX(6) && y > pixelY(1) && y < pixelY(-1)).toBe(false);
    expect(x).toBeGreaterThan(0);
    expect(x).toBeLessThan(1280);
    expect(y).toBeGreaterThan(0);
    expect(y).toBeLessThan(1280);
  });
});

describe("scale bar", () => {
  it("represents one kilometre with a line proportional to the rendered map size and extent", () => {
    const spec = pickScaleBar(2200, 120)!;
    expect(spec.lengthM).toBe(1000);
    expect(spec.label).toBe("1 km");
    expect(spec.barMm).toBeCloseTo(1000 * 120 / 2200);

    const largerMap = pickScaleBar(2200, 240)!;
    expect(largerMap.barMm).toBeCloseTo(spec.barMm * 2);

    const largerExtent = pickScaleBar(4400, 120)!;
    expect(largerExtent.barMm).toBeCloseTo(spec.barMm / 2);
  });

  it("returns null for unusable inputs", () => {
    expect(pickScaleBar(0, 120)).toBeNull();
    expect(pickScaleBar(Number.NaN, 120)).toBeNull();
    expect(pickScaleBar(2200, 0)).toBeNull();
  });
});
