export interface FlowArrowCandidate {
  id: string;
  corridorId: string;
  x: number;
  y: number;
  size: number;
  value: number;
  corridorValue: number;
  angle: number;
  order: number;
}

export interface FlowConfluenceCandidate {
  id: string;
  x: number;
  y: number;
  radius: number;
  value: number;
  significance: number;
  inflowingCells: number;
}

export type PlacedFlowSymbol =
  | (FlowArrowCandidate & { kind: "arrow" })
  | (FlowConfluenceCandidate & { kind: "confluence" });

export interface SymbolViewport {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
}

export function flowArrowCandidates(
  points: Array<{ x: number; y: number }>, corridorId: string, pathIndex: number,
  value: number, size: number, limits: SymbolViewport,
): FlowArrowCandidate[] {
  const candidates: FlowArrowCandidate[] = [];
  if (points.length < 2) return candidates;
  const lengths = points.slice(1).map((point, index) => Math.hypot(point.x - points[index].x, point.y - points[index].y));
  const total = lengths.reduce((sum, length) => sum + length, 0);
  if (total <= 0) return candidates;
  const targets: number[] = [];
  if (total < 60) targets.push(total / 2);
  else for (let target = 18; target < total; target += 100) targets.push(target);
  let segment = 0, startDistance = 0;
  for (const [order, target] of targets.entries()) {
    while (segment < lengths.length - 1 && startDistance + lengths[segment] <= target)
      startDistance += lengths[segment++];
    const length = lengths[segment];
    if (!length) continue;
    const from = points[segment], to = points[segment + 1];
    const fraction = Math.max(0, Math.min(1, (target - startDistance) / length));
    const x = from.x + (to.x - from.x) * fraction, y = from.y + (to.y - from.y) * fraction;
    if (x < limits.minX || x > limits.maxX || y < limits.minY || y > limits.maxY) continue;
    candidates.push({ id: `${corridorId}:${pathIndex}:${order}`, corridorId, x, y, size, value,
      corridorValue: value, angle: Math.atan2(to.y - from.y, to.x - from.x), order });
  }
  return candidates;
}

const GRID_SIZE = 32;
const CONFLUENCE_GAP = 5;
const ARROW_GAP = 4;
const ARROW_CONFLUENCE_GAP = 6;
const MIN_CORRIDOR_ARROW_SPACING = 60;

class SpatialGrid<T extends { x: number; y: number }> {
  private readonly cells = new Map<string, T[]>();

  add(item: T) {
    const key = this.key(item.x, item.y);
    const cell = this.cells.get(key);
    if (cell) cell.push(item);
    else this.cells.set(key, [item]);
  }

  near(x: number, y: number, radius: number): T[] {
    const minCol = Math.floor((x - radius) / GRID_SIZE);
    const maxCol = Math.floor((x + radius) / GRID_SIZE);
    const minRow = Math.floor((y - radius) / GRID_SIZE);
    const maxRow = Math.floor((y + radius) / GRID_SIZE);
    const found: T[] = [];
    for (let row = minRow; row <= maxRow; row++) {
      for (let col = minCol; col <= maxCol; col++) {
        const cell = this.cells.get(`${col}:${row}`);
        if (cell) found.push(...cell);
      }
    }
    return found;
  }

  private key(x: number, y: number) {
    return `${Math.floor(x / GRID_SIZE)}:${Math.floor(y / GRID_SIZE)}`;
  }
}

function distance(a: { x: number; y: number }, b: { x: number; y: number }) {
  return Math.hypot(a.x - b.x, a.y - b.y);
}

function isInsideViewport(point: { x: number; y: number }, viewport: SymbolViewport) {
  return point.x >= viewport.minX && point.x <= viewport.maxX &&
    point.y >= viewport.minY && point.y <= viewport.maxY;
}

export function placeFlowSymbols(
  arrows: FlowArrowCandidate[],
  confluences: FlowConfluenceCandidate[],
  viewport: SymbolViewport,
): PlacedFlowSymbol[] {
  const validConfluences = confluences
    .filter(candidate => candidate.inflowingCells >= 2 && isInsideViewport(candidate, viewport))
    .sort((a, b) => b.significance - a.significance || a.id.localeCompare(b.id));
  const validArrows = arrows
    .filter(candidate => isInsideViewport(candidate, viewport))
    .sort((a, b) => b.corridorValue - a.corridorValue ||
      a.order - b.order || a.id.localeCompare(b.id));
  const maxRadius = validConfluences.reduce((maximum, item) => Math.max(maximum, item.radius), 0);
  const maxArrowSize = validArrows.reduce((maximum, item) => Math.max(maximum, item.size), 0);
  const confluenceGrid = new SpatialGrid<FlowConfluenceCandidate>();
  const arrowGrid = new SpatialGrid<FlowArrowCandidate>();
  const accepted: PlacedFlowSymbol[] = [];
  for (const candidate of validConfluences) {
    const collides = confluenceGrid.near(candidate.x, candidate.y, candidate.radius + maxRadius + CONFLUENCE_GAP)
      .some(other => distance(candidate, other) < candidate.radius + other.radius + CONFLUENCE_GAP);
    if (collides) continue;
    confluenceGrid.add(candidate);
    accepted.push({ ...candidate, kind: "confluence" });
  }

  const previousArrowByCorridor = new Map<string, FlowArrowCandidate>();
  for (const candidate of validArrows) {
    const confluenceCollision = confluenceGrid.near(candidate.x, candidate.y, candidate.size + maxRadius + ARROW_CONFLUENCE_GAP)
      .some(other => distance(candidate, other) < candidate.size + other.radius + ARROW_CONFLUENCE_GAP);
    if (confluenceCollision) continue;
    const arrowCollision = arrowGrid.near(candidate.x, candidate.y, candidate.size + maxArrowSize + ARROW_GAP)
      .some(other => distance(candidate, other) < candidate.size + other.size + ARROW_GAP);
    if (arrowCollision) continue;
    const previous = previousArrowByCorridor.get(candidate.corridorId);
    if (previous && distance(candidate, previous) < MIN_CORRIDOR_ARROW_SPACING) continue;
    arrowGrid.add(candidate);
    previousArrowByCorridor.set(candidate.corridorId, candidate);
    accepted.push({ ...candidate, kind: "arrow" });
  }
  return accepted;
}
