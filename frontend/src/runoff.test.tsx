import { fireEvent, render, within } from "@testing-library/react";
import * as L from "leaflet";
import { describe, expect, it, vi } from "vitest";
import MapView from "./components/MapView";
import type { CatchmentFeature, RunoffNetwork } from "./components/MapView";
import RunoffControls from "./components/RunoffControls";
import { initial } from "./lib/drawing";
import { RUNOFF_HIGH_COLOR, RUNOFF_LOW_COLOR, runoffAreaWidth } from "./lib/runoff";

const network: RunoffNetwork = {
  type: "FeatureCollection", threshold_km2: 0.25, qualified_cells: 10,
  features: [{ type: "Feature", geometry: { type: "LineString", coordinates: [[75, 27], [75.01, 27.01]] },
    properties: { id: "1-2-0", downstream_index: 2, contributing_area_km2: 1.25, length_km: 1.4, aoi_length_km: 1 } },
    { type: "Feature", geometry: { type: "LineString", coordinates: [[75.01, 27.01], [75.02, 27.02]] },
      properties: { id: "2-3-1", downstream_index: 3, contributing_area_km2: 5, length_km: 1, aoi_length_km: 1 } }],
};
const catchment: CatchmentFeature = { type: "Feature",
  geometry: { type: "Polygon", coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] },
  properties: { feature_id: "1-2-0", downstream_index: 2, area_km2: 1.25, aoi_area_km2: 0.75,
    aoi_share_pct: 25, mean_elevation_m: 120, mean_slope_degrees: 3, upstream_corridors: 2,
    raster_edge_clipped: true, natural_boundary: { type: "LineString", coordinates: [[75, 27], [75.01, 27]] },
    clipped_boundary: { type: "LineString", coordinates: [[75.01, 27], [75.01, 27.01]] },
    full_corridor: { type: "LineString", coordinates: [[74.99, 26.99], [75, 27], [75.01, 27.01]] } } };
