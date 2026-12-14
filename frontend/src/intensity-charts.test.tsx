import { cloneElement, type ReactElement } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("recharts", async importOriginal => {
  const recharts = await importOriginal<typeof import("recharts")>();
  return {
    ...recharts,
    ResponsiveContainer: ({ children }: { children: ReactElement<{ width: number; height: number }> }) =>
      cloneElement(children, { width: 600, height: 230 }),
  };
});

import ResultsPanel from "./components/ResultsPanel";
import { withThreeMonthAverage } from "./components/MovingAverage";
import { chartDecimalPlaces, chartNumber, chartTickNumber, fmtKm2, formatMeasurement } from "./lib/format";
import { runoffAreaColor, runoffAreaRange } from "./lib/runoff";

describe("three-month moving averages", () => {
  it("uses three consecutive available months, including zero and across years", () => {
    const rows = [
      { month: "2020-11", value: 0 }, { month: "2020-12", value: 3 }, { month: "2021-01", value: 6 },
      { month: "2021-02", value: null }, { month: "2021-03", value: 9 }, { month: "2021-05", value: 12 },
      { month: "2021-06", value: 15 }, { month: "2021-07", value: 18 },
    ];
    expect(withThreeMonthAverage(rows, row => row.value).map(row => row.moving_average))
      .toEqual([null, null, 3, null, null, null, null, 15]);
    expect(withThreeMonthAverage([
      { month: "2023-01", value: 1 }, { month: "2023-02", value: Infinity }, { month: "2023-03", value: 3 },
    ], row => row.value)[2].moving_average).toBeNull();
  });

  it("draws the outlined dashed average on both monthly area charts", () => {
    const monthly = [1, 2, 3, 4].map((value, index) => ({
      month: `2020-0${index + 1}`, vegetation_km2: value, water_km2: value, observed_pct: 100,
    }));
    const result = { monthly, seasonal: [], annual: [], aoi: { area_km2: 5 } };
    const view = render(<ResultsPanel a={{ result }} waterAnalysis={{ result }} />);
    for (const [tab, title] of [["Vegetation", "Monthly | Area under Vegetation (km²)"],
      ["Surface Water", "Monthly | Surface Water Area (km²)"]]) {
      fireEvent.click(screen.getByRole("tab", { name: tab }));
      const chart = screen.getByRole("heading", { name: title }).closest(".chartbox")!;
      expect(chart.textContent).toContain("3-month moving average");
      expect(chart.querySelector('path.recharts-line-curve[stroke="#222"]')?.getAttribute("stroke-dasharray")).toBe("5 4");
      expect(chart.querySelector('path.recharts-line-curve[stroke="#fff"]')).toBeTruthy();
      expect(chart.querySelectorAll(".recharts-bar-rectangle")).toHaveLength(4);
    }
    view.unmount();
  });
});

