import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { cloneElement, type ReactElement } from "react";

vi.mock("./api", () => ({ analyzeClimate: vi.fn() }));
vi.mock("recharts", async importOriginal => {
  const recharts = await importOriginal<typeof import("recharts")>();
  return { ...recharts, ResponsiveContainer: ({ children }: { children: ReactElement<{ width: number; height: number }> }) =>
    cloneElement(children, { width: 600, height: 280 }) };
});

import { analyzeClimate } from "./api";
import ClimatologyPanel, { calculatePaddedDomain, calculateTukeyWhiskers, ClimateChartTooltip, formatBoxPlotTooltip, MissingClimatePoint } from "./components/ClimatologyPanel";
import ResultsPanel from "./components/ResultsPanel";

const emptyResult = {
  start_date: "2023-01-01", end_date: "2023-12-31", monthly: [], annual: [], monthly_climatology: [], temperature_climatology: [],
  summary: { annual_mean_mm: null, monthly_mean_mm: null, wettest_month: null, wettest_month_mm: null,
    wettest_period: null, wettest_period_mm: null, annual_mean_temperature_c: null, monthly_mean_temperature_c: null,
    warmest_month: null, warmest_month_c: null, coldest_month: null, coldest_month_c: null,
    highest_monthly_max_period: null, highest_monthly_max_c: null, lowest_monthly_min_period: null, lowest_monthly_min_c: null,
    total_precipitation_mm: null, complete_rainfall_years: 0, valid_months: 0, requested_months: 0,
    missing_data_months: [], valid_cells: 0, intersecting_cells: 0, aoi_grid_coverage_pct: 0,
    latest_data: null, latest_available_date: "2026-10-21", precipitation_grid_coverage_pct: 0, temperature_grid_coverage_pct: 0, unavailable_period: null },
  spatial_distribution: { precipitation: { type: "FeatureCollection", features: [] }, temperature: { type: "FeatureCollection", features: [] } },
  sources: {
    precipitation: { name: "Open-Meteo Historical Weather API", dataset: "era5", resource: "https://open-meteo.com/en/docs/historical-weather-api",
      attribution: "CC BY 4.0", attribution_url: "https://open-meteo.com/en/terms", resolution_km: 25, methodology: "test" },
    temperature: { name: "Open-Meteo Historical Weather API", dataset: "era5_land", resource: "https://open-meteo.com/en/docs/historical-weather-api",
      attribution: "CC BY 4.0", attribution_url: "https://open-meteo.com/en/terms", resolution_km: 11, methodology: "test" },
    soil_moisture: { name: "Open-Meteo Historical Weather API", dataset: "era5_land", resource: "https://open-meteo.com/en/docs/historical-weather-api",
      attribution: "CC BY 4.0", attribution_url: "https://open-meteo.com/en/terms", resolution_km: 11, methodology: "test" },
  },
  soil_moisture: {
    unit: "m³/m³", monthly: [], annual: [], seasonal: [], seasons: [],
    monthly_distributions: { soil_moisture_0_7cm: [], soil_moisture_7_28cm: [], soil_moisture_28_100cm: [], soil_moisture_0_100cm: [] },
    summary: { profile_average: null, surface_average: null, middle_layer_average: null, deep_average: null, valid_observations: 0,
      wettest_rainfall_season: null, driest_rainfall_season: null, wettest_season_soil_moisture: null, driest_season_soil_moisture: null },
    source: { name: "Open-Meteo Historical Weather API", dataset: "era5_land", resource: "https://open-meteo.com/en/docs/historical-weather-api",
      attribution: "CC BY 4.0", attribution_url: "https://open-meteo.com/en/terms", resolution_km: 11, methodology: "test" },
    methodology: "test",
  },
};

