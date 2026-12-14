/** Pure drawing state machine for AOI creation. No Leaflet/DOM dependencies, so it is unit-testable.
 *  Rectangle: pointerDown -> pointerMove* -> pointerUp.  Polygon: click* -> (dblClick | finish).  */
export type Tool = "none" | "rectangle" | "polygon";
export interface Pt { lat: number; lng: number; x: number; y: number }  // x,y = screen pixels (for double-click de-duplication)
export interface Poly { type: "Polygon"; coordinates: number[][][] }
export interface DrawState {
  tool: Tool; phase: "idle" | "dragging" | "drawing";
  start?: Pt; current?: Pt; vertices: Pt[]; hover?: Pt;
  result?: Poly; error?: string;
}
export type DrawEvent =
  | { t: "selectTool"; tool: Tool } | { t: "pointerDown"; p: Pt } | { t: "pointerMove"; p: Pt }
  | { t: "pointerUp"; p: Pt } | { t: "pointerCancel" } | { t: "click"; p: Pt } | { t: "dblClick"; p: Pt }
  | { t: "finish" } | { t: "cancel" } | { t: "consume" };

const MIN_RECT_DEG = 1e-5;       // smaller drags are treated as accidental clicks
const DUP_CLICK_PX = 4;          // the 2nd click of a double-click lands within this distance
export const initial: DrawState = { tool: "none", phase: "idle", vertices: [] };

const segInt = (a: number[], b: number[], c: number[], d: number[]) => {
  const o = (p: number[], q: number[], r: number[]) => Math.sign((q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]));
  const on = (p: number[], q: number[], r: number[]) => Math.min(p[0], q[0]) <= r[0] && r[0] <= Math.max(p[0], q[0]) && Math.min(p[1], q[1]) <= r[1] && r[1] <= Math.max(p[1], q[1]);
  const o1 = o(a, b, c), o2 = o(a, b, d), o3 = o(c, d, a), o4 = o(c, d, b);
  if (o1 !== o2 && o3 !== o4) return true;
  return (o1 === 0 && on(a, b, c)) || (o2 === 0 && on(a, b, d)) || (o3 === 0 && on(c, d, a)) || (o4 === 0 && on(c, d, b));
};
/** True if any two non-adjacent edges of the closed ring cross or touch. */
export function selfIntersects(ring: number[][]): boolean {
  const n = ring.length;
  for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) {
    if (j === i + 1 || (i === 0 && j === n - 1)) continue;
    if (segInt(ring[i], ring[(i + 1) % n], ring[j], ring[(j + 1) % n])) return true;
  }
  return false;
}
const ll = (p: Pt) => [p.lng, p.lat];
const dist = (a: Pt, b: Pt) => Math.hypot(a.x - b.x, a.y - b.y);
export const rectPolygon = (a: Pt, b: Pt): Poly => {
  const w = Math.min(a.lng, b.lng), e = Math.max(a.lng, b.lng), s = Math.min(a.lat, b.lat), n = Math.max(a.lat, b.lat);
  return { type: "Polygon", coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]] };   // counter-clockwise, always simple
};

export function reduce(s: DrawState, ev: DrawEvent): DrawState {
  switch (ev.t) {
    case "selectTool":   // switching tools discards any in-progress shape: no stale state leaks between tools
      return { ...initial, tool: ev.tool };
    case "cancel": case "pointerCancel":
      return { ...initial, tool: s.tool };
    case "consume":
      return { ...initial };
    case "pointerDown":
      if (s.tool !== "rectangle" || s.phase !== "idle") return s;
      return { ...s, phase: "dragging", start: ev.p, current: ev.p, error: undefined, result: undefined };
    case "pointerMove":
      if (s.phase === "dragging") return { ...s, current: ev.p };
      if (s.phase === "drawing") return { ...s, hover: ev.p };
      return s;
    case "pointerUp": {
      if (s.tool !== "rectangle" || s.phase !== "dragging" || !s.start) return s;
      if (Math.abs(ev.p.lng - s.start.lng) < MIN_RECT_DEG || Math.abs(ev.p.lat - s.start.lat) < MIN_RECT_DEG)
        return { ...initial, tool: "rectangle", error: "Rectangle too small — drag across the map." };
      return { ...initial, result: rectPolygon(s.start, ev.p) };
    }
    case "click": {
      if (s.tool !== "polygon") return s;
      const last = s.vertices[s.vertices.length - 1];
      if (last && dist(last, ev.p) < DUP_CLICK_PX) return s;       // 2nd click of a double-click, or a jittery repeat
      return { ...s, phase: "drawing", vertices: [...s.vertices, ev.p], error: undefined, hover: ev.p };
    }
    case "dblClick": case "finish": {
      if (s.tool !== "polygon" || s.phase !== "drawing") return s;
      // a dblclick's own clicks were already de-duplicated, so no vertex is added here
      if (s.vertices.length < 3) return { ...s, error: `Need at least 3 vertices (have ${s.vertices.length}).` };
      const ring = [...s.vertices.map(ll), ll(s.vertices[0])];
      if (selfIntersects(ring.slice(0, -1))) return { ...s, error: "Polygon edges cross each other. Press Esc to redraw, or keep clicking to adjust the outline." };
      return { ...initial, result: { type: "Polygon", coordinates: [ring] } };
    }
  }
}
