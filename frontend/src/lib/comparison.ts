export function previousYearPeriod(kind: string, period: string): string {
  if (kind === "class" || kind === "season") {
    const match = /^(\d{4})-(.+)$/.exec(period);
    if (match) return `${Number(match[1]) - 1}-${match[2]}`;
  } else if (kind === "annual" && /^\d{4}$/.test(period)) {
    return String(Number(period) - 1);
  }
  return "";
}

export function comparisonLeftCandidates(kind: string, periods: string[], rightPeriod: string): string[] {
  const rightIndex = periods.indexOf(rightPeriod);
  if (rightIndex < 0) return [];
  const earlier = periods.slice(0, rightIndex);
  const slot = (period: string) => kind === "annual" ? "" : period.replace(/^\d{4}-/, "");
  const sameSlot = earlier.filter(period => slot(period) === slot(rightPeriod));
  return [...new Set([...sameSlot, ...earlier])].filter(period => period && period !== rightPeriod);
}

export async function findAvailablePeriod(
  candidates: string[],
  isAvailable: (period: string) => Promise<boolean>,
): Promise<string> {
  for (const period of candidates) {
    if (await isAvailable(period)) return period;
  }
  return "";
}
