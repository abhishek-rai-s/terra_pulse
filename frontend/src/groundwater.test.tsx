import { cloneElement, type ReactElement } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import * as L from "leaflet";
import { afterEach, describe, expect, it, vi } from "vitest";
import MapView from "./components/MapView";
import { initial } from "./lib/drawing";

vi.mock("recharts", async importOriginal => {
  const recharts = await importOriginal<typeof import("recharts")>();
  return {
    ...recharts,
    ResponsiveContainer: ({ children }: { children: ReactElement<{ width: number; height: number }> }) =>
      cloneElement(children, { width: 360, height: 240 }),
  };
});

vi.mock("./api", () => ({ post: vi.fn() }));
import { post } from "./api";
import GroundwaterPanel, { dataExtent, groundwaterAxis, type GroundwaterMapData } from "./components/GroundwaterPanel";
import { fitGroundwaterStations } from "./App";

const geometry = { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] };
const station = { station_id: "one", station_code: "S1", station_name: "Station One", agency: "Agency",
  latitude: 27, longitude: 75, groundwater_mbgl: 2.345, groundwater_elevation_m: 97.655,
  dem_elevation_m: 100, dem_vertical_datum: "EGM96", conversion_status: "valid", valid_observation_count: 1, confidence: "High", distance_km: 1.234 };
const result = {
  monthly: ["2023-01", "2023-02"].map(month => ({ month, groundwater_mbgl_idw: 2.345,
    groundwater_elevation_idw: 97.655, stations_used: 1, selection_radius_km: 10, confidence: "Low" })),
  stations: ["2023-01", "2023-02"].flatMap(month => [{ ...station, month }, { ...station, station_id: "two",
    station_code: "S2", station_name: "Station Two", longitude: 75.01, distance_km: 3.2, month }]),
  change: null as { baseline_year: number; current_year: number; baseline_m: number; current_m: number; change_m: number; matched_seasons: number } | null,
  aoi_reference: { latitude: 27, longitude: 75 }, source: { name: "WRIS", url: "https://indiawris.gov.in", method: "" },
};

