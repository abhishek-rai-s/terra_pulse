import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useEffect } from "react";
import { describe, expect, it, vi } from "vitest";
import App from "./App";
import ReportNameDialog from "./components/ReportNameDialog";
import { parseCoordinateSearch } from "./lib/coordinates";
import type { CatchmentFeature, Overlay, ProfileVector, RunoffFeature, TerrainOverlay } from "./components/MapView";

const mocks = vi.hoisted(() => ({
  phase: 0,
  finished: false,
  releaseWater: null as null | ((value: unknown) => void),
  releaseCatchment: null as null | ((value: unknown) => void),
  releaseProfilePoint: null as null | ((value: unknown) => void),
  ApiError: class ApiError extends Error {
    constructor(public code: string, message: string, public http: number) { super(message); }
  },
  catchmentCalls: 0,
  post: vi.fn(),
  get: vi.fn(),
  searchPlaces: vi.fn(),
  preview: vi.fn(),
  areaProfilePreview: vi.fn(),
  terrainPreview: vi.fn(),
  upload: vi.fn(),
  map: {
    fitBounds: vi.fn(), invalidateSize: vi.fn(), on: vi.fn(), off: vi.fn(),
    getCenter: () => ({ lat: 27, lng: 75 }),
    getBounds: () => ({
      getSouthWest: () => ({ lat: 26, lng: 74, distanceTo: () => 1 }),
      getNorthEast: () => ({ lat: 28, lng: 76, distanceTo: () => 1 }),
      getWest: () => 74, getSouth: () => 26, getEast: () => 76, getNorth: () => 28,
    }),
  },
}));
vi.mock("./api", () => ({
  get: mocks.get, post: mocks.post, upload: mocks.upload, preview: mocks.preview,
  terrainPreview: mocks.terrainPreview, areaProfilePreview: mocks.areaProfilePreview, searchPlaces: mocks.searchPlaces, ApiError: mocks.ApiError,
}));
vi.mock("./components/MapView", () => ({
  default: ({ vegetationOverlay, waterOverlay, areaProfileOverlay, profileVectors, comparison, terrainOverlays, catchment, runoffVisible, onSelectRunoff, onClearRunoff, onAreaProfileClick, onMap, searchLocation }: {
    vegetationOverlay: Overlay | null; waterOverlay: Overlay | null; terrainOverlays: TerrainOverlay[];
    areaProfileOverlay?: Overlay | null; comparison?: { layers: Array<{ id: string; left: Overlay | null; right: Overlay | null }> } | null;
    profileVectors?: { id: string; data: ProfileVector; opacity: number }[];
    catchment?: CatchmentFeature | null; runoffVisible?: boolean; onSelectRunoff?: (feature: RunoffFeature) => void; onClearRunoff?: () => void;
    onAreaProfileClick?: (point: { lat: number; lng: number }) => void;
    onMap: (map: typeof mocks.map) => void;
    searchLocation?: { lat: number; lon: number; inside_region: boolean } | null;
  }) => {
    useEffect(() => { onMap(mocks.map); }, []);
    return <div data-testid="map-layers" data-vegetation={!!vegetationOverlay} data-water={!!waterOverlay}
      data-terrain={terrainOverlays.some(layer => layer.id === "elevation_m")}
      data-profile={!!areaProfileOverlay}
      data-vectors={JSON.stringify(profileVectors?.map(layer => ({ id: layer.id, colors: layer.data.features.map(feature => feature.properties.color) })) ?? [])}
      data-search-lat={searchLocation?.lat} data-search-lon={searchLocation?.lon} data-search-inside={searchLocation?.inside_region}
      data-profile-compare={comparison?.layers.some(layer => layer.id === "area_profile" && !!layer.left && !!layer.right) ?? false}
      data-wetness={terrainOverlays.some(layer => layer.id === "twi_class" && layer.visible)}
      data-catchment={runoffVisible ? catchment?.properties.feature_id ?? "none" : "none"}
      data-hillshade-visible={terrainOverlays.some(layer => layer.id === "hillshade" && layer.visible)}
      data-hillshade-opacity={terrainOverlays.find(layer => layer.id === "hillshade")?.overlay.opacity}>
      {[1, 2].map(n => <button key={n} onClick={() => onSelectRunoff?.({
        type: "Feature", geometry: { type: "LineString", coordinates: [[75, 27], [75.01, 27.01]] },
        properties: { id: `segment-${n}`, downstream_index: n, contributing_area_km2: 1, length_km: 1, aoi_length_km: 1 },
      })}>Select test corridor {n}</button>)}
      <button onClick={onClearRunoff}>Click outside corridors</button>
      <button onClick={() => onAreaProfileClick?.({ lat: 27, lng: 75 })}>Identify inside</button>
      <button onClick={() => onAreaProfileClick?.({ lat: 0, lng: 0 })}>Identify outside</button>
      <button onClick={() => onAreaProfileClick?.({ lat: 0, lng: 1 })}>Identify invalid</button>
    </div>;
  },
}));
vi.mock("./components/ResultsPanel", () => ({ default: ({ wetnessLegend, runoff, runId, selectedAreaProfileClass, groundwaterEnabled }: {
  wetnessLegend?: { items: Array<{ label: string; color: string | null }> } | null;
  runoff?: { longest_corridor?: { aoi_length_km: number } | null } | null;
  runId?: string;
  selectedAreaProfileClass?: number | null;
  groundwaterEnabled?: boolean;
}) => <section className="results" data-testid="results-panel" data-run-id={runId} data-groundwater-enabled={groundwaterEnabled}><div data-testid="wetness-chart-legend">{wetnessLegend?.items[0]?.color ?? "missing"}</div>
  <div data-testid="runoff-summary">{runoff?.longest_corridor?.aoi_length_km ?? "missing"}</div>
  <div data-testid="profile-selection">{selectedAreaProfileClass ?? "none"}</div></section> }));
vi.mock("./components/WorkspaceStatusBar", () => ({ default: ({ coverageVisible, onCoverageVisibleChange }: {
  coverageVisible: boolean; onCoverageVisibleChange: (visible: boolean) => void;
}) => <label><input type="checkbox" role="switch" checked={coverageVisible}
  onChange={event => onCoverageVisibleChange(event.target.checked)} />Data coverage</label> }));

describe("coordinate search formats", () => {
  it.each([
    ["27°23'22.9\"N 76°42'40.3\"E", 27 + 23 / 60 + 22.9 / 3600, 76 + 42 / 60 + 40.3 / 3600],
    ["27°23′22.9″N, 76°42′40.3″E", 27 + 23 / 60 + 22.9 / 3600, 76 + 42 / 60 + 40.3 / 3600],
    ["S 27°23.5' W 76°42.5'", -(27 + 23.5 / 60), -(76 + 42.5 / 60)],
    ["27.5S, 76.5W", -27.5, -76.5],
    ["N27.5 E76.5", 27.5, 76.5],
    ["-27.5, +76.5", -27.5, 76.5],
    ["27.5 76.5", 27.5, 76.5],
    ["-0°30'S, 0°30'W", -0.5, -0.5],
  ])("converts %s to exact latitude and longitude", (query, lat, lon) => {
    const result = parseCoordinateSearch(query);
    expect(result).not.toBeNull();
    expect(result).not.toHaveProperty("error");
    if (result && "lat" in result) {
      expect(result.lat).toBeCloseTo(lat, 10);
      expect(result.lon).toBeCloseTo(lon, 10);
    }
  });

  it.each([
    "27°60'0\"N 76°42'40\"E", "27°23'60\"N 76°42'40\"E",
    "27.5°23'N 76°42'E", "27°23.5'10\"N 76°42'E",
    "-27°N 76°E", "+27°S 76°E", "27°E 76°N",
    "85°4'N 76°E", "27°N 180°0'1\"E", "27.5, 75.5, 1",
  ])("rejects invalid coordinates %s without geocoding", query => {
    expect(parseCoordinateSearch(query)).toHaveProperty("error");
  });

  it("keeps ordinary addresses and place names as geocoder searches", () => {
    expect(parseCoordinateSearch("27 Main Street, Jaipur")).toBeNull();
    expect(parseCoordinateSearch("New Delhi")).toBeNull();
  });
});

