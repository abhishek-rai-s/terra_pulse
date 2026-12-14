import { useMemo } from "react";
import { RUNOFF_HIGH_COLOR, RUNOFF_LOW_COLOR, runoffAreaRange, runoffRangeLabels } from "../lib/runoff";
import type { RunoffNetwork } from "./MapView";

export default function RunoffControls({ visible, onVisibilityChange, flowSymbolsVisible, onFlowSymbolsVisibilityChange, onRetry, network, status, error,
  catchmentLoading, catchmentError, onRetryCatchment }: {
  visible: boolean;
  onVisibilityChange: () => void;
  flowSymbolsVisible: boolean;
  onFlowSymbolsVisibilityChange: () => void;
  onRetry: () => void;
  network: RunoffNetwork | null;
  status: "idle" | "starting" | "loading" | "queued" | "ready" | "error";
  error: string;
  catchmentLoading: boolean;
  catchmentError: string;
  onRetryCatchment: () => void;
}) {
  const range = useMemo(() => network ? runoffAreaRange(network) : null, [network]);
  const labels = range ? runoffRangeLabels(range) : [];
  return <div className="map-product-legend">
    <label className="map-layer-toggle"><input type="checkbox" checked={visible} onChange={onVisibilityChange} /><span>Potential Runoff Corridors</span></label>
    {visible && <label className="map-layer-toggle flow-symbol-toggle">
      <input type="checkbox" checked={flowSymbolsVisible} onChange={onFlowSymbolsVisibilityChange} />
      <span>Flow Direction &amp; Confluences</span>
    </label>}
    {status === "starting" && <span className="muted" role="status">Starting runoff job…</span>}
    {status === "loading" && <span className="muted" role="status">Extracting runoff corridors…</span>}
    {status === "queued" && <span className="muted" role="status">Waiting for the analysis worker to finish earlier jobs…</span>}
    {status === "error" && <><span className="err" role="alert">{error}</span><button type="button" onClick={onRetry}>Retry</button></>}
    {visible && range && <div className="layer-legend" aria-label="Runoff upstream area legend">
      <b>Upstream area · km²</b>
      <div className="grad" style={{ background: range.min === range.max ? RUNOFF_HIGH_COLOR
        : `linear-gradient(to right, ${RUNOFF_LOW_COLOR}, ${RUNOFF_HIGH_COLOR})` }} />
      <div className="lbls"><span>{labels[0]}</span>
        {range.min !== range.max && <span>{labels[1]}</span>}</div>
      <div className="layer-legend-note">Log scale · Include area outside AOI · Click a Corridor to view its Catchment </div>
    </div>}
    {catchmentLoading && <span className="muted" role="status">Delineating catchment…</span>}
    {catchmentError && <><span className="err" role="alert">{catchmentError}</span>
      <button type="button" onClick={onRetryCatchment}>Retry catchment</button></>}
  </div>;
}