describe("annual intensity chart scales", () => {
  it("rounds small measurements to their first significant digit without collapsing ranges", () => {
    expect(chartNumber(10)).toBe("10.00");
    expect(chartNumber(0.008325)).toBe("0.008");
    expect(chartNumber(0.0000466)).toBe("0.00005");
    expect(formatMeasurement(-0.0000466, 3)).toBe("-0.00005");
    expect(formatMeasurement(0.00045)).toBe("0.0005");
    expect(formatMeasurement(-0.00045)).toBe("-0.0005");
    expect(formatMeasurement(0.00999)).toBe("0.01");
    expect(formatMeasurement(0.01234)).toBe("0.01");
    expect(formatMeasurement(0)).toBe("0.00");
    expect(formatMeasurement(1e-13)).toBe("0.0000000000001");
    expect(Number(formatMeasurement(Number.MIN_VALUE))).toBeGreaterThan(0);
    expect(fmtKm2(0.0000466)).toBe("0.00005");
    const digits = chartDecimalPlaces([1.001, 1.002]);
    expect([chartNumber(1.001, digits), chartNumber(1.002, digits)]).toEqual(["1.001", "1.002"]);
    const smallDigits = chartDecimalPlaces([0.0000466, 0.0000467]);
    expect(chartNumber(0.0000466, smallDigits)).not.toBe(chartNumber(0.0000467, smallDigits));
    expect(chartTickNumber(0.0000466)).not.toBe(chartTickNumber(0.0000467));
    const extremeDigits = chartDecimalPlaces([Number.MIN_VALUE, 2 * Number.MIN_VALUE]);
    expect(chartNumber(Number.MIN_VALUE, extremeDigits)).not.toBe(chartNumber(2 * Number.MIN_VALUE, extremeDigits));
  });

  it("uses each result's total area for both charts, including after switching results", () => {
    const vegetation = { result: {
      aoi: { area_km2: 12.345 }, monthly: [{ month: "2020-01", vegetation_km2: 1 }],
      seasonal: [{ year: 2020, season: "WN", vegetation_km2: 1 }],
      annual: [{ year: 2020, single_season_km2: 1 }],
    } };
    const water = { result: {
      aoi: { area_km2: 8 }, monthly: [{ month: "2020-01", water_km2: 1 }],
      seasonal: [{ year: 2020, season: "WN", water_km2: 1 }],
      annual: [{ year: 2020, intensity_1_km2: 1 }],
    } };
    const view = render(<ResultsPanel a={vegetation} waterAnalysis={water} />);
    const yTicks = (title: string) => {
      const chart = screen.getByRole("heading", { name: title }).closest(".chartbox")!;
      return [...chart.querySelectorAll(".recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value")]
        .map(tick => tick.textContent);
    };

    fireEvent.click(screen.getByRole("tab", { name: "Vegetation" }));
    expect(screen.getAllByRole("button", { name: /^Maximize/ })).toHaveLength(3);
    for (const chart of view.container.querySelectorAll(".chartbox")) {
      expect(chart.textContent).toMatch(/Year-Season|Year|Year-Month/);
      expect(chart.textContent).toMatch(/(?:Vegetation area|Area) \(km²\)/);
    }
    expect(yTicks("Annual | vegetation Intensity Area (km²)")).toEqual(["0", "2", "4", "6", "8", "10", "12"]);
    const vegetationChart = screen.getByRole("heading", { name: "Annual | vegetation Intensity Area (km²)" }).closest(".chartbox")!;
    const labels = vegetationChart.querySelectorAll(".recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value");
    const axisLine = vegetationChart.querySelector(".recharts-yAxis .recharts-cartesian-axis-line")!;
    expect(labels[0].getAttribute("y")).toBe(axisLine.getAttribute("y2"));
    // axis stays fixed to the 12.35 km² AOI; round gridlines sit inside it
    expect(Number(labels[labels.length - 1].getAttribute("y"))).toBeGreaterThan(Number(axisLine.getAttribute("y1")));
    fireEvent.click(screen.getByRole("tab", { name: "Surface Water" }));
    expect(screen.getAllByRole("button", { name: /^Maximize/ })).toHaveLength(3);
    for (const chart of view.container.querySelectorAll(".chartbox")) {
      expect(chart.textContent).toMatch(/Year-Season|Year|Year-Month/);
      expect(chart.textContent).toMatch(/(?:Water area|Area) \(km²\)/);
    }
    expect(screen.getByRole("tab", { name: "Surface Water" }).className).toBe("selected");
    expect(yTicks("Annual | Surface Water Intensity Area (km²)")).toEqual(["0", "2", "4", "6", "8"]);
    const waterChart = screen.getByRole("heading", { name: "Annual | Surface Water Intensity Area (km²)" }).closest(".chartbox")!;
    const waterLabels = waterChart.querySelectorAll(".recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value");
    const waterAxisLine = waterChart.querySelector(".recharts-yAxis .recharts-cartesian-axis-line")!;
    expect(waterLabels[0].getAttribute("y")).toBe(waterAxisLine.getAttribute("y2"));
    expect(waterLabels[waterLabels.length - 1].getAttribute("y")).toBe(waterAxisLine.getAttribute("y1"));

    view.rerender(<ResultsPanel a={vegetation} waterAnalysis={{ result: { ...water.result, aoi: { area_km2: 16 } } }} />);
    expect(yTicks("Annual | Surface Water Intensity Area (km²)")).toEqual(["0", "2", "4", "6", "8", "10", "12", "14", "16"]);
    expect(within(view.container).getByRole("heading", { name: "Monthly | Surface Water Area (km²)" })).toBeTruthy();
  });

  describe("terrain histogram markers", () => {
    it("uses elevation preview colours for the corresponding histogram bins", () => {
      const terrain = { id: "terrain", status: "completed", result: { summary: {
        elevation_histogram: [
          { start: 0, end: 50, center: 25, area_km2: 1 },
          { start: 200, end: 300, center: 250, area_km2: 2 },
        ],
      } } };
      const legend = { histogram_colors: ["#355c3a", "#b8c878"] };
      const view = render(<ResultsPanel a={null} terrainAnalysis={terrain} elevationLegend={legend} />);
      fireEvent.click(within(view.container).getByRole("tab", { name: "Terrain" }));
      const section = within(view.container).getByRole("heading", { name: "Elevation" }).closest("section")!;
      expect(within(view.container).getAllByRole("button", { name: /^Maximize/ })).toHaveLength(4);
      fireEvent.click(within(section).getByRole("button", { name: "Maximize Elevation" }));
      expect(screen.getByRole("dialog", { name: "Elevation" })).toBe(section);
      fireEvent.click(within(section).getByRole("button", { name: "Close Elevation" }));
      const colors = () => [...section.querySelectorAll(".recharts-bar-rectangle path")].map(bar => bar.getAttribute("fill"));
      expect(colors()).toEqual(legend.histogram_colors);
      view.rerender(<ResultsPanel a={null} terrainAnalysis={terrain} elevationLegend={{
        ...legend, histogram_colors: ["#ffffff", "#00843d"],
      }} />);
      expect(colors()).toEqual(["#ffffff", "#00843d"]);
      view.rerender(<ResultsPanel a={null} terrainAnalysis={terrain} />);
      expect(colors()).toEqual(["#b8b8b8", "#b8b8b8"]);
      expect(section.textContent).toContain("map colour is unavailable");
    });

    it("shows the predominant percent-slope class in the summary", () => {
      const classes = ["0-1%", "1-3%", "3-8%", "8-15%", "15-30%", ">30%"]
        .map((name, index) => ({ class: name, area_km2: index === 2 ? 3 : 0.4 }));
      const terrain = { id: "terrain", status: "completed", result: { source: { resolution_m: 1000 }, summary: {
        elevation: {}, aoi_pixels: 5, slope_classes: classes,
      } } };
      const view = render(<ResultsPanel a={null} terrainAnalysis={terrain} />);
      fireEvent.click(within(view.container).getByRole("tab", { name: "Terrain" }));
      expect(view.container.querySelector('[aria-label="Terrain summary"]')?.textContent)
        .toContain("Gently sloping (3-8%)Predominant slope · 3.00 km² (60.0% of total AOI)");
      expect(view.container.querySelector('[aria-label="Slope classes"]')?.textContent)
        .toContain("Nearly level (0-1%)");
    });

    it("summarizes legacy terrain relief and slope<5°, without inventing missing values", () => {
      const slopeClasses = [
        { class: "0-2°", area_km2: 1.2, percentage: 30 },
        { class: "2-5°", area_km2: 0.8, percentage: 20 },
        { class: "5-10°", area_km2: 2, percentage: 50 },
      ];
      const terrain = { id: "terrain", status: "completed", result: { source: { resolution_m: 1000 }, summary: {
        elevation: { min: 100.25, max: 150.75 }, aoi_pixels: 5, slope_classes: slopeClasses,
      } } };
      const view = render(<ResultsPanel a={null} terrainAnalysis={terrain} />);
      fireEvent.click(within(view.container).getByRole("tab", { name: "Terrain" }));
      const cards = view.container.querySelector('[aria-label="Terrain summary"]')!;
      expect(cards.querySelectorAll(".kpi")).toHaveLength(4);
      expect(cards.textContent).toContain("50.50 mTerrain relief");
      expect(cards.textContent).toContain("2.00 km² (40.0%)Gentle terrain");
      expect(cards.textContent).toContain("Very high potential accumulation");
      expect(cards.textContent).toContain("Longest potential runoff corridor");
      expect(cards.textContent).toContain("% of total AOI");

      view.rerender(<ResultsPanel a={null} terrainAnalysis={{ ...terrain, result: { ...terrain.result, summary: {
        aoi_pixels: 5,
        elevation: { min: 100, max: 100 },
        slope_classes: slopeClasses.map(item => ({ ...item, area_km2: item.class === "5-10°" ? 2 : 0,
          percentage: item.class === "5-10°" ? 100 : 0 })),
      } } }} />);
      expect(cards.textContent).toContain("0.00 mTerrain relief");
      expect(cards.textContent).toContain("0.00 km² (0.0%)Gentle terrain");

      view.rerender(<ResultsPanel a={null} terrainAnalysis={{ ...terrain, result: { ...terrain.result, summary: {
        aoi_pixels: 5,
        elevation: { min: 100 }, slope_classes: slopeClasses.filter(item => item.class !== "2-5°"),
      } } }} />);
      expect(cards.textContent).toContain("—Terrain relief");
      expect(cards.textContent).toContain("—Gentle terrain");

      view.rerender(<ResultsPanel a={null} terrainAnalysis={{ ...terrain, result: { ...terrain.result, summary: {
        aoi_pixels: 5,
        elevation: { min: 100, max: 90 },
        slope_classes: slopeClasses.map(item => ({ ...item, area_km2: 0, percentage: 0 })),
      } } }} />);
      expect(cards.textContent).toContain("—Terrain relief");
      expect(cards.textContent).toContain("—Gentle terrain");
    });

    it("shows marker lines and dots without chart labels, retaining the legend", () => {
      const terrain = { id: "terrain", status: "completed", result: { summary: {
        elevation: { min: 100, mean: 125, median: 120, max: 150 },
        elevation_histogram: [
          { start: 100, end: 125, center: 112.5, area_km2: 1.5 },
          { start: 125, end: 150, center: 137.5, area_km2: 0.5 },
        ],
        twi_thresholds: { method: "median_mad_fixed_v2", median: 4, thresholds: [3, 4, 5] },
        twi_histogram: [{ start: 2, end: 7, center: 4.5, area_km2: 2 }],
      } } };
      const view = render(<ResultsPanel a={null} terrainAnalysis={terrain} />);
      fireEvent.click(within(view.container).getByRole("tab", { name: "Terrain" }));

      for (const [heading, count] of [["Elevation", 4], ["Potential Water Accumulation", 3]] as const) {
        const section = within(view.container).getByRole("heading", { name: heading }).closest("section")!;
        const plot = section.querySelector(".terrain-chart-plot")!;
        expect(plot.querySelectorAll(".recharts-reference-line")).toHaveLength(count);
        expect(plot.querySelectorAll(".recharts-reference-dot")).toHaveLength(count);
        expect(plot.querySelectorAll(".recharts-reference-line .recharts-label")).toHaveLength(0);
        expect(section.querySelectorAll(".terrain-chart-annotations span")).toHaveLength(count);
      }
      expect(within(view.container).getByText(/Median \(M\) · Moderate \/ high: 4\.00 TWI/)).toBeTruthy();
    });

    it("reclassifies an older TWI result and refreshes the map", async () => {
      const oldSummary = { twi_thresholds: { method: "median_mad_fixed_v1", median: 4, thresholds: [3, 5, 6] } };
      const newSummary = { twi_thresholds: { method: "median_mad_fixed_v2", median: 4, thresholds: [3, 4, 5] } };
      const changed = vi.fn();
      const refresh = vi.fn();
      const fetchMock = vi.fn(async () => ({ ok: true, json: async () => ({ summary: oldSummary }) }));
      vi.stubGlobal("fetch", fetchMock);
      try {
        const view = render(<ResultsPanel a={null} terrainAnalysis={{ id: "legacy", status: "completed", result: { summary: oldSummary } }}
          onTerrainAnalysisChange={changed} onTerrainThresholdsChanged={refresh} />);
        const ui = within(view.container);
        fireEvent.click(ui.getByRole("tab", { name: "Terrain" }));
        expect(ui.queryByLabelText(/TWI MAD multiplier/)).toBeNull();
        fireEvent.click(ui.getByRole("button", { name: "Apply fixed-MAD classification" }));
        await waitFor(() => expect(ui.getByRole("alert").textContent).toContain("Restart the backend"));
        expect(changed).not.toHaveBeenCalled();
        expect(refresh).not.toHaveBeenCalled();
        fetchMock.mockImplementation(async () => ({ ok: true, json: async () => ({ summary: newSummary }) }));
        fireEvent.click(ui.getByRole("button", { name: "Apply fixed-MAD classification" }));
        await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
        expect(changed).toHaveBeenCalledWith(expect.objectContaining({ result: { summary: newSummary } }));
        expect(fetchMock).toHaveBeenCalledWith("/api/terrain/analyses/legacy/thresholds",
          expect.objectContaining({ method: "POST", body: "{}" }));
      } finally {
        vi.unstubAllGlobals();
      }
    });

    it("uses classified map colours and percentages, including threshold-crossing and uniform bins", async () => {
      const legend = { type: "classes" as const, items: [
        { label: "Low", color: "#112233" }, { label: "Moderate", color: "#445566" },
        { label: "High", color: "#778899" }, { label: "Very high", color: "#abcdef" },
      ] };
      const classes = legend.items.map((item, index) => ({ class: item.label, area_km2: index + 1, percentage: (index + 1) * 10 }));
      const terrain = { id: "terrain", status: "completed", result: { source: { resolution_m: 1000 }, summary: {
        aoi_pixels: 12, twi: { area_km2: 10 },
        twi_thresholds: { method: "median_mad_fixed_v2", median: 2, thresholds: [1, 2, 3] },
        twi_classes: classes,
        twi_histogram: [
          { start: 0, end: 0.5, center: 0.25, area_km2: 1 },
          { start: 0.5, end: 1.5, center: 1, area_km2: 2 },
          { start: 1.5, end: 2.5, center: 2, area_km2: 2 },
          { start: 2.5, end: 3.5, center: 3, area_km2: 3 },
        ],
      } } };
      const view = render(<ResultsPanel a={null} terrainAnalysis={terrain} wetnessLegend={legend} />);
      fireEvent.click(within(view.container).getByRole("tab", { name: "Terrain" }));
      const section = within(view.container).getByRole("heading", { name: "Potential Water Accumulation" }).closest("section")!;
      const bars = () => [...section.querySelectorAll(".recharts-bar-rectangle path")];
      expect(bars()[0].getAttribute("fill")).toBe("#112233");
      expect(bars()[0].getAttribute("stroke")).toBe("#aebbc2");
      const gradient = section.querySelectorAll("linearGradient")[0];
      expect(bars()[1].getAttribute("fill")).toBe(`url(#${gradient.id})`);
      expect([...gradient.querySelectorAll("stop")].map(stop => [stop.getAttribute("offset"), stop.getAttribute("stop-color")]))
        .toEqual([["0%", "#112233"], ["50%", "#112233"], ["50%", "#445566"], ["100%", "#445566"]]);
      const medianGradient = section.querySelectorAll("linearGradient")[1];
      expect(bars()[2].getAttribute("fill")).toBe(`url(#${medianGradient.id})`);
      expect([...medianGradient.querySelectorAll("stop")].map(stop => stop.getAttribute("stop-color")))
        .toEqual(["#445566", "#445566", "#778899", "#778899"]);
      const key = section.querySelector('[aria-label="Wetness classes"]')!;
      const axisNote = section.querySelector(".terrain-chart-axis-note")!;
      expect(key.compareDocumentPosition(axisNote) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(axisNote.textContent).toContain("TWI value · bar height is area within the AOI (km²) · percentages of total AOI");
      expect(axisNote.textContent).toContain("M − 1.4826 × MAD, M, and M + 1.4826 × MAD");
      expect(section.querySelectorAll(".terrain-chart-axis-note")).toHaveLength(1);
      expect(key.textContent).toBe("Low · 8.33%Moderate · 16.67%High · 25.00%Very high · 33.33%No data · 16.67%");
      expect([...key.querySelectorAll<HTMLElement>("span:not(:last-child) i")].map(item => item.style.backgroundColor))
        .toEqual(["rgb(17, 34, 51)", "rgb(68, 85, 102)", "rgb(119, 136, 153)", "rgb(171, 205, 239)"]);
      expect(key.querySelector(".terrain-no-data")).toBeTruthy();
      expect(section.querySelector(".terrain-class-list")).toBeNull();
      fireEvent.mouseEnter(bars()[1]);
      await waitFor(() => expect([...document.body.querySelectorAll(".floating-chart-tooltip .terrain-chart-tooltip")].at(-1)?.textContent)
        .toBe("0.50–1.50 TWI2.00 km² of valid AOI"));
      fireEvent.mouseEnter(bars()[0]);
      await waitFor(() => expect([...document.body.querySelectorAll(".floating-chart-tooltip .terrain-chart-tooltip")].at(-1)?.textContent)
        .toBe("0.00–0.50 TWI1.00 km² of valid AOI"));

      view.rerender(<ResultsPanel a={null} wetnessLegend={legend} terrainAnalysis={{ ...terrain, result: { ...terrain.result, summary: {
        ...terrain.result.summary, twi_thresholds: { method: "median_mad_fixed_v2", median: 2, uniform: true, thresholds: [2, 2, 2] },
        twi_histogram: [{ start: 2, end: 2.05, center: 2.025, area_km2: 1 },
          { start: 2.05, end: 2.1, center: 2.075, area_km2: 0 }],
      } } }} />);
      expect(bars()[0].getAttribute("fill")).toBe("#778899");
      view.rerender(<ResultsPanel a={null} terrainAnalysis={terrain} />);
      expect(bars()[0].getAttribute("fill")).toBe("#b8b8b8");
      expect(section.textContent).toContain("map colour or classification threshold is unavailable");
    });

    it("charts complete map corridor lengths and colors length bins by catchment area", async () => {
      const terrain = { id: "terrain", status: "completed", result: { summary: {} } };
      const features = [0.1, 1, 10, 100].map((length, index) => ({
        type: "Feature" as const,
        geometry: { type: "LineString" as const, coordinates: [[75, 27], [75.01, 27.01]] as [number, number][] },
        properties: { id: `${index}`, downstream_index: index, contributing_area_km2: 10 ** index,
          length_km: length * 10, aoi_length_km: length },
      }));
      const edges = Array.from({ length: 5 }, (_, index) => Math.exp(Math.log(0.1) +
        (Math.log(100) - Math.log(0.1)) * index / 4));
      const distribution = {
        binning: "log_length_v1", length_basis: "aoi_length_km", corridor_count: 4,
        min_length_km: 0.1, max_length_km: 100, min_catchment_area_km2: 1, max_catchment_area_km2: 1000,
        bins: edges.slice(0, -1).map((start_km, index) => ({
          index, start_km, end_km: edges[index + 1], center_km: Math.sqrt(start_km * edges[index + 1]),
          corridor_count: 1, median_catchment_area_km2: 10 ** index,
        })),
      };
      const runoff = { type: "FeatureCollection" as const, features, threshold_km2: 0.5, qualified_cells: 30,
        corridor_length_distribution: distribution };
      const view = render(<ResultsPanel a={null} terrainAnalysis={terrain} runoff={runoff} runoffStatus="ready" />);
      fireEvent.click(within(view.container).getByRole("tab", { name: "Terrain" }));
      const section = within(view.container).getByRole("heading", { name: "Potential Runoff Corridors" }).closest("section")!;
      expect(section.textContent).toContain("4 corridor(s) shown at the 90th-percentile cell threshold of 0.50 km².");
      expect(section.textContent).toContain("Map-visible corridor length (km, log scale)");
      expect(section.textContent).toContain("Corridors (log₁₀(count + 1))");
      expect(section.textContent).toContain("Bar color: median catchment area per length bin (log scale)");
      const yLabel = [...section.querySelectorAll("text.recharts-label")]
        .find(label => label.textContent === "Corridors (log₁₀(count + 1))");
      expect(yLabel?.getAttribute("text-anchor")).toBe("middle");
      const xTicks = [...section.querySelectorAll(".recharts-xAxis-tick-labels .recharts-cartesian-axis-tick-value")]
        .map(tick => tick.textContent);
      expect(xTicks[0]).toBe("0.10");
      expect(xTicks[xTicks.length - 1]).toBe("100.00");
      const bars = [...section.querySelectorAll(".recharts-bar-rectangle path")];
      expect(bars).toHaveLength(4);
      const areaRange = runoffAreaRange(runoff);
      expect(bars.map(bar => bar.getAttribute("fill"))).toEqual(features.map(feature =>
        runoffAreaColor(feature.properties.contributing_area_km2, areaRange)));
      expect(bars[0].getAttribute("stroke")).toBe("#aebbc2");
      fireEvent.mouseEnter(bars[0]);
      await waitFor(() => expect([...document.body.querySelectorAll(".floating-chart-tooltip .terrain-chart-tooltip")].at(-1)?.textContent)
        .toContain("Median catchment area: 1.00 km²"));

      const uniform = features.map(feature => ({ ...feature,
        properties: { ...feature.properties, aoi_length_km: 5 } }));
      view.rerender(<ResultsPanel a={null} terrainAnalysis={terrain} runoff={{ ...runoff, features: uniform,
        corridor_length_distribution: { ...distribution, min_length_km: 5, max_length_km: 5,
          bins: [{ index: 0, start_km: 5, end_km: 5, center_km: 5, corridor_count: 4, median_catchment_area_km2: 55 }] },
      }} runoffStatus="ready" />);
      expect(section.querySelectorAll(".recharts-bar-rectangle path")).toHaveLength(1);
      expect(section.querySelector(".recharts-bar-rectangle path")?.getAttribute("fill"))
        .toBe(runoffAreaColor(55, areaRange));
      view.rerender(<ResultsPanel a={null} terrainAnalysis={terrain} runoff={{ ...runoff, features: [],
        corridor_length_distribution: { ...distribution, corridor_count: 0, min_length_km: null, max_length_km: null,
          min_catchment_area_km2: null, max_catchment_area_km2: null, bins: [] },
      }} runoffStatus="ready" />);
      expect(section.textContent).toContain("No corridors intersect the AOI.");
    });

    it("shows very high accumulation and the longest corridor summary when available", () => {
      const terrain = { id: "terrain", status: "completed", result: { source: { resolution_m: 1000 }, summary: {
        aoi_pixels: 10, twi_classes: [{ class: "Very high", area_km2: 2.1234, percentage: 80 }],
      } } };
      const runoff = { type: "FeatureCollection" as const, features: [], threshold_km2: 1, qualified_cells: 0,
        longest_corridor: { aoi_length_km: 3.256, upstream_aoi_area_km2: 4.234 } };
      const view = render(<ResultsPanel a={null} terrainAnalysis={terrain} runoff={runoff} runoffStatus="ready" />);
      fireEvent.click(within(view.container).getByRole("tab", { name: "Terrain" }));
      const cards = view.container.querySelector('[aria-label="Terrain summary"]')!;
      expect(cards.textContent).toContain("2.12 km² (21.2%)Very high potential accumulation");
      expect(cards.textContent).toContain("3.26 kmLongest potential runoff corridor");
      expect(cards.textContent).toContain("upstream inside AOI: 4.23 km² (42.3% of total AOI)");
      expect(within(view.container).getByRole("heading", { name: "Potential Runoff Corridors" })).toBeTruthy();
      expect(view.container.querySelector('[aria-label="Source-to-outlet path statistics"]')).toBeNull();
      const section = within(view.container).getByRole("heading", { name: "Potential Water Accumulation" }).closest("section")!;
      expect(section.querySelector(".kpis")).toBeNull();

      view.rerender(<ResultsPanel a={null} terrainAnalysis={terrain} runoffStatus="loading" />);
      expect(cards.textContent).toContain("awaiting runoff calculation");
      expect(cards.textContent).not.toContain("3.26 kmLongest");
      view.rerender(<ResultsPanel a={null} terrainAnalysis={terrain} runoff={{ ...runoff, longest_corridor: null }} runoffStatus="ready" />);
      expect(cards.textContent).toContain("no corridor intersects the AOI");
      view.rerender(<ResultsPanel a={null} terrainAnalysis={{ ...terrain, result: { ...terrain.result, summary: {
        ...terrain.result.summary, twi_classes: [{ class: "Very high", area_km2: 0, percentage: 0 }],
      } } }} runoff={runoff} runoffStatus="error" />);
      expect(cards.textContent).toContain("0.00 km² (0.0%)Very high potential accumulation");
    });


    it("uses each product's valid area and handles missing or inconsistent AOI metadata", () => {
      const summary = {
        aoi_pixels: 10, elevation: { count: 5, area_km2: 5 },
        slope: { area_km2: 8 }, twi: { area_km2: 7 },
        slope_classes: [{ class: "0-2°", area_km2: 2 }, { class: "2-5°", area_km2: 6 }],
        twi_classes: [{ class: "Low", area_km2: 3 }, { class: "High", area_km2: 4 }],
      };
      const terrain = { id: "terrain", status: "completed", result: { source: { resolution_m: 1000 }, summary } };
      const view = render(<ResultsPanel a={null} terrainAnalysis={terrain} />);
      fireEvent.click(within(view.container).getByRole("tab", { name: "Terrain" }));
      const slopeKey = () => view.container.querySelector('[aria-label="Slope classes"]')?.textContent;
      const twiKey = () => view.container.querySelector('[aria-label="Wetness classes"]')?.textContent;
      expect(slopeKey()).toBe("0-2° · 20.00%2-5° · 60.00%No data · 20.00%");
      expect(twiKey()).toBe("Low · 30.00%High · 40.00%No data · 30.00%");

      view.rerender(<ResultsPanel a={null} terrainAnalysis={{ ...terrain, result: { summary } }} />);
      expect(slopeKey()).toBe("0-2° · 20.00%2-5° · 60.00%No data · 20.00%");
      view.rerender(<ResultsPanel a={null} terrainAnalysis={{ ...terrain, result: { summary: {
        ...summary, elevation: { count: 0, area_km2: 0 },
      } } }} />);
      expect(slopeKey()).toBe("0-2° · —2-5° · —No data · —");
      expect(twiKey()).toBe("Low · —High · —No data · —");

      view.rerender(<ResultsPanel a={null} terrainAnalysis={{ ...terrain, result: { ...terrain.result, summary: {
        ...summary, slope: { area_km2: 11 }, twi: { area_km2: 0 },
      } } }} />);
      expect(slopeKey()).toContain("No data · —");
      expect(twiKey()).toContain("No data · 100.00%");
    });

    it("scales small slope areas and shows the hovered class and its actual area", async () => {
      const terrain = { id: "terrain", status: "completed", result: { source: { resolution_m: 15 }, summary: {
        aoi_pixels: 4, slope: { area_km2: 0.000675 },
        slope_classes: [
          { class: "0-2°", area_km2: 0.000225, percentage: 33.3 },
          { class: "2-5°", area_km2: 0.00045, percentage: 66.7 },
        ],
      } } };
      const view = render(<ResultsPanel a={null} terrainAnalysis={terrain} />);
      fireEvent.click(within(view.container).getByRole("tab", { name: "Terrain" }));
      const section = within(view.container).getByRole("heading", { name: "Slope" }).closest("section")!;
      const ticks = [...section.querySelectorAll(".recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value")]
        .map(tick => tick.textContent);
      expect(ticks).toEqual(["0", "0.0001", "0.0002", "0.0003", "0.0004", "0.0005"]);
      const bars = section.querySelectorAll(".recharts-bar-rectangle path");
      expect(section.querySelector('[aria-label="Slope classes"]')?.textContent)
        .toBe("0-2° · 25.00%2-5° · 50.00%No data · 25.00%");
      fireEvent.mouseEnter(bars[1]);
      await waitFor(() => {
        expect([...document.body.querySelectorAll(".floating-chart-tooltip .terrain-chart-tooltip")].at(-1)?.textContent).toBe("2-5°0.0005 km² (50.00%)");
      });
      fireEvent.mouseEnter(bars[0]);
      await waitFor(() => {
        expect([...document.body.querySelectorAll(".floating-chart-tooltip .terrain-chart-tooltip")].at(-1)?.textContent).toBe("0-2°0.0002 km² (25.00%)");
      });
    });

    it("colors slope classes using the active map gradient and AOI maximum", () => {
      const terrain = { id: "terrain", status: "completed", result: { summary: {
        slope: { max: 40 },
        slope_classes: ["0-2°", "2-5°", "5-10°", "10-20°", ">20°"]
          .map(label => ({ class: label, area_km2: 1, percentage: 20 })),
      } } };
      const legend = { type: "ramp" as const, min: 2, max: 20,
        stops: [[0, "#000000"], [1, "#ffffff"]] as [number, string][] };
      const view = render(<ResultsPanel a={null} terrainAnalysis={terrain} slopeLegend={legend} />);
      fireEvent.click(within(view.container).getByRole("tab", { name: "Terrain" }));
      const section = within(view.container).getByRole("heading", { name: "Slope" }).closest("section")!;
      const barColors = () => [...section.querySelectorAll(".recharts-bar-rectangle path")]
        .map(bar => bar.getAttribute("fill"));
      expect(barColors()).toEqual(["#000000", "#151515", "#4d4d4d", "#b8b8b8", "#ffffff"]);
      expect(section.textContent).toContain("class midpoint");

      view.rerender(<ResultsPanel a={null} terrainAnalysis={terrain} slopeLegend={{
        ...legend, min: 0, max: 40,
      }} />);
      expect(barColors()).toEqual(["#060606", "#161616", "#2f2f2f", "#5f5f5f", "#bfbfbf"]);
      view.rerender(<ResultsPanel a={null} terrainAnalysis={terrain} slopeLegend={{
        type: "ramp", min: 0, max: 20,
        stops: [[0, "#ffffcc"], [0.5, "#fd8d3c"], [1, "#bd0026"]],
      }} />);
      expect(barColors()[0]).toBe("#fef3bd");
      expect(barColors()[4]).toBe("#bd0026");
      view.rerender(<ResultsPanel a={null} terrainAnalysis={terrain} />);
      expect(barColors()).toEqual(Array(5).fill("#b8b8b8"));
      expect(section.textContent).toContain("map color is unavailable");
    });

    it("places slope statistics within their classes, including the open-ended class", () => {
      const terrain = { id: "terrain", status: "completed", result: { summary: {
        slope: { min: 1, median: 3.5, mean: 30, max: 40 },
        slope_classes: ["0-2°", "2-5°", "5-10°", "10-20°", ">20°"]
          .map(label => ({ class: label, area_km2: 1, percentage: 20 })),
      } } };
      const view = render(<ResultsPanel a={null} terrainAnalysis={terrain} />);
      fireEvent.click(within(view.container).getByRole("tab", { name: "Terrain" }));
      const section = within(view.container).getByRole("heading", { name: "Slope" }).closest("section")!;
      expect(section.querySelector(".terrain-chart-annotations")?.textContent)
        .toContain("Min: 1.00 °Mean: 30.00 °Median: 3.50 °Max: 40.00 °");
      const lines = [...section.querySelectorAll(".recharts-reference-line line")];
      expect(lines).toHaveLength(4);
      expect(section.querySelectorAll(".recharts-reference-dot")).toHaveLength(4);
      expect(section.querySelectorAll(".recharts-reference-line .recharts-label")).toHaveLength(0);
      const axis = section.querySelector(".recharts-xAxis .recharts-cartesian-axis-line")!;
      const left = Number(axis.getAttribute("x1"));
      const width = Number(axis.getAttribute("x2")) - left;
      const fractions = lines.map(line => (Number(line.getAttribute("x1")) - left) / width);
      [0.1, 0.9, 0.3, 1].forEach((value, index) => expect(fractions[index]).toBeCloseTo(value));

      view.rerender(<ResultsPanel a={null} terrainAnalysis={{ ...terrain, result: { summary: {
        ...terrain.result.summary, slope: { mean: 10, max: 15 },
      } } }} />);
      const shortRangeLines = [...section.querySelectorAll(".recharts-reference-line line")];
      expect(shortRangeLines).toHaveLength(2);
      expect((Number(shortRangeLines[0].getAttribute("x1")) - left) / width).toBeCloseTo(0.6);
      expect((Number(shortRangeLines[1].getAttribute("x1")) - left) / width).toBeCloseTo(0.7);

      view.rerender(<ResultsPanel a={null} terrainAnalysis={{ ...terrain, result: { summary: {
        ...terrain.result.summary, slope: { min: 0, max: 0 },
      } } }} />);
      expect(section.querySelectorAll(".recharts-reference-line")).toHaveLength(2);
      expect(section.querySelector(".terrain-chart-annotations")?.textContent).toContain("Min: 0.00 °");
      view.rerender(<ResultsPanel a={null} terrainAnalysis={{ ...terrain, result: { summary: {
        ...terrain.result.summary, slope: { min: 0.0000466, max: 40 },
      } } }} />);
      expect(section.querySelector(".terrain-chart-annotations")?.textContent).toContain("Min: 0.00005 °");
    });
  });
});
