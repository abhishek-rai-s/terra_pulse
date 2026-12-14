import { describe, it, expect } from "vitest";
import { reduce, initial, selfIntersects, DrawState, DrawEvent, Pt } from "./drawing";
import { bboxFromInputs, boxPolygon, pad } from "./bounds";

const P = (lng: number, lat: number, x = lng * 100, y = lat * 100): Pt => ({ lng, lat, x, y });
const run = (evs: DrawEvent[], s: DrawState = initial) => evs.reduce(reduce, s);

describe("rectangle", () => {
  it("drag creates a simple 5-point ring (large area, any direction)", () => {
    const s = run([{ t: "selectTool", tool: "rectangle" }, { t: "pointerDown", p: P(10, 5) }, { t: "pointerMove", p: P(20, 8) }, { t: "pointerMove", p: P(40, -30) }, { t: "pointerUp", p: P(40, -30) }]);
    expect(s.result!.coordinates[0]).toEqual([[10, -30], [40, -30], [40, 5], [10, 5], [10, -30]]);
    expect(selfIntersects(s.result!.coordinates[0].slice(0, -1))).toBe(false);
    expect(s.phase).toBe("idle");
  });
  it("preview updates continuously while dragging", () => {
    let s = run([{ t: "selectTool", tool: "rectangle" }, { t: "pointerDown", p: P(0, 0) }]);
    expect(s.phase).toBe("dragging");
    s = reduce(s, { t: "pointerMove", p: P(3, 3) }); expect(s.current!.lng).toBe(3);
    s = reduce(s, { t: "pointerMove", p: P(9, 9) }); expect(s.current!.lng).toBe(9);
  });
  it("does not start without the tool active", () => { expect(run([{ t: "pointerDown", p: P(0, 0) }]).phase).toBe("idle"); });
  it("accidental click is rejected with a message", () => {
    const s = run([{ t: "selectTool", tool: "rectangle" }, { t: "pointerDown", p: P(1, 1) }, { t: "pointerUp", p: P(1, 1) }]);
    expect(s.result).toBeUndefined(); expect(s.error).toMatch(/too small/); expect(s.tool).toBe("rectangle");
  });
  it("pointer cancel / interruption aborts cleanly and tool stays armed", () => {
    const s = run([{ t: "selectTool", tool: "rectangle" }, { t: "pointerDown", p: P(1, 1) }, { t: "pointerMove", p: P(5, 5) }, { t: "pointerCancel" }]);
    expect(s.phase).toBe("idle"); expect(s.result).toBeUndefined(); expect(s.tool).toBe("rectangle");
  });
  it("second pointerDown mid-drag is ignored", () => {
    const s = run([{ t: "selectTool", tool: "rectangle" }, { t: "pointerDown", p: P(1, 1) }, { t: "pointerDown", p: P(9, 9) }]);
    expect(s.start!.lng).toBe(1);
  });
});

