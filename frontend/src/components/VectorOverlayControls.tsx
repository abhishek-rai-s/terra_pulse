import { useRef, useState } from "react";
import { upload, ApiError } from "../api";
import type { Box } from "../lib/bounds";
import type { VectorOverlay } from "./MapView";

export const VECTOR_OVERLAY_COLORS = ["#d6336c", "#1c7ed6", "#e67700", "#7048e8", "#0b7285", "#c92a2a", "#5c940d", "#862e9c"];
const ACCEPT = ".geojson,.json,.kml,.kmz,.zip";

interface OverlayUpload {
  name: string; feature_count: number; geometry_types: VectorOverlay["geometryTypes"];
  bounds: Box; simplified: boolean; data: VectorOverlay["data"];
}

/** Pick the first palette colour not already used, so each loaded layer is distinguishable. */
export function nextOverlayColor(overlays: Pick<VectorOverlay, "color">[]) {
  const used = new Set(overlays.map(layer => layer.color));
  return VECTOR_OVERLAY_COLORS.find(color => !used.has(color)) ?? VECTOR_OVERLAY_COLORS[overlays.length % VECTOR_OVERLAY_COLORS.length];
}

function GeometrySwatch({ kind, color }: { kind: VectorOverlay["geometryTypes"][number]; color: string }) {
  if (kind === "point") return <i className="vector-overlay-swatch is-point" style={{ background: color }} />;
  if (kind === "line") return <i className="vector-overlay-swatch is-line" style={{ borderTopColor: color }} />;
  return <i className="vector-overlay-swatch is-polygon" style={{ borderColor: color, background: `${color}2e` }} />;
}
const KIND_LABEL = { point: "Points", line: "Lines", polygon: "Polygons" } as const;

export default function VectorOverlayControls({ overlays, onChange, onZoom }: {
  overlays: VectorOverlay[];
  onChange: (update: (current: VectorOverlay[]) => VectorOverlay[]) => void;
  onZoom: (bounds: Box) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const load = async (file?: File) => {
    if (!file) return;
    setBusy(true); setError("");
    try {
      const result = await upload<OverlayUpload>("/api/overlays/upload", file);
      const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
      onChange(current => [...current, {
        id, name: result.name, color: nextOverlayColor(current), visible: true, featureCount: result.feature_count,
        geometryTypes: result.geometry_types, bounds: result.bounds, simplified: result.simplified, data: result.data,
      }]);
      onZoom(result.bounds);
    } catch (reason) {
      setError(reason instanceof ApiError || reason instanceof Error ? reason.message : "Could not load the overlay file.");
    } finally { setBusy(false); }
  };
  const update = (id: string, patch: Partial<VectorOverlay>) => onChange(current => current.map(layer => layer.id === id ? { ...layer, ...patch } : layer));

  return <div className="vector-overlay-controls" role="region" aria-label="Overlay layers">
    <div className="vector-overlay-heading">
      <span className="layer-group-title muted layer-legend-title">Overlay layers</span>
      <button type="button" className="vector-overlay-add" disabled={busy} onClick={() => input.current?.click()}
        title="Add a display-only vector layer (GeoJSON, KML/KMZ or zipped shapefile). It is not used as the analysis area.">
        <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14" /></svg>
        <span>{busy ? "Loading…" : "Add overlay"}</span>
      </button>
      <input ref={input} className="file-input-hidden" type="file" accept={ACCEPT} aria-label="Upload overlay layer"
        onChange={event => { void load(event.target.files?.[0]); event.target.value = ""; }} />
    </div>
    {error && <span className="err" role="alert">{error}</span>}
    {overlays.map(layer => <div className="map-product-legend vector-overlay-item" key={layer.id}>
      <div className="vector-overlay-row">
        <label className="map-layer-toggle">
          <input type="checkbox" checked={layer.visible} onChange={() => update(layer.id, { visible: !layer.visible })} />
          <span title={layer.name}>{layer.name}</span>
        </label>
        <button type="button" className="vector-overlay-icon" aria-label={`Zoom to ${layer.name}`} title="Zoom to layer" onClick={() => onZoom(layer.bounds)}>
          <svg aria-hidden="true" viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m15.5 15.5 5 5" /></svg>
        </button>
        <button type="button" className="vector-overlay-icon" aria-label={`Remove ${layer.name}`} title="Remove layer"
          onClick={() => onChange(current => current.filter(item => item.id !== layer.id))}>
          <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18" /></svg>
        </button>
      </div>
      {layer.visible && <div className="layer-legend">
        {layer.geometryTypes.map(kind => <div key={kind}><GeometrySwatch kind={kind} color={layer.color} />{KIND_LABEL[kind]}</div>)}
        <div className="muted layer-legend-note">
          {layer.featureCount.toLocaleString()} feature{layer.featureCount === 1 ? "" : "s"} · click a feature for its attributes
          {layer.simplified && " · geometry simplified for display"}
        </div>
      </div>}
    </div>)}
  </div>;
}
