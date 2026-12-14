import { render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { FeatureCollection, LineString } from "geojson";
import ContourLabels, { contourLabelStyle } from "./components/ContourLabels";

const mocks = vi.hoisted(() => {
  const map = { on: vi.fn(), off: vi.fn() };
  const layer = { addTo: vi.fn(), remove: vi.fn(), getMaplibreMap: vi.fn((): typeof map | null => map) };
  return { leaflet: { hasLayer: vi.fn(() => true) }, map, layer, maplibreGL: vi.fn(() => layer), setWorkerUrl: vi.fn() };
});

vi.mock("@maplibre/maplibre-gl-leaflet", () => ({ maplibreGL: mocks.maplibreGL }));
vi.mock("maplibre-gl", () => ({ setWorkerUrl: mocks.setWorkerUrl }));
vi.mock("react-leaflet", () => ({ useMap: () => mocks.leaflet }));

const contours: FeatureCollection<LineString> = {
  type: "FeatureCollection",
  features: [{
    type: "Feature",
    properties: { elevation_m: 450 },
    geometry: { type: "LineString", coordinates: [[75, 27], [75.01, 27.01]] },
  }],
};

describe("contour labels", () => {
  it("uses the original elevation and line geometries with native curved collision-aware labels", () => {
    const style = contourLabelStyle(contours);
    expect(style.sources.contours).toMatchObject({ type: "geojson", data: contours });
    expect(style.layers).toHaveLength(1);
    expect(style.layers[0]).toMatchObject({
      type: "symbol",
      source: "contours",
      layout: {
        "symbol-placement": "line",
        "text-field": ["to-string", ["get", "elevation_m"]],
        "text-keep-upright": true,
        "text-allow-overlap": false,
        "text-max-angle": 45,
      },
    });
    expect(style.glyphs).toBeUndefined();
  });

  it("updates and removes the overlay and reports renderer errors", () => {
    mocks.map.on.mockClear();
    mocks.map.off.mockClear();
    mocks.layer.remove.mockClear();
    const onError = vi.fn();
    const view = render(<ContourLabels contours={contours} onError={onError} />);
    expect(mocks.layer.addTo).toHaveBeenCalledWith(mocks.leaflet);
    const errorHandler = mocks.map.on.mock.calls.find(call => call[0] === "error")![1];
    errorHandler({ error: new Error("render failed") });
    expect(onError).toHaveBeenCalledWith("Contour labels could not be displayed: render failed");

    view.rerender(<ContourLabels contours={{ ...contours, features: [] }} onError={onError} />);
    expect(mocks.layer.remove).toHaveBeenCalledTimes(1);
    expect(mocks.maplibreGL).toHaveBeenLastCalledWith(expect.objectContaining({
      style: expect.objectContaining({ sources: { contours: { type: "geojson", data: { ...contours, features: [] }, tolerance: 0 } } }),
    }));
    view.unmount();
    expect(mocks.layer.remove).toHaveBeenCalledTimes(2);
    expect(mocks.map.off).toHaveBeenCalledWith("error", errorHandler);
  });

  it("reports initialization failure and removes a partially added layer", () => {
    const log = vi.spyOn(console, "error").mockImplementation(() => {});
    mocks.layer.remove.mockClear();
    mocks.layer.addTo.mockImplementationOnce(() => { throw new Error("WebGL unavailable"); });
    mocks.layer.getMaplibreMap.mockReturnValueOnce(null);
    const onError = vi.fn();

    render(<ContourLabels contours={contours} onError={onError} />);

    expect(onError).toHaveBeenCalledWith("Contour labels could not be displayed.");
    expect(mocks.layer.remove).toHaveBeenCalledOnce();
    log.mockRestore();
  });
});