describe("polygon", () => {
  const sq = [P(0, 0), P(10, 0), P(10, 10), P(5, 14), P(0, 10)];
  it("supports more than three vertices and finishes via button", () => {
    let s = run([{ t: "selectTool", tool: "polygon" }, ...sq.map(p => ({ t: "click", p }) as DrawEvent)]);
    expect(s.vertices).toHaveLength(5); expect(s.phase).toBe("drawing");   // does NOT stop after 3
    s = reduce(s, { t: "finish" });
    expect(s.result!.coordinates[0]).toHaveLength(6);                       // 5 vertices + closing point
    expect(s.result!.coordinates[0][0]).toEqual(s.result!.coordinates[0][5]);
  });
  it("double-click finishes without adding stray vertices", () => {
    const last = P(0, 10);
    // browsers emit click, click, dblclick at the same pixel
    const s = run([{ t: "selectTool", tool: "polygon" }, ...sq.slice(0, 4).map(p => ({ t: "click", p }) as DrawEvent),
      { t: "click", p: last }, { t: "click", p: { ...last, x: last.x + 1 } }, { t: "dblClick", p: last }]);
    expect(s.result!.coordinates[0]).toHaveLength(6);
  });
  it("finish with <3 vertices errors and keeps drawing", () => {
    const s = run([{ t: "selectTool", tool: "polygon" }, { t: "click", p: P(0, 0) }, { t: "click", p: P(5, 5) }, { t: "finish" }]);
    expect(s.error).toMatch(/at least 3/); expect(s.phase).toBe("drawing"); expect(s.vertices).toHaveLength(2);
  });
  it("rejects self-intersecting outline but lets the user continue", () => {
    let s = run([{ t: "selectTool", tool: "polygon" }, ...[P(0, 0), P(10, 10), P(10, 0), P(0, 10)].map(p => ({ t: "click", p }) as DrawEvent), { t: "finish" }]);
    expect(s.error).toMatch(/cross/); expect(s.result).toBeUndefined();
    s = reduce(s, { t: "click", p: P(-5, 5) }); expect(s.vertices).toHaveLength(5);
  });
  it("cancel clears; hover tracked for the rubber-band preview", () => {
    let s = run([{ t: "selectTool", tool: "polygon" }, { t: "click", p: P(0, 0) }, { t: "pointerMove", p: P(3, 3) }]);
    expect(s.hover!.lng).toBe(3);
    s = reduce(s, { t: "cancel" }); expect(s.vertices).toHaveLength(0); expect(s.phase).toBe("idle"); expect(s.tool).toBe("polygon");
  });
  it("clicks are ignored unless the polygon tool is active", () => { expect(run([{ t: "click", p: P(0, 0) }]).vertices).toHaveLength(0); });
});

describe("tool switching", () => {
  it("discards in-progress shapes and works afterwards", () => {
    let s = run([{ t: "selectTool", tool: "polygon" }, { t: "click", p: P(0, 0) }, { t: "click", p: P(5, 0) }, { t: "selectTool", tool: "rectangle" }]);
    expect(s.vertices).toHaveLength(0); expect(s.tool).toBe("rectangle");
    s = run([{ t: "pointerDown", p: P(0, 0) }, { t: "pointerUp", p: P(4, 4) }], s); expect(s.result).toBeDefined();
    s = run([{ t: "consume" }, { t: "selectTool", tool: "polygon" }, ...[P(0, 0), P(4, 0), P(4, 4), P(0, 4)].map(p => ({ t: "click", p }) as DrawEvent), { t: "finish" }], s);
    expect(s.result!.coordinates[0]).toHaveLength(5);
  });
});

describe("geometry + bounds helpers", () => {
  it("selfIntersects", () => {
    expect(selfIntersects([[0, 0], [4, 0], [4, 4], [0, 4]])).toBe(false);
    expect(selfIntersects([[0, 0], [4, 4], [4, 0], [0, 4]])).toBe(true);
  });
  it("manual bbox validation", () => {
    expect(bboxFromInputs(["14", "41", "14.1", "41.1"]).box).toEqual([14, 41, 14.1, 41.1]);
    expect(bboxFromInputs(["14", "41", "13", "41.1"]).error).toMatch(/less than/);
    expect(bboxFromInputs(["", "41", "13", "41.1"]).error).toMatch(/four numbers/);
    expect(bboxFromInputs(["14", "41", "190", "42"]).error).toMatch(/WGS84/);
  });
  it("boxPolygon is a closed simple ring; pad grows the box", () => {
    const p = boxPolygon([1, 2, 3, 4]); expect(p.coordinates[0]).toHaveLength(5); expect(p.coordinates[0][0]).toEqual(p.coordinates[0][4]); expect(selfIntersects(p.coordinates[0].slice(0, -1))).toBe(false);
    expect(pad([0, 0, 10, 10], 0.1)).toEqual([-1, -1, 11, 11]);
  });
});
