import { useEffect, useMemo, useState } from "react";
import { ApiError, downloadBundle, get, post } from "../api";

type Format = "csv" | "raster" | "shapefile";
type DatasetId = "lulc" | "soil" | "aquifer" | "climatology" | "vegetation" | "water" | "groundwater";

const DATASETS: { id: DatasetId; label: string; detail: string; formats: Format[] }[] = [
  { id: "lulc", label: "Land cover (LULC)", detail: "Class area, change and transitions · yearly class rasters", formats: ["csv", "raster"] },
  { id: "soil", label: "Soil texture", detail: "Area by texture class · classified polygons", formats: ["csv", "shapefile"] },
  { id: "aquifer", label: "Aquifer", detail: "Area by principal and major aquifer · classified polygons", formats: ["csv", "shapefile"] },
  { id: "climatology", label: "Climatology", detail: "Rainfall, temperature and soil moisture tables", formats: ["csv"] },
  { id: "vegetation", label: "Vegetation", detail: "Monthly, seasonal and annual tables · vegetation rasters", formats: ["csv", "raster"] },
  { id: "water", label: "Water", detail: "Monthly, seasonal and annual tables · water rasters", formats: ["csv", "raster"] },
  { id: "groundwater", label: "Groundwater", detail: "Monthly levels and station directory · station points", formats: ["csv", "shapefile"] },
];

type Selection = Partial<Record<DatasetId, Format[]>>;

export interface DownloadDialogProps {
  onClose: () => void;
  vegetation: any;
  water: any;
  areaProfile: any;
  groundwaterAvailable?: boolean;
  geometry: unknown;
  startYear: number | "";
  endYear: number | "";
  onAnalysisUpdate: (product: "vegetation" | "water", analysis: any) => void;
}

const delay = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));

