import { fireEvent, render, screen } from "@testing-library/react";
import * as L from "leaflet";
import { useState } from "react";
import { MapContainer, Pane } from "react-leaflet";
import { describe, expect, it, vi } from "vitest";
import type { FeatureCollection, LineString } from "geojson";
import ContourLabels from "./components/ContourLabels";
import MapView from "./components/MapView";
import { initial } from "./lib/drawing";

const mocks = vi.hoisted(() => ({ removals: vi.fn() }));
vi.mock("maplibre-gl", () => ({ setWorkerUrl: vi.fn() }));
vi.mock("@maplibre/maplibre-gl-leaflet", () => ({
  maplibreGL: () => {
    let map: import("leaflet").Map;
    const container = document.createElement("div");
    const glMap = { on: vi.fn(), off: vi.fn() };
    return {
      addTo(leafletMap: import("leaflet").Map) {
        map = leafletMap;
        map.getPane("terrainContourLabels")!.appendChild(container);
      },
      getMaplibreMap: () => glMap,
      remove() {
        const pane = map.getPane("terrainContourLabels") ?? map.getPane("tilePane")!;
        pane.removeChild(container);
        mocks.removals();
      },
    };
  },
}));

const contours: FeatureCollection<LineString> = {
  type: "FeatureCollection",
  features: [{ type: "Feature", properties: { elevation_m: 450 },
    geometry: { type: "LineString", coordinates: [[75, 27], [75.01, 27.01]] } }],
};

function ContourToggle() {
  const [visible, setVisible] = useState(false);
  return <>
    <button onClick={() => setVisible(value => !value)}>Toggle contours</button>
    <MapContainer center={[27, 75]} zoom={14}>
      {visible && <Pane name="terrainContourLabels"><ContourLabels contours={contours} /></Pane>}
    </MapContainer>
  </>;
}

describe("contour label pane lifecycle", () => {
  it("blends hillshade over analytical rasters and below contour lines", () => {
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const overlay = { url: "blob:terrain", bounds: [[27, 75], [27.01, 75.01]] as [[number, number], [number, number]], opacity: 0.8 };
    const props = {
      nav: [74.9, 26.9, 75.1, 27.1] as [number, number, number, number],
      region: [74.99, 26.99, 75.03, 27.03] as [number, number, number, number],
      basemap: { id: "blank", url: "", subdomains: "", max_zoom: 18, attribution: "" },
      aoi: null, vegetationOverlay: overlay, waterOverlay: null,
      draw: initial, dispatch: vi.fn(), onMap: vi.fn(),
    };
    const hillshade = { id: "hillshade", label: "Hillshade", overlay, legend: null, visible: false };
    const elevation = { id: "elevation_m", label: "Elevation", overlay, legend: null, visible: true };
    const slope = { id: "slope_degrees", label: "Slope", overlay, legend: null, visible: true };
    const wetness = { id: "twi_class", label: "Wetness", overlay, legend: null, visible: true };
    try {
      const view = render(<MapView {...props} terrainOverlays={[hillshade, elevation, slope, wetness]} />);
      expect(view.container.querySelector(".leaflet-terrain-hillshade-pane")).toBeNull();
      view.rerender(<MapView {...props} terrainOverlays={[{ ...hillshade, visible: true }, elevation, slope, wetness]} />);
      const pane = view.container.querySelector<HTMLElement>(".leaflet-terrain-hillshade-pane")!;
      const thematic = view.container.querySelector<HTMLElement>(".leaflet-terrain-elevation_m-pane")!;
      const vegetation = view.container.querySelector<HTMLElement>(".leaflet-vegetationRaster-pane")!;
      expect(Number(pane.style.zIndex)).toBeGreaterThan(Number(vegetation.style.zIndex));
      expect(Number(pane.style.zIndex)).toBeGreaterThan(Number(thematic.style.zIndex));
      for (const id of ["slope_degrees", "twi_class"]) {
        expect(Number(pane.style.zIndex)).toBeGreaterThan(
          Number(view.container.querySelector<HTMLElement>(`.leaflet-terrain-${id}-pane`)!.style.zIndex));
      }
      expect(Number(pane.style.zIndex)).toBeLessThan(418);
      expect(pane.style.mixBlendMode).toBe("soft-light");
      expect(pane.style.filter).toBe("brightness(0.707) contrast(6)");
      expect(pane.style.pointerEvents).toBe("none");
      expect(pane.querySelector("img")!.style.opacity).toBe("0.8");
      view.rerender(<MapView {...props} terrainOverlays={[hillshade, elevation]} />);
      expect(view.container.querySelector(".leaflet-terrain-hillshade-pane")).toBeNull();
      expect(view.container.querySelector(".leaflet-terrain-elevation_m-pane")).toBeTruthy();
      view.unmount();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("removes the overlay before its pane when toggled repeatedly or unmounted", () => {
    mocks.removals.mockClear();
    const view = render(<ContourToggle />);
    const toggle = screen.getByRole("button", { name: "Toggle contours" });
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    expect(mocks.removals).toHaveBeenCalledTimes(1);
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    expect(mocks.removals).toHaveBeenCalledTimes(2);
    fireEvent.click(toggle);
    view.unmount();
    expect(mocks.removals).toHaveBeenCalledTimes(3);
  });

  it("draws the original contour above its noninteractive outline and removes both on toggle", () => {
    const svgDescriptor = Object.getOwnPropertyDescriptor(L.Browser, "svg")!;
    Object.defineProperty(L.Browser, "svg", { ...svgDescriptor, value: true });
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    const props = {
      nav: [74.9, 26.9, 75.1, 27.1] as [number, number, number, number],
      region: [74.99, 26.99, 75.03, 27.03] as [number, number, number, number],
      basemap: { id: "blank", url: "", subdomains: "", max_zoom: 18, attribution: "" },
      aoi: null, vegetationOverlay: null, waterOverlay: null, terrainContours: contours,
      draw: initial, dispatch: vi.fn(), onMap: vi.fn(),
    };
    try {
      const view = render(<MapView {...props} terrainContoursVisible />);
      const paths = [...view.container.querySelectorAll(".leaflet-terrainContours-pane path")];
      expect(paths).toHaveLength(2);
      expect(paths[0].getAttribute("stroke")).toBe("#F8F6F0");
      expect(Number(paths[0].getAttribute("stroke-width"))).toBeGreaterThan(Number(paths[1].getAttribute("stroke-width")));
      expect(paths[0].classList.contains("leaflet-interactive")).toBe(false);
      expect(paths[0].getAttribute("d")).toBe(paths[1].getAttribute("d"));
      expect(paths[1].getAttribute("stroke")).toBe("#3d3428");
      view.rerender(<MapView {...props} terrainContoursVisible={false} />);
      expect(view.container.querySelectorAll(".leaflet-terrainContours-pane path")).toHaveLength(0);
      view.unmount();
    } finally {
      Object.defineProperty(L.Browser, "svg", svgDescriptor);
      vi.unstubAllGlobals();
    }
  });
});