describe("report site name suggestion", () => {
  const geometry = { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] };

  it("uses the largest intersecting village as the default and placeholder", async () => {
    mocks.post.mockReset().mockResolvedValue({ largest_intersecting_village: "Village B", warnings: [] });
    const onOpen = vi.fn();
    const view = render(<ReportNameDialog geometry={geometry} onClose={vi.fn()} onOpen={onOpen} />);
    const input = await screen.findByDisplayValue("Village B") as HTMLInputElement;
    expect(input.placeholder).toBe("Village B");
    expect(mocks.post).toHaveBeenCalledWith("/api/reports/site-name", { geometry });
    fireEvent.click(screen.getByRole("button", { name: "Open report" }));
    expect(onOpen).toHaveBeenCalledWith("Village B");
    view.unmount();
  });

  it("does not overwrite a name typed while the village lookup is pending", async () => {
    let resolve!: (value: unknown) => void;
    mocks.post.mockReset().mockImplementation(() => new Promise(done => { resolve = done; }));
    const onOpen = vi.fn();
    const view = render(<ReportNameDialog geometry={geometry} onClose={vi.fn()} onOpen={onOpen} />);
    const input = screen.getByRole("textbox", { name: "Site name" }) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "My site" } });
    await act(async () => { resolve({ largest_intersecting_village: "Village B", warnings: [] }); });
    expect(input.value).toBe("My site");
    expect(input.placeholder).toBe("Village B");
    fireEvent.click(screen.getByRole("button", { name: "Open report" }));
    expect(onOpen).toHaveBeenCalledWith("My site");
    view.unmount();
  });

  it.each([
    { result: { largest_intersecting_village: null, warnings: [] }, message: /No named village overlaps/ },
    { result: { largest_intersecting_village: null, warnings: ["Village boundaries unavailable: missing"] }, message: /Village boundaries unavailable: missing/ },
  ])("reports an unavailable village suggestion", async ({ result, message }) => {
    mocks.post.mockReset().mockResolvedValue(result);
    const view = render(<ReportNameDialog geometry={geometry} onClose={vi.fn()} onOpen={vi.fn()} />);
    expect(await screen.findByText(message)).toBeTruthy();
    expect((screen.getByRole("textbox", { name: "Site name" }) as HTMLInputElement).value).toBe("");
    view.unmount();
  });

  it("reports lookup errors without preventing a manually entered name", async () => {
    mocks.post.mockReset().mockRejectedValue(new Error("Service unavailable"));
    const onOpen = vi.fn();
    const view = render(<ReportNameDialog geometry={geometry} onClose={vi.fn()} onOpen={onOpen} />);
    expect(await screen.findByText(/Village name unavailable: Service unavailable/)).toBeTruthy();
    fireEvent.change(screen.getByRole("textbox", { name: "Site name" }), { target: { value: "Manual site" } });
    fireEvent.click(screen.getByRole("button", { name: "Open report" }));
    expect(onOpen).toHaveBeenCalledWith("Manual site");
    view.unmount();
  });
});