const catchmentProps = { catchmentLoading: false, catchmentError: "", onRetryCatchment: vi.fn() };
describe("runoff corridors", () => {
  it("uses the corridor width function for zoom-scaled symbols", () => {
    expect(runoffAreaWidth(0.5, 0.25, 9)).toBe(1);
    expect(runoffAreaWidth(0.5, 0.25, 17)).toBeGreaterThan(runoffAreaWidth(0.5, 0.25, 9));
  });

  it("rounds small catchment hover measurements", () => {
    const svgDescriptor = Object.getOwnPropertyDescriptor(L.Browser, "svg")!;
    Object.defineProperty(L.Browser, "svg", { ...svgDescriptor, value: true });
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    try {
      const view = render(<MapView nav={[74.9, 26.9, 75.1, 27.1]} region={[74.99, 26.99, 75.03, 27.03]}
        basemap={{ id: "blank", url: "", subdomains: "", max_zoom: 18, attribution: "" }}
        aoi={null} vegetationOverlay={null} waterOverlay={null} draw={initial} dispatch={vi.fn()} onMap={vi.fn()}
        runoff={network} runoffKey="job" selectedRunoffId="1-2-0"
        catchment={{ ...catchment, properties: { ...catchment.properties, area_km2: 0.0000466 } }} />);
      fireEvent.mouseOver(view.container.querySelector(".leaflet-terrainCatchment-pane path")!);
      expect(view.container.querySelector(".leaflet-terrainCatchmentTooltip-pane")?.textContent).toContain("0.00005 km²");
      view.unmount();
    } finally {
      Object.defineProperty(L.Browser, "svg", svgDescriptor);
      vi.unstubAllGlobals();
    }
  });

  it("distinguishes waiting in the worker queue from extraction", () => {
    const props = { visible: false, onVisibilityChange: vi.fn(), onRetry: vi.fn(),
      flowSymbolsVisible: true, onFlowSymbolsVisibilityChange: vi.fn(),
      network: null, error: "", ...catchmentProps };
    const view = render(<RunoffControls {...props} status="starting" />);
    expect(within(view.container).getByRole("status").textContent).toMatch(/Starting runoff job/);
    view.rerender(<RunoffControls {...props} status="queued" />);
    expect(within(view.container).getByRole("status").textContent).toMatch(/Waiting for the analysis worker/);
    view.rerender(<RunoffControls {...props} status="loading" />);
    expect(within(view.container).getByRole("status").textContent).toMatch(/Extracting runoff/);
  });

  it("shows the runoff legend without a separate catchment checkbox", () => {
    const retry = vi.fn();
    const changeVisibility = vi.fn();
    const changeFlowVisibility = vi.fn();
    const view = render(<RunoffControls visible={false} onVisibilityChange={changeVisibility}
      flowSymbolsVisible={false} onFlowSymbolsVisibilityChange={changeFlowVisibility}
      onRetry={retry} network={network} status="ready" error="" {...catchmentProps} />);
    const ui = within(view.container);
    expect(view.container.querySelector("label")?.className).toBe("map-layer-toggle");
    expect(ui.queryByRole("checkbox", { name: "Flow Direction & Confluences" })).toBeNull();
    expect(ui.queryByText(/90th-percentile threshold/)).toBeNull();
    expect(ui.queryByRole("combobox")).toBeNull();
    expect(ui.queryByRole("spinbutton")).toBeNull();
    fireEvent.click(ui.getByRole("checkbox", { name: "Potential Runoff Corridors" }));
    expect(changeVisibility).toHaveBeenCalledOnce();
    expect(ui.queryByRole("checkbox", { name: "Show contributing area" })).toBeNull();
    expect(ui.queryByRole("checkbox", { name: "P90 Runoff Paths" })).toBeNull();
    expect(retry).not.toHaveBeenCalled();
    view.rerender(<RunoffControls visible onVisibilityChange={changeVisibility}
      flowSymbolsVisible={false} onFlowSymbolsVisibilityChange={changeFlowVisibility}
      onRetry={retry} network={network} status="ready" error="" {...catchmentProps} />);
    const flowToggle = ui.getByRole("checkbox", { name: "Flow Direction & Confluences" }) as HTMLInputElement;
    expect(flowToggle.checked).toBe(false);
    fireEvent.click(flowToggle);
    expect(changeFlowVisibility).toHaveBeenCalledOnce();
    expect(ui.getByLabelText("Runoff upstream area legend").textContent).toContain("1.255Log scale");
    expect(ui.queryByRole("button", { name: "Delineate catchment" })).toBeNull();
    expect(ui.queryByText(/Catchment area/)).toBeNull();
    view.rerender(<RunoffControls visible onVisibilityChange={changeVisibility}
      flowSymbolsVisible={false} onFlowSymbolsVisibilityChange={changeFlowVisibility}
      onRetry={retry} network={network} status="ready" error=""
      {...catchmentProps} catchmentLoading />);
    expect(ui.getByRole("status").textContent).toMatch(/Delineating catchment/);
    view.rerender(<RunoffControls visible onVisibilityChange={changeVisibility}
      flowSymbolsVisible={false} onFlowSymbolsVisibilityChange={changeFlowVisibility}
      onRetry={retry} network={network} status="ready" error="" {...catchmentProps} catchmentError="Catchment failed." />);
    expect(ui.getByRole("alert").textContent).toBe("Catchment failed.");
    fireEvent.click(ui.getByRole("button", { name: "Retry catchment" }));
    expect(catchmentProps.onRetryCatchment).toHaveBeenCalledOnce();
    view.rerender(<RunoffControls visible onVisibilityChange={changeVisibility}
      flowSymbolsVisible={false} onFlowSymbolsVisibilityChange={changeFlowVisibility}
      onRetry={retry} network={null} status="error" error="Extraction failed." {...catchmentProps} />);
    fireEvent.click(ui.getByRole("button", { name: "Retry" }));
    expect(retry).toHaveBeenCalledOnce();
  });

  it("displays the area below the network and highlights the full selected corridor", () => {
    const svgDescriptor = Object.getOwnPropertyDescriptor(L.Browser, "svg")!;
    Object.defineProperty(L.Browser, "svg", { ...svgDescriptor, value: true });
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const onSelectRunoff = vi.fn();
    const onClearRunoff = vi.fn();
    const props = {
      nav: [74.9, 26.9, 75.1, 27.1] as [number, number, number, number],
      region: [74.99, 26.99, 75.03, 27.03] as [number, number, number, number],
      basemap: { id: "blank", url: "", subdomains: "", max_zoom: 18, attribution: "" },
      aoi: null, vegetationOverlay: null, waterOverlay: null,
      draw: initial, dispatch: vi.fn(), onMap: vi.fn(), onSelectRunoff, onClearRunoff,
    };
    try {
      const view = render(<MapView {...props} runoff={network} catchment={catchment} runoffKey="job" selectedRunoffId="1-2-0" />);
      const catchmentPath = view.container.querySelector(".leaflet-terrainCatchment-pane path")!;
      expect(catchmentPath).toBeTruthy();
      const paths = view.container.querySelectorAll(".leaflet-terrainRunoff-pane path");
      const path = paths[0];
      expect(path.getAttribute("stroke")).toBe(RUNOFF_LOW_COLOR);
      expect(paths[1].getAttribute("stroke")).toBe(RUNOFF_HIGH_COLOR);
      const selectedPaths = view.container.querySelectorAll(".leaflet-terrainSelectedRunoff-pane path");
      expect(selectedPaths).toHaveLength(1);
      expect(selectedPaths[0].getAttribute("stroke")).toBe("#ffe44d");
      const boundaries = view.container.querySelectorAll(".leaflet-terrainCatchment-pane path");
      expect(boundaries[0].getAttribute("fill")).toBe("#f5a43a");
      expect(boundaries[0].getAttribute("fill-opacity")).toBe("0.3");
      expect(boundaries[1].getAttribute("stroke")).toBe("#b65e13");
      expect(boundaries[2].getAttribute("stroke")).toBe("#d97706");
      expect(boundaries[2].getAttribute("stroke-dasharray")).toBe("6 4");
      fireEvent.mouseOver(catchmentPath);
      const pane = view.container.querySelector(".leaflet-terrainCatchmentTooltip-pane")!;
      const stats = within(pane as HTMLElement).getByRole("table", { name: "Corridor and catchment" });
      expect(stats.textContent).toContain("Corridor ID1-2-0");
      expect(stats.textContent).toContain("Corridor length1.400 km1.000 km");
      expect(stats.textContent).toContain("Catchment area1.250 km²0.750 km²");
      expect(stats.textContent).toContain("Upstream mapped corridors2");
      expect(stats.textContent).toContain("Share of analysis AOI25.00%");
      expect(stats.textContent).toContain("Mean elevation120.0 m");
      expect(stats.textContent).toContain("Mean slope3.0°");
      expect(pane.textContent).toContain("raster or NoData edge");
      fireEvent.click(paths[1]);
      expect(onSelectRunoff).toHaveBeenCalledWith(network.features[1]);
      expect(onClearRunoff).not.toHaveBeenCalled();
      fireEvent.click(view.container.querySelector(".leaflet-container")!);
      expect(onClearRunoff).toHaveBeenCalledOnce();
      onClearRunoff.mockClear();
      view.rerender(<MapView {...props} runoff={network} runoffVisible={false} catchment={catchment} runoffKey="job" selectedRunoffId="1-2-0" />);
      expect(view.container.querySelector(".leaflet-terrainCatchment-pane path")).toBeNull();
      expect(view.container.querySelector(".leaflet-terrainRunoff-pane path")).toBeNull();
      expect(view.container.querySelector(".leaflet-terrainFlowSymbols-pane")).toBeNull();
      fireEvent.click(view.container.querySelector(".leaflet-container")!);
      expect(onClearRunoff).toHaveBeenCalledOnce();
      view.rerender(<MapView {...props} runoff={network} runoffKey="job" />);
      expect(path.getAttribute("stroke")).toBe(RUNOFF_LOW_COLOR);
      view.rerender(<MapView {...props} runoff={null} />);
      expect(view.container.querySelector(".leaflet-terrainRunoff-pane path")).toBeNull();
      view.unmount();
    } finally {
      Object.defineProperty(L.Browser, "svg", svgDescriptor);
      vi.unstubAllGlobals();
    }
  });
});