afterEach(() => {
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

describe("groundwater charts and station layer", () => {
  it("uses the completed run refresh instead of a stale cache query, without a refresh button", async () => {
    let resolveCache!: (value: typeof result) => void;
    vi.mocked(post).mockImplementation(() => new Promise(resolve => { resolveCache = resolve; }));
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2023} endYear={2023} refresh={{ status: "loading" }} />);
    expect(screen.getByText(/Refreshing India-WRIS/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Refresh India/ })).toBeNull();
    const refreshed = { ...result, stations: result.stations.map(row => ({ ...row, station_name: "Refreshed station" })) };
    view.rerender(<GroundwaterPanel geometry={geometry} startYear={2023} endYear={2023} refresh={{ status: "success",
      response: { result: refreshed, observations_updated: 4, districts: 1, failed_requests: 0, elevation_sampling: { sampled: 1, missing: 0 } } }} />);
    expect(screen.getAllByText("Refreshed station").length).toBeGreaterThan(0);
    await act(async () => { resolveCache(result); });
    expect(screen.queryByText("Station One")).toBeNull();
    expect(vi.mocked(post).mock.calls.filter(([path]) => path === "/api/groundwater/refresh")).toHaveLength(0);
    view.unmount();
  });

  it("reports a refresh failure while retaining cached groundwater", async () => {
    vi.mocked(post).mockResolvedValue(result);
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2023} endYear={2023} refresh={{ status: "error", error: "WRIS unavailable" }} />);
    expect(await screen.findByText("Station One")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("WRIS unavailable");
    view.unmount();
  });

  it("explains zero refresh counts without treating them as an error", () => {
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2023} endYear={2023} refresh={{ status: "success",
      response: { result, observations_updated: 0, districts: 2, failed_requests: 0, elevation_sampling: { sampled: 0, missing: 0 } } }} />);
    expect(screen.getByText(/existing coverage may have been reused/).textContent).toContain("0 WRIS request group(s) failed");
    expect(screen.queryByRole("alert")).toBeNull();
    view.unmount();
  });

  it("pads the axis for positive, negative and empty data", () => {
    expect(dataExtent([10, 20])).toEqual([9, 21]);
    expect(dataExtent([-20, -10])).toEqual([-21, 0.1]);
    expect(dataExtent([0])).toEqual([0, 0.1]);
    expect(dataExtent([])).toEqual([0, 1]);
  });

  it("compresses only the unused AMSL range while preserving values and zero", () => {
    const axis = groundwaterAxis([95, 100, 105]);
    expect(axis.broken).toBe(true);
    expect(axis.encode(0)).toBe(0);
    for (const value of [0, 95, 100, 105]) expect(axis.decode(axis.encode(value))).toBeCloseTo(value);
    expect(axis.encode(95)).toBeGreaterThan(0.2);
    expect(groundwaterAxis([0, 100]).broken).toBe(false);
    expect(groundwaterAxis([-1, 105]).broken).toBe(false);
    expect(groundwaterAxis([]).broken).toBe(false);
  });

  it("averages yearly seasonal means and compares the latest complete year with the earliest year", () => {
    const observations: [string, number][] = [
      ["2022-01", 100], ["2021-12", 80], ["2020-03", 30], ["2021-01", 20],
      ["2021-03", 40], ["2021-06", 60], ["2020-01", 10], ["2021-02", 20],
    ];
    const data = { ...result, stations: [], change: { baseline_year: 2020, current_year: 2021, baseline_m: 180, change_m: -30,
      current_m: 150, matched_seasons: 2 }, monthly: observations.map(([month, value]) => ({
      ...result.monthly[0], month, groundwater_mbgl_idw: value, groundwater_elevation_idw: 200 - value,
    })) };
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2020} endYear={2022} refresh={{ status: "success",
      response: { result: data, observations_updated: 0, districts: 0, failed_requests: 0, elevation_sampling: { sampled: 0, missing: 0 } } }} />);
    const cards = view.container.querySelectorAll(".groundwater-kpis .kpi");
    expect(cards[0].textContent).toContain("143.33 m AMSL");
    expect(cards[0].textContent).toContain("(2020–2022)");
    expect(cards[1].textContent).toContain("-30.00 m · -16.67%");
    expect(cards[2].textContent).toContain("m AMSL");
    expect(cards[3].textContent).toContain("m AMSL");
    expect(screen.getByText(/Elevation model: GEM-15 DTM/).textContent).toContain("Vertical datum: EGM96");
    expect(cards[1].textContent).toContain("2021 vs base year 2020 (180.00 m AMSL)");
    expect(cards[1].textContent).not.toContain("paired");
    expect(screen.getByText(/stations may differ between years/)).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Groundwater unit" })).toBeNull();
    view.unmount();
  });

  it("reports a rising level with a positive sign", () => {
    const data = { ...result, stations: [], change: { baseline_year: 2020, current_year: 2021, baseline_m: 90, change_m: 5,
      current_m: 95, matched_seasons: 1 }, monthly: ["2020-01", "2021-01", "2021-03", "2021-06", "2021-10"]
      .map(month => ({ ...result.monthly[0], month, groundwater_mbgl_idw: month.startsWith("2020") ? 10 : 5,
        groundwater_elevation_idw: month.startsWith("2020") ? 90 : 95 })) };
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2020} endYear={2021} refresh={{ status: "success",
      response: { result: data, observations_updated: 0, districts: 0, failed_requests: 0, elevation_sampling: { sampled: 0, missing: 0 } } }} />);
    const card = view.container.querySelectorAll(".groundwater-kpis .kpi")[1];
    expect(card.textContent).toContain("+5.00 m · +5.56%");
    expect(card.textContent).toContain("2021 vs base year 2020 (90.00 m AMSL)");
    view.unmount();
  });

  it("shows a zero change without a percentage when the baseline is zero", () => {
    const data = { ...result, stations: [], change: { baseline_year: 2020, current_year: 2021, baseline_m: 0, change_m: 0,
      current_m: 0, matched_seasons: 1 }, monthly: ["2020-01", "2021-01", "2021-03", "2021-06", "2021-10"]
      .map(month => ({ ...result.monthly[0], month, groundwater_mbgl_idw: 0 })) };
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2020} endYear={2021} refresh={{ status: "success",
      response: { result: data, observations_updated: 0, districts: 0, failed_requests: 0, elevation_sampling: { sampled: 0, missing: 0 } } }} />);
    const card = view.container.querySelectorAll(".groundwater-kpis .kpi")[1];
    expect(card.textContent).toContain("0.00 m");
    expect(card.textContent).toContain("2021 vs base year 2020 (0.00 m AMSL)");
    expect(card.textContent).toContain("percentage unavailable");
    expect(card.textContent).not.toContain("%");
    view.unmount();
  });

  it("requires a later complete year for change and excludes missing unit values", () => {
    const data = { ...result, stations: [], monthly: ["2020-01", "2020-03", "2020-06", "2020-10", "2021-01"]
      .map(month => ({ ...result.monthly[0], month, groundwater_mbgl_idw: 0, groundwater_elevation_idw: null })) };
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2020} endYear={2021} refresh={{ status: "success",
      response: { result: data, observations_updated: 0, districts: 0, failed_requests: 0, elevation_sampling: { sampled: 0, missing: 0 } } }} />);
    const cards = view.container.querySelectorAll(".groundwater-kpis .kpi");
    expect(cards[0].textContent).toContain("Insufficient Data");
    expect(cards[1].textContent).toContain("Insufficient Data");
    view.unmount();
  });

  it("plots single-month seasonal estimates, including zero, and leaves empty seasons absent", async () => {
    vi.mocked(post).mockResolvedValue({ ...result, stations: [], monthly: [
      { ...result.monthly[0], month: "2019-01", groundwater_elevation_idw: 3 },
      { ...result.monthly[0], month: "2019-03", groundwater_elevation_idw: 6 },
      { ...result.monthly[0], month: "2020-01", groundwater_elevation_idw: 0 },
      { ...result.monthly[0], month: "2021-01", groundwater_elevation_idw: null },
    ] });
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2019} endYear={2021} />);
    await screen.findByText("WN · 1.50 m AMSL");
    const chart = screen.getByRole("heading", { name: "Seasonal Groundwater Elevation" }).closest<HTMLElement>(".chartbox")!;
    await waitFor(() => expect(chart.querySelectorAll(".recharts-bar-rectangle")).toHaveLength(3));
    expect(chart.querySelector(".recharts-line-curve")).toBeNull();
    expect(screen.getByText("SM · 6.00 m AMSL")).toBeTruthy();
    expect(chart.textContent).toContain("a season with one estimate uses that value");
    view.unmount();
  });

  it("shows negative elevations on both rendered axes", async () => {
    vi.mocked(post).mockResolvedValue({ ...result, stations: [], monthly: [
      { ...result.monthly[0], groundwater_elevation_idw: -2 },
      { ...result.monthly[1], groundwater_elevation_idw: 0 },
    ] });
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2023} endYear={2023} />);
    await screen.findAllByText("WN · -1.00 m AMSL");
    for (const title of ["Seasonal Groundwater Elevation", "Monthly Groundwater Elevation — Monitoring Stations"]) {
      const chart = screen.getByRole("heading", { name: title }).closest(".chartbox")!;
      await waitFor(() => expect(chart.querySelectorAll(".recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value").length).toBeGreaterThan(0));
      const ticks = [...chart.querySelectorAll(".recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value")];
      expect(ticks.some(tick => Number(tick.textContent) < 0)).toBe(true);
    }
    view.unmount();
  });

  it("uses identical seasonal and monthly ticks for elevation", async () => {
    vi.mocked(post).mockResolvedValue({ ...result, stations: result.stations.map(row => ({
      ...row, groundwater_mbgl: 30, groundwater_elevation_m: 140,
    })) });
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2023} endYear={2023} />);
    await screen.findByText("1.23 km");
    const ticks = (title: string) => [...screen.getByRole("heading", { name: title }).closest(".chartbox")!
      .querySelectorAll(".recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value")].map(el => el.textContent);
    const check = () => {
      const seasonal = ticks("Seasonal Groundwater Elevation");
      const monthly = ticks("Monthly Groundwater Elevation — Monitoring Stations");
      expect(seasonal.length).toBeGreaterThanOrEqual(5);
      expect(seasonal).toEqual(monthly);
      expect(monthly).toContain("0.00");
    };
    check();
    for (const title of ["Seasonal Groundwater Elevation", "Monthly Groundwater Elevation — Monitoring Stations"]) {
      const chart = screen.getByRole("heading", { name: title }).closest(".chartbox")!;
      expect(chart.querySelector('[aria-label="Axis break"]')).toBeTruthy();
      expect(chart.textContent).toContain("axis break compresses");
    }
    view.unmount();
  });

  it("toggles the AOI and station lines without rescaling and removes the table maximize control", async () => {
    vi.mocked(post).mockResolvedValue(result);
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2023} endYear={2023} />);
    await screen.findByText("1.23 km");
    const chart = screen.getByRole("heading", { name: "Monthly Groundwater Elevation — Monitoring Stations" }).closest<HTMLElement>(".chartbox")!;
    const averageLine = chart.querySelector(".recharts-line-curve")!;
    const aoi = within(chart).getByRole("button", { name: "AOI IDW average" });
    const swatch = aoi.querySelector("i")!;
    const lineColor = document.createElement("i");
    lineColor.style.background = averageLine.getAttribute("stroke")!;
    expect(swatch.style.background).toBe(lineColor.style.background);
    expect(swatch.style.opacity).toBe(averageLine.getAttribute("stroke-opacity"));
    expect(swatch.style.height).toBe(`${averageLine.getAttribute("stroke-width")}px`);
    const ticks = () => [...chart.querySelectorAll(".recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value")].map(el => el.textContent);
    await waitFor(() => expect(ticks().length).toBeGreaterThan(0));
    const before = ticks();
    const stationButton = within(chart).getByRole("button", { name: "S1 (Agency)" });
    expect(stationButton.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(stationButton);
    expect(stationButton.getAttribute("aria-pressed")).toBe("false");
    expect(ticks()).toEqual(before);
    fireEvent.click(stationButton);
    expect(stationButton.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(aoi);
    expect(aoi.getAttribute("aria-pressed")).toBe("false");
    expect(screen.queryByRole("button", { name: "Maximize Groundwater Stations" })).toBeNull();
    view.unmount();
  });

  it("fits all station markers with padding and limits zoom for a single station", () => {
    const map = { invalidateSize: vi.fn(), fitBounds: vi.fn() };
    const points = [
      { station_id: "one", station_code: "S1", color: "red", station_name: "One", agency: "A", latitude: 27, longitude: 75, distance_km: 1, first_year: 2020, last_year: 2021, monthly_records: 2 },
      { station_id: "two", station_code: "S2", color: "blue", station_name: "Two", agency: "A", latitude: 28, longitude: 76, distance_km: 2, first_year: 2020, last_year: 2021, monthly_records: 2 },
    ];
    fitGroundwaterStations(map, points);
    const [bounds, options] = map.fitBounds.mock.calls[0];
    expect(bounds.contains([27, 75]) && bounds.contains([28, 76])).toBe(true);
    expect(options).toEqual({ padding: [40, 40], maxZoom: 14 });
    fitGroundwaterStations(map, [points[0]]);
    expect(map.fitBounds).toHaveBeenLastCalledWith(expect.any(L.LatLngBounds), { padding: [40, 40], maxZoom: 14 });
  });

  it("formats chart axes and makes every station available on the map", async () => {
    vi.mocked(post).mockResolvedValue({ ...result, stations: [...result.stations].reverse() });
    const onMapDataChange = vi.fn<(value: GroundwaterMapData | null) => void>();
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2023} endYear={2023} onMapDataChange={onMapDataChange} />);
    await screen.findByText("1.23 km");
    const layer = onMapDataChange.mock.calls.at(-1)?.[0];
    expect(layer?.stations.map(item => item.station_name)).toEqual(["Station One", "Station Two"]);
    for (const item of layer!.stations) {
      const legend = screen.getByRole("button", { name: `${item.station_code} (${item.agency})` });
      const expected = document.createElement("i");
      expected.style.background = item.color;
      expect(legend.querySelector("i")?.style.background).toBe(expected.style.background);
      const row = within(screen.getByRole("table", { name: "Groundwater station annual coverage" })).getByText(item.station_name).closest("tr")!;
      expect(row.querySelector(".groundwater-station-name i")?.getAttribute("style")).toBe(expected.getAttribute("style"));
    }
    const table = screen.getByRole("table", { name: "Groundwater station annual coverage" });
    expect(table.textContent).toContain("Station ID");
    expect(within(table).getByText("S1")).toBeTruthy();
    expect(layer).toEqual({ stations: expect.any(Array) });
    expect(screen.getByText("1.23 km")).toBeTruthy();

    for (const title of ["Seasonal Groundwater Elevation", "Monthly Groundwater Elevation — Monitoring Stations"]) {
      const chart = screen.getByRole("heading", { name: title }).closest(".chartbox")!;
      const ticks = [...chart.querySelectorAll(".recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value")];
      expect(ticks.length).toBeGreaterThan(0);
      expect(ticks.every(tick => /^-?\d+\.\d{2}$/.test(tick.textContent ?? ""))).toBe(true);
      expect(chart.textContent).toContain("Groundwater elevation (m AMSL)");
      expect(chart.querySelector(".groundwater-chart-legend")).toBeTruthy();
      expect(chart.querySelector(".chart-expandable-plot")).toBeTruthy();
    }
    expect(screen.queryByRole("group", { name: "Groundwater unit" })).toBeNull();
    view.unmount();
  });

  it("lists stations from nearest to farthest", async () => {
    vi.mocked(post).mockResolvedValue({ ...result, stations: result.stations.map(row => row.station_id === "one" ? { ...row, distance_km: 8.5 } : row) });
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2023} endYear={2023} />);
    const table = await screen.findByRole("table", { name: "Groundwater station annual coverage" });
    await waitFor(() => expect(within(table).getAllByRole("row")).toHaveLength(3));
    const names = within(table).getAllByRole("row").slice(1).map(row => row.querySelector(".groundwater-station-name")?.textContent);
    expect(names).toEqual(["Station Two", "Station One"]);
    const legend = screen.getByRole("heading", { name: "Monthly Groundwater Elevation — Monitoring Stations" }).closest(".chartbox")!.querySelector(".groundwater-chart-legend")!;
    expect([...legend.querySelectorAll("button")].map(button => button.textContent)).toEqual(["AOI IDW average", "Station Two", "Station One"]);
    view.unmount();
  });

  it("provides the full agency name when the table cell is truncated", async () => {
    const agency = "A very long groundwater monitoring agency";
    vi.mocked(post).mockResolvedValue({ ...result, stations: result.stations.map(row => ({ ...row, agency })) });
    const view = render(<GroundwaterPanel geometry={geometry} startYear={2023} endYear={2023} />);
    const table = await screen.findByRole("table", { name: "Groundwater station annual coverage" });
    await waitFor(() => expect(within(table).getAllByTitle(agency)).toHaveLength(2));
    expect(within(table).getAllByTitle(agency)[0].textContent).toBe(agency);
    view.unmount();
  });

  it("displays the table details when a station marker is clicked and removes the layer when hidden", () => {
    const svgDescriptor = Object.getOwnPropertyDescriptor(L.Browser, "svg")!;
    Object.defineProperty(L.Browser, "svg", { ...svgDescriptor, value: true });
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const points = [{ station_id: "one", station_code: "S1", color: "#cc4400", station_name: "Station One", agency: "Agency", latitude: 27,
      longitude: 75, distance_km: 1.234, first_year: 2022, last_year: 2023, monthly_records: 10 },
      { station_id: "two", station_code: "S2", color: "#229900", station_name: "Station Two", agency: "Agency", latitude: 27.01,
        longitude: 75.01, distance_km: 3.2, first_year: 2023, last_year: 2023, monthly_records: 2 }];
    try {
      const props = { nav: [74.9, 26.9, 75.1, 27.1] as [number, number, number, number],
        region: [74.99, 26.99, 75.03, 27.03] as [number, number, number, number],
        basemap: { id: "blank", url: "", subdomains: "", max_zoom: 18, attribution: "" },
        aoi: null, vegetationOverlay: null, waterOverlay: null, draw: initial, dispatch: vi.fn(), onMap: vi.fn() };
      const view = render(<MapView {...props} groundwaterStations={points} />);
      const markers = view.container.querySelectorAll(".leaflet-groundwaterStations-pane path");
      expect(markers).toHaveLength(2);
      expect(markers[0].getAttribute("fill")).toBe(points[0].color);
      expect(markers[1].getAttribute("fill")).toBe(points[1].color);
      fireEvent.mouseOver(markers[0]);
      expect(view.container.querySelector(".leaflet-tooltip")?.textContent).toContain("Station ID: S1");
      fireEvent.click(markers[0]);
      const popup = view.container.querySelector<HTMLElement>(".leaflet-popup-content")!;
      expect(within(popup).getByText("Station One")).toBeTruthy();
      expect(popup.textContent).toContain("Station ID: S1");
      expect(popup.textContent).toContain("Agency: Agency");
      expect(popup.textContent).toContain("Distance: 1.23 km");
      expect(popup.textContent).toContain("Year range: 2022–2023");
      expect(popup.textContent).toContain("Monthly records: 10");
      view.rerender(<MapView {...props} groundwaterStations={null} />);
      expect(view.container.querySelector(".leaflet-groundwaterStations-pane")).toBeNull();
      view.unmount();
    } finally {
      Object.defineProperty(L.Browser, "svg", svgDescriptor);
    }
  });

  it("expands coincident stations into individually accessible markers and collapses on zoom", () => {
    const svgDescriptor = Object.getOwnPropertyDescriptor(L.Browser, "svg")!;
    Object.defineProperty(L.Browser, "svg", { ...svgDescriptor, value: true });
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(600);
    const height = vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(400);
    const points = [0, 1, 2].map(index => ({ station_id: String(index), station_code: `S${index}`,
      color: ["#cc4400", "#229900", "#1144aa"][index], station_name: `Station ${index}`, agency: "Agency",
      latitude: 27, longitude: 75, distance_km: 1, first_year: 2022, last_year: 2023, monthly_records: 10 }));
    let map!: L.Map;
    try {
      const props = { nav: [74.9, 26.9, 75.1, 27.1] as [number, number, number, number],
        region: [74.99, 26.99, 75.03, 27.03] as [number, number, number, number],
        basemap: { id: "blank", url: "", subdomains: "", max_zoom: 18, attribution: "" },
        aoi: null, vegetationOverlay: null, waterOverlay: null, draw: initial, dispatch: vi.fn(), onMap: (value: L.Map) => { map = value; } };
      const view = render(<MapView {...props} groundwaterStations={points} />);
      const paths = () => [...view.container.querySelectorAll(".leaflet-groundwaterStations-pane path")];
      expect(paths()).toHaveLength(1);
      fireEvent.click(paths()[0]);
      expect(paths()).toHaveLength(6);
      const markers = paths().filter(path => path.getAttribute("fill") !== "none");
      expect(markers.map(path => path.getAttribute("fill"))).toEqual(points.map(point => point.color));
      expect(new Set(markers.map(path => path.getAttribute("d"))).size).toBe(3);
      fireEvent.click(markers[2]);
      expect(view.container.querySelector(".leaflet-popup-content")?.textContent).toContain("Station ID: S2");
      act(() => { map.fire("zoomstart"); });
      expect(paths()).toHaveLength(1);
      fireEvent.click(paths()[0]);
      expect(paths()).toHaveLength(6);
      act(() => { map.fire("click", { latlng: L.latLng(27, 75), containerPoint: L.point(300, 200) }); });
      expect(paths()).toHaveLength(1);
      view.rerender(<MapView {...props} groundwaterStations={null} />);
      expect(view.container.querySelector(".leaflet-groundwaterStations-pane")).toBeNull();
      view.unmount();
    } finally {
      width.mockRestore();
      height.mockRestore();
      Object.defineProperty(L.Browser, "svg", svgDescriptor);
    }
  });
});