describe("ordered analysis batch", () => {
  it("uses the public PNG for the dashboard logo", async () => {
    mocks.get.mockResolvedValue({ basemaps: [{ id: "blank" }], default_basemap: "blank",
      start_year: 2020, water_start_year: 2020, region_bounds: [74, 26, 76, 28],
      nav_bounds: [74, 26, 76, 28], store: { ready: true }, selective_analysis: true });
    const view = render(<App />);
    expect((await screen.findByRole("img", { name: "Sattva logo" })).getAttribute("src")).toBe("/Sattva_logo.png");
    view.unmount();
  });

  it("requires a site name before opening the full report", async () => {
    const geometry = { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] };
    mocks.post.mockReset();
    mocks.get.mockReset();
    mocks.upload.mockResolvedValue({ geometry, bbox: [75, 27, 75.01, 27.01], area_km2: 1 });
    mocks.areaProfilePreview.mockResolvedValue({ url: "blob:test", bounds: [[27, 75], [27.01, 75.01]], legend: null });
    mocks.post.mockImplementation(async (path: string) => path === "/api/analysis-batches"
      ? { id: "site-batch", run_id: "RUN_SITE" } : {});
    mocks.get.mockImplementation(async (path: string) => {
      if (path === "/api/config") return { basemaps: [{ id: "blank" }], default_basemap: "blank",
        start_year: 2020, water_start_year: 2020, region_bounds: [74, 26, 76, 28],
        nav_bounds: [74, 26, 76, 28], store: { ready: true }, selective_analysis: true };
      if (path === "/api/analysis-batches/site-batch") return { id: "site-batch", run_id: "RUN_SITE",
        status: "completed", step: 5, sequence_version: 3, terrain_id: null, runoff_id: null, vegetation_id: null,
        water_id: null, area_profile_id: "site-profile", errors: [], last_error: null };
      if (path === "/api/area-profiles/site-profile") return { id: "site-profile", status: "completed", result: { years: [2020] } };
      if (path.startsWith("/api/coverage")) return { type: "FeatureCollection", features: [] };
      throw new Error(`Unexpected GET ${path}`);
    });
    const view = render(<App />);
    await screen.findByRole("button", { name: "Run analysis" });
    fireEvent.change(screen.getByLabelText("Upload GeoJSON, KML or zipped shapefile"),
      { target: { files: [new File(["{}"], "aoi.json")] } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Run analysis" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Select analyses" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select all" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Site Profile" }));
    fireEvent.click(screen.getByRole("button", { name: "Run analysis" }));
    const fullReport = screen.getByRole("button", { name: "Full report" }) as HTMLButtonElement;
    await waitFor(() => expect(fullReport.disabled).toBe(false), { timeout: 5000 });
    const openReport = vi.spyOn(window, "open").mockReturnValue(null);
    fullReport.focus();
    fireEvent.click(fullReport);
    expect(screen.getByRole("dialog", { name: "Name your site" })).toBeTruthy();
    expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Site name" }));
    expect((screen.getByRole("button", { name: "Open report" }) as HTMLButtonElement).disabled).toBe(true);
    screen.getByRole("button", { name: "Cancel" }).focus();
    fireEvent.keyDown(window, { key: "Tab" });
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Close site name window" }));
    fireEvent.keyDown(window, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(openReport).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(fullReport);
    fireEvent.click(fullReport);
    fireEvent.change(screen.getByRole("textbox", { name: "Site name" }), { target: { value: "  " } });
    fireEvent.click(screen.getByRole("button", { name: "Open report" }));
    expect(openReport).not.toHaveBeenCalled();
    expect((screen.getByRole("button", { name: "Open report" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.submit(screen.getByRole("textbox", { name: "Site name" }).closest("form")!);
    expect(openReport).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole("textbox", { name: "Site name" }), { target: { value: "  River & Hills  " } });
    fireEvent.click(screen.getByRole("button", { name: "Open report" }));
    expect(openReport).toHaveBeenLastCalledWith("/report/view?batch_id=site-batch&site_name=River%20%26%20Hills", "_blank", "noopener,noreferrer");
    expect(screen.queryByRole("dialog", { name: "Name your site" })).toBeNull();
    fireEvent.click(fullReport);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Name your site" })).toBeNull();
    expect(openReport).toHaveBeenCalledTimes(1);
    openReport.mockRestore();
    view.unmount();
  }, 10000);

  it("toggles the timelapse and compare drawer while retaining periods and pausing hidden playback", async () => {
    const geometry = { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] };
    mocks.post.mockReset();
    mocks.get.mockReset();
    mocks.upload.mockResolvedValue({ geometry, bbox: [75, 27, 75.01, 27.01], area_km2: 1 });
    mocks.areaProfilePreview.mockResolvedValue({ url: "blob:test", bounds: [[27, 75], [27.01, 75.01]], legend: null });
    mocks.post.mockImplementation(async (path: string) => path === "/api/analysis-batches"
      ? { id: "drawer-batch", run_id: "RUN_DRAWER" } : {});
    mocks.get.mockImplementation(async (path: string) => {
      if (path === "/api/config") return { basemaps: [{ id: "blank" }], default_basemap: "blank",
        start_year: 2020, water_start_year: 2020, region_bounds: [74, 26, 76, 28],
        nav_bounds: [74, 26, 76, 28], store: { ready: true }, selective_analysis: true };
      if (path === "/api/analysis-batches/drawer-batch") return { id: "drawer-batch", run_id: "RUN_DRAWER",
        status: "completed", step: 5, sequence_version: 3, terrain_id: null, runoff_id: null, vegetation_id: null,
        water_id: null, area_profile_id: "drawer-profile", errors: [], last_error: null };
      if (path === "/api/area-profiles/drawer-profile") return { id: "drawer-profile", status: "completed", result: { years: [2020, 2021] } };
      if (path.startsWith("/api/coverage")) return { type: "FeatureCollection", features: [] };
      throw new Error(`Unexpected GET ${path}`);
    });
    const view = render(<App />);
    await screen.findByRole("button", { name: "Run analysis" });
    expect(screen.queryByRole("button", { name: "Show timelapse and compare controls" })).toBeNull();
    fireEvent.change(screen.getByLabelText("Upload GeoJSON, KML or zipped shapefile"),
      { target: { files: [new File(["{}"], "aoi.json")] } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Run analysis" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Select analyses" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select all" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Site Profile" }));
    fireEvent.click(screen.getByRole("button", { name: "Run analysis" }));

    const toggle = await screen.findByRole("button", { name: "Show timelapse and compare controls" }, { timeout: 5000 });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("region", { name: "Map period controls" })).toBeNull();
    const panel = document.getElementById(toggle.getAttribute("aria-controls")!)!;
    expect(panel.hasAttribute("inert")).toBe(true);
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("region", { name: "Map period controls" }).classList.contains("is-open")).toBe(true);
    expect(panel.hasAttribute("inert")).toBe(false);
    fireEvent.change(screen.getByRole("combobox", { name: "Period" }), { target: { value: "2020" } });
    fireEvent.click(screen.getByRole("button", { name: "Play timeline" }));
    expect(screen.getByRole("button", { name: "Pause timeline" })).toBeTruthy();
    fireEvent.click(toggle);
    expect(screen.queryByRole("button", { name: "Pause timeline" })).toBeNull();
    fireEvent.click(toggle);
    expect(screen.getByRole("button", { name: "Play timeline" })).toBeTruthy();
    fireEvent.click(screen.getByRole("switch", { name: "Switch between Timelaps and Slider" }));
    fireEvent.change(screen.getByRole("combobox", { name: "Left comparison period" }), { target: { value: "2021" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Right comparison period" }), { target: { value: "2020" } });
    fireEvent.click(toggle);
    expect(panel.classList.contains("is-open")).toBe(false);
    fireEvent.click(toggle);
    expect(screen.getByRole("switch", { name: "Switch between Timelaps and Slider" }).getAttribute("aria-checked")).toBe("true");
    expect((screen.getByRole("combobox", { name: "Left comparison period" }) as HTMLSelectElement).value).toBe("2021");
    expect((screen.getByRole("combobox", { name: "Right comparison period" }) as HTMLSelectElement).value).toBe("2020");
    view.unmount();
  }, 10000);

  it.each([false, true])("cancels groundwater when clearing the area (batch submission pending: %s)", async pending => {
    const geometry = { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] };
    let releaseBatch!: (value: unknown) => void;
    let releaseGroundwater!: (value: unknown) => void;
    mocks.post.mockReset();
    mocks.get.mockReset();
    mocks.upload.mockResolvedValue({ geometry, bbox: [75, 27, 75.01, 27.01], area_km2: 1 });
    mocks.get.mockImplementation(async (path: string) => {
      if (path === "/api/config") return { basemaps: [{ id: "blank" }], default_basemap: "blank",
        start_year: 2020, water_start_year: 2020, region_bounds: [74, 26, 76, 28],
        nav_bounds: [74, 26, 76, 28], store: { ready: true }, selective_analysis: true };
      if (path.startsWith("/api/coverage")) return { type: "FeatureCollection", features: [] };
      throw new Error(`Unexpected GET ${path}`);
    });
    mocks.post.mockImplementation(async (path: string) => {
      if (path === "/api/analysis-batches") return pending
        ? new Promise(resolve => { releaseBatch = resolve; })
        : { id: "batch-clear", run_id: "RUN_20261124_001" };
      if (path === "/api/groundwater/refresh") return new Promise(resolve => { releaseGroundwater = resolve; });
      if (path === "/api/jobs/cancel-all" || path === "/api/analysis-batches/batch-clear/cancel" || path.startsWith("/api/run-logs/")) return {};
      throw new Error(`Unexpected POST ${path}`);
    });
    const view = render(<App />);
    await screen.findByRole("button", { name: "Run analysis" });
    fireEvent.change(screen.getByLabelText("Upload GeoJSON, KML or zipped shapefile"),
      { target: { files: [new File(["{}"], "aoi.json")] } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Run analysis" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Run analysis" }));
    await waitFor(() => expect(mocks.post).toHaveBeenCalledWith("/api/analysis-batches", expect.anything()));
    if (!pending) {
      await waitFor(() => expect(mocks.post).toHaveBeenCalledWith("/api/groundwater/refresh", expect.anything()));
      expect(screen.getByTestId("results-panel").getAttribute("data-groundwater-enabled")).toBe("false");
    }
    fireEvent.click(screen.getByRole("button", { name: "Clear area" }));
    if (pending) await act(async () => { releaseBatch({ id: "batch-clear", run_id: "RUN_20261124_001" }); });
    await waitFor(() => expect(mocks.post).toHaveBeenCalledWith("/api/analysis-batches/batch-clear/cancel", {}));
    if (!pending) await act(async () => { releaseGroundwater({ result: {}, failed_requests: 0 }); });
    expect(screen.queryByTestId("results-panel")).toBeNull();
    if (pending) expect(mocks.post.mock.calls.some(([path]) => path === "/api/groundwater/refresh")).toBe(false);
    view.unmount();
  });

  it("toggles soil and major-aquifer maps with chart-matching colors", async () => {
    const geometry = { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] };
    const feature = (name: string, color: string, principal_name?: string, major_name?: string) => ({
      type: "Feature", geometry, properties: { name, color, principal_name, major_name },
    });
    mocks.post.mockReset();
    mocks.upload.mockResolvedValue({ geometry, bbox: [75, 27, 75.01, 27.01], area_km2: 1 });
    mocks.areaProfilePreview.mockResolvedValue({ url: "blob:test", bounds: [[27, 75], [27.01, 75.01]], legend: null });
    mocks.post.mockImplementation(async (path: string) => path === "/api/analysis-batches"
      ? { id: "vector-batch", run_id: "RUN_VECTORS" } : {});
    mocks.get.mockImplementation(async (path: string) => {
      if (path === "/api/config") return { basemaps: [{ id: "blank" }], default_basemap: "blank",
        start_year: 2020, water_start_year: 2020, region_bounds: [74, 26, 76, 28],
        nav_bounds: [74, 26, 76, 28], store: { ready: true }, selective_analysis: true };
      if (path === "/api/analysis-batches/vector-batch") return { id: "vector-batch", run_id: "RUN_VECTORS",
        status: "completed", step: 5, sequence_version: 3, terrain_id: null, runoff_id: null, vegetation_id: null,
        water_id: null, area_profile_id: "p", errors: [], last_error: null };
      if (path === "/api/area-profiles/p") return { id: "p", status: "completed", result: { years: [2020],
        aquifer_profile: { principal_aquifers: [{ name: "Alluvium", major_aquifers: [{ name: "Older", shade: "#123456" }] }] } } };
      if (path.includes("/vector-profile/soil")) return { type: "FeatureCollection", features: [feature("Fine Texture", "#8c4a32")] };
      if (path.includes("/vector-profile/aquifer")) return { type: "FeatureCollection", features: [feature("Older", "#abcdef", "Alluvium", "Older")] };
      if (path.startsWith("/api/coverage")) return { type: "FeatureCollection", features: [] };
      throw new Error(`Unexpected GET ${path}`);
    });
    const view = render(<App />);
    await screen.findByRole("button", { name: "Run analysis" });
    fireEvent.change(screen.getByLabelText("Upload GeoJSON, KML or zipped shapefile"),
      { target: { files: [new File(["{}"], "aoi.json")] } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Run analysis" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Select analyses" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select all" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Site Profile" }));
    fireEvent.click(screen.getByRole("button", { name: "Run analysis" }));
    const soil = await screen.findByRole("checkbox", { name: "Soil texture" }, { timeout: 5000 });
    const aquifer = screen.getByRole("checkbox", { name: "Major aquifers" });
    fireEvent.click(soil);
    fireEvent.click(aquifer);
    await screen.findByText("Fine Texture");
    await screen.findByText("Alluvium — Older");
    expect(screen.getByTestId("map-layers").getAttribute("data-vectors")).toContain("#123456");
    expect(screen.getByTestId("map-layers").getAttribute("data-vectors")).toContain("#8c4a32");
    fireEvent.click(soil);
    expect(screen.getByTestId("map-layers").getAttribute("data-vectors")).not.toContain("#8c4a32");
    view.unmount();
  }, 10000);

  it("prevents analysis submission when the backend does not support selections", async () => {
    const geometry = { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] };
    mocks.post.mockReset();
    mocks.upload.mockResolvedValue({ geometry, bbox: [75, 27, 75.01, 27.01], area_km2: 1 });
    mocks.get.mockImplementation(async (path: string) => {
      if (path === "/api/config") return { basemaps: [{ id: "blank" }], default_basemap: "blank",
        start_year: 2020, water_start_year: 2020, region_bounds: [74, 26, 76, 28],
        nav_bounds: [74, 26, 76, 28], store: { ready: true } };
      if (path.startsWith("/api/coverage")) return { type: "FeatureCollection", features: [] };
      throw new Error(`Unexpected GET ${path}`);
    });
    const view = render(<App />);
    await screen.findByText("Restart the backend and worker to enable analysis selection.");
    fireEvent.change(screen.getByLabelText("Upload GeoJSON, KML or zipped shapefile"),
      { target: { files: [new File(["{}"], "aoi.json")] } });
    await waitFor(() => expect(mocks.upload).toHaveBeenCalled());
    expect((screen.getByRole("button", { name: "Run analysis" }) as HTMLButtonElement).disabled).toBe(true);
    expect(mocks.post.mock.calls.some(([path]) => path === "/api/analysis-batches")).toBe(false);
    view.unmount();
  });

  it("runs only selected analyses, requires a selection, and retains choices between runs", async () => {
    const geometry = { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] };
    mocks.post.mockReset();
    mocks.get.mockReset();
    mocks.upload.mockResolvedValue({ geometry, bbox: [75, 27, 75.01, 27.01], area_km2: 1 });
    let runs = 0;
    mocks.post.mockImplementation(async (path: string) => {
      if (path === "/api/analysis-batches") return { id: `batch-${++runs}`, run_id: `RUN_20261124_00${runs}` };
      if (path === "/api/groundwater/refresh") return { districts: 0, observations_updated: 0, failed_requests: 0,
        elevation_sampling: { sampled: 0, missing: 0 }, result: { monthly: [], stations: [] } };
      if (path.startsWith("/api/run-logs/")) return {};
      throw new Error(`Unexpected POST ${path}`);
    });
    mocks.get.mockImplementation(async (path: string) => {
      if (path === "/api/config") return { basemaps: [{ id: "blank" }], default_basemap: "blank",
        start_year: 2020, water_start_year: 2020, region_bounds: [74, 26, 76, 28],
        nav_bounds: [74, 26, 76, 28], store: { ready: true }, selective_analysis: true };
      if (path.startsWith("/api/analysis-batches/")) return {
        id: `batch-${runs}`, run_id: `RUN_20261124_00${runs}`, status: "completed", step: 5, sequence_version: 2,
        terrain_id: null, runoff_id: null, vegetation_id: null, water_id: null, area_profile_id: null,
        errors: [], last_error: null,
      };
      if (path.startsWith("/api/coverage")) return { type: "FeatureCollection", features: [] };
      throw new Error(`Unexpected GET ${path}`);
    });
    const view = render(<App />);
    await screen.findByRole("button", { name: "Run analysis" });
    fireEvent.change(screen.getByLabelText("Upload GeoJSON, KML or zipped shapefile"),
      { target: { files: [new File(["{}"], "aoi.json")] } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Run analysis" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Select analyses" }));
    const choices = screen.getByRole("group", { name: "Analyses to run" });
    const selectAll = within(choices).getByRole("checkbox", { name: "Select all" }) as HTMLInputElement;
    expect(within(choices).getAllByRole("checkbox").every(checkbox => (checkbox as HTMLInputElement).checked)).toBe(true);
    fireEvent.click(selectAll);
    expect(within(choices).getAllByRole("checkbox").every(checkbox => !(checkbox as HTMLInputElement).checked)).toBe(true);
    expect((screen.getByRole("button", { name: "Run analysis" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(within(choices).getByRole("checkbox", { name: "Groundwater" }));
    expect(selectAll.indeterminate).toBe(true);
    fireEvent.click(selectAll);
    expect(selectAll.checked).toBe(true);
    expect(within(choices).getAllByRole("checkbox").every(checkbox => (checkbox as HTMLInputElement).checked)).toBe(true);
    fireEvent.click(selectAll);
    fireEvent.click(within(choices).getByRole("checkbox", { name: "Groundwater" }));
    fireEvent.click(screen.getByRole("button", { name: "Run analysis" }));
    await waitFor(() => expect(mocks.post).toHaveBeenCalledWith("/api/analysis-batches", expect.objectContaining({ selected_analyses: ["groundwater"] })));
    await waitFor(() => expect(mocks.post).toHaveBeenCalledWith("/api/groundwater/refresh", expect.objectContaining({ prepare_aoi_dem: true })));
    expect(screen.getByTestId("results-panel").getAttribute("data-groundwater-enabled")).toBe("true");
    await waitFor(() => expect((screen.getByRole("button", { name: "Run analysis" }) as HTMLButtonElement).disabled).toBe(false), { timeout: 5000 });
    fireEvent.click(screen.getByRole("button", { name: "Select analyses" }));
    expect((screen.getByRole("checkbox", { name: "Groundwater" }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByRole("checkbox", { name: "Terrain" }) as HTMLInputElement).checked).toBe(false);
    fireEvent.click(screen.getByRole("checkbox", { name: "Groundwater" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Vegetation" }));
    mocks.post.mockClear();
    fireEvent.click(screen.getByRole("button", { name: "Run analysis" }));
    await waitFor(() => expect(mocks.post).toHaveBeenCalledWith("/api/analysis-batches", expect.objectContaining({ selected_analyses: ["vegetation"] })));
    expect(mocks.post.mock.calls.some(([path]) => path === "/api/groundwater/refresh")).toBe(false);
    expect(screen.getByTestId("results-panel").getAttribute("data-groundwater-enabled")).toBe("false");
    view.unmount();
  });

  it("navigates to exact coordinates without geocoding and preserves place searches", async () => {
    mocks.searchPlaces.mockReset();
    mocks.get.mockImplementation(async (path: string) => {
      if (path === "/api/config") return { basemaps: [{ id: "blank" }], default_basemap: "blank",
        start_year: 2020, water_start_year: 2020, region_bounds: [74, 26, 76, 28],
        nav_bounds: [73, 25, 77, 29], store: { ready: true }, selective_analysis: true };
      throw new Error(`Unexpected GET ${path}`);
    });
    const view = render(<App />);
    const input = await screen.findByRole("textbox", { name: "Search places, addresses or latitude, longitude" });
    const submit = screen.getByRole("button", { name: "Search locations" });
    const map = screen.getByTestId("map-layers");
    fireEvent.change(input, { target: { value: " 27.1234567, 75.9876543 " } });
    fireEvent.click(submit);
    expect(map.getAttribute("data-search-lat")).toBe("27.1234567");
    expect(map.getAttribute("data-search-lon")).toBe("75.9876543");
    expect(map.getAttribute("data-search-inside")).toBe("true");
    expect(mocks.searchPlaces).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: "27°23'22.9\"N 76°42'40.3\"E" } });
    fireEvent.click(submit);
    expect(Number(map.getAttribute("data-search-lat"))).toBeCloseTo(27 + 23 / 60 + 22.9 / 3600, 10);
    expect(Number(map.getAttribute("data-search-lon"))).toBeCloseTo(76 + 42 / 60 + 40.3 / 3600, 10);
    expect(mocks.searchPlaces).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: "27°60'N 76°42'E" } });
    fireEvent.click(submit);
    expect(screen.getByRole("alert").textContent).toContain("latitude, longitude");
    expect(Number(map.getAttribute("data-search-lat"))).toBeCloseTo(27 + 23 / 60 + 22.9 / 3600, 10);
    expect(mocks.searchPlaces).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: "-10.25, 70.125" } });
    fireEvent.click(submit);
    expect(map.getAttribute("data-search-lat")).toBe("-10.25");
    expect(map.getAttribute("data-search-lon")).toBe("70.125");
    expect(screen.getByText(/Outside available data boundary/)).toBeTruthy();

    fireEvent.change(input, { target: { value: "91, 70" } });
    fireEvent.click(submit);
    expect(screen.getByRole("alert").textContent).toContain("latitude between");
    expect(map.getAttribute("data-search-lat")).toBe("-10.25");
    expect(mocks.searchPlaces).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: "27.5, 75.5, 1" } });
    fireEvent.click(submit);
    expect(screen.getByRole("alert").textContent).toContain("latitude, longitude");
    expect(mocks.searchPlaces).not.toHaveBeenCalled();

    let resolveSearch!: (result: { results: Array<{ name: string; lat: number; lon: number; inside_region: boolean }> }) => void;
    mocks.searchPlaces.mockImplementationOnce(() => new Promise(resolve => { resolveSearch = resolve; }));
    fireEvent.change(input, { target: { value: "Jaipur" } });
    fireEvent.click(submit);
    expect(mocks.searchPlaces).toHaveBeenCalledWith("Jaipur");
    fireEvent.change(input, { target: { value: "27.5, 75.5" } });
    fireEvent.click(submit);
    await act(async () => { resolveSearch({ results: [{ name: "Old result", lat: 1, lon: 2, inside_region: false }] }); });
    expect(map.getAttribute("data-search-lat")).toBe("27.5");
    expect(screen.queryByText("Old result")).toBeNull();

    mocks.searchPlaces.mockResolvedValueOnce({ results: [{ name: "Jaipur", lat: 26.9, lon: 75.8, inside_region: true }] });
    fireEvent.change(input, { target: { value: "Jaipur" } });
    fireEvent.click(submit);
    fireEvent.click(await screen.findByRole("option", { name: /Jaipur/ }));
    expect(map.getAttribute("data-search-lat")).toBe("26.9");
    expect(map.getAttribute("data-search-lon")).toBe("75.8");
    view.unmount();
  });

  it("shows each completed product without waiting for another preview", async () => {
    const geometry = { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] };
    const legend = { type: "ramp", unit: "m", min: 0, max: 1, stops: [[0, "#000000"], [1, "#ffffff"]] };
    const image = { url: "blob:test", bounds: [[27, 75], [27.01, 75.01]], legend };
    mocks.phase = 0;
    mocks.finished = false;
    mocks.catchmentCalls = 0;
    mocks.map.fitBounds.mockClear();
    mocks.map.invalidateSize.mockClear();
    mocks.releaseCatchment = null;
    let releaseGroundwater!: (value: unknown) => void;
    mocks.upload.mockResolvedValue({ geometry, bbox: [75, 27, 75.01, 27.01], area_km2: 1 });
    mocks.post.mockImplementation(async (path: string) => {
      if (path === "/api/analysis-batches") return { id: "batch-1", run_id: "RUN_20261124_001" };
      if (path === "/api/groundwater/refresh") return new Promise(resolve => { releaseGroundwater = resolve; });
      if (path === "/api/run-logs/RUN_20261124_001/response-received") return { response_recorded: true };
      if (path === "/api/run-logs/RUN_20261124_001/displayed") return { display_recorded: true };
      if (path === "/api/terrain/analyses/t/runoff") return { job_id: "r-new" };
      if (path === "/api/terrain/analyses/t/runoff/r-new/catchment") {
        mocks.catchmentCalls++;
        if (mocks.catchmentCalls === 1) return new Promise(resolve => { mocks.releaseCatchment = resolve; });
        return { type: "Feature", geometry: { type: "Polygon", coordinates: [] },
          properties: { feature_id: "segment-2", downstream_index: 2, area_km2: 3, aoi_area_km2: 2,
            aoi_share_pct: 20, mean_elevation_m: 120, mean_slope_degrees: 3, upstream_corridors: 1,
            raster_edge_clipped: false, natural_boundary: null, clipped_boundary: null,
            full_corridor: { type: "LineString", coordinates: [[75, 27], [75.01, 27.01]] } } };
      }
      throw new Error(`Unexpected POST ${path}`);
    });
    mocks.get.mockImplementation(async (path: string) => {
      if (path === "/api/config") return { basemaps: [{ id: "blank" }], default_basemap: "blank",
        start_year: 2020, water_start_year: 2020, region_bounds: [74, 26, 76, 28],
        nav_bounds: [74, 26, 76, 28], store: { ready: true }, selective_analysis: true };
      if (path === "/api/analysis-batches/batch-1") return {
        id: "batch-1", run_id: "RUN_20261124_001", status: mocks.finished ? "completed" : "running",
        step: mocks.finished ? 5 : mocks.phase ? 4 : 2, sequence_version: 2, terrain_id: "t",
        runoff_id: "r", vegetation_id: "v", water_id: mocks.phase ? "w" : null,
        area_profile_id: "p", errors: [], last_error: null,
      };
      if (path === "/api/groundwater/refresh/RUN_20261124_001/progress") return { done: 1, total: 2, pages: 3 };
      if (path === "/api/terrain/analyses/t") return { id: "t", product: "terrain", status: "completed", result: { summary: {} } };
      if (path === "/api/terrain/analyses/t/layers") return { layers: [
        { id: "elevation_m", label: "Elevation" }, { id: "twi", label: "TWI" },
        { id: "twi_class", label: "Wetness class" }, { id: "hillshade", label: "Hillshade" },
      ] };
      if (path === "/api/terrain/analyses/t/runoff/r") return { status: "completed", result: {
        type: "FeatureCollection", threshold_km2: 1, threshold_method: "context_p90_v1", features: [],
        network_method: "longest_branch_aoi_v1",
        confluences: [],
        longest_corridor: { aoi_length_km: 99, upstream_aoi_area_km2: 1 },
        contributing_area_distribution: { binning: "linear_v1", min: 1, max: 1, count: 1, mean: 1, q1: 1, median: 1, q3: 1, p90: 1,
          bins: [{ start: 1, end: 1, count: 1 }] },
      } };
      if (path === "/api/terrain/analyses/t/runoff/r-new") return { status: "completed", result: {
        type: "FeatureCollection", threshold_km2: 1, threshold_method: "context_p90_v1", features: [],
        network_method: "longest_branch_aoi_v1",
        confluences: [],
        corridor_length_distribution: { binning: "log_length_v1", length_basis: "aoi_length_km",
          corridor_count: 0, min_length_km: null, max_length_km: null,
          min_catchment_area_km2: null, max_catchment_area_km2: null, bins: [] },
        contributing_area_distribution: { binning: "log_v1", min: 1, max: 1, count: 1, mean: 1, q1: 1, median: 1, q3: 1, p90: 1,
          bins: [{ start: 1, end: 1, count: 1 }] },
        longest_corridor: { aoi_length_km: 2, upstream_aoi_area_km2: 1 },
      } };
      if (path === "/api/analyses/v") return { id: "v", product: "vegetation", status: mocks.phase ? "completed" : "running", result: mocks.phase ? {} : null };
      if (path === "/api/analyses/w") return { id: "w", product: "water", status: "completed", result: {} };
      if (path === "/api/area-profiles/p") return { id: "p", product: "area_profile", status: "completed", result: { years: [2020, 2021, 2025] } };
      if (path.includes("/class-at-point")) {
        if (path.includes("lon=0")) throw new mocks.ApiError("outside_aoi", "outside", 422);
        if (path.includes("lon=1")) throw new mocks.ApiError("invalid_point", "Cached raster is invalid", 422);
        return new Promise(resolve => { mocks.releaseProfilePoint = resolve; });
      }
      if (path.endsWith("/layers")) return { months: ["2020-01", "2021-01"], seasons: [], years: [2020, 2021] };
      throw new Error(`Unexpected GET ${path}`);
    });
    mocks.terrainPreview.mockImplementation(async (_id: string, layer: string) => layer === "twi_class"
      ? { ...image, legend: { type: "classes", items: [{ label: "High", color: "#2171b5" }] } } : image);
    mocks.preview.mockImplementation((id: string) => id === "w"
      ? new Promise(resolve => { mocks.releaseWater = resolve; }) : Promise.resolve(image));
    mocks.areaProfilePreview.mockResolvedValue(image);

    const view = render(<App />);
    const boundsSpy = vi.spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue(new DOMRect(0, 0, 600, 400));
    await screen.findByRole("button", { name: "Run analysis" });
    const header = view.container.querySelector("header")!;
    expect(within(header).getAllByRole("img").map(image => image.getAttribute("alt"))).toEqual(["Sattva logo", "TerraPulse logo"]);
    expect(within(header).queryByRole("link", { name: "Guide Book" })).toBeNull();
    const help = within(header).getByRole("button", { name: "Help & Information" });
    fireEvent.click(help);
    const helpDialog = within(header).getByRole("dialog", { name: "Help & Information" });
    expect(within(helpDialog).getByRole("link", { name: "Guide Book" }).getAttribute("href"))
      .toContain("docs.google.com/document/");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(within(header).queryByRole("dialog", { name: "Help & Information" })).toBeNull();
    fireEvent.change(screen.getByLabelText("Upload GeoJSON, KML or zipped shapefile"),
      { target: { files: [new File(["{}"], "aoi.json")] } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Run analysis" }) as HTMLButtonElement).disabled).toBe(false));
    const coverage = screen.getByRole("switch", { name: "Data coverage" }) as HTMLInputElement;
    expect(coverage.checked).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Run analysis" }));
    await waitFor(() => expect(mocks.post).toHaveBeenCalledWith("/api/groundwater/refresh", {
      geometry, start_year: 2020, end_year: new Date().getFullYear(), run_id: "RUN_20261124_001",
    }));
    expect(coverage.checked).toBe(false);
    expect(mocks.map.fitBounds).not.toHaveBeenCalled();
    await screen.findByRole("progressbar", { name: "Analysis progress (estimated by step)" });
    await screen.findByText(/Ongoing process: .*Groundwater/, {}, { timeout: 5000 });
    await screen.findByText(/Groundwater groups 1\/2, API pages 3/, {}, { timeout: 5000 });
    expect(screen.getByTestId("results-panel").getAttribute("data-groundwater-enabled")).toBe("false");
    expect((screen.getByRole("button", { name: "Full report" }) as HTMLButtonElement).disabled).toBe(true);
    await screen.findByRole("checkbox", { name: "Elevation (m)" }, { timeout: 5000 });
    const landCover = await screen.findByRole("checkbox", { name: "Annual Land cover" }, { timeout: 5000 });
    await waitFor(() => expect(mocks.areaProfilePreview).toHaveBeenCalledWith("p", 2025, null));
    expect(mocks.map.fitBounds).toHaveBeenCalledTimes(1);
    expect(mocks.map.fitBounds).toHaveBeenCalledWith([[27, 75], [27.01, 75.01]], { padding: [40, 40] });
    expect(screen.getByTestId("results-panel").getAttribute("data-run-id")).toBe("RUN_20261124_001");
    expect(screen.getByRole("region", { name: "Administrative boundaries" })).toBeTruthy();
    expect(screen.getByText("1/5 finished · Ongoing process: Runoff, Groundwater · Groundwater groups 1/2, API pages 3 · Queued: Vegetation, Surface Water")).toBeTruthy();
    expect(screen.getByText("AOI area: 1.00 km²")).toBeTruthy();
    expect(screen.queryByText("Terrain (GEM-15)")).toBeNull();
    expect(screen.getByTestId("map-layers").getAttribute("data-terrain")).toBe("true");
    const hillshade = screen.getByRole("checkbox", { name: "Hillshade" });
    expect(screen.getByTestId("map-layers").getAttribute("data-hillshade-visible")).toBe("false");
    fireEvent.click(hillshade);
    expect(screen.getByTestId("map-layers").getAttribute("data-hillshade-visible")).toBe("true");
    expect(screen.getByTestId("map-layers").getAttribute("data-hillshade-opacity")).toBe("1");
    const wetnessToggle = screen.getByRole("checkbox", { name: "Potential Water Accumulation" });
    expect(screen.queryByRole("combobox", { name: "Potential Water Accumulation display" })).toBeNull();
    expect(mocks.terrainPreview).toHaveBeenCalledWith("t", "twi_class");
    expect(mocks.terrainPreview).not.toHaveBeenCalledWith("t", "twi");
    expect(screen.getByTestId("wetness-chart-legend").textContent).toBe("#2171b5");
    await waitFor(() => expect(screen.getByTestId("runoff-summary").textContent).toBe("2"));
    expect(screen.queryByRole("checkbox", { name: "P90 Runoff Paths" })).toBeNull();
    fireEvent.click(screen.getByRole("checkbox", { name: "Potential Runoff Corridors" }));
    fireEvent.click(screen.getByRole("button", { name: "Select test corridor 1" }));
    await waitFor(() => expect(mocks.releaseCatchment).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Select test corridor 2" }));
    await waitFor(() => expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("segment-2"));
    mocks.releaseCatchment!({ type: "Feature", geometry: { type: "Polygon", coordinates: [] },
      properties: { feature_id: "segment-1", downstream_index: 1, area_km2: 1, aoi_area_km2: 0.5 } });
    await waitFor(() => expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("segment-2"));
    expect(mocks.post).toHaveBeenLastCalledWith("/api/terrain/analyses/t/runoff/r-new/catchment", { feature_id: "segment-2" });
    expect(screen.queryByRole("checkbox", { name: "Show contributing area" })).toBeNull();
    const showRunoff = screen.getByRole("checkbox", { name: "Potential Runoff Corridors" });
    fireEvent.click(showRunoff);
    expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("none");
    fireEvent.click(showRunoff);
    expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("segment-2");
    fireEvent.click(screen.getByRole("button", { name: "Select test corridor 2" }));
    await waitFor(() => expect(mocks.catchmentCalls).toBe(3));
    await waitFor(() => expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("segment-2"));
    fireEvent.click(screen.getByRole("button", { name: "Click outside corridors" }));
    expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("none");
    mocks.post.mockResolvedValueOnce({ type: "Feature", geometry: { type: "Polygon", coordinates: [] },
      properties: { feature_id: "segment-1", downstream_index: 1, area_km2: 1 } });
    fireEvent.click(screen.getByRole("button", { name: "Select test corridor 1" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Catchment area within the AOI is unavailable");
    expect(screen.getByTestId("map-layers").getAttribute("data-catchment")).toBe("none");
    fireEvent.click(screen.getByRole("button", { name: "Click outside corridors" }));
    expect(screen.getByTestId("map-layers").getAttribute("data-wetness")).toBe("false");
    fireEvent.click(wetnessToggle);
    expect(screen.getByText("High")).toBeTruthy();
    expect(screen.getByTestId("map-layers").getAttribute("data-wetness")).toBe("true");
    fireEvent.click(wetnessToggle);
    expect(screen.getByTestId("map-layers").getAttribute("data-wetness")).toBe("false");
    expect(screen.queryByRole("checkbox", { name: /Vegetation/ })).toBeNull();

    mocks.phase = 1;
    await screen.findByRole("checkbox", { name: "Vegetation (m)" }, { timeout: 5000 });
    fireEvent.click(screen.getByRole("button", { name: "Show timelapse and compare controls" }));
    expect((screen.getByRole("combobox", { name: "Month, season, or year" }) as HTMLSelectElement).value).toBe("annual");
    expect((screen.getByRole("combobox", { name: "Period" }) as HTMLSelectElement).value).toBe("2025");
    expect(mocks.map.fitBounds).toHaveBeenCalledTimes(1);
    await screen.findByText("3/5 finished · Ongoing process: Surface Water, Groundwater · Groundwater groups 1/2, API pages 3 · Queued: None", {}, { timeout: 5000 });
    expect(screen.getByTestId("map-layers").getAttribute("data-vegetation")).toBe("false");
    fireEvent.click(screen.getByRole("button", { name: "Analysis layer opacity" }));
    fireEvent.change(screen.getByRole("slider", { name: /Layer opacity/ }), { target: { value: "0.5" } });
    expect(screen.getByTestId("map-layers").getAttribute("data-hillshade-opacity")).toBe("1");
    expect(screen.queryByRole("checkbox", { name: "Surface Water (m)" })).toBeNull();
    await waitFor(() => expect(mocks.releaseWater).toBeTruthy());
    mocks.releaseWater!(image);
    await screen.findByRole("checkbox", { name: "Surface Water (m)" });
    expect(screen.getByTestId("map-layers").getAttribute("data-water")).toBe("false");
    expect(screen.queryByRole("button", { name: "Run Area Profile" })).toBeNull();
    fireEvent.click(landCover);
    expect((screen.getByRole("combobox", { name: "Month, season, or year" }) as HTMLSelectElement).value).toBe("annual");
    fireEvent.change(screen.getByRole("combobox", { name: "Month, season, or year" }), { target: { value: "class" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Period" }), { target: { value: "2020-01" } });
    expect(screen.getByTestId("map-layers").getAttribute("data-profile")).toBe("false");
    fireEvent.click(screen.getByRole("button", { name: "Play timeline" }));
    fireEvent.click(landCover);
    expect(screen.getByRole("button", { name: "Play timeline" })).toBeTruthy();
    expect((screen.getByRole("combobox", { name: "Month, season, or year" }) as HTMLSelectElement).value).toBe("annual");
    expect((screen.getByRole("combobox", { name: "Period" }) as HTMLSelectElement).value).toBe("2025");
    fireEvent.change(screen.getByRole("combobox", { name: "Period" }), { target: { value: "2021" } });
    await waitFor(() => expect(mocks.areaProfilePreview).toHaveBeenCalledWith("p", 2021, null));
    fireEvent.click(screen.getByRole("button", { name: "Identify inside" }));
    await waitFor(() => expect(mocks.releaseProfilePoint).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Identify outside" }));
    await waitFor(() => expect(screen.getByTestId("profile-selection").textContent).toBe("none"));
    fireEvent.click(screen.getByRole("button", { name: "Identify invalid" }));
    expect(await screen.findAllByText("Cached raster is invalid")).not.toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Identify outside" }));
    await waitFor(() => expect(screen.queryByText("Cached raster is invalid")).toBeNull());
    mocks.releaseProfilePoint!({ code: 1, class_name: "Water", year: 2021 });
    await waitFor(() => expect(screen.getByTestId("profile-selection").textContent).toBe("none"));
    expect(screen.queryByText("outside")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Identify inside" }));
    await waitFor(() => expect(mocks.releaseProfilePoint).toBeTruthy());
    mocks.releaseProfilePoint!({ code: 1, class_name: "Water", year: 2021 });
    await waitFor(() => expect(screen.getByTestId("profile-selection").textContent).toBe("1"));
    await waitFor(() => expect(mocks.areaProfilePreview).toHaveBeenCalledWith("p", 2021, 1));
    fireEvent.click(screen.getByRole("button", { name: "Identify outside" }));
    await waitFor(() => expect(screen.getByTestId("profile-selection").textContent).toBe("none"));
    fireEvent.change(screen.getByRole("combobox", { name: "Period" }), { target: { value: "2020" } });
    await waitFor(() => expect(mocks.areaProfilePreview).toHaveBeenCalledWith("p", 2020, null));
    mocks.preview.mockResolvedValue(image);
    fireEvent.click(screen.getByRole("switch", { name: "Switch between Timelaps and Slider" }));
    fireEvent.change(screen.getByRole("combobox", { name: "Left comparison period" }), { target: { value: "2020" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Right comparison period" }), { target: { value: "2021" } });
    await waitFor(() => expect(screen.getByTestId("map-layers").getAttribute("data-profile-compare")).toBe("true"));
    fireEvent.change(screen.getByRole("combobox", { name: "Month, season, or year" }), { target: { value: "class" } });
    expect((screen.getByRole("combobox", { name: "Month, season, or year" }) as HTMLSelectElement).value).toBe("class");
    fireEvent.click(landCover);
    fireEvent.click(landCover);
    expect((screen.getByRole("combobox", { name: "Month, season, or year" }) as HTMLSelectElement).value).toBe("annual");
    expect((screen.getByRole("combobox", { name: "Right comparison period" }) as HTMLSelectElement).value).toBe("2025");
    await waitFor(() => expect(screen.getByTestId("map-layers").getAttribute("data-profile-compare")).toBe("true"));
    mocks.finished = true;
    await waitFor(() => expect(mocks.post).toHaveBeenCalledWith(
      "/api/run-logs/RUN_20261124_001/displayed",
      expect.objectContaining({
        click_to_display_seconds: expect.any(Number),
        frontend_render_seconds: expect.any(Number),
      }),
    ), { timeout: 3000 });
    expect(screen.getByRole("progressbar", { name: "Analysis progress (estimated by step)" }).getAttribute("aria-valuenow")).toBe("89");
    expect(screen.getByText("4/5 finished · Ongoing process: Groundwater · Groundwater groups 1/2, API pages 3 · Queued: None")).toBeTruthy();
    await act(async () => { releaseGroundwater({ result: {}, observations_updated: 0, districts: 1, failed_requests: 0, elevation_sampling: { sampled: 0, missing: 0 } }); });
    expect(screen.getByTestId("results-panel").getAttribute("data-groundwater-enabled")).toBe("true");
    await waitFor(() => expect((screen.getByRole("button", { name: "Full report" }) as HTMLButtonElement).disabled).toBe(false));
    const openReport = vi.spyOn(window, "open").mockReturnValue(null);
    fireEvent.click(screen.getByRole("button", { name: "Full report" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Site name" }), { target: { value: "Test site" } });
    fireEvent.click(screen.getByRole("button", { name: "Open report" }));
    expect(openReport).toHaveBeenCalledWith("/report/view?batch_id=batch-1&site_name=Test%20site", "_blank", "noopener,noreferrer");
    openReport.mockRestore();
    await waitFor(() => expect(screen.queryByRole("progressbar", { name: "Analysis progress (estimated by step)" })).toBeNull());
    expect(mocks.map.fitBounds).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Zoom to area" }));
    expect(mocks.map.fitBounds).toHaveBeenCalledTimes(2);
    expect(mocks.post.mock.calls.map(call => call[0])).toEqual(["/api/analysis-batches",
      "/api/run-logs/RUN_20261124_001/response-received", "/api/groundwater/refresh", "/api/terrain/analyses/t/runoff",
      "/api/terrain/analyses/t/runoff/r-new/catchment", "/api/terrain/analyses/t/runoff/r-new/catchment",
      "/api/terrain/analyses/t/runoff/r-new/catchment",
      "/api/terrain/analyses/t/runoff/r-new/catchment",
      "/api/run-logs/RUN_20261124_001/displayed"]);
    boundsSpy.mockRestore();
    view.unmount();
  }, 10000);

  it("uses the latest available land-cover year when 2025 is absent", async () => {
    const geometry = { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] };
    const image = { url: "blob:test", bounds: [[27, 75], [27.01, 75.01]], legend: null };
    mocks.areaProfilePreview.mockClear();
    mocks.upload.mockResolvedValue({ geometry, bbox: [75, 27, 75.01, 27.01], area_km2: 1 });
    mocks.post.mockImplementation(async (path: string) => {
      if (path === "/api/analysis-batches") return { id: "fallback", run_id: "RUN_FALLBACK" };
      if (path === "/api/groundwater/refresh") throw new Error("WRIS unavailable");
      if (path.startsWith("/api/run-logs/")) return {};
      throw new Error(`Unexpected POST ${path}`);
    });
    mocks.get.mockImplementation(async (path: string) => {
      if (path === "/api/config") return { basemaps: [{ id: "blank" }], default_basemap: "blank",
        start_year: 2020, water_start_year: 2020, region_bounds: [74, 26, 76, 28],
        nav_bounds: [74, 26, 76, 28], store: { ready: true }, selective_analysis: true };
      if (path === "/api/analysis-batches/fallback") return {
        id: "fallback", run_id: "RUN_FALLBACK", status: "completed", step: 5, sequence_version: 2,
        terrain_id: null, runoff_id: null, vegetation_id: "v", water_id: null, area_profile_id: "p",
        errors: [], last_error: null,
      };
      if (path === "/api/analyses/v") return { id: "v", product: "vegetation", status: "completed", result: {} };
      if (path === "/api/area-profiles/p") return { id: "p", status: "completed", result: { years: [2020, 2021] } };
      if (path === "/api/analyses/v/layers") return { months: ["2026-01"], seasons: [], years: [2020, 2021, 2026] };
      throw new Error(`Unexpected GET ${path}`);
    });
    mocks.preview.mockResolvedValue(image);
    mocks.areaProfilePreview.mockResolvedValue(image);
    const view = render(<App />);
    await screen.findByRole("button", { name: "Run analysis" });
    fireEvent.change(screen.getByLabelText("Upload GeoJSON, KML or zipped shapefile"),
      { target: { files: [new File(["{}"], "aoi.json")] } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Run analysis" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Run analysis" }));
    await screen.findByText("Groundwater refresh failed: WRIS unavailable");
    await screen.findByRole("checkbox", { name: "Annual Land cover" }, { timeout: 5000 });
    await waitFor(() => expect((screen.getByRole("combobox", { name: "Period" }) as HTMLSelectElement).value).toBe("2021"));
    await waitFor(() => expect(mocks.areaProfilePreview).toHaveBeenCalledWith("p", 2021, null));
    view.unmount();
  }, 10000);
});
