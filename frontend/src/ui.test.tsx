import { describe, it, expect } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import * as L from "leaflet";
import StatusChip from "./components/StatusChip";
import WorkspaceStatusBar from "./components/WorkspaceStatusBar";
import ResultsPanel, { AnnualTooltip, AnnualWaterTooltip, MonthlyVegetationTooltip, MonthlyWaterTooltip, SeasonalVegetationTooltip, SeasonalWaterTooltip, formatTooltipValue, monthlyCoverageStatus } from "./components/ResultsPanel";
import MapView, { comparisonImageClipPercent, comparisonPositionFromClientX } from "./components/MapView";
import { initial } from "./lib/drawing";
import { comparisonLeftCandidates, findAvailablePeriod, previousYearPeriod } from "./lib/comparison";
import { fmtKm2, storeChip } from "./lib/format";
import { get, searchPlaces, preview, ApiError } from "./api";
import { vi } from "vitest";
import { batchProgress, fiveStageProgress } from "./App";

describe("combined analysis progress", () => {
  it("advances across products and accounts for cache and monthly processing", () => {
    const batch = { status: "running" as const, step: 3 };
    const cache = batchProgress(batch, { status: "running", stage: "cache", progress: { done: 50, total: 100 } });
    const months = batchProgress(batch, { status: "running", stage: "months", progress: { done: 1, total: 24 } });
    expect(cache).toBeGreaterThan(60);
    expect(months).toBeGreaterThan(cache);
    expect(batchProgress({ ...batch, status: "completed", step: 5 })).toBe(100);
    expect(batchProgress({ ...batch, status: "queued" }, { status: "running", stage: "months", progress: { done: 24, total: 24 } })).toBe(60);
  });
  it("uses the matching site profile step for new and resumed legacy batches", () => {
    const analysis = { status: "running", stage: "lulc_cells", progress: { done: 2, total: 4 } };
    expect(batchProgress({ status: "running", step: 0, sequence_version: 2 }, analysis)).toBe(4);
    expect(batchProgress({ status: "running", step: 4, sequence_version: 1 }, analysis)).toBe(84);
  });
  it("counts parallel groundwater only when its refresh finishes", () => {
    expect(fiveStageProgress({ status: "completed", step: 5, sequence_version: 2 }, null, { status: "loading" })).toEqual({ percent: 80, completed: 4 });
    expect(fiveStageProgress({ status: "running", step: 2, sequence_version: 2 }, null, { status: "error", error: "failed" })).toEqual({ percent: 50, completed: 2 });
    expect(fiveStageProgress({ status: "running", step: 1, sequence_version: 1 }, null, { status: "loading" })).toEqual({ percent: 10, completed: 0 });
    expect(fiveStageProgress({ status: "running", step: 5, sequence_version: 2 }, null, { status: "error", error: "failed" }).percent).toBe(99);
  });
  it("advances groundwater by completed groups while reserving time for final processing", () => {
    const batch = { status: "completed" as const, step: 5, sequence_version: 2 };
    expect(fiveStageProgress(batch, null, { status: "loading", progress: { done: 1, total: 2, pages: 4 } }, ["groundwater"]))
      .toEqual({ percent: 47, completed: 0 });
    expect(fiveStageProgress(batch, null, { status: "loading", progress: { done: 2, total: 2, pages: 4 } }, ["groundwater"]))
      .toEqual({ percent: 95, completed: 0 });
  });
  it("counts only selected analyses", () => {
    expect(fiveStageProgress({ status: "completed", step: 5, sequence_version: 2 }, null, { status: "loading" }, ["groundwater"]))
      .toEqual({ percent: 0, completed: 0 });
    expect(fiveStageProgress({ status: "running", step: 3, sequence_version: 2 }, null, null, ["terrain", "water"]))
      .toEqual({ percent: 50, completed: 1 });
    expect(fiveStageProgress({ status: "completed", step: 5, sequence_version: 2 }, null, null, ["vegetation"]))
      .toEqual({ percent: 100, completed: 1 });
  });
});