describe("climatology global AOI and time selection", () => {
  it("draws and identifies the moving average on the monthly rainfall trend", async () => {
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const monthly = [0, 3, 6, 9].map((value, index) => ({
      month: `2023-0${index + 1}`, precipitation_mm: value, temperature_c: null, temperature_max_c: null,
      temperature_min_c: null, valid_cells: 1, valid_temperature_cells: 0, valid_precipitation_cells: 1,
      temperature_intersecting_cells: 0, intersecting_cells: 1, precipitation_coverage_pct: 100,
      temperature_coverage_pct: 0, is_partial: index === 3,
    }));
    vi.mocked(analyzeClimate).mockResolvedValue({ ...emptyResult, monthly } as any);
    const view = render(<ClimatologyPanel geometry={{ type: "Polygon", coordinates: [] }} startYear={2023} endYear={2023} />);
    const chart = (await within(view.container).findByRole("heading", { name: "Monthly | Precipitation Trend (mm/month)" })).closest(".chartbox")!;
    await waitFor(() => expect(chart.querySelector('path.recharts-line-curve[stroke="#222"]')?.getAttribute("stroke-dasharray")).toBe("5 4"));
    expect(chart.querySelector('path.recharts-line-curve[stroke="#fff"]')).toBeTruthy();
    expect(chart.textContent).toContain("Partial months");
    const tooltip = render(<ClimateChartTooltip active label="2023-03" parameter="precipitation"
      payload={[{ payload: { month: "2023-03", precipitation_mm: 6, moving_average: 3 } }]} />);
    expect(tooltip.container.textContent).toContain("3-month moving average: 3.00 mm");
    tooltip.unmount();
    view.unmount();
    vi.unstubAllGlobals();
  });

  it("associates the climate request with the current run when provided", async () => {
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const analyze = vi.mocked(analyzeClimate);
    analyze.mockResolvedValue(emptyResult as any);
    const geometry = { type: "Polygon", coordinates: [] };
    const view = render(<ResultsPanel a={null} groundwaterEnabled={false} geometry={geometry} startYear={2023} endYear={2023} runId="RUN_20261124_001" />);
    await waitFor(() => expect(analyze).toHaveBeenCalledWith({
      geometry, start_date: "2023-01-01", end_date: "2023-12-31", run_id: "RUN_20261124_001",
    }));
    expect(screen.getByRole("tab", { name: "Climatology" }).getAttribute("aria-selected")).toBe("true");
    expect(analyze).toHaveBeenCalledTimes(1);
    view.rerender(<ResultsPanel a={null} groundwaterEnabled={false} geometry={geometry} startYear={2023} endYear={2023} runId="RUN_20261124_002" />);
    await waitFor(() => expect(analyze).toHaveBeenCalledWith({
      geometry, start_date: "2023-01-01", end_date: "2023-12-31", run_id: "RUN_20261124_002",
    }));
    expect(analyze).toHaveBeenCalledTimes(2);
    view.unmount();
    vi.unstubAllGlobals();
  });

  it("labels climate trend and distribution axes with their units", async () => {
    vi.stubGlobal("ResizeObserver", class {
      callback: ResizeObserverCallback;
      constructor(callback: ResizeObserverCallback) { this.callback = callback; }
      observe(target: Element) {
        this.callback([{ target, contentRect: new DOMRect(0, 0, 600, 280), borderBoxSize: [],
          contentBoxSize: [], devicePixelContentBoxSize: [] }], this);
      }
      disconnect() {}
      unobserve() {}
    });
    vi.mocked(analyzeClimate).mockResolvedValue(emptyResult as any);
    const view = render(<ClimatologyPanel geometry={{ type: "Polygon", coordinates: [] }} startYear={2023} endYear={2023} />);
    await waitFor(() => expect(within(view.container).getByText("Open-Meteo, CC BY 4.0")).toBeTruthy());
    const rainfall = view.container.querySelector(".climate-chart")!;
    expect(rainfall.textContent).toContain("Year-Month");
    expect(rainfall.textContent).toContain("Precipitation (mm/month)");
    expect(view.container.querySelector('[aria-label="Monthly mm/month distribution; red dot marks the mean"]')?.textContent)
      .toContain("Value (mm/month)");
    fireEvent.click(within(view.container).getByRole("tab", { name: "Temperature" }));
    expect(view.container.querySelector(".climate-chart")?.textContent).toContain("Temperature (°C)");
    expect(view.container.querySelector('[aria-label="Monthly °C distribution; red dot marks the mean"]')?.textContent).toContain("Month");
    fireEvent.click(within(view.container).getByRole("tab", { name: "Soil Moisture" }));
    expect(view.container.querySelector('[aria-label^="Monthly soil-moisture distribution"]')?.textContent)
      .toContain("Soil moisture (m³/m³)");
    view.unmount();
    vi.unstubAllGlobals();
  });

  it("uses the supplied global AOI and years without adding local date selectors", async () => {
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const analyze = vi.mocked(analyzeClimate);
    analyze.mockResolvedValue(emptyResult as any);
    const firstAoi = { type: "Polygon", coordinates: [[[77, 28], [77.2, 28], [77.2, 28.2], [77, 28.2], [77, 28]]] };
    const secondAoi = { type: "Polygon", coordinates: [[[78, 27], [78.2, 27], [78.2, 27.2], [78, 27.2], [78, 27]]] };
    const view = render(<ClimatologyPanel geometry={firstAoi} startYear={2023} endYear={2023} />);
    await waitFor(() => expect(analyze).toHaveBeenCalledWith({ geometry: firstAoi, start_date: "2023-01-01", end_date: "2023-12-31" }));
    await waitFor(() => expect(screen.getByText("Open-Meteo, CC BY 4.0")).toBeTruthy());
    
    expect(screen.getByText("No climate observations are available for this AOI and global year range.")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Temperature" }));
    
    expect(screen.getByText("No climate observations are available for this AOI and global year range.")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Soil Moisture" }));
    expect(screen.getByText("No valid soil-moisture observations are available for this AOI and selected period.")).toBeTruthy();
    expect(screen.getByText(/Seasonal \| Soil-moisture by Depth/)).toBeTruthy();
    expect(screen.queryByText(/Selected period:/)).toBeNull();
    expect(view.queryByLabelText("Climate start year")).toBeNull();
    view.rerender(<ClimatologyPanel geometry={secondAoi} startYear={2024} endYear={2025} />);
    await waitFor(() => expect(analyze).toHaveBeenCalledWith({ geometry: secondAoi, start_date: "2024-01-01", end_date: "2025-12-31" }));
  });

  it("renders explicit markers and explanatory hover content for missing climate observations", () => {
    const marker = render(<svg><MissingClimatePoint parameter="precipitation" cx={24} cy={48} payload={{ precipitation_mm: null }} /></svg>);
    expect(marker.container.querySelector('[aria-label^="Month: No rainfall data"]')).toBeTruthy();
    expect(marker.container.querySelector("title")).toBeNull();
    marker.unmount();
    const rainfallTooltip = render(<ClimateChartTooltip active label="2023-02" parameter="precipitation"
      payload={[{ value: 0, payload: { month: "2023-02", precipitation_mm: null, precipitation_status_reason: "No rainfall grid observations.", precipitation_coverage_pct: 0 } }]} />);
    expect(rainfallTooltip.container.textContent).toContain("No rainfall data.");
    expect(rainfallTooltip.container.querySelector(".missing-data-tooltip")).toBeTruthy();
    rainfallTooltip.unmount();
    const zeroRainfallTooltip = render(<ClimateChartTooltip active label="2023-03" parameter="precipitation"
      payload={[{ value: 0, payload: { month: "2023-03", precipitation_mm: 0, precipitation_coverage_pct: 100 } }]} />);
    expect(zeroRainfallTooltip.container.textContent).toContain("0.00 mm");
    expect(zeroRainfallTooltip.container.textContent).not.toContain("No rainfall data");
    zeroRainfallTooltip.unmount();
    const tooltip = render(<ClimateChartTooltip active label="2023-01" parameter="temperature"
      payload={[{ value: 0, payload: { month: "2023-01", temperature_c: null, temperature_max_c: null, temperature_min_c: null, temperature_status_reason: "No temperature observations in this month.", temperature_coverage_pct: 0 } }]} />);
    expect(tooltip.container.textContent).toContain("No temperature data.");
    expect(tooltip.container.querySelector(".missing-data-tooltip")).toBeTruthy();
  });

  it("rounds small climate tooltip measurements without changing ordinary precision", () => {
    const view = render(<ClimateChartTooltip active label="2023-01" parameter="precipitation"
      payload={[{ payload: { month: "2023-01", precipitation_mm: 0.0000466 } }]} />);
    expect(view.container.textContent).toContain("0.00005 mm");
    view.rerender(<ClimateChartTooltip active label="2023-01" parameter="precipitation"
      payload={[{ payload: { month: "2023-01", precipitation_mm: 1.234 } }]} />);
    expect(view.container.textContent).toContain("1.23 mm");
  });

  it("rounds small soil-moisture measurements in summary cards", async () => {
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    vi.mocked(analyzeClimate).mockResolvedValue({
      ...emptyResult,
      soil_moisture: {
        ...emptyResult.soil_moisture,
        summary: { ...emptyResult.soil_moisture.summary, surface_average: 0.0000466 },
      },
    } as any);
    const view = render(<ClimatologyPanel geometry={{ type: "Polygon", coordinates: [] }} startYear={2023} endYear={2023} />);
    fireEvent.click(within(view.container).getByRole("tab", { name: "Soil Moisture" }));
    expect(await within(view.container).findByText("0.00005 m³/m³")).toBeTruthy();
    view.unmount();
    vi.unstubAllGlobals();
  });

  it("shows four annual and monthly summary cards for rainfall and temperature", async () => {
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const analyze = vi.mocked(analyzeClimate);
    analyze.mockResolvedValue({
      ...emptyResult,
      annual: [
        { year: 2020, precipitation_total_mm: 1000, mean_2m_temperature_c: 10 },
        { year: 2021, precipitation_total_mm: 1500, mean_2m_temperature_c: 11 },
      ],
      monthly_climatology: [
        { month: "Feb", month_number: 2, rainfall_mm: 20, min_mm: 10, q1_mm: 15, median_mm: 20, q3_mm: 25, max_mm: 30, years: 2, samples: 2, observations: [10, 30] },
        { month: "Jun", month_number: 6, rainfall_mm: 200, min_mm: 180, q1_mm: 190, median_mm: 200, q3_mm: 210, max_mm: 220, years: 2, samples: 2, observations: [180, 220] },
      ],
      temperature_climatology: [
        { month: "Jun", month_number: 6, temperature_c: 30, min_c: 28, q1_c: 29, median_c: 30, q3_c: 31, max_c: 32, min_daily_c: 20, max_daily_c: 40, years: 2, observations: [28, 32] },
        { month: "Jan", month_number: 1, temperature_c: 15, min_c: 13, q1_c: 14, median_c: 15, q3_c: 16, max_c: 17, min_daily_c: -5, max_daily_c: 55, years: 2, observations: [13, 17] },
      ],
      summary: {
        ...emptyResult.summary,
        wettest_month: "Jun",
        wettest_month_mm: 200,
        highest_monthly_max_period: "2021-06",
        highest_monthly_max_c: 40,
        lowest_monthly_min_period: "2021-01",
        lowest_monthly_min_c: 0,
      },
    } as any);
    const view = render(<ClimatologyPanel geometry={{ type: "Polygon", coordinates: [] }} startYear={2020} endYear={2021} />);
    const panel = within(view.container);
    await waitFor(() => expect(panel.getByText("1250.00 mm/year")).toBeTruthy());
    const climateSource = () => view.container.querySelector(".climate-method")?.textContent ?? "";
    expect(climateSource()).toContain("era5 · 25 km");
    expect(climateSource()).not.toContain("era5_land");
    expect(panel.queryByRole("tab", { name: "Summary" })).toBeNull();
    expect(view.container.querySelectorAll(".climate-kpis .kpi")).toHaveLength(4);
    const boxPlotTooltip = formatBoxPlotTooltip({ month: "Feb", mean: 20, min: 10, q1: 15, median: 20, q3: 25, max: 30, samples: 2, observations: [10, 30] }, "mm/month");
    expect(boxPlotTooltip).toContain("\nMean: 20.00 mm/month\n");
    expect(boxPlotTooltip).not.toContain(", ");
    expect(boxPlotTooltip).toContain("Tukey whiskers: 10.00–30.00 mm/month");
    expect(calculateTukeyWhiskers([1, 2, 2, 3, 10], 2, 3, 1, 10)).toEqual({ low: 1, high: 3, outliers: [10] });
    expect(calculatePaddedDomain([10, 30], .2)).toEqual([8.4, 31.6]);
    expect(calculatePaddedDomain([-5, 15], .02)).toEqual([0, 16.6]);
    expect(calculatePaddedDomain([-5, -1], .02)).toEqual([0, .04]);
    expect(panel.getByText("+500.00 mm · +50.0%")).toBeTruthy();
    expect(panel.getByText(/base year 2020 \(1000\.00 mm\)/)).toBeTruthy();
    expect(panel.getByRole("button", { name: /Maximize Monthly \| Precipitation Trend/ })).toBeTruthy();
    expect(panel.getByRole("button", { name: /Maximize Monthly \| Precipitation Distribution/ })).toBeTruthy();

    fireEvent.click(panel.getByRole("tab", { name: "Temperature" }));
    expect(panel.getByRole("button", { name: /Maximize Monthly \| Temperature Trend/ })).toBeTruthy();
    expect(panel.getByRole("button", { name: /Maximize Monthly \| Temperature Distribution/ })).toBeTruthy();
    expect(climateSource()).toContain("era5_land · 11 km");
    expect(climateSource()).not.toContain("era5 · 25 km");
    expect(panel.getByText("10.50 °C")).toBeTruthy();
    expect(view.container.querySelectorAll(".climate-kpis .kpi")).toHaveLength(4);
    expect(panel.getByText("30 °C · Jun")).toBeTruthy();
    expect(panel.getByText("15 °C · Jan")).toBeTruthy();
    expect(panel.getByText("+1.00 °C")).toBeTruthy();
    expect(panel.getByText(/base year 2020 \(annual mean 10\.00 °C\)/)).toBeTruthy();
  });

  it("shows rainfall-month soil summaries and an all-year season/depth heatmap", async () => {
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    vi.mocked(analyzeClimate).mockResolvedValue({
      ...emptyResult,
      monthly_climatology: [
        { month: "Jan", month_number: 1, rainfall_mm: 20, min_mm: 10, q1_mm: 15, median_mm: 20, q3_mm: 25, max_mm: 30, years: 2, samples: 2, observations: [10, 30] },
        { month: "Jun", month_number: 6, rainfall_mm: 200, min_mm: 180, q1_mm: 190, median_mm: 200, q3_mm: 210, max_mm: 220, years: 2, samples: 2, observations: [180, 220] },
      ],
      soil_moisture: {
        ...emptyResult.soil_moisture,
        seasons: [{ id: "WN", months: [1, 2] }, { id: "SM", months: [3, 4, 5] }],
        annual: [
          { year: 2022, soil_moisture_0_7cm: 0.2, soil_moisture_7_28cm: 0.3, soil_moisture_28_100cm: 0.4, soil_moisture_0_100cm: 0.31 },
          { year: 2023, soil_moisture_0_7cm: 0.25, soil_moisture_7_28cm: 0.35, soil_moisture_28_100cm: 0.45, soil_moisture_0_100cm: 0.39 },
        ],
        seasonal: [
          { year: 2022, season: "WN", soil_moisture_0_7cm: 0.21, soil_moisture_7_28cm: 0.24, soil_moisture_28_100cm: 0.27 },
          { year: 2022, season: "SM", soil_moisture_0_7cm: null, soil_moisture_7_28cm: 0.25, soil_moisture_28_100cm: 0.28 },
          { year: 2023, season: "WN", soil_moisture_0_7cm: 0.23, soil_moisture_7_28cm: 0.26, soil_moisture_28_100cm: 0.29 },
          { year: 2023, season: "SM", soil_moisture_0_7cm: 0.24, soil_moisture_7_28cm: 0.27, soil_moisture_28_100cm: 0.30 },
        ],
        monthly: [
          { month: "2022-01", year: 2022, month_number: 1, is_partial: false, soil_moisture_0_100cm_mean: 0.15,
            soil_moisture_0_100cm_coverage_pct: 80, soil_moisture_0_100cm_valid_area_days: 3100,
            soil_moisture_0_7cm_mean: 0.12, soil_moisture_0_7cm_valid_area_days: 3100,
            soil_moisture_7_28cm_mean: 0.22, soil_moisture_7_28cm_valid_area_days: 3100,
            soil_moisture_28_100cm_mean: 0.32, soil_moisture_28_100cm_valid_area_days: 3100 },
          { month: "2023-01", year: 2023, month_number: 1, is_partial: false, soil_moisture_0_100cm_mean: 0.17,
            soil_moisture_0_100cm_coverage_pct: 82, soil_moisture_0_100cm_valid_area_days: 3100,
            soil_moisture_0_7cm_mean: 0.14, soil_moisture_0_7cm_valid_area_days: 3100,
            soil_moisture_7_28cm_mean: 0.24, soil_moisture_7_28cm_valid_area_days: 3100,
            soil_moisture_28_100cm_mean: 0.34, soil_moisture_28_100cm_valid_area_days: 3100 },
          { month: "2022-06", year: 2022, month_number: 6, is_partial: false, soil_moisture_0_100cm_mean: 0.31,
            soil_moisture_0_100cm_coverage_pct: 85, soil_moisture_0_100cm_valid_area_days: 3000,
            soil_moisture_0_7cm_mean: 0.35, soil_moisture_0_7cm_valid_area_days: 3000,
            soil_moisture_7_28cm_mean: 0.25, soil_moisture_7_28cm_valid_area_days: 3000,
            soil_moisture_28_100cm_mean: 0.15, soil_moisture_28_100cm_valid_area_days: 3000 },
          { month: "2023-06", year: 2023, month_number: 6, is_partial: false, soil_moisture_0_100cm_mean: 0.33,
            soil_moisture_0_100cm_coverage_pct: 88, soil_moisture_0_100cm_valid_area_days: 3000,
            soil_moisture_0_7cm_mean: 0.4, soil_moisture_0_7cm_valid_area_days: 3000,
            soil_moisture_7_28cm_mean: 0.3, soil_moisture_7_28cm_valid_area_days: 3000,
            soil_moisture_28_100cm_mean: 0.2, soil_moisture_28_100cm_valid_area_days: 3000 },
        ],
        monthly_distributions: {
          ...emptyResult.soil_moisture.monthly_distributions,
          soil_moisture_0_7cm: [{ month: "Jan", month_number: 1, observations: [{ year: 2022, value: 0.21 }],
            mean: 0.21, min: 0.21, q1: 0.21, median: 0.21, q3: 0.21, max: 0.21, samples: 1 }],
          soil_moisture_7_28cm: [{ month: "Jan", month_number: 1, observations: [{ year: 2022, value: 0.31 }],
            mean: 0.31, min: 0.31, q1: 0.31, median: 0.31, q3: 0.31, max: 0.31, samples: 1 }],
          soil_moisture_28_100cm: [{ month: "Jan", month_number: 1, observations: [{ year: 2022, value: 0.41 }],
            mean: 0.41, min: 0.41, q1: 0.41, median: 0.41, q3: 0.41, max: 0.41, samples: 1 }],
          soil_moisture_0_100cm: [{ month: "Jan", month_number: 1, observations: [{ year: 2022, value: 0.31 }],
            mean: 0.31, min: 0.31, q1: 0.31, median: 0.31, q3: 0.31, max: 0.31, samples: 1 }],
        },
        summary: { profile_average: 0.25, surface_average: 0.21, middle_layer_average: 0.24, deep_average: 0.27,
          valid_observations: 420, wettest_rainfall_season: "SM", driest_rainfall_season: "WN",
          wettest_season_soil_moisture: 0.26, driest_season_soil_moisture: 0.22 },
      },
    } as any);
    const view = render(<ClimatologyPanel geometry={{ type: "Polygon", coordinates: [] }} startYear={2022} endYear={2023} />);
    const panel = within(view.container);
    fireEvent.click(within(panel.getByRole("tablist", { name: "Climate parameter" })).getByRole("tab", { name: "Soil Moisture" }));
    expect(await panel.findByText("0.210 m³/m³")).toBeTruthy();
    expect(panel.getByText("+0.050 m³/m³")).toBeTruthy();
    expect(panel.getByText(/2023 vs base year 2022 \(annual mean 0\.200 m³\/m³ · 0–7 cm\)/)).toBeTruthy();
    expect(panel.getByText("0.375 m³/m³ · Jun")).toBeTruthy();
    expect(panel.getByText("0.130 m³/m³ · Jan")).toBeTruthy();
    expect(panel.getByText(/Wettest soil-moisture month/)).toBeTruthy();
    expect(panel.getByText(/Driest soil-moisture month/)).toBeTruthy();
    expect(panel.queryByText("Deep-layer average · 28–100 cm")).toBeNull();
    expect(panel.queryByText(/Rainfall-wettest/)).toBeNull();
    expect(panel.queryByRole("combobox", { name: "Soil profile year" })).toBeNull();
    expect(panel.queryByRole("combobox", { name: "Soil profile season" })).toBeNull();
    const soilDepthTabs = panel.getByRole("tablist", { name: "Soil distribution depth layer" });
    const soilCards = view.container.querySelector(".soil-kpis");
    const soilCharts = [...view.container.querySelectorAll(".soil-chart")];
    expect(soilDepthTabs.compareDocumentPosition(soilCards!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(soilCharts[0].querySelector("h4")?.textContent).toContain("Monthly | Soil-Moisture Distribution");
    expect(soilCharts[1].querySelector("h4")?.textContent).toContain("Seasonal | Soil-moisture by Depth");
    expect(soilCharts[0].compareDocumentPosition(soilCharts[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(panel.getByRole("button", { name: /Maximize Monthly \| Soil-Moisture Distribution/ }));
    const expandedSoil = panel.getByRole("dialog", { name: /Monthly \| Soil-Moisture Distribution/ });
    expect((expandedSoil.querySelector("[data-depth-layer]") as HTMLElement).style.height).toBe("440px");
    fireEvent.click(within(expandedSoil).getByRole("button", { name: /Close Monthly \| Soil-Moisture Distribution/ }));
    expect((soilCharts[0].querySelector("[data-depth-layer]") as HTMLElement).style.height).toBe("290px");
    expect(panel.getByRole("button", { name: /Maximize Seasonal \| Soil-moisture by Depth/ })).toBeTruthy();
    expect(within(soilDepthTabs).getByRole("tab", { name: "0–100 cm" })).toBeTruthy();
    expect(within(soilDepthTabs).getByRole("tab", { name: "0–7 cm" }).getAttribute("aria-selected")).toBe("true");
    expect(soilCharts[0].querySelector("[data-depth-layer]")?.getAttribute("data-depth-layer")).toBe("0–7 cm");
    fireEvent.click(within(soilDepthTabs).getByRole("tab", { name: "7–28 cm" }));
    expect(panel.getByText("0.240 m³/m³")).toBeTruthy();
    expect(panel.getByText("0.275 m³/m³ · Jun")).toBeTruthy();
    expect(panel.getByText("0.230 m³/m³ · Jan")).toBeTruthy();
    expect(panel.getByText("+0.050 m³/m³")).toBeTruthy();
    expect(soilCharts[0].querySelector("[data-depth-layer]")?.getAttribute("data-depth-layer")).toBe("7–28 cm");
    fireEvent.click(within(soilDepthTabs).getByRole("tab", { name: "28–100 cm" }));
    expect(panel.getByText("0.270 m³/m³")).toBeTruthy();
    expect(panel.getByText("0.330 m³/m³ · Jan")).toBeTruthy();
    expect(panel.getByText("0.175 m³/m³ · Jun")).toBeTruthy();
    expect(soilCharts[0].querySelector("[data-depth-layer]")?.getAttribute("data-depth-layer")).toBe("28–100 cm");
    fireEvent.click(within(soilDepthTabs).getByRole("tab", { name: "0–100 cm" }));
    expect(within(soilDepthTabs).getByRole("tab", { name: "0–100 cm" }).getAttribute("aria-selected")).toBe("true");
    expect(panel.getByText("0.250 m³/m³")).toBeTruthy();
    expect(panel.getByText("+0.080 m³/m³")).toBeTruthy();
    expect(panel.getByText("0.320 m³/m³ · Jun")).toBeTruthy();
    expect(panel.getByText("0.160 m³/m³ · Jan")).toBeTruthy();
    expect(soilCharts[0].querySelector("[data-depth-layer]")?.getAttribute("data-depth-layer")).toBe("0–100 cm");
    expect(panel.getByText(/Monthly \| Soil-Moisture Distribution/)).toBeTruthy();
    const heatmap = panel.getByRole("img", { name: "Soil-moisture heatmap across all years and seasons" });
    expect(panel.getByText("Crossed cells = no data; hover for reason.")).toBeTruthy();
    const missingCell = heatmap.querySelector('[aria-label="2022 SM · 0–7 cm: No data."]')!;
    fireEvent.mouseEnter(missingCell);
    const hint = screen.getByRole("tooltip");
    expect(hint.parentElement).toBe(document.body);
    expect(hint.textContent).toContain("No data.");
    fireEvent.mouseLeave(missingCell);
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.focus(missingCell);
    expect(screen.getByRole("tooltip").textContent).toContain("No data.");
    fireEvent.blur(missingCell);
    expect(heatmap.querySelectorAll(".soil-heatmap-cell")).toHaveLength(12);
    expect(heatmap.querySelector('[data-year="2023"][data-season="SM"][data-layer="soil_moisture_28_100cm"]')?.getAttribute("data-value")).toBe("0.3");
    expect(heatmap.getAttribute("data-scale-max")).toBe("0.3");
    expect(heatmap.querySelector('[data-year="2023"][data-season="SM"][data-layer="soil_moisture_28_100cm"]')?.getAttribute("fill")).toBe("rgb(1,102,94)");
    expect(heatmap.querySelector('[data-year="2022"][data-season="WN"][data-layer="soil_moisture_0_7cm"]')?.getAttribute("fill")).toBe("rgb(145,207,201)");
    expect(heatmap.querySelector("g > title")?.textContent).toContain("0.210 m³/m³");
    expect(panel.getByText("0.300 m³/m³")).toBeTruthy();
    expect(panel.getByLabelText("Soil moisture color scale").querySelector("i")?.getAttribute("style")).toContain("rgb(140, 81, 10)");
    expect(heatmap.textContent).toContain("Depth (cm)");
    expect(heatmap.textContent).toContain("Year-Season");
    expect(heatmap.getAttribute("width")).toBeNull();
    const surfaceHeight = Number(heatmap.querySelector('[data-year="2022"][data-season="WN"][data-layer="soil_moisture_0_7cm"]')?.getAttribute("height"));
    const middleHeight = Number(heatmap.querySelector('[data-year="2022"][data-season="WN"][data-layer="soil_moisture_7_28cm"]')?.getAttribute("height"));
    const deepHeight = Number(heatmap.querySelector('[data-year="2022"][data-season="WN"][data-layer="soil_moisture_28_100cm"]')?.getAttribute("height"));
    expect(middleHeight / surfaceHeight).toBeCloseTo(3);
    expect(deepHeight / middleHeight).toBeCloseTo(72 / 21);
    expect(panel.getByText(/Vertical band height represents layer depth/)).toBeTruthy();
  });
});
