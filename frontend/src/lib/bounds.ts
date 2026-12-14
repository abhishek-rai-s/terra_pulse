export type Box = [number, number, number, number];   // W,S,E,N (WGS84)
export function bboxFromInputs(v: string[]): { box?: Box; error?: string } {
  const n = v.map(Number);
  if (v.some(x => x.trim() === "") || n.some(Number.isNaN)) return { error: "Enter four numbers: west, south, east, north." };
  const [w, s, e, nn] = n;
  if (w < -180 || e > 180 || s < -90 || nn > 90) return { error: "Coordinates must be WGS84 lon (-180..180) / lat (-90..90)." };
  if (!(w < e && s < nn)) return { error: "West must be less than east, and south less than north." };
  return { box: [w, s, e, nn] };
}
export const boxPolygon = (b: Box) => ({ type: "Polygon" as const, coordinates: [[[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]], [b[0], b[1]]]] });
export const pad = (b: Box, f = 0.1): Box => { const dx = (b[2] - b[0]) * f, dy = (b[3] - b[1]) * f; return [b[0] - dx, b[1] - dy, b[2] + dx, b[3] + dy]; };
