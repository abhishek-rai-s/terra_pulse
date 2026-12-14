import { useLayoutEffect, useRef } from "react";
import { maplibreGL } from "@maplibre/maplibre-gl-leaflet";
import { setWorkerUrl } from "maplibre-gl";
import type { ErrorEventType, StyleSpecification } from "maplibre-gl";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import type { FeatureCollection, LineString, MultiLineString } from "geojson";
import { useMap } from "react-leaflet";

type Contours = FeatureCollection<LineString | MultiLineString>;

export function contourLabelStyle(contours: Contours): StyleSpecification {
  return {
    version: 8,
    sources: { contours: { type: "geojson", data: contours, tolerance: 0 } },
    layers: [{
      id: "contour-elevation-labels",
      type: "symbol",
      source: "contours",
      filter: ["==", ["typeof", ["get", "elevation_m"]], "number"],
      layout: {
        "symbol-placement": "line",
        "symbol-spacing": 260,
        "text-field": ["to-string", ["get", "elevation_m"]],
        "text-font": ["Inter Medium", "Arial"],
        "text-size": 11,
        "text-max-angle": 45,
        "text-keep-upright": true,
        "text-padding": 8,
        "text-allow-overlap": false,
        "text-ignore-placement": false,
      },
      paint: {
        "text-color": "#563B2B",
        "text-halo-color": "#F8F6F0",
        "text-halo-width": 3,
      },
    }],
  };
}

export default function ContourLabels({ contours, onError }: {
  contours: Contours;
  onError?: (message: string) => void;
}) {
  const leafletMap = useMap();
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;

  // Remove the MapLibre layer before React Leaflet removes its pane in a passive effect.
  useLayoutEffect(() => {
    setWorkerUrl(workerUrl);
    const options = {
      style: contourLabelStyle(contours),
      pane: "terrainContourLabels",
      padding: 0,
      interactive: false,
      attributionControl: false as const,
    };
    const layer = maplibreGL(options);
    try {
      layer.addTo(leafletMap);
    } catch (error) {
      console.error("Could not initialize contour labels:", error);
      onErrorRef.current?.("Contour labels could not be displayed.");
      if (leafletMap.hasLayer(layer)) {
        if (!layer.getMaplibreMap()) {
          layer.onRemove = function () {
            this.getContainer()?.remove();
            return this;
          };
        }
        layer.remove();
      }
      return;
    }
    const map = layer.getMaplibreMap();
    const handleError = (event: ErrorEventType["error"]) => {
      console.error("Contour label rendering failed:", event.error);
      onErrorRef.current?.(`Contour labels could not be displayed: ${event.error.message}`);
    };
    map.on("error", handleError);
    return () => {
      map.off("error", handleError);
      layer.remove();
    };
  }, [leafletMap, contours]);

  return null;
}
