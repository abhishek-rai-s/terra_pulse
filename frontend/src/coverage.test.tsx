import { fireEvent, render } from "@testing-library/react";
import * as L from "leaflet";
import { describe, expect, it, vi } from "vitest";
import MapView, { type CoverageLayer } from "./components/MapView";
import { initial } from "./lib/drawing";

describe("coverage grid navigation", () => {
  it("shows district groundwater request years and updates the tooltip when they change", () => {
    const svgDescriptor = Object.getOwnPropertyDescriptor(L.Browser, "svg")!;
    Object.defineProperty(L.Browser, "svg", { ...svgDescriptor, value: true });
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const feature: CoverageLayer["features"][number] = {
      type: "Feature",
      geometry: { type: "Polygon", coordinates: [[[74.9, 26.9], [75.1, 26.9], [75.1, 27.1], [74.9, 27.1], [74.9, 26.9]]] },
      properties: { cell_id: "single", year_count: 0.5, years: [2020, 2021], vegetation_years: [], water_years: [],
        lulc_years: [], groundwater_years: [2020, 2021], months: 2, aggregated: false,
        coverage_pct: 100, covered_cells: 1, total_cells: 1 },
    };
    const props = {
      nav: [74.8, 26.8, 75.2, 27.2] as [number, number, number, number],
      region: [74.9, 26.9, 75.1, 27.1] as [number, number, number, number],
      basemap: { id: "blank", url: "", subdomains: "", max_zoom: 18, attribution: "" },
      aoi: null, vegetationOverlay: null, waterOverlay: null, draw: initial, dispatch: vi.fn(), onMap: vi.fn(),
    };
    const coverage: CoverageLayer = { type: "FeatureCollection", features: [feature] };
    try {
      const view = render(<MapView {...props} coverage={coverage} />);
      fireEvent.mouseOver(view.container.querySelector(".leaflet-overlay-pane path")!);
      expect(view.container.textContent).toContain("Groundwater*: 2 years");
      expect(view.container.textContent).toContain("* District request coverage does not guarantee observations");
      const updated = { ...feature, properties: { ...feature.properties, groundwater_years: [2021] } };
      view.rerender(<MapView {...props} coverage={{ ...coverage, features: [updated] }} />);
      fireEvent.mouseOver(view.container.querySelector(".leaflet-overlay-pane path")!);
      expect(view.container.textContent).toContain("Groundwater*: 1 year");
      const aggregate = { ...updated, properties: { ...updated.properties, aggregated: true } };
      view.rerender(<MapView {...props} coverage={{ ...coverage, aggregated: true, features: [aggregate] }} />);
      fireEvent.mouseOver(view.container.querySelector(".leaflet-overlay-pane path")!);
      expect(view.container.textContent).not.toContain("Groundwater*");
      expect(view.container.textContent).not.toContain("coverage does not guarantee observations");
      view.unmount();
    } finally {
      Object.defineProperty(L.Browser, "svg", svgDescriptor);
      vi.unstubAllGlobals();
    }
  });

  it("renders profile polygons with their class color and selected opacity", () => {
    const svgDescriptor = Object.getOwnPropertyDescriptor(L.Browser, "svg")!;
    Object.defineProperty(L.Browser, "svg", { ...svgDescriptor, value: true });
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const data = { type: "FeatureCollection" as const, features: [{
      type: "Feature" as const, geometry: { type: "Polygon" as const, coordinates: [[[75, 27], [75.01, 27], [75.01, 27.01], [75, 27]]] },
      properties: { name: "Fine Texture", color: "#8c4a32" },
    }] };
    const props = {
      nav: [74.8, 26.8, 75.2, 27.2] as [number, number, number, number],
      region: [74.9, 26.9, 75.1, 27.1] as [number, number, number, number],
      basemap: { id: "blank", url: "", subdomains: "", max_zoom: 18, attribution: "" },
      aoi: null, vegetationOverlay: null, waterOverlay: null, draw: initial, dispatch: vi.fn(), onMap: vi.fn(),
    };
    try {
      const view = render(<MapView {...props} profileVectors={[{ id: "soil-p", data, opacity: 0.6 }]} />);
      const path = view.container.querySelector(".leaflet-profile-vector-soil-p-pane path")!;
      expect(path.getAttribute("fill")).toBe("#8c4a32");
      expect(path.getAttribute("fill-opacity")).toBe("0.6");
      view.rerender(<MapView {...props} profileVectors={[]} />);
      expect(view.container.querySelector(".leaflet-profile-vector-soil-p-pane path")).toBeNull();
      view.unmount();
    } finally {
      Object.defineProperty(L.Browser, "svg", svgDescriptor);
      vi.unstubAllGlobals();
    }
  });

  it("fits cached cell bounds on double-click without triggering map zoom or drawing", () => {
    const svgDescriptor = Object.getOwnPropertyDescriptor(L.Browser, "svg")!;
    Object.defineProperty(L.Browser, "svg", { ...svgDescriptor, value: true });
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    let map: L.Map | undefined;
    const dispatch = vi.fn();
    const feature: CoverageLayer["features"][number] = {
      type: "Feature",
      geometry: { type: "Polygon", coordinates: [[[74.9, 26.9], [75.1, 26.9], [75.1, 27.1], [74.9, 27.1], [74.9, 26.9]]] },
      properties: { cell_id: "aggregate", year_count: 1, years: [2020], vegetation_years: [2020], water_years: [],
        lulc_years: [], groundwater_years: [], months: 1, aggregated: true, coverage_pct: 1, covered_cells: 100, total_cells: 10000,
        cached_bounds: [75, 27, 75.02, 27.03] },
    };
    const coverage: CoverageLayer = { type: "FeatureCollection", aggregated: true, features: [feature] };
    const props = {
      nav: [74.8, 26.8, 75.2, 27.2] as [number, number, number, number],
      region: [74.9, 26.9, 75.1, 27.1] as [number, number, number, number],
      basemap: { id: "blank", url: "", subdomains: "", max_zoom: 18, attribution: "" },
      aoi: null, vegetationOverlay: null, waterOverlay: null, draw: initial, dispatch,
      onMap: (instance: L.Map) => { map = instance; },
    };
    try {
      const view = render(<MapView {...props} coverage={coverage} />);
      const fitBounds = vi.spyOn(map!, "fitBounds").mockImplementation(() => map!);
      const mapDoubleClick = vi.fn();
      map!.on("dblclick", mapDoubleClick);
      fireEvent.doubleClick(view.container.querySelector(".leaflet-overlay-pane path")!);
      const [bounds, options] = fitBounds.mock.calls[0];
      expect((bounds as L.LatLngBounds).getSouthWest()).toEqual(L.latLng(27, 75));
      expect((bounds as L.LatLngBounds).getNorthEast()).toEqual(L.latLng(27.03, 75.02));
      expect(options).toEqual({ padding: [40, 40] });
      expect(mapDoubleClick).not.toHaveBeenCalled();
      expect(dispatch).not.toHaveBeenCalled();

      const single: CoverageLayer["features"][number] = { ...feature, properties: { ...feature.properties, cell_id: "single", aggregated: false,
        cached_bounds: [75.01, 27.01, 75.02, 27.02] } };
      view.rerender(<MapView {...props} coverage={{ ...coverage, aggregated: false, features: [single] }} />);
      fireEvent.doubleClick(view.container.querySelector(".leaflet-overlay-pane path")!);
      const singleBounds = fitBounds.mock.calls[1][0] as L.LatLngBounds;
      expect(singleBounds.getSouthWest()).toEqual(L.latLng(27.01, 75.01));
      expect(singleBounds.getNorthEast()).toEqual(L.latLng(27.02, 75.02));
      const { cached_bounds: _bounds, ...legacyProperties } = feature.properties;
      view.rerender(<MapView {...props} coverage={{ ...coverage, features: [{ ...feature, properties: legacyProperties }] }} />);
      fireEvent.doubleClick(view.container.querySelector(".leaflet-overlay-pane path")!);
      expect(fitBounds).toHaveBeenCalledTimes(2);
      view.rerender(<MapView {...props} draw={{ ...initial, tool: "polygon" }} coverage={coverage} />);
      fireEvent.doubleClick(view.container.querySelector(".leaflet-overlay-pane path")!);
      expect(fitBounds).toHaveBeenCalledTimes(2);
      expect(dispatch).toHaveBeenCalledWith(expect.objectContaining({ t: "dblClick" }));
      view.unmount();
    } finally {
      Object.defineProperty(L.Browser, "svg", svgDescriptor);
      vi.unstubAllGlobals();
    }
  });
});
