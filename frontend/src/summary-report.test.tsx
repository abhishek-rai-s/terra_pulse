import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { cloneElement, StrictMode, type ReactElement } from "react";
import SummaryReport, { alignRainfallSoilMoisture } from "./components/SummaryReport";
import { downloadReportPdf, get, post } from "./api";
import { renderReportMap } from "./lib/report-static-map";

vi.mock("./api", () => ({ post: vi.fn(), get: vi.fn(), downloadReportPdf: vi.fn() }));
vi.mock("recharts", async importOriginal => {
  const recharts = await importOriginal<typeof import("recharts")>();
  return {
    ...recharts,
    ResponsiveContainer: ({ children }: { children: ReactElement<{ width: number; height: number }> }) =>
      cloneElement(children, { width: 600, height: 260 }),
  };
});
vi.mock("./lib/report-static-map", () => ({
  isMappableStation: (station: any) => Number.isFinite(station.longitude) && Number.isFinite(station.latitude),
  renderReportMap: vi.fn(async () => ({ image: "data:image/png;base64,dGVzdA==", legend: null, extentWidthM: 2200 })),
  renderLocator: vi.fn(() => "data:image/png;base64,dGVzdA=="),
}));
vi.mock("react-leaflet", async () => {
  const React = await import("react");
  const Box = ({ children }: any) => React.createElement("div", null, children);
  return { MapContainer: Box, TileLayer: () => null, GeoJSON: () => null, ImageOverlay: () => null,
    CircleMarker: Box, Tooltip: Box, ScaleControl: () => null,
    useMap: () => ({ getContainer: () => document.createElement("div"), invalidateSize: () => {}, fitBounds: () => {} }) };
});

const sampleReport = {
  report_id: "batch-1:2", generated_at: "2026-12-02T00:00:00Z", aoi: { area_km2: 12, geometry: { type: "Polygon", coordinates: [[[76, 13], [76.1, 13], [76.1, 13.1], [76, 13.1], [76, 13]]] } },
  period: { requested_start_year: 2017, requested_end_year: 2026, complete_calendar_years: [2017, 2025] },
  modules: {
    area_profile: { status: "not_assessed", metrics: {}, source: {}, data: {} },
    terrain: { status: "pending", metrics: {}, source: {}, data: {} },
    vegetation: { status: "completed", metrics: { available_months: { value: 12 } }, source: {},
      data: { monthly: [{ month: "2026-01", vegetation_km2: 2.5, observed_pct: 95, status: "valid" }] } },
    water: { status: "not_selected", metrics: {}, source: {}, data: {} },
    groundwater: { status: "not_assessed", metrics: {}, source: {}, reason: "No records", data: {} },
    climate: { status: "completed", metrics: {}, source: {}, coverage: {}, data: {} },
  },
  groundwater: { regional_station_count: 0, inside_aoi_station_count: 0, valid_station_months: 0 },
  data_quality: { flags: [], not_assessed: [{ module: "terrain", status: "pending", reason: "Still running." }] },
  references: [], cache: { hit: false },
};

