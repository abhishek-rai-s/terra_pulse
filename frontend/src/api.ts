import { CLIMATE_PARAMETERS } from "./climatology/parameters";

export class ApiError extends Error { constructor(public code: string, message: string, public http: number) { super(message); } }
async function parse(r: Response) {
  if (r.ok) return r;
  let code = "error", msg = `Request failed (${r.status})`;
  try { const j = await r.json(); const d = j.detail; if (d && typeof d === "object" && !Array.isArray(d)) { code = d.code ?? code; msg = d.message ?? msg; } else if (Array.isArray(d)) { code = "invalid_request"; msg = "Invalid input: " + d.map((x: any) => (x.loc || []).slice(-1) + " " + x.msg).join("; "); } } catch { /* non-JSON */ }
  throw new ApiError(code, msg, r.status);
}
export async function get<T = any>(path: string): Promise<T> { return (await parse(await fetch(path))).json(); }
export async function searchPlaces<T = any>(query: string): Promise<T> {
  return (await parse(await fetch(`/api/geocode?q=${encodeURIComponent(query)}`))).json();
}
export async function post<T = any>(path: string, body?: unknown): Promise<T> {
  return (await parse(await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) }))).json();
}
export async function analyzeClimate<T = any>(body: { geometry: unknown; start_date: string; end_date: string; run_id?: string }): Promise<T> {
  const precipitation = CLIMATE_PARAMETERS.find(parameter => parameter.id === "precipitation");
  return post<T>(precipitation?.endpoint ?? "/api/climatology/open-meteo", body);
}
export async function upload<T = any>(path: string, file: File): Promise<T> {
  const f = new FormData(); f.append("file", file); return (await parse(await fetch(path, { method: "POST", body: f }))).json();
}
async function imagePreview(path: string, options?: RequestInit) {
  const r = await parse(await fetch(path, options)); const blob = await r.blob();
  return { url: URL.createObjectURL(blob), bounds: JSON.parse(r.headers.get("X-Bounds")!) as [[number, number], [number, number]], legend: JSON.parse(r.headers.get("X-Legend")!) };
}
export async function preview(id: string, layer: string) {
  return imagePreview(`/api/analyses/${id}/preview?layer=${encodeURIComponent(layer)}`);
}
export async function terrainPreview(id: string, layer: string) {
  return imagePreview(`/api/terrain/analyses/${id}/preview?layer=${encodeURIComponent(layer)}`, { cache: "no-store" });
}
export async function areaProfilePreview(id: string, year: number, classCode: number | null = null) {
  const params = new URLSearchParams({ year: String(year) });
  if (classCode != null) params.set("class_code", String(classCode));
  return imagePreview(`/api/area-profiles/${id}/preview?${params}`);
}
export async function downloadBundle(body: unknown, onProgress?: (received: number, total: number) => void): Promise<Blob> {
  const response = await parse(await fetch("/api/downloads", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }));
  const total = Number(response.headers.get("Content-Length") ?? 0);
  if (!response.body || !onProgress) return response.blob();
  const reader = response.body.getReader(); const chunks: Uint8Array[] = []; let received = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value); received += value.length; onProgress(received, total);
  }
  return new Blob(chunks as BlobPart[], { type: "application/zip" });
}

export async function downloadReportPdf(body: unknown): Promise<{ blob: Blob; filename: string | null }> {
  const response = await parse(await fetch("/api/reports/pdf", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }));
  const disposition = response.headers.get("Content-Disposition") ?? "";
  // Non-ASCII names (e.g. Hindi site names) arrive only in the RFC 5987 filename* form.
  const encoded = disposition.match(/filename\*=utf-8''([^;]+)/i)?.[1];
  let filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] ?? null;
  if (encoded) { try { filename = decodeURIComponent(encoded); } catch { /* keep plain filename */ } }
  return { blob: await response.blob(), filename };
}