export default function DownloadDialog({ onClose, vegetation, water, areaProfile, groundwaterAvailable = false, geometry, startYear, endYear, onAnalysisUpdate }: DownloadDialogProps) {
  const [selection, setSelection] = useState<Selection>({});
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<{ label: string; value: number | null } | null>(null);
  const [error, setError] = useState("");

  const done = (analysis: any) => analysis?.status === "completed";
  const unavailable = useMemo<Record<DatasetId, string>>(() => {
    const profileReason = done(areaProfile) ? "" : "Run Site Profile first";
    return {
      lulc: profileReason, soil: profileReason, aquifer: profileReason,
      climatology: geometry && startYear !== "" && endYear !== "" ? "" : "Draw an area and choose years first",
      vegetation: done(vegetation) ? "" : "Run the vegetation analysis first",
      water: done(water) ? "" : "Run the water analysis first",
      groundwater: groundwaterAvailable && geometry ? "" : "Run the groundwater analysis first",
    };
  }, [areaProfile, vegetation, water, groundwaterAvailable, geometry, startYear, endYear]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape" && !busy) onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, onClose]);

  const toggle = (id: DatasetId, format: Format) => setSelection(current => {
    const formats = current[id] ?? [];
    const next = formats.includes(format) ? formats.filter(item => item !== format) : [...formats, format];
    return { ...current, [id]: next };
  });
  const available = DATASETS.filter(item => !unavailable[item.id]);
  const allSelected = available.length > 0 && available.every(item => item.formats.every(format => selection[item.id]?.includes(format)));
  const toggleAll = () => setSelection(allSelected ? {} : Object.fromEntries(available.map(item => [item.id, [...item.formats]])));
  const chosen = DATASETS.filter(item => (selection[item.id]?.length ?? 0) > 0 && !unavailable[item.id]);

  const prepareRasters = async (product: "vegetation" | "water", analysis: any, from: number, span: number) => {
    let current = analysis;
    if (current.export?.status !== "ready") {
      setProgress({ label: `Preparing ${product} rasters…`, value: from });
      await post(`/api/analyses/${current.id}/export`);
      for (;;) {
        await delay(1500);
        current = await get(`/api/analyses/${current.id}`);
        const step = current.export?.progress;
        if (step?.total) setProgress({ label: `Preparing ${product} rasters ${step.done}/${step.total}…`, value: from + span * step.done / step.total });
        if (current.export?.status === "ready") break;
        if (current.export?.status === "failed") throw new ApiError("export_failed", current.export.error ?? `Could not prepare ${product} rasters.`, 500);
      }
      onAnalysisUpdate(product, current);
    }
  };

  const start = async () => {
    setBusy(true); setError(""); setProgress({ label: "Starting…", value: 0 });
    try {
      const prep = (["vegetation", "water"] as const).filter(id => selection[id]?.includes("raster"));
      const prepSpan = prep.length ? 40 : 0;
      for (const [index, product] of prep.entries()) await prepareRasters(product, product === "water" ? water : vegetation, prepSpan * index / prep.length, prepSpan / prep.length);
      setProgress({ label: "Building ZIP on the server…", value: prepSpan + 10 });
      const blob = await downloadBundle({
        items: Object.fromEntries(chosen.map(item => [item.id, selection[item.id]])),
        analyses: { vegetation: vegetation?.id ?? null, water: water?.id ?? null, area_profile: areaProfile?.id ?? null },
        geometry, start_date: startYear === "" ? null : `${startYear}-01-01`, end_date: endYear === "" ? null : `${endYear}-12-31`,
      }, (received, total) => setProgress({ label: "Downloading ZIP…", value: total ? 60 + 40 * received / total : null }));
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url; link.download = "terrapulse_download.zip"; document.body.appendChild(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      setProgress({ label: "Download started.", value: 100 }); onClose();
    } catch (e) {
      setError((e as Error).message || "Download failed.");
      setProgress(null);
    } finally { setBusy(false); }
  };

  return (
    <div className="download-dialog-backdrop" onMouseDown={event => { if (event.target === event.currentTarget && !busy) onClose(); }}>
      <section className="download-dialog" role="dialog" aria-modal="true" aria-label="Download data">
        <header>
          <h3>Download data</h3>
          <button type="button" className="download-dialog-close" aria-label="Close download window" onClick={onClose} disabled={busy}>×</button>
        </header>
        <p className="muted">Choose what to include. Everything selected is delivered as one ZIP file for the current area.</p>
        <label className="download-select-all"><input type="checkbox" checked={allSelected} onChange={toggleAll} disabled={busy || !available.length} /> Select all available</label>
        <table className="download-table">
          <thead><tr><th scope="col">Data</th><th scope="col">CSV</th><th scope="col">Raster / Shapefile</th></tr></thead>
          <tbody>
            {DATASETS.map(item => (
              <tr key={item.id} className={unavailable[item.id] ? "is-disabled" : ""}>
                <th scope="row">{item.label}<small>{unavailable[item.id] || item.detail}</small></th>
                {(["csv", item.formats.includes("shapefile") ? "shapefile" : "raster"] as Format[]).map(format => (
                  <td key={format}>{item.formats.includes(format)
                    ? <input type="checkbox" aria-label={`${item.label} ${format === "csv" ? "CSV" : format === "shapefile" ? "Shapefile" : "raster"}`}
                        checked={selection[item.id]?.includes(format) ?? false} disabled={busy || !!unavailable[item.id]} onChange={() => toggle(item.id, format)} />
                    : <span aria-hidden="true">–</span>}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        {progress && !error && <div className="download-progress"><progress max={100} value={progress.value ?? undefined} aria-label="Download progress" /><span role="status">{progress.label}{progress.value != null ? ` ${Math.round(progress.value)}%` : ""}</span></div>}
        {error && <p className="download-dialog-error" role="alert">{error}</p>}
        <footer>
          <button type="button" onClick={onClose} disabled={busy}>Cancel</button>
          <button type="button" className="primary" onClick={start} disabled={busy || !chosen.length}>{busy ? "Preparing…" : "Download ZIP"}</button>
        </footer>
      </section>
    </div>
  );
}