describe("status chip (honest data status)", () => {
  it("explains unavailable storage", () => {
    const c = storeChip({ ready: false, problem: "SQLite is unavailable" });
    expect(c.tone).toBe("err"); expect(c.detail).toMatch(/SQLite/);
  });
  it("shows on-demand readiness and cached products", () => {
    const empty = storeChip({ ready: true, cached_cells: 0, cached_cell_months: 0, failed_months: [] });
    expect(empty.text).toContain("on demand");
    const cached = storeChip({ ready: true, cached_cells: 12, cached_cell_months: 40, latest_month: "2026-09", failed_months: [] });
    expect(cached.tone).toBe("ok"); expect(cached.text).toContain("12 cached cells");
    expect(cached.detail).toContain("40 cell-month products");
    expect(storeChip({ ready: true, cached_cells: 1, cached_cell_months: 2, failed_months: ["2020-03"] }).tone).toBe("warn");
  });
  it("shows running analysis work", () => {
    expect(storeChip({ ready: true, active_run: { kind: "analysis" } }).text).toBe("Processing vegetation data");
    expect(storeChip({ ready: true, active_run: { kind: "analysis", product: "terrain" } }).text).toBe("Processing terrain data");
    expect(storeChip({ ready: true, active_run: { kind: "analysis", product: "area_profile" } }).text).toBe("Processing Site Profile");
    expect(storeChip({ ready: true, active_run: { kind: "runoff" } }).text).toBe("Processing terrain data");
    expect(storeChip({ ready: true, active_run: { kind: "export" } }).text).toBe("Preparing export");
  });
  it("renders", () => { render(<StatusChip store={{ ready: true, cached_cells: 0, cached_cell_months: 0 }} />); expect(screen.getByRole("status").textContent).toContain("data loads on demand"); });
});
describe("workspace dataset status", () => {
  it("provides a coverage switch and year-count legend", () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ datasets: [] }) })));
    const onChange = vi.fn();
    const view = render(<WorkspaceStatusBar lastUpdated={null} view={null} coverageVisible onCoverageVisibleChange={onChange} />);
    expect(screen.getByRole("switch", { name: "Data coverage" })).toBeTruthy();
    expect(screen.getByText("<2 years")).toBeTruthy();
    expect(screen.getByText("2–<4")).toBeTruthy();
    expect(screen.getByText("4–<7")).toBeTruthy();
    expect(screen.getByText("8+")).toBeTruthy();
    fireEvent.click(screen.getByRole("switch", { name: "Data coverage" }));
    expect(onChange).toHaveBeenCalledWith(false);
    view.unmount();
  });

  it("groups datasets into static and near-real-time with links and usage in a dismissible popover", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({
      ok: true,
      json: async () => ({ datasets: [
        { id: "sentinel-2-l2a", name: "Sentinel-2 L2A", latest_data: "2026-09-28", category: "near_realtime",
          used_for: "Vegetation: monthly NDVI", url: "https://example.test/s2" },
        { id: "google-gem-15-v1", name: "Google GEM-15 elevation model (15 m)", latest_data: null,
          latest_data_label: "Static model (v1)", category: "static", used_for: "Terrain", url: "https://example.test/gem-15",
          source: { label: "GEM-15 STAC catalog", resolution_m: 15 } },
      ] }),
    })));
    render(<WorkspaceStatusBar lastUpdated="2026-10-26T12:00:00Z" view={{ widthKm: 50, heightKm: 50, lat: 26.4931, lon: 75.5736 }} />);
    expect(screen.getByText(/Last updated:/).textContent).toContain("Oct 26, 2026");
    await waitFor(() => expect(screen.getByRole("button", { name: "Datasets (2)" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Datasets (2)" }));
    await waitFor(() => expect(screen.getByText("Sep 28, 2026")).toBeTruthy());
    expect(screen.getByText("Static data")).toBeTruthy();
    expect(screen.getByText("Near-real-time data")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Sentinel-2 L2A" }).getAttribute("href")).toBe("https://example.test/s2");
    expect(screen.getByText("Terrain")).toBeTruthy();
    expect(screen.getByText("Static model (v1)")).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "Dataset" })).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "Data used for" })).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "Latest data" })).toBeTruthy();
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Datasets and latest data" })).toBeNull());
  });
});
describe("analysis results charts", () => {
  it("disables unselected results while keeping climatology available", () => {
    const view = render(<ResultsPanel a={null} groundwaterEnabled={false} />);
    for (const name of ["Site Profile", "Terrain", "Vegetation", "Surface Water", "Groundwater"]) {
      expect((screen.getByRole("tab", { name }) as HTMLButtonElement).disabled).toBe(true);
    }
    expect((screen.getByRole("tab", { name: "Climatology" }) as HTMLButtonElement).disabled).toBe(false);
    view.rerender(<ResultsPanel a={null} groundwaterEnabled />);
    expect((screen.getByRole("tab", { name: "Groundwater" }) as HTMLButtonElement).disabled).toBe(false);
    view.unmount();
  });
  it("opens Climatology first and shows the vegetation charts when selected", () => {
    const analysis = {
      id: "test",
      result: {
        aoi: { area_km2: 2, clipped_to_region: false },
        coverage: { months_with_data: 2, months_expected: 4 },
        monthly: [
          { month: "2020-01", status: "valid", vegetation_km2: 1, observed_pct: 100 },
          { month: "2020-02", status: "no_imagery", vegetation_km2: null, observed_pct: 0,
            status_reason: "No imagery was published for this month." },
        ],
        seasonal: [
          { year: 2020, season: "WN", vegetation_km2: 1, completeness_pct: 100 },
          { year: 2020, season: "SM", vegetation_km2: null, completeness_pct: 0,
            status_reason: "No imagery was published for this period." },
        ],
        annual: [{ year: 2020, vegetation_seasons_mean: 1, no_season_km2: 0, single_season_km2: 1,
          double_seasons_km2: 0, triple_seasons_km2: 0, all_year_km2: 0, no_data_km2: 1 }],
      },
    };
    render(<ResultsPanel a={analysis} />);
    expect(screen.getByRole("tab", { name: "Climatology" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.queryByRole("tab", { name: "Summary" })).toBeNull();
    expect(screen.queryByText(/WIP/i)).toBeNull();
    expect(screen.getByRole("tab", { name: "Rainfall" })).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Vegetation" }));
    expect(screen.getByRole("heading", { name: "Monthly | Area under Vegetation (km²)" })).toBeTruthy();
    expect(screen.getByText(">90% AOI coverage")).toBeTruthy();
    expect(screen.getByText("Some coverage (<90%)")).toBeTruthy();
    expect(screen.getAllByText("No valid observation (cloud, no imagery)")).toHaveLength(2);
    expect(screen.getAllByText("Observed, none detected (0)")).toHaveLength(2);
    expect(screen.getByRole("heading", { name: "Seasonal | Area under Vegetation (km²)" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Annual | vegetation Intensity Area (km²)" })).toBeTruthy();
    expect(screen.getByText(/Sentinel-2 Level-2A/)).toBeTruthy();
    expect(screen.getByText(/Monthly NDVI is cloud-masked/)).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Vegetation" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Surface Water" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Climatology" })).toBeTruthy();
    expect(screen.getByLabelText("Annual category order").textContent).toBe("No seasonSingle seasonDouble seasonsTriple seasonsAll yearNo data");
    
  });
  it("shows Surface Water after Vegetation with the same three-chart layout", () => {
    const vegetation = { result: { monthly: [], seasonal: [], annual: [], aoi: { area_km2: 2 } } };
    const surfaceWater = {
      result: {
        monthly: [{ month: "2020-01", water_km2: 1, water_pct: 50, mean_water_probability: 0.6, observed_pct: 100 }],
        seasonal: [{ year: 2020, season: "WN", water_km2: 1, mean_water_probability: 0.6 }],
        annual: [{ year: 2020, intensity_0_km2: 0, intensity_1_km2: 1, intensity_2_km2: 0,
          intensity_3_km2: 0, intensity_4_km2: 0, no_data_km2: 1 }],
      },
    };
    const { container } = render(<ResultsPanel a={vegetation} waterAnalysis={surfaceWater} />);
    const ui = within(container);
    fireEvent.click(ui.getByRole("tab", { name: "Surface Water" }));
    expect(ui.getByRole("heading", { level: 3, name: "Surface Water" })).toBeTruthy();
    expect(ui.getByRole("heading", { name: "Monthly | Surface Water Area (km²)" })).toBeTruthy();
    expect(ui.getByRole("heading", { name: "Seasonal | Surface Water Area (km²)" })).toBeTruthy();
    expect(ui.getByRole("heading", { name: "Annual | Surface Water Intensity Area (km²)" })).toBeTruthy();
    const waterCharts = [...container.querySelectorAll(".water-results .chartbox h4")].map(heading => heading.textContent);
    expect(waterCharts).toEqual([
      "Seasonal | Surface Water Area (km²)",
      "Annual | Surface Water Intensity Area (km²)",
      "Monthly | Surface Water Area (km²)",
    ]);
    expect(ui.queryByRole("heading", { name: "Seasonal mean water probability" })).toBeNull();
    expect(container.querySelector(".water-results table")).toBeNull();
  });
  it("makes completed results available while another product is running", () => {
    const { container } = render(<ResultsPanel
      a={{ status: "completed", result: { monthly: [], seasonal: [], annual: [], aoi: { area_km2: 2 } } }}
      waterAnalysis={{ status: "running" }}
    />);
    const ui = within(container);
    expect(ui.getByRole("tab", { name: "Vegetation" }).hasAttribute("disabled")).toBe(false);
    expect(ui.getByRole("tab", { name: "Surface Water" }).hasAttribute("disabled")).toBe(true);
    expect(document.querySelector(".combined-analysis-status")).toBeNull();
  });
  it("shows terrain summaries and updates TWI thresholds", async () => {
    const summary = {
      elevation: { min: 100, median: 120, mean: 125, max: 150 },
      elevation_histogram: [
        { start: 100, end: 125, center: 112.5, area_km2: 1.5 },
        { start: 125, end: 150, center: 137.5, area_km2: 0.5 },
      ],
      slope: { mean: 3 },
      contributing_area: { max: 0.4 },
      twi: { mean: 4.5 },
      twi_thresholds: { multiplier: 2, thresholds: [3, 5, 7] },
      twi_histogram: [{ start: 2, end: 7, center: 4.5, area_km2: 2 }],
      slope_classes: [
        { class: "0-2°", area_km2: 2, percentage: 60 },
        { class: "2-5°", area_km2: 0.5, percentage: 15 },
        { class: "5-10°", area_km2: 0.4, percentage: 12 },
        { class: "10-20°", area_km2: 0.3, percentage: 9 },
        { class: ">20°", area_km2: 0.1, percentage: 4 },
      ],
      twi_classes: [{ class: "Low", area_km2: 1, percentage: 30 }, { class: "Very high", area_km2: 0.5, percentage: 15 }],
      valid_aoi_pixels: 100,
      aoi_pixels: 100,
      valid_aoi_pct: 100,
    };
    const analysis = { id: "terrain-1", status: "completed", result: { summary, contours: { type: "FeatureCollection", features: [] } } };
    const onThresholdsChanged = vi.fn();
    vi.stubGlobal("fetch", vi.fn(async () => ({
      ok: true,
      json: async () => ({ summary: { ...summary, twi_thresholds: { method: "median_mad_fixed_v2", median: 4, thresholds: [3, 4, 5] } } }),
    })));
    const { container } = render(<ResultsPanel a={null} terrainAnalysis={analysis} onTerrainThresholdsChanged={onThresholdsChanged} />);
    const ui = within(container);
    fireEvent.click(ui.getByRole("tab", { name: "Terrain" }));
    expect(ui.queryByRole("tablist", { name: "Terrain analysis" })).toBeNull();
    expect(ui.getByRole("heading", { name: "Elevation" })).toBeTruthy();
    expect(ui.getByRole("heading", { name: "Slope" })).toBeTruthy();
    expect(ui.getByRole("heading", { name: "Potential Water Accumulation" })).toBeTruthy();
    expect(ui.getByText(/Min: 100\.00 m/)).toBeTruthy();
    expect(ui.getByText(/Mean: 125\.00 m/)).toBeTruthy();
    expect(ui.getByText(/Median: 120\.00 m/)).toBeTruthy();
    expect(ui.getByText(/Max: 150\.00 m/)).toBeTruthy();
    expect(container.querySelector(".terrain-class-legend")?.textContent).toContain("0-2°");
    expect(ui.getByText(/High \/ very high: 7\.00 TWI/)).toBeTruthy();
    expect(ui.getByRole("link", { name: "Google GEM-15 v1 Digital Terrain Model" })).toBeTruthy();
    expect(ui.getByText("Source")).toBeTruthy();
    expect(ui.queryByRole("button", { name: /Export Terrain|Download Terrain ZIP/ })).toBeNull();
    fireEvent.click(ui.getByRole("button", { name: "Apply fixed-MAD classification" }));
    await waitFor(() => expect(onThresholdsChanged).toHaveBeenCalledOnce());
    expect(fetch).toHaveBeenCalledWith("/api/terrain/analyses/terrain-1/thresholds", expect.objectContaining({ method: "POST" }));
  });
  it("explains when a saved terrain result predates histogram summaries", () => {
    const analysis = {
      id: "legacy-terrain",
      status: "completed",
      result: { summary: { elevation: {}, slope_classes: [], twi_classes: [] } },
    };
    const { container } = render(<ResultsPanel a={null} terrainAnalysis={analysis} />);
    const ui = within(container);

    fireEvent.click(ui.getByRole("tab", { name: "Terrain" }));

    expect(ui.getAllByText(/Histogram data is missing from this saved result/)).toHaveLength(2);
  });
  it("shows annual tooltip values in legend order with category names", () => {
    render(<AnnualTooltip active label={2020} payload={[
      { dataKey: "all_year_km2", value: 5 },
      { dataKey: "single_season_km2", value: 2 },
      { dataKey: "no_season_km2", value: 1 },
      { dataKey: "triple_seasons_km2", value: 4 },
      { dataKey: "double_seasons_km2", value: 3 },
      { dataKey: "no_data_km2", value: 6, payload: { status_reason: "Imagery has not been processed for this period." } },
    ]} />);
    const tooltip = screen.getByText("2020").parentElement!;
    expect(tooltip.textContent).toBe("2020No season: 1.00 km²Single season: 2.00 km²Double seasons: 3.00 km²Triple seasons: 4.00 km²All year: 5.00 km²No data: 6.00 km²Imagery has not been processed for this period.");
    expect(tooltip.textContent).not.toContain("Area:");
  });
  it("explains missing imagery and download status in monthly and seasonal chart tooltips", () => {
    const monthly = render(<MonthlyVegetationTooltip active label="2020-02" payload={[{ value: 0, payload: {
      month: "2020-02", status: "no_imagery", vegetation_km2: null, observed_pct: 0,
      status_reason: "No imagery was published for this month.",
    } }]} />);
    expect(monthly.container.textContent).toContain("No imagery.");
    expect(monthly.container.textContent).toContain("Valid observation coverage: 0.00%");
    expect(monthly.container.querySelector(".missing-data-tooltip")).toBeTruthy();
    monthly.unmount();
    const seasonal = render(<SeasonalVegetationTooltip active label="2020 SM" payload={[{ value: 0, payload: {
      label: "2020 SM", vegetation_km2: null, status_reason: "Imagery has not been processed for this period.",
    } }]} />);
    expect(seasonal.container.textContent).toContain("No seasonal observations.");
    expect(seasonal.container.querySelector(".missing-data-tooltip")).toBeTruthy();
  });
  it("shows water area and coverage with the same formatting as vegetation", () => {
    const monthly = render(<MonthlyWaterTooltip active payload={[{ value: 1.236, payload: {
      month: "2020-01", water_km2: 1.236, observed_pct: 75.5,
    } }]} />);
    expect(monthly.container.textContent).toBe("2020-01Water area: 1.24 km²Valid observation coverage: 75.50%");
    expect(monthly.container.querySelector(".missing-data-tooltip")).toBeTruthy();
    monthly.unmount();
    const seasonal = render(<SeasonalWaterTooltip active payload={[{ value: 0, payload: {
      label: "2020 WN", water_km2: 0,
    } }]} />);
    expect(seasonal.container.textContent).toBe("2020 WNWater area: 0.00 km²");
    expect(seasonal.container.querySelector(".missing-data-tooltip")).toBeTruthy();
  });
  it("does not display missing water observations as zero area", () => {
    const monthly = render(<MonthlyWaterTooltip active label="2020-02" payload={[{ value: 0, payload: {
      status: "no_imagery", water_km2: null, observed_pct: 0,
    } }]} />);
    expect(monthly.container.textContent).toBe("2020-02No imagery.Valid observation coverage: 0.00%");
    monthly.unmount();
    const seasonal = render(<SeasonalWaterTooltip active label="2020 SM" payload={[{ value: 0, payload: {
      water_km2: null,
    } }]} />);
    expect(seasonal.container.textContent).toBe("2020 SMNo seasonal observations.");
    seasonal.unmount();
    const inactive = render(<MonthlyWaterTooltip payload={[{ payload: { water_km2: 1 } }]} />);
    expect(inactive.container.textContent).toBe("");
  });
  it("shows annual water intensity values in legend order with two decimal places", () => {
    const { container } = render(<AnnualWaterTooltip active label={2020} payload={[
      { dataKey: "intensity_4_km2", value: 4 },
      { dataKey: "intensity_1_km2", value: 1.236 },
      { dataKey: "intensity_0_km2", value: 0 },
      { dataKey: "intensity_3_km2", value: 3 },
      { dataKey: "intensity_2_km2", value: 2 },
      { dataKey: "no_data_km2", value: null },
    ]} />);
    expect(container.textContent).toBe("2020No seasons: 0.00 km²Single season: 1.24 km²Double seasons: 2.00 km²Triple seasons: 3.00 km²All Year: 4.00 km²No data: no data");
  });
  it("formats chart hover values to two decimal places", () => {
    expect(formatTooltipValue(1.236)).toBe("1.24");
    expect(formatTooltipValue(1)).toBe("1.00");
    expect(formatTooltipValue(null)).toBe("—");
  });
  it("colors monthly bars by AOI valid-observation coverage", () => {
    expect(monthlyCoverageStatus(100).label).toBe(">90% AOI coverage");
    expect(monthlyCoverageStatus(90).label).toBe(">90% AOI coverage");
    expect(monthlyCoverageStatus(50).label).toBe("Some coverage (<90%)");
    expect(monthlyCoverageStatus(0).label).toBe("No valid observations");
    expect(monthlyCoverageStatus(undefined).label).toBe("No valid observations");
  });
});
describe("formatters", () => {
  it("km2", () => { expect(fmtKm2(null)).toBe("–"); expect(fmtKm2(2494.9)).toBe("2495"); expect(fmtKm2(12.345)).toBe("12.3"); expect(fmtKm2(0.5)).toBe("0.50"); });
});
describe("coordinate map navigation", () => {
  it("flies to the exact outside coordinate without navigation bounds restricting it", async () => {
    const svgDescriptor = Object.getOwnPropertyDescriptor(L.Browser, "svg")!;
    Object.defineProperty(L.Browser, "svg", { ...svgDescriptor, value: true });
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const flyTo = vi.spyOn(L.Map.prototype, "flyTo").mockImplementation(function (this: L.Map) { return this; });
    let map: L.Map | undefined;
    try {
      const props = { nav: [73, 25, 77, 29] as [number, number, number, number],
        region: [74, 26, 76, 28] as [number, number, number, number],
        basemap: { id: "blank", url: "", subdomains: "", max_zoom: 18, attribution: "" },
        aoi: null, vegetationOverlay: null, waterOverlay: null, draw: initial, dispatch: vi.fn(),
        onMap: (value: L.Map) => { map = value; } };
      const view = render(<MapView {...props} />);
      view.rerender(<MapView {...props} searchLocation={{ lat: -10.25, lon: 70.125, name: "-10.25, 70.125", inside_region: false, exactCoordinate: true }} />);
      await waitFor(() => expect(flyTo).toHaveBeenCalledWith([-10.25, 70.125], 13, { duration: 0.8 }));
      expect(map?.options.maxBounds).toBeFalsy();
      view.unmount();
    } finally {
      flyTo.mockRestore();
      vi.unstubAllGlobals();
      Object.defineProperty(L.Browser, "svg", svgDescriptor);
    }
  });
});

describe("api client", () => {
  it("searches place names through the backend geocoder", async () => {
    const results = [{ name: "Sample place", lat: 25, lon: 75, inside_region: true }];
    const fetchMock = vi.fn(async () => ({ ok: true, json: async () => ({ results }) }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(searchPlaces("Sample place & town")).resolves.toEqual({ results });
    expect(fetchMock).toHaveBeenCalledWith("/api/geocode?q=Sample%20place%20%26%20town");
  });
  it("reads the preview legend from the backend X-Legend header", async () => {
    const legend = { title: "Monthly Vegetation", type: "classes", items: [] };
    vi.stubGlobal("URL", { createObjectURL: vi.fn(() => "blob:preview") });
    vi.stubGlobal("fetch", vi.fn(async () => ({
      ok: true,
      blob: async () => new Blob(),
      headers: { get: (name: string) => name === "X-Bounds" ? "[[1,2],[3,4]]" : name === "X-Legend" ? JSON.stringify(legend) : null },
    })));
    await expect(preview("analysis-id", "class:2026-09")).resolves.toMatchObject({
      url: "blob:preview",
      bounds: [[1, 2], [3, 4]],
      legend,
    });
  });
  describe("map comparison divider", () => {
    it("calculates image clipping from the image's current on-screen bounds", () => {
      expect(comparisonImageClipPercent(300, { left: 0, width: 600 } as DOMRect)).toBe(50);
      expect(comparisonImageClipPercent(300, { left: -30, width: 600 } as DOMRect)).toBeCloseTo(55);
      expect(comparisonImageClipPercent(300, { left: 30, width: 600 } as DOMRect)).toBeCloseTo(45);
    });
    describe("comparison period defaults", () => {
      it("matches the same month or season from the first available year", () => {
        expect(previousYearPeriod("season", "2026-kharif")).toBe("2025-kharif");
        expect(previousYearPeriod("class", "2026-09")).toBe("2025-09");
        expect(comparisonLeftCandidates("season", ["2023-rabi", "2024-kharif", "2025-kharif", "2025-rabi", "2026-kharif"], "2026-kharif"))
          .toEqual(["2024-kharif", "2025-kharif", "2023-rabi", "2025-rabi"]);
        expect(comparisonLeftCandidates("class", ["2018-01", "2018-09", "2019-09", "2026-09"], "2026-09")[0]).toBe("2018-09");
      });
      it("falls back to the oldest earlier period for annual comparisons", () => {
        expect(comparisonLeftCandidates("annual", ["2023", "2025", "2026"], "2026")).toEqual(["2023", "2025"]);
      });
      it("selects the first available timeline period from newest to oldest", async () => {
        const available = new Set(["2025-11", "2025-09"]);
        await expect(findAvailablePeriod(["2026-01", "2025-12", "2025-11", "2025-10"], async period => available.has(period)))
          .resolves.toBe("2025-11");
      });
    });
    it("clamps image clipping when the divider is outside the image", () => {
      expect(comparisonImageClipPercent(300, { left: -400, width: 600 } as DOMRect)).toBe(100);
      expect(comparisonImageClipPercent(300, { left: 400, width: 600 } as DOMRect)).toBe(0);
    });
    it("calculates slider position relative to the Leaflet map bounds", () => {
      const mapBounds = { left: 210, width: 600 } as DOMRect;
      expect(comparisonPositionFromClientX(510, mapBounds)).toBe(50);
      expect(comparisonPositionFromClientX(210, mapBounds)).toBe(0);
      expect(comparisonPositionFromClientX(900, mapBounds)).toBe(100);
    });
    it("uses a safe midpoint when the map has no measurable width", () => {
      expect(comparisonPositionFromClientX(100, { left: 0, width: 0 } as DOMRect)).toBe(50);
    });
  });
  it("surfaces structured server errors", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 422, json: async () => ({ detail: { code: "invalid_aoi", message: "Polygon is invalid" } }) })));
    await expect(get("/x")).rejects.toMatchObject({ code: "invalid_aoi", message: "Polygon is invalid", http: 422 });
  });
  it("summarises validation errors", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 422, json: async () => ({ detail: [{ loc: ["body", "start_year"], msg: "bad" }] }) })));
    await expect(get("/x")).rejects.toThrow(/start_year bad/);
  });
  it("handles non-JSON failures", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 502, json: async () => { throw new Error("html"); } })));
    await expect(get("/x")).rejects.toBeInstanceOf(ApiError);
  });
});
