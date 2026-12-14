import { describe, expect, it } from "vitest";
import { flowArrowCandidates, placeFlowSymbols, type FlowArrowCandidate, type FlowConfluenceCandidate, type PlacedFlowSymbol } from "./lib/flow-symbol-placement";

const symbolExtent = (symbol: PlacedFlowSymbol) => symbol.kind === "arrow" ? symbol.size : symbol.radius;

describe("flow symbol placement", () => {
  it("places directional arrows along projected paths within the viewport", () => {
    const arrows = flowArrowCandidates([{ x: 0, y: 0 }, { x: 0, y: 200 }], "river", 0, 10, 4,
      { minX: -10, minY: 0, maxX: 10, maxY: 150 });
    expect(arrows.map(arrow => [arrow.x, arrow.y])).toEqual([[0, 18], [0, 118]]);
    expect(arrows.every(arrow => arrow.angle === Math.PI / 2)).toBe(true);
    expect(flowArrowCandidates([{ x: 0, y: 0 }, { x: 0, y: 0 }], "river", 0, 10, 4,
      { minX: -10, minY: -10, maxX: 10, maxY: 10 })).toEqual([]);
  });

  it("keeps all symbols separated and only places true merge nodes", () => {
    const arrows: FlowArrowCandidate[] = [
      { id: "major-1", corridorId: "major", x: 200, y: 100, size: 4, value: 10, corridorValue: 10, angle: 0, order: 0 },
      { id: "major-2", corridorId: "major", x: 250, y: 100, size: 4, value: 10, corridorValue: 10, angle: 0, order: 1 },
      { id: "major-3", corridorId: "major", x: 270, y: 100, size: 4, value: 10, corridorValue: 10, angle: 0, order: 2 },
      { id: "tributary", corridorId: "tributary", x: 100, y: 100, size: 4, value: 2, corridorValue: 2, angle: 0, order: 0 },
    ];
    const confluences: FlowConfluenceCandidate[] = [
      { id: "strong-merge", x: 100, y: 100, radius: 5, value: 10, significance: 10, inflowingCells: 2 },
      { id: "weak-merge", x: 111, y: 100, radius: 5, value: 5, significance: 5, inflowingCells: 2 },
      { id: "not-a-merge", x: 170, y: 100, radius: 5, value: 3, significance: 1, inflowingCells: 1 },
      { id: "separate-merge", x: 145, y: 100, radius: 5, value: 3, significance: 3, inflowingCells: 3 },
    ];

    const placed = placeFlowSymbols(arrows, confluences, { minX: 0, minY: 0, maxX: 400, maxY: 300 });
    const circles = placed.filter((symbol): symbol is Extract<PlacedFlowSymbol, { kind: "confluence" }> =>
      symbol.kind === "confluence");
    const acceptedArrows = placed.filter((symbol): symbol is Extract<PlacedFlowSymbol, { kind: "arrow" }> =>
      symbol.kind === "arrow");

    expect(circles.map(symbol => symbol.id)).toEqual(["strong-merge", "separate-merge"]);
    expect(placed.some(symbol => symbol.id === "not-a-merge")).toBe(false);
    for (const arrow of acceptedArrows) {
      for (const confluence of circles) {
        expect(Math.hypot(arrow.x - confluence.x, arrow.y - confluence.y))
          .toBeGreaterThanOrEqual(arrow.size + confluence.radius + 6);
      }
    }
    for (let first = 0; first < placed.length; first++) {
      for (let second = first + 1; second < placed.length; second++) {
        const a = placed[first];
        const b = placed[second];
        const separation = Math.hypot(a.x - b.x, a.y - b.y);
        const gap = a.kind === b.kind ? a.kind === "arrow" ? 4 : 5 : 6;
        const minimum = symbolExtent(a) + symbolExtent(b) + gap;
        expect(separation).toBeGreaterThanOrEqual(minimum);
      }
    }
  });
});
