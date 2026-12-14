/** Every dataset and document TerraPulse cites, read from config/references.json (shared with the backend). */
import data from "../../../config/references.json";

export type DatasetSource = { name: string; url?: string; data_url?: string; aliases?: string[]; attribution?: string; attribution_url?: string };
type LiteratureSource = { text: string; cite?: string; name?: string; url?: string };

type DatasetId = keyof typeof data.datasets;

export const DATASETS: Record<DatasetId, DatasetSource> = data.datasets;
/** Keyed literature; entries with `cite` are quoted in report prose. */
export const LITERATURE = data.literature;

/** Credit lines under report figures, resolved to the dataset link. */
export const REPORT_CREDITS = Object.fromEntries(Object.entries(data.report_credits).map(([key, credit]) =>
  [key, { label: credit.label, url: DATASETS[credit.source as DatasetId].url }])) as Record<keyof typeof data.report_credits, { label: string; url?: string }>;

/** Literature ids a dashboard module lists as its sources (soil and aquifer guidance documents). */
export const MODULE_LITERATURE_IDS = new Set(Object.values(data.module_sources).flat().filter(id => id in data.literature));

export type ResolvedSource =
  | { kind: "dataset"; id: string; name: string; url?: string }
  | { kind: "literature"; id: string; name: string; text: string; url?: string };

/** Find a source by id, name or alias, as the backend reports it. */
export function findSource(idOrName: string): ResolvedSource | undefined {
  for (const [id, item] of Object.entries(DATASETS) as [string, DatasetSource][]) {
    if (id === idOrName || item.name === idOrName || item.aliases?.includes(idOrName)) return { kind: "dataset", id, name: item.name, url: item.url };
  }
  for (const [id, item] of Object.entries(LITERATURE) as [string, LiteratureSource][]) {
    if (id === idOrName || item.name === idOrName) return { kind: "literature", id, name: item.name ?? item.cite ?? id, text: item.text, url: item.url };
  }
  return undefined;
}