describe("Summary report view", () => {
  beforeEach(() => {
    cleanup(); vi.mocked(post).mockReset(); vi.mocked(get).mockReset();
    vi.mocked(downloadReportPdf).mockReset();
    vi.mocked(renderReportMap).mockReset();
    vi.mocked(renderReportMap).mockResolvedValue({ image: "data:image/png;base64,dGVzdA==", overlay: "", legend: null, extentWidthM: 2200, warnings: [] });
    window.history.replaceState({}, "", "/");
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    vi.stubGlobal("URL", { createObjectURL: vi.fn(() => "blob:report"), revokeObjectURL: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    vi.mocked(get).mockResolvedValue({ basemaps: [
      { id: "osm", name: "OSM", url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png", attribution: "© OpenStreetMap contributors", max_zoom: 19 },
      { id: "satellite", name: "Satellite", url: "/satellite/{z}/{x}/{y}", attribution: "Tiles © Esri", max_zoom: 18 },
    ] } as any);
  });

  it("renders static maps and concise summaries without collapsible data tables", async () => {
    vi.mocked(post).mockImplementation(async (path) => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : sampleReport as any);
    render(<SummaryReport batchId="batch-1" />);

    expect(await screen.findByRole("heading", { name: "Landscape and Environmental Assessment" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Terrain and runoff shape local land conditions" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Soil Moisture Assessment" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "About this assessment" })).toBeTruthy();
    expect(screen.getByText("Terrain · pending")).toBeTruthy();
    expect(screen.getByText("Still running.")).toBeTruthy();
    expect((await screen.findByRole("img", { name: /AOI boundary overview, static map/ })).getAttribute("src")).toContain("data:image/png");
    expect(document.querySelector(".report-data-details")).toBeNull();
    expect(document.querySelector(".report-leaflet-map")).toBeNull();
    expect(screen.getByRole("button", { name: "Download PDF" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Print report" })).toBeTruthy();
    expect(post).toHaveBeenCalledWith("/api/reports", { batch_id: "batch-1" });
  });

  it("shows source interpretations for land cover, soils and principal and major aquifers", async () => {
    const report = { ...sampleReport, modules: { ...sampleReport.modules, area_profile: {
      status: "completed", metrics: {}, source: {}, data: {
        classes: [{ code: 4, name: "Crops", interpretation: "Cultivated land." },
          { code: 5, name: "Former water", interpretation: "Water." }, { code: 6, name: "Absent class" }],
        annual: [{ year: 2020, classes: [{ code: 4, area_km2: 1 }, { code: 5, area_km2: 1 }] },
          { year: 2025, classes: [{ code: 4, area_km2: 1 }, { code: 5, area_km2: 0 }, { code: 6, area_km2: 0 }] }],
        soil_type_profile: { categories: [{ name: "Alluvial", area_sq_km: 1, interpretation: "River sediment." }, { name: "Absent soil", area_sq_km: 0 }] },
        soil_profile: { categories: [{ name: "Loam", area_sq_km: 1, interpretation: "" }, { name: "Absent texture", area_sq_km: 0 }] },
        aquifer_profile: { principal_aquifers: [{ name: "Rock", area_sq_km: 1, interpretation: "Hard rock.",
          major_aquifers: [{ name: "Basalt", area_sq_km: 1, interpretation: "Fractured basalt." },
            { name: "Granite", area_sq_km: 1, interpretation: "  " },
            { name: "Absent subtype", area_sq_km: 0 }] },
          { name: "Unsubdivided", area_sq_km: 1, interpretation: "Principal interpretation.", major_aquifers: [{ name: "Unmapped", area_sq_km: 0 }] },
          { name: "Unknown", area_sq_km: 1, major_aquifers: [{ name: "Unknown major", area_sq_km: 1 }] },
          { name: "Absent aquifer", area_sq_km: 0 }] },
      },
    } } };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any : report as any);
    render(<SummaryReport batchId="batch-1" />);
    const land = await screen.findByRole("table", { name: /Land-cover class definitions/ });
    expect(within(land).getByText("Cultivated land.")).toBeTruthy();
    expect(within(land).getByText("Former water")).toBeTruthy();
    expect(within(land).queryByText("Absent class")).toBeNull();
    expect(within(screen.getByRole("table", { name: /Soil type definitions/ })).getByText("River sediment.")).toBeTruthy();
    expect(within(screen.getByRole("table", { name: /Soil texture definitions/ })).getByText("Interpretation unavailable")).toBeTruthy();
    const aquifer = screen.getByRole("table", { name: /Aquifer definitions/ });
    expect(within(aquifer).getAllByRole("columnheader").map(header => header.textContent)).toEqual(["Principal aquifer", "Major aquifer", "Interpretation"]);
    for (const [major, interpretation] of [["Basalt", "Fractured basalt."], ["Granite", "Hard rock."], ["Not available", "Principal interpretation."], ["Unknown major", "Interpretation unavailable"]]) {
      const row = within(aquifer).getByText(major).closest("tr")!;
      expect(within(row).getByText(interpretation)).toBeTruthy();
    }
    for (const name of ["Absent soil", "Absent texture", "Absent aquifer", "Absent subtype", "Unmapped"])
      expect(screen.queryByText(name)).toBeNull();
  });

  it("uses dashboard branding, links known sources, and enables hillshade only on elevation", async () => {
    const report = { ...sampleReport, references: [
      { name: "GEM-15" }, { name: "Google Earth Engine" },
      { name: "Google Earth Engine / Esri 10 m annual LULC" },
      { name: "Open-Meteo Historical Weather API · ERA5 reanalysis" },
      { name: "Open-Meteo Historical Weather API · ERA5-Land reanalysis" },
      { name: "Provided source", url: "https://example.org/source" },
      { name: "Unknown reference" },
    ], modules: { ...sampleReport.modules,
      terrain: { status: "completed", analysis_id: "terrain-1", metrics: {}, source: {}, data: {
        summary: { contour_interval_m: 5 },
        contours: { type: "FeatureCollection", features: [{ type: "Feature", properties: { elevation_m: 520 },
          geometry: { type: "LineString", coordinates: [[75,12],[75.01,12.01]] } }] },
      } },
      groundwater: { status: "completed", metrics: {}, source: {}, data: { monthly: [{ month: "2025-01" }] } },
    } };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any : report as any);
    vi.mocked(renderReportMap).mockImplementation(async options => ({
      image: "data:image/png;base64,dGVzdA==", overlay: "", legend: null, extentWidthM: 2200,
      warnings: options.hillshadeSrc ? ["Hillshade unavailable: preview failed"] : [],
    }));
    render(<SummaryReport batchId="batch-1" />);
    const sattva = await screen.findByRole("img", { name: "Sattva" });
    const terra = screen.getByRole("img", { name: "TerraPulse" });
    expect(sattva.getAttribute("src")).toBe("/Sattva_logo.png");
    expect(terra.getAttribute("src")).toBe("/logo.svg");
    expect(sattva.compareDocumentPosition(terra) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByText("A satellite lens on environmental change")).toBeTruthy();
    for (const reference of report.references.slice(0, 6)) {
      const name = reference.name === "Google Earth Engine / Esri 10 m annual LULC" ? "Esri 10 m annual LULC" : reference.name;
      expect(screen.getByRole("link", { name }).getAttribute("href")).toMatch(/^https:\/\//);
    }
    expect(screen.getByText("Unknown reference (link unavailable)")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Esri 10 m annual LULC" }).getAttribute("href")).toBe("https://gee-community-catalog.org/projects/S2TSLULC/");
    expect(screen.queryByText("Google Earth Engine / Esri 10 m annual LULC")).toBeNull();
    const groundwaterRow = screen.getByText("Groundwater elevation", { selector: "th" }).closest("tr")!;
    expect(within(groundwaterRow).getByRole("link").getAttribute("href")).toBe("https://indiawris.gov.in/");
    expect((await screen.findByRole("link", { name: /OpenStreetMap contributors/ })).getAttribute("href")).toBe("https://www.openstreetmap.org/copyright");
    await waitFor(() => expect(vi.mocked(renderReportMap).mock.calls.some(([options]) => options.hillshadeSrc)).toBe(true));
    const shaded = vi.mocked(renderReportMap).mock.calls.map(([options]) => options).filter(options => options.hillshadeSrc);
    expect(shaded).toHaveLength(1);
    expect(shaded[0].src).toContain("layer=elevation_m");
    expect(shaded[0].hillshadeSrc).toContain("layer=hillshade");
    expect(shaded[0].contours).toEqual(report.modules.terrain.data.contours);
    expect(vi.mocked(renderReportMap).mock.calls.filter(([options]) => options.contours)).toHaveLength(1);
    expect(screen.getByText(/5 m contours/)).toBeTruthy();
    const warning = await screen.findByText("Hillshade unavailable: preview failed");
    expect(within(warning.closest("figure")!).getByRole("img", { name: /Elevation \(m\), static map/ })).toBeTruthy();
  });

  it("keeps figure and table index labels separate from their titles", async () => {
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any : sampleReport as any);
    const { container } = render(<SummaryReport batchId="batch-1" />);
    await waitFor(() => expect(container.querySelectorAll(".report-index li a").length).toBeGreaterThan(0));
    const lists = container.querySelectorAll(".report-index");
    for (const list of lists) {
      const links = list.querySelectorAll("li a");
      expect(links.length).toBeGreaterThan(0);
      for (const link of links) {
        expect(link.querySelector("b")?.textContent).toMatch(/^(Figure|Table) /);
        expect(link.querySelector("span")?.textContent).toBeTruthy();
      }
    }
  });

  it("labels the overview village boundaries with a dashed line key", async () => {
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any : sampleReport as any);
    render(<SummaryReport batchId="batch-1" />);
    const label = await screen.findByText("Village boundaries");
    expect(label.querySelector("i")?.classList.contains("report-village-boundary-key")).toBe(true);
    expect(label.closest(".report-map-figure-key")).toBeTruthy();
    expect(within(label.closest(".report-map-legend-note")!).queryByText("Administrative boundaries")).toBeNull();
  });

  it.each([false, true])("loads the largest upstream catchment and reports failures (failure=%s)", async fails => {
    const feature = (id: string, area: number, length: number) => ({
      type: "Feature", geometry: { type: "LineString", coordinates: [[75, 12], [75.01, 12.01]] },
      properties: { id, contributing_area_km2: area, length_km: length, aoi_length_km: length, downstream_index: 1 },
    });
    const network = { type: "FeatureCollection", features: [feature("longest", 2, 20), feature("largest", 10, 1),
      feature("invalid", NaN, 30), feature("tied", 10, 5)],
      threshold_km2: 1, qualified_cells: 10 };
    const catchment = { type: "Feature", geometry: { type: "Polygon", coordinates: [[[75, 12], [75.1, 12], [75.1, 12.1], [75, 12]]] },
      properties: { feature_id: "largest", area_km2: 5, full_corridor: network.features[1].geometry, raster_edge_clipped: false } };
    const report = { ...sampleReport, modules: { ...sampleReport.modules, terrain: {
      status: "completed", analysis_id: "terrain-1", metrics: {}, source: {}, data: { summary: {}, runoff: network, runoff_id: "job-1" },
    } } };
    vi.mocked(post).mockImplementation(async path => {
      if (path === "/api/reports/map-context") return { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any;
      if (path.endsWith("/catchment/largest")) {
        if (fails) throw new Error("Delineation failed");
        return catchment as any;
      }
      return report as any;
    });
    render(<SummaryReport batchId="batch-1" />);
    await screen.findByRole("img", { name: /Modelled potential runoff corridors, static map/ });
    expect(post).toHaveBeenCalledWith("/api/terrain/analyses/terrain-1/runoff/job-1/catchment/largest");
    const options = vi.mocked(renderReportMap).mock.calls.map(([value]) => value).find(value => value.runoff);
    expect(options?.catchment).toEqual(fails ? null : catchment);
    if (fails) expect(screen.getByText("Largest catchment unavailable: Delineation failed")).toBeTruthy();
    else expect(screen.getByText("Largest upstream catchment")).toBeTruthy();
  });

  it("explicitly reports a missing runoff job instead of claiming a catchment was highlighted", async () => {
    const network = { type: "FeatureCollection", features: [{ type: "Feature",
      geometry: { type: "LineString", coordinates: [[75, 12], [75.01, 12.01]] },
      properties: { id: "one", contributing_area_km2: 1, length_km: 1, aoi_length_km: 1 } }],
      threshold_km2: 1, qualified_cells: 1 };
    const report = { ...sampleReport, modules: { ...sampleReport.modules, terrain: {
      status: "completed", analysis_id: "terrain-1", metrics: {}, source: {}, data: { summary: {}, runoff: network },
    } } };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any : report as any);
    render(<SummaryReport batchId="batch-1" />);
    expect(await screen.findByText("Largest catchment unavailable: The saved runoff job identifier is unavailable.")).toBeTruthy();
    expect(screen.queryByText("Largest upstream catchment")).toBeNull();
    expect(vi.mocked(post).mock.calls.some(([path]) => path.endsWith("/catchment/largest"))).toBe(false);
  });

  it("renders vertically stacked locators beside OSM and satellite AOI maps", async () => {
    const inset = (name: string) => [{ properties: { name, selected: true } }];
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {
        state: inset("Rajasthan"), district: inset("Alwar"), subdistrict: inset("Behror"),
      }, warnings: [] } as any
      : sampleReport as any);
    const { container } = render(<SummaryReport batchId="batch-1" />);

    expect(await screen.findByAltText("Area of interest on OpenStreetMap")).toBeTruthy();
    expect(screen.getByAltText("Area of interest on satellite imagery")).toBeTruthy();
    expect(container.querySelector(".report-overview-map-grid")).toBeTruthy();
    expect(container.querySelector(".report-locators-vertical")).toBeTruthy();
    for (const [level, name] of [["state", "Rajasthan"], ["district", "Alwar"], ["subdistrict", "Behror"]]) {
      const locator = screen.getByAltText(`${level} locator map, intersecting areas highlighted`).parentElement!;
      expect(Array.from(locator.children).map(child => child.tagName)).toEqual(["B", "SMALL", "IMG"]);
      expect(locator.children[1].textContent).toBe(name);
    }
    expect(container.querySelectorAll(".report-overview-map-pair .report-map-furniture")).toHaveLength(1);
    expect(vi.mocked(renderReportMap).mock.calls.some(([options]) => options.basemap.url.startsWith("https://tile.openstreetmap.org/"))).toBe(true);
    expect(vi.mocked(renderReportMap).mock.calls.some(([options]) => options.basemap.url.startsWith("/satellite/"))).toBe(true);
  });

  it("uses the station inventory colors for the map and chart and breaks the elevation axes", async () => {
    const stations = [
      { station_id: "excluded", station_name: "Excluded", station_status: "excluded", qc_status: "qc_rejected", month: "2024-01", longitude: 75.01, latitude: 12.01, distance_km: 3 },
      { station_id: "a", station_name: "Well A", station_status: "active", qc_status: "qc_approved", month: "2024-01", longitude: 75.02, latitude: 12.02, distance_km: 2, groundwater_mbgl: 4, groundwater_elevation_m: 100 },
      { station_id: "b", station_name: "Well B", station_status: "active", qc_status: "qc_approved", month: "2024-02", longitude: 75.03, latitude: 12.03, distance_km: 1, groundwater_mbgl: 8, groundwater_elevation_m: 104 },
    ];
    const report = {
      ...sampleReport,
      modules: { ...sampleReport.modules, groundwater: { status: "completed", metrics: {}, source: {}, data: {
        stations, monthly: [
          { month: "2024-01", groundwater_elevation_idw: 101 },
          { month: "2024-02", groundwater_elevation_idw: 103 },
        ],
      } } },
    };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : report as any);
    render(<SummaryReport batchId="batch-1" />);

    const table = await screen.findByRole("table", { name: /Groundwater monitoring stations/ });
    await screen.findByRole("img", { name: /Groundwater monitoring stations around the area, static map/ });
    const mapOptions = vi.mocked(renderReportMap).mock.calls.map(([options]) => options).find(options => options.stations.length === 3)!;
    for (const station of mapOptions.stations) {
      const swatch = within(table).getByLabelText(`${station.station_name} legend`) as HTMLElement;
      const color = document.createElement("i");
      color.style.background = station.color;
      expect(swatch.style.background).toBe(color.style.background);
      if (station.station_status === "active") {
        const chartLegend = screen.getByText(station.station_name, { selector: ".report-chart-legend span" });
        expect((chartLegend.querySelector("i") as HTMLElement).style.background).toBe(swatch.style.background);
      }
    }
    expect(screen.queryByLabelText("Monthly groundwater depth (m bgl)")).toBeNull();
    expect(screen.getAllByText(/axis break compresses the unused lower elevation range/i)).toHaveLength(2);
    expect(screen.getAllByLabelText("Axis break")).toHaveLength(2);
  });

  it("keeps both persistence chart axes fixed to the total AOI area when series are hidden", async () => {
    const report = {
      ...sampleReport, aoi: { ...sampleReport.aoi, area_km2: 12.35 },
      modules: {
        ...sampleReport.modules,
        vegetation: { ...sampleReport.modules.vegetation, data: { annual: [{ year: 2025, no_season_km2: 2, single_season_km2: 3 }] } },
        water: { ...sampleReport.modules.water, data: {
          seasonal: [{ year: 2025, season: "WN", water_km2: 1 }],
          annual: [{ year: 2025, intensity_0_km2: 2, intensity_1_km2: 3 }],
        } },
      },
    };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : report as any);
    render(<SummaryReport batchId="batch-1" />);
    for (const title of [
      "Annual vegetation persistence by number of vegetated seasons (km²)",
      "Annual surface-water persistence by number of seasons with water (km²)",
    ]) {
      const figure = (await screen.findByText(title, { selector: "figcaption" })).closest("figure")!;
      const yTicks = () => Array.from(figure.querySelectorAll(".recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value"))
        .map(tick => Number(tick.textContent));
      await waitFor(() => expect(yTicks()).toEqual([0, 2, 4, 6, 8, 10, 12]));
      // Section 5.2 charts share one legend, so only the water chart has its own toggles.
      const toggle = within(figure).queryByRole("button", { name: /Single season|1 season/ });
      if (toggle) fireEvent.click(toggle);
      expect(yTicks()).toEqual([0, 2, 4, 6, 8, 10, 12]);
    }
  });

  it("lays out section 5.2 as two maps, one shared legend and two charts on a shared axis", async () => {
    const annual = [
      { year: 2025, no_season_km2: 4, single_season_km2: 3, double_seasons_km2: 3, triple_seasons_km2: 1, all_year_km2: 1 },
      { year: 2026, no_season_km2: 3, single_season_km2: 4, double_seasons_km2: 3, triple_seasons_km2: 1, all_year_km2: 1 },
    ];
    const cropAnnual = [
      { year: 2025, mask_year: 2025, mask_fallback: false, no_season_km2: 1, single_season_km2: 2, double_seasons_km2: 2, triple_seasons_km2: 0, all_year_km2: 0, no_data_km2: 0, cropland_km2: 5 },
      { year: 2026, mask_year: 2025, mask_fallback: true, no_season_km2: 1, single_season_km2: 1, double_seasons_km2: 3, triple_seasons_km2: 0, all_year_km2: 0, no_data_km2: 0, cropland_km2: 5 },
    ];
    const report = {
      ...sampleReport, aoi: { ...sampleReport.aoi, area_km2: 12 },
      modules: {
        ...sampleReport.modules,
        vegetation: { ...sampleReport.modules.vegetation, analysis_id: "veg-1", data: { ...sampleReport.modules.vegetation.data, annual } },
      },
      crop_intensity: {
        annual: cropAnnual, preview_url: "/api/reports/batch-1/crop-intensity/preview",
        summary: {
          has_cropland: true, map_year: 2026, map_mask_year: 2025, map_mask_fallback: true, fallback_years: [2026],
          land_cover_years: [2025], cropland_km2: 5, cropped_km2: 4, multi_season_km2: 3, fallow_km2: 1,
          cropping_intensity_pct: 175, vegetation_multi_season_km2: 5, multi_season_on_cropland_pct: 60,
          change: { start_year: 2017, end_year: 2025, cropland_km2: -0.5, multi_season_km2: 0.2 },
        },
      },
    };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : report as any);
    render(<SummaryReport batchId="batch-1" />);

    await screen.findByRole("img", { name: /Vegetation intensity, 2026, static map/ });
    await screen.findByRole("img", { name: /Crop intensity, 2026 \(cropland only\), static map/ });
    expect(renderReportMap).toHaveBeenCalledWith(expect.objectContaining({ src: "/api/reports/batch-1/crop-intensity/preview?year=2026" }));
    expect(screen.getAllByText("Number of seasons classified as vegetated (0–4)")).toHaveLength(1);
    expect(screen.getByText("Not cropland (crop map only): basemap shown")).toBeTruthy();
    for (const title of [
      "Annual vegetation persistence by number of vegetated seasons (km²)",
      "Annual crop intensity by number of vegetated seasons (km²)",
    ]) {
      const figure = (await screen.findByText(title, { selector: "figcaption" })).closest("figure")!;
      expect(figure.querySelector(".report-chart-legend")).toBeNull();
      await waitFor(() => expect(Array.from(figure.querySelectorAll(".recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value"))
        .map(tick => Number(tick.textContent)).at(-1)).toBe(12));
    }
    expect(screen.getByText(/Within cropland \(5(\.0+)? km²\), 3(\.0+)? km² \(60%\) was green in two or more seasons/)).toBeTruthy();
    expect(screen.getByText(/Cropland decreased by 0\.50? km² between 2017 and 2025/)).toBeTruthy();
    expect(screen.getAllByText(/2026 uses the 2025 land-cover mask/).length).toBeGreaterThan(0);
  });

  it("labels report chart axes and omits the heatmap hover instruction", async () => {
    const landClasses = [
      { code: 1, name: "Crops", area_km2: 8, color: "#008800" },
      { code: 2, name: "Water", area_km2: 4, color: "#0000ff" },
    ];
    const report = {
      ...sampleReport,
      modules: {
        ...sampleReport.modules,
        area_profile: { ...sampleReport.modules.area_profile, data: { classes: landClasses, annual: [{ year: 2025, classes: landClasses }] } },
        terrain: { ...sampleReport.modules.terrain, data: { summary: { slope_classes: [{ class: "0–1%", area_km2: 5 }] } } },
        climate: { ...sampleReport.modules.climate, data: {
          annual: [{ year: 2025, precipitation_total_mm: 100, mean_2m_temperature_c: 20 }],
          monthly: [{ month: "2025-01", precipitation_mm: 10, temperature_c: 20 }],
          soil_moisture: {
            monthly: [{ month: "2025-01", soil_moisture_0_7cm: 0.2 }],
            seasonal: [{ year: 2025, season: "WN", soil_moisture_0_7cm: 0.2 }],
            seasons: [{ id: "WN" }],
          },
        } },
        vegetation: { ...sampleReport.modules.vegetation, data: {
          monthly: [{ month: "2025-01", vegetation_km2: 2, mean_valid_obs: 3 }],
          seasonal: [{ year: 2025, season: "WN", vegetation_km2: 2 }],
          annual: [{ year: 2025, single_season_km2: 2 }],
        } },
        water: { ...sampleReport.modules.water, data: {
          monthly: [{ month: "2025-01", water_km2: 1 }],
          seasonal: [{ year: 2025, season: "WN", water_km2: 1 }],
          annual: [{ year: 2025, intensity_1_km2: 1 }],
        } },
        groundwater: { ...sampleReport.modules.groundwater, data: {
          stations: [{ station_id: "a", station_name: "Well A", station_status: "active", qc_status: "qc_approved", month: "2025-01", longitude: 75.02, latitude: 12.02, groundwater_elevation_m: 100 }],
          monthly: [{ month: "2025-01", groundwater_elevation_idw: 101 }],
        } },
      },
    };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : report as any);
    render(<SummaryReport batchId="batch-1" />);
    const expected = [
      ["Annual land-cover share (%)", "Year", "Mapped area (%)"],
      ["Land-cover area by class, 2025 (km²)", "Area (km²)", "Land-cover class"],
      ["Area by slope class (km², percent-slope classes)", "Slope class (%)", "AOI area (km²)"],
      ["Annual rainfall totals (mm/year)", "Year", "Rainfall (mm/year)"],
      ["Monthly temperature: mean, maximum and minimum (°C)", "Year-Month", "Temperature (°C)"],
      ["Mean monthly rainfall and soil moisture by depth (2025)", "Month", "Rainfall (mm/month)", "Soil moisture (m³/m³)"],
      ["Monthly vegetation area with observation coverage and 3-month average (km²)", "Year-Month", "Vegetation area (km²)"],
      ["Seasonal vegetation area by year and season (km²)", "Year-Season", "Vegetation area (km²)"],
      ["Annual vegetation persistence by number of vegetated seasons (km²)", "Year", "Area (km²)"],
      ["Monthly surface-water area with observation coverage and 3-month average (km²)", "Year-Month", "Surface-water area (km²)"],
      ["Annual surface-water persistence by number of seasons with water (km²)", "Year", "Area (km²)"],
      ["Monthly groundwater elevation (m AMSL)", "Year-Month", "Elevation (m AMSL)"],
      ["Seasonal groundwater elevation (m AMSL)", "Year-Season", "Elevation (m AMSL)"],
      ["Annual mean 2 m temperature (°C)", "Year", "Temperature (°C)"],
    ];
    for (const [title, ...labels] of expected) {
      const figure = (await screen.findByText(title, { selector: "figcaption" })).closest("figure")!;
      await waitFor(() => expect([...figure.querySelectorAll(".recharts-label")].map(label => label.textContent)).toEqual(labels));
    }
    const heatmap = (await screen.findByText("Seasonal soil moisture by depth layer (m³/m³)", { selector: "figcaption" })).closest("figure")!;
    expect(within(heatmap).getByText("Crossed cells = no data.")).toBeTruthy();
    expect(within(heatmap).queryByText(/hover for reason/i)).toBeNull();
  });

  it("labels the standalone monthly rainfall chart when soil moisture is unavailable", async () => {
    const report = {
      ...sampleReport,
      modules: { ...sampleReport.modules, climate: { ...sampleReport.modules.climate, data: {
        monthly: [{ month: "2025-01", precipitation_mm: 10 }],
      } } },
    };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : report as any);
    render(<SummaryReport batchId="batch-1" />);
    const figure = (await screen.findByText("Monthly precipitation and 3-month moving average (mm)", { selector: "figcaption" })).closest("figure")!;
    await waitFor(() => expect([...figure.querySelectorAll(".recharts-label")].map(label => label.textContent))
      .toEqual(["Year-Month", "Precipitation (mm/month)"]));
  });

  it("plots calendar-month means and compares the peak months of the mean curves", async () => {
    const climate = [], soil = [];
    for (const year of [2022, 2023]) for (let month = 1; month <= 12; month++) {
      const date = `${year}-${String(month).padStart(2, "0")}`;
      if (!(year === 2023 && month === 2)) climate.push({
        month: date, precipitation_mm: month === 8 ? (year === 2022 ? 100 : 120) : year === 2022 ? 20 : 40,
      });
      soil.push({
        month: date,
        soil_moisture_0_7cm: month === 9 ? 0.8 : year === 2022 ? 0.2 : 0.4,
        soil_moisture_7_28cm: month === 2 ? null : month === 10 ? 0.8 : 0.3,
        soil_moisture_28_100cm: month === 11 ? 0.8 : 0.3,
      });
    }
    climate.push({ month: "2024-01", precipitation_mm: 1000 });
    soil.push({ month: "2024-01", soil_moisture_0_7cm: 0.9, soil_moisture_7_28cm: 0.9, soil_moisture_28_100cm: 0.9 });
    const alignment = alignRainfallSoilMoisture(climate, soil, [2022, 2023])!;
    expect(alignment.rows).toHaveLength(12);
    expect(alignment.rows[0].rain).toBe(30);
    expect(alignment.rows[1].rain).toBe(20);
    expect(alignment.rows[1].sm0).toBeCloseTo(0.3);
    expect(alignment.rows[1].sm1).toBeNull();
    expect(alignment.rows[7].rain).toBe(110);
    expect(alignment.lags).toEqual([1, null, 3]);
    expect(alignment.period).toBe("2022–2023");
    const partial = alignRainfallSoilMoisture(climate, soil, [])!;
    expect(partial.rows[0].rain).toBeCloseTo(1060 / 3);
    expect(partial.completeYears).toBe(false);
    expect(alignRainfallSoilMoisture(climate, soil, [2021])).toBeNull();
    const flatRain = climate.map(row => ({ ...row, precipitation_mm: 10 }));
    expect(alignRainfallSoilMoisture(flatRain, soil, [2022, 2023])?.lags).toEqual([null, null, null]);

    const report = {
      ...sampleReport, period: { ...sampleReport.period, complete_calendar_years: [2022, 2023] },
      modules: { ...sampleReport.modules, climate: { ...sampleReport.modules.climate, data: {
        monthly: climate, soil_moisture: { monthly: soil },
      } } },
    };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : report as any);
    render(<SummaryReport batchId="batch-1" />);
    const figure = (await screen.findByText("Mean monthly rainfall and soil moisture by depth (2022–2023)", { selector: "figcaption" })).closest("figure")!;
    await waitFor(() => expect([...figure.querySelectorAll(".recharts-xAxis-tick-labels .recharts-cartesian-axis-tick-value")]
      .map(tick => tick.textContent)).toEqual(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]));
    expect(figure.textContent).toContain("rainfall peaks in August");
    expect(figure.textContent).toContain("soil moisture 0–7 cm peaks in September (1-month lag)");
    expect(figure.textContent).toContain("soil moisture 28–100 cm peaks in November (3-month lag)");
    expect(figure.textContent).not.toContain("soil moisture 7–28 cm peaks");
    expect(figure.textContent).toContain("not individual-year lags");
    expect(figure.querySelectorAll(".recharts-bar")).toHaveLength(0);
  });

  it("uses the current run's evidence in the cover, summary, contents and introductory chapter", async () => {
    const report = {
      ...sampleReport,
      aoi: { ...sampleReport.aoi, administrative_areas: { district: ["Alwar"], state: ["Rajasthan"] } },
      findings: [{ rule_id: "LUC-01", evidence_type: "observed", confidence: "moderate", observation: "Rangeland covers most of the mapped area." }],
      sector_priorities: [{ sector: "Agriculture", issue_and_location: "Seasonal vegetation", evidence: "VEG-01", rule_ids: ["VEG-01"] }],
      modules: {
        ...sampleReport.modules,
        area_profile: { ...sampleReport.modules.area_profile, data: { annual: [{ year: 2025, classes: [{ name: "Rangeland", share_of_aoi_percent: 64.9 }] }] } },
        climate: { ...sampleReport.modules.climate, data: { summary: { annual_mean_mm: 674.7, annual_mean_temperature_c: 25 } } },
      },
    };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : report as any);
    const { container } = render(<SummaryReport batchId="batch-1" />);
    const about = await screen.findByRole("heading", { name: "About this assessment" });
    expect(about.closest("section")?.textContent).toContain("Alwar, Rajasthan");
    const executive = container.querySelector("#report-executive") as HTMLElement;
    expect(within(executive).getByText("64.9 %")).toBeTruthy();
    expect(within(executive).getByText("Rangeland covers most of the mapped area.")).toBeTruthy();
    expect(within(executive).getByRole("link", { name: "Area Profile" }).getAttribute("href")).toBe("#report-area");
    expect(within(executive).getByText(/Seasonal vegetation/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "About this assessment" }).getAttribute("href")).toBe("#report-about");
    expect(await screen.findByRole("link", { name: /Assessment framework/ })).toBeTruthy();
    expect(screen.queryByText("Consider comparing cropping timing with the seasonal vegetation pattern.")).toBeNull();
  });

  it("renders chapter-numbered land-use content and the slope-by-land-cover table", async () => {
    const overlay = {
      year: 2025,
      method: "Bilinear slope sampling at land-cover pixel centres.",
      note: "The terrain model is 15 m.",
      slope_classes: ["0–1%", "1–3%", "3–8%", "8–15%", "15–30%", ">30%"],
      sampled_area_km2: 5,
      valid_pixels: 50000,
      slope_percent: { min: 0, max: 42, mean: 12 },
      land_cover: [
        { code: 4, name: "Crops", area_km2: 2, pixels: 20000, slope_classes: [
          { class: "0–1%", area_km2: 0.1, percent_of_land_cover: 5, pixels: 1000 },
          { class: "1–3%", area_km2: 0.2, percent_of_land_cover: 10, pixels: 2000 },
          { class: "3–8%", area_km2: 0.5, percent_of_land_cover: 25, pixels: 5000 },
          { class: "8–15%", area_km2: 0.4, percent_of_land_cover: 20, pixels: 4000 },
          { class: "15–30%", area_km2: 0.5, percent_of_land_cover: 25, pixels: 5000 },
          { class: ">30%", area_km2: 0.3, percent_of_land_cover: 15, pixels: 3000 },
        ] },
        { code: 5, name: "Built Area", area_km2: 1, pixels: 10000, slope_classes: [
          { class: "0–1%", area_km2: 0.1, percent_of_land_cover: 10, pixels: 1000 },
          { class: "1–3%", area_km2: 0.1, percent_of_land_cover: 10, pixels: 1000 },
          { class: "3–8%", area_km2: 0.2, percent_of_land_cover: 20, pixels: 2000 },
          { class: "8–15%", area_km2: 0.2, percent_of_land_cover: 20, pixels: 2000 },
          { class: "15–30%", area_km2: 0.2, percent_of_land_cover: 20, pixels: 2000 },
          { class: ">30%", area_km2: 0.2, percent_of_land_cover: 20, pixels: 2000 },
        ] },
      ],
    };
    const report = {
      ...sampleReport,
      modules: {
        ...sampleReport.modules,
        area_profile: { ...sampleReport.modules.area_profile, analysis_id: "area-1", data: {
          annual: [{ year: 2025, classes: [{ code: 4, name: "Crops", area_km2: 2, share_of_aoi_percent: 40 }, { code: 5, name: "Built Area", area_km2: 1, share_of_aoi_percent: 20 }] }],
          classes: [{ code: 4, name: "Crops" }, { code: 5, name: "Built Area" }],
        } },
        terrain: { ...sampleReport.modules.terrain, analysis_id: "terrain-1", data: {
          summary: { slope_classes: [{ class: "0-1%", area_km2: 1, percentage: 20 }] },
          runoff: { type: "FeatureCollection", features: [] },
        } },
      },
    };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : report as any);
    vi.mocked(get).mockImplementation(async (path: string) => path.startsWith("/api/area-profiles/area-1/slope-landcover")
      ? overlay as any
      : { basemaps: [
        { id: "osm", name: "OSM", url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png", attribution: "© OpenStreetMap contributors", max_zoom: 19 },
        { id: "satellite", name: "Satellite", url: "/satellite/{z}/{x}/{y}", attribution: "Tiles © Esri", max_zoom: 18 },
      ] } as any);
    const { container } = render(<SummaryReport batchId="batch-1" />);
    await screen.findByRole("heading", { name: /3.4 Steep ground and land use/ });
    await waitFor(() => expect(get).toHaveBeenCalledWith(expect.stringContaining("/slope-landcover?")));
    await screen.findByText(/cropland 40% and built area 40% falls/);
    const chapter = container.querySelector("#report-terrain") as HTMLElement;
    expect(within(chapter).getByRole("heading", { name: /3.4 Steep ground and land use/ })).toBeTruthy();
    expect(within(chapter).getAllByText("Crops").length).toBeGreaterThan(0);
    expect(within(chapter).getAllByText("0.5").length).toBeGreaterThan(0);
    expect(within(chapter).getByRole("table").querySelector("caption")?.textContent).toContain("Table 3.1");
    const figure = chapter.querySelector(".report-slope-landcover") as HTMLElement;
    expect(figure.querySelector("figcaption")?.getAttribute("data-figure-label")).toBe("Figure 3.7");
    expect(container.querySelector("#report-area h4")?.textContent).toMatch(/^2\.1/);
    expect((await screen.findByRole("link", { name: /Figure 3\.7/ })).getAttribute("href")).toBe(`#${figure.id}`);
  });

  it("downloads a generated PDF and reports export failures", async () => {
    vi.mocked(post).mockImplementation(async (path) => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : sampleReport as any);
    vi.mocked(downloadReportPdf).mockResolvedValue({ blob: new Blob(["pdf"]), filename: "assessment.pdf" });
    render(<SummaryReport batchId="batch-1" />);

    await screen.findByRole("heading", { name: "Environmental Assessment" });
    expect(screen.queryByRole("button", { name: /download (technical|operator) log/i })).toBeNull();
    screen.getByRole("button", { name: "Download PDF" }).click();

    expect(await screen.findByText("PDF download started.")).toBeTruthy();
    expect(downloadReportPdf).toHaveBeenCalledWith({ batch_id: "batch-1" });
    expect(HTMLAnchorElement.prototype.click).toHaveBeenCalled();

    vi.mocked(downloadReportPdf).mockRejectedValueOnce(new Error("Chromium is unavailable."));
    screen.getByRole("button", { name: "Download PDF" }).click();
    expect(await screen.findByText("Chromium is unavailable.")).toBeTruthy();
  });

  it("renders integrated assessment and rule-supported priorities when provided", async () => {
    const report = {
      ...sampleReport,
      integrated_assessment: [{
        combination: "Rainfall seasonality × vegetation seasonality",
        what_data_show: "Seasonal patterns are described; spatial co-occurrence is not established.",
        evidence_type: "Reanalysis × rule-based",
        spatial_reference: "Whole-AOI",
        confidence: "Lower",
        rule_ids: ["CLM-02", "VEG-01"],
      }],
      sector_priorities: [{
        sector: "Agriculture",
        issue_and_location: "Seasonal vegetation area across the AOI",
        evidence: "VEG-01",
        suggested_response: "Consider field verification.",
        status: "Potential intervention requiring assessment",
        validation: "Land-cover confirmation",
      }],
    };
    vi.mocked(post).mockImplementation(async (path) => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : report as any);
    render(<SummaryReport batchId="batch-1" />);

    expect(await screen.findByRole("heading", { name: "Cross-indicator associations" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Sector planning considerations" })).toBeTruthy();
    expect(screen.getByText("Rainfall seasonality × vegetation seasonality")).toBeTruthy();
  });

  it("withholds vegetation annual change when DQ-03 fires", async () => {
    const report = {
      ...sampleReport,
      data_quality: {
        ...sampleReport.data_quality,
        flags: [{
          id: "DQ-03",
          severity: "caution",
          modules: ["vegetation"],
          message: "Vegetation change is withheld.",
        }],
      },
      modules: {
        ...sampleReport.modules,
        vegetation: {
          ...sampleReport.modules.vegetation,
          data: {
            monthly: [],
            seasonal: [
              { year: 2020, season: "MO", vegetation_km2: 2 },
              { year: 2025, season: "MO", vegetation_km2: 5 },
            ],
          },
        },
      },
    };
    vi.mocked(post).mockImplementation(async (path) => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : report as any);
    render(<SummaryReport batchId="batch-1" />);

    expect(await screen.findByText("Change is not reliable: endpoint observation coverage differs.")).toBeTruthy();
  });

  it("reuses in-flight report requests when effects are replayed", async () => {
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : sampleReport as any);
    render(<StrictMode><SummaryReport batchId="batch-1" /></StrictMode>);

    await screen.findByRole("img", { name: /AOI boundary overview, static map/ });
    expect(vi.mocked(post).mock.calls.filter(([path]) => path === "/api/reports")).toHaveLength(1);
    expect(vi.mocked(post).mock.calls.filter(([path]) => path === "/api/reports/map-context")).toHaveLength(1);
    expect(get).toHaveBeenCalledTimes(1);
  });

  it.each([
    { change: "a revision", batchId: "batch-1", revision: "2" },
    { change: "another batch", batchId: "batch-2", revision: "1" },
  ])("retains map images across report UI updates and reloads for $change", async ({ batchId, revision }) => {
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : sampleReport as any);
    vi.mocked(downloadReportPdf).mockResolvedValue({ blob: new Blob(["pdf"]), filename: null });
    const view = render(<SummaryReport batchId="batch-1" revision="1" />);
    const image = await screen.findByRole("img", { name: /Groundwater monitoring stations and AOI, static map/ });
    const mapCalls = vi.mocked(renderReportMap).mock.calls.length;
    screen.getByRole("button", { name: "Download PDF" }).click();
    await screen.findByText("PDF download started.");
    expect(renderReportMap).toHaveBeenCalledTimes(mapCalls);
    expect(screen.getByRole("img", { name: /Groundwater monitoring stations and AOI, static map/ })).toBe(image);
    expect(vi.mocked(post).mock.calls.filter(([path]) => path === "/api/reports")).toHaveLength(1);

    view.rerender(<SummaryReport batchId={batchId} revision={revision} />);
    await screen.findByRole("img", { name: /Groundwater monitoring stations and AOI, static map/ });
    expect(vi.mocked(post).mock.calls.filter(([path]) => path === "/api/reports")).toHaveLength(2);
    expect(post).toHaveBeenCalledWith("/api/reports", { batch_id: batchId });
  });

  it("retries a failed report request rather than retaining the rejected request", async () => {
    let attempts = 0;
    vi.mocked(post).mockImplementation(async path => {
      if (path === "/api/reports/map-context") return { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any;
      if (++attempts === 1) throw new Error("Report temporarily unavailable.");
      return sampleReport as any;
    });
    render(<SummaryReport batchId="batch-1" />);
    await screen.findByText("Report temporarily unavailable.");
    screen.getByRole("button", { name: "Retry" }).click();
    await screen.findByRole("img", { name: /AOI boundary overview, static map/ });
    expect(attempts).toBe(2);
  });

  it("maps annual intensity for each module's latest year rather than its latest month", async () => {
    const report = {
      ...sampleReport,
      modules: {
        ...sampleReport.modules,
        vegetation: {
          ...sampleReport.modules.vegetation, analysis_id: "veg-1",
          data: { ...sampleReport.modules.vegetation.data, annual: [{ year: 2024 }, { year: 2025 }, { year: 2023 }] },
        },
        water: {
          ...sampleReport.modules.water, status: "completed", analysis_id: "water-1",
          data: { monthly: [{ month: "2026-01", water_km2: 1 }], annual: [{ year: 2022 }, { year: 2024 }, { year: 2023 }] },
        },
      },
    };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : report as any);
    render(<SummaryReport batchId="batch-1" />);

    await screen.findByRole("img", { name: /Vegetation intensity, 2025, static map/ });
    await screen.findByRole("img", { name: /Surface-water persistence, 2024, static map/ });
    for (const [id, year] of [["veg-1", 2025], ["water-1", 2024]]) {
      expect(renderReportMap).toHaveBeenCalledWith(expect.objectContaining({
        src: `/api/analyses/${id}/preview?layer=annual:${year}`,
      }));
    }
    expect(vi.mocked(renderReportMap).mock.calls.some(([options]) => options.src?.includes("layer=class:"))).toBe(false);
  });

  it("does not substitute monthly classification when annual intensity is unavailable", async () => {
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : {
        ...sampleReport,
        modules: {
          ...sampleReport.modules,
          vegetation: { ...sampleReport.modules.vegetation, analysis_id: "veg-1" },
          water: { ...sampleReport.modules.water, analysis_id: "water-1", data: { monthly: [{ month: "2026-01", water_km2: 1 }], annual: [] } },
        },
      } as any);
    render(<SummaryReport batchId="batch-1" />);

    await screen.findByRole("img", { name: /AOI boundary overview, static map/ });
    expect(screen.queryByText("Vegetation annual intensity · year unavailable")).toBeNull();
    expect(screen.queryByText("Surface-water annual intensity · year unavailable")).toBeNull();
    expect(vi.mocked(renderReportMap).mock.calls.some(([options]) => options.src?.startsWith("/api/analyses/"))).toBe(false);
  });

  it("pairs map figures with prose while keeping charts and tables outside map rows", async () => {
    const report = {
      ...sampleReport,
      modules: {
        ...sampleReport.modules,
        terrain: { ...sampleReport.modules.terrain, analysis_id: "terrain-layout", data: {
          summary: { elevation: { min: 100, max: 200, mean: 150 }, slope: { max: 20 },
            slope_classes: [{ class: "0-1%", area_km2: 12 }] },
          runoff: { type: "FeatureCollection", features: [] },
        } },
        vegetation: { ...sampleReport.modules.vegetation, analysis_id: "vegetation-layout", data: {
          ...sampleReport.modules.vegetation.data, years: [2025], annual: [{ year: 2025 }] },
        },
        water: { ...sampleReport.modules.water, analysis_id: "water-layout", data: { years: [2025], annual: [{ year: 2025 }] } },
      },
    };
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : report as any);
    const { container } = render(<SummaryReport batchId="batch-1" />);
    await screen.findByRole("heading", { name: "Landscape and Environmental Assessment" });
    const overviewLegend = screen.getByLabelText("Overview map legend");
    expect(within(overviewLegend).getByText("Area of interest")).toBeTruthy();
    expect(within(overviewLegend).getByText("Administrative boundaries")).toBeTruthy();
    expect(within(overviewLegend).getByText("Intersecting administrative units (locators)")).toBeTruthy();
    expect(overviewLegend.querySelectorAll("span > i")).toHaveLength(3);
    const maps = container.querySelectorAll<HTMLElement>(".report-chapter .report-map-figure");
    expect(maps.length).toBeGreaterThanOrEqual(7);
    for (const map of maps) {
      const pair = map.closest(".report-map-row");
      expect(pair?.querySelector(".report-map-copy p")?.textContent).toBeTruthy();
      expect(pair?.firstElementChild?.classList.contains("report-map-copy")).toBe(true);
    }
    expect(container.querySelectorAll(".report-map-row .report-chart, .report-map-row .report-table")).toHaveLength(0);
    expect(container.querySelector("#report-ch-3 > .report-chart")).not.toBeNull();
    expect(container.querySelector("#report-ch-6 > .report-table-wrap")).not.toBeNull();
    const numberedFigures = container.querySelectorAll<HTMLElement>("figure[data-figure-num]");
    expect(numberedFigures.length).toBeGreaterThan(7);
    for (const figure of numberedFigures) {
      expect(figure.querySelector("figcaption")?.getAttribute("data-figure-label")).toBe(`Figure ${figure.dataset.figureNum}`);
    }
    await waitFor(() => {
      for (const figure of numberedFigures) {
        expect(container.querySelector(`.report-index a[href="#${figure.id}"]`)?.textContent).toContain(`Figure ${figure.dataset.figureNum}`);
      }
    });
    const prose = container.querySelectorAll(".report-map-copy p, .report-chapter > p:not(.report-chapter-number), .report-box p, .report-chapter-scope, .report-exec-lead, .report-overview-note, .report-key-list, .report-decision-list, .report-limits-list, .report-evidence-definitions");
    expect(prose.length).toBeGreaterThan(20);
    for (const element of prose) expect(element.classList.contains("report-runner-text")).toBe(true);
    expect(container.querySelector(".report-kicker.report-runner-text, .report-figure-meta .report-runner-text")).toBeNull();
  });

  it("uses the source panel width for report charts and PDF export", async () => {
    window.history.replaceState({}, "", "/report/view?chart_width=480&site_name=River%20%26%20Hills");
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : sampleReport as any);
    vi.mocked(downloadReportPdf).mockResolvedValue({ blob: new Blob(["pdf"]), filename: null });
    const { container } = render(<SummaryReport batchId="batch-1" />);
    await screen.findByRole("heading", { name: "Landscape and Environmental Assessment" });
    expect(container.querySelector(".summary-report")?.getAttribute("style")).toContain("--report-panel-width: 480");
    expect(container.querySelector(".report-cover-location")?.textContent).toContain("River & Hills");
    expect(container.querySelector("#report-ch-1")?.textContent).toContain("at River & Hills");
    screen.getByRole("button", { name: "Download PDF" }).click();
    await screen.findByText("PDF download started.");
    expect(downloadReportPdf).toHaveBeenCalledWith({ batch_id: "batch-1", chart_width: 480, site_name: "River & Hills" });
  });

  it("omits a broken map rather than rendering unavailable placeholder text", async () => {
    vi.mocked(post).mockImplementation(async path => path === "/api/reports/map-context"
      ? { bounds: [75, 12, 77, 14], outlines: {}, insets: {}, warnings: [] } as any
      : sampleReport as any);
    vi.mocked(renderReportMap).mockRejectedValueOnce(new Error("Satellite tile unavailable."));
    render(<SummaryReport batchId="batch-1" />);
    await screen.findByRole("heading", { name: "Landscape and Environmental Assessment" });
    expect(screen.queryByText("The thematic map layer is unavailable.")).toBeNull();
    expect(document.querySelectorAll(".report-map-unavailable")).toHaveLength(0);
  });
});


