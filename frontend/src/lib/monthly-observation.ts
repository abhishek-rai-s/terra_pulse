/* A month has "no value" when it was not observed (no imagery, all pixels cloud-masked or not downloaded);
   it is a true zero when it was observed and nothing was detected. The two are drawn differently
   in both the dashboard and the report: unobserved runs become a shaded window, observed zeros a baseline stub. */
const NO_OBSERVATION_STATUSES = new Set(["not_downloaded", "no_imagery", "all_invalid", "invalid", "no_data"]);

function finite(value: unknown): number | null {
  const n = typeof value === "number" ? value : value == null || value === "" ? NaN : Number(value);
  return Number.isFinite(n) ? n : null;
}

export function isUnobserved(row: Record<string, any>, keyName: string): boolean {
  const observed = finite(row.observed_pct);
  return finite(row[keyName]) == null || NO_OBSERVATION_STATUSES.has(String(row.status ?? "")) || (observed != null && observed <= 0);
}

/** Collapse consecutive unobserved periods (months or seasons) into [first, last] windows on the x-axis key. */
export function unobservedWindows(rows: Array<Record<string, any>>, xKey = "month"): Array<[string, string]> {
  const windows: Array<[string, string]> = [];
  rows.forEach((row, index) => {
    if (!row.no_observation) return;
    if (index > 0 && rows[index - 1].no_observation) windows[windows.length - 1][1] = String(row[xKey]);
    else windows.push([String(row[xKey]), String(row[xKey])]);
  });
  return windows;
}
