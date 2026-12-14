/**
 * A small stand-in for CanvasRenderingContext2D that records vector drawing as SVG.
 *
 * The report maps draw their rasters (basemap tiles, thematic PNGs) on a real canvas and all their
 * vectors (AOI outline, boundaries, runoff lines, stations, labels) through this context, then stack
 * the SVG over the raster image. Vectors therefore stay sharp at any zoom and in the printed PDF.
 * Only the subset of the canvas API that report-static-map.ts uses is implemented.
 */

type State = {
  strokeStyle: string; fillStyle: string; lineWidth: number; globalAlpha: number;
  lineDash: number[]; lineDashOffset: number; lineCap: string; lineJoin: string;
  font: string; textAlign: string; textBaseline: string;
};

const ANCHOR: Record<string, string> = { center: "middle", left: "start", start: "start", right: "end", end: "end" };
const BASELINE: Record<string, string> = { middle: "central", top: "hanging", hanging: "hanging", bottom: "text-after-edge", alphabetic: "alphabetic" };

const n = (value: number) => (Math.round(value * 100) / 100).toString();
const escapeXml = (text: string) => text.replace(/[<>&"']/g, c => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;", "'": "&apos;" }[c]!));

export class SvgContext {
  strokeStyle = "#000"; fillStyle = "#000"; lineWidth = 1; globalAlpha = 1;
  lineDashOffset = 0; lineCap = "butt"; lineJoin = "miter";
  font = "10px sans-serif"; textAlign = "start"; textBaseline = "alphabetic";
  /** Raster-only canvas settings, accepted and ignored. */
  globalCompositeOperation = "source-over"; filter = "none";
  private lineDash: number[] = [];
  private path = "";
  private stack: State[] = [];
  private parts: string[] = [];
  private measurer: CanvasRenderingContext2D | null | undefined;

  constructor(readonly width: number, readonly height: number) {}

  save() {
    this.stack.push({
      strokeStyle: this.strokeStyle, fillStyle: this.fillStyle, lineWidth: this.lineWidth, globalAlpha: this.globalAlpha,
      lineDash: this.lineDash, lineDashOffset: this.lineDashOffset, lineCap: this.lineCap, lineJoin: this.lineJoin,
      font: this.font, textAlign: this.textAlign, textBaseline: this.textBaseline,
    });
  }
  restore() {
    const state = this.stack.pop();
    if (!state) return;
    const { lineDash, ...rest } = state;
    Object.assign(this, rest);
    this.lineDash = lineDash;
  }
  setLineDash(segments: number[]) { this.lineDash = [...segments]; }
  getLineDash() { return [...this.lineDash]; }

  beginPath() { this.path = ""; }
  moveTo(x: number, y: number) { this.path += `M${n(x)} ${n(y)}`; }
  lineTo(x: number, y: number) { this.path += `${this.path ? "L" : "M"}${n(x)} ${n(y)}`; }
  closePath() { if (this.path) this.path += "Z"; }
  rect(x: number, y: number, w: number, h: number) { this.path += `M${n(x)} ${n(y)}h${n(w)}v${n(h)}h${n(-w)}Z`; }
  arc(x: number, y: number, r: number, start = 0, end = Math.PI * 2) {
    if (Math.abs(end - start) >= Math.PI * 2 - 1e-9) {
      this.path += `M${n(x + r)} ${n(y)}A${n(r)} ${n(r)} 0 1 0 ${n(x - r)} ${n(y)}A${n(r)} ${n(r)} 0 1 0 ${n(x + r)} ${n(y)}Z`;
      return;
    }
    const [x1, y1, x2, y2] = [x + r * Math.cos(start), y + r * Math.sin(start), x + r * Math.cos(end), y + r * Math.sin(end)];
    const large = Math.abs(end - start) > Math.PI ? 1 : 0;
    this.path += `${this.path ? "L" : "M"}${n(x1)} ${n(y1)}A${n(r)} ${n(r)} 0 ${large} 1 ${n(x2)} ${n(y2)}`;
  }
  /** The map frame clips everything already (the SVG viewBox); nothing to record. */
  clip() {}

  private opacity() { return this.globalAlpha < 1 ? ` opacity="${n(this.globalAlpha)}"` : ""; }
  private strokeAttrs() {
    let attrs = ` stroke="${escapeXml(this.strokeStyle)}" stroke-width="${n(this.lineWidth)}"`;
    if (this.lineCap !== "butt") attrs += ` stroke-linecap="${this.lineCap}"`;
    if (this.lineJoin !== "miter") attrs += ` stroke-linejoin="${this.lineJoin}"`;
    if (this.lineDash.length) {
      attrs += ` stroke-dasharray="${this.lineDash.map(n).join(" ")}"`;
      if (this.lineDashOffset) attrs += ` stroke-dashoffset="${n(this.lineDashOffset)}"`;
    }
    return attrs;
  }
  fill(rule: "nonzero" | "evenodd" = "nonzero") {
    if (!this.path) return;
    this.parts.push(`<path d="${this.path}" fill="${escapeXml(this.fillStyle)}"${rule === "evenodd" ? ' fill-rule="evenodd"' : ""}${this.opacity()}/>`);
  }
  stroke() {
    if (!this.path) return;
    this.parts.push(`<path d="${this.path}" fill="none"${this.strokeAttrs()}${this.opacity()}/>`);
  }
  fillRect(x: number, y: number, w: number, h: number) {
    this.parts.push(`<rect x="${n(x)}" y="${n(y)}" width="${n(w)}" height="${n(h)}" fill="${escapeXml(this.fillStyle)}"${this.opacity()}/>`);
  }

  private text(text: string, x: number, y: number, paint: string) {
    const anchor = ANCHOR[this.textAlign] ?? "start", baseline = BASELINE[this.textBaseline] ?? "alphabetic";
    this.parts.push(`<text x="${n(x)}" y="${n(y)}" style="font:${escapeXml(this.font)}" text-anchor="${anchor}" dominant-baseline="${baseline}"${paint}${this.opacity()}>${escapeXml(text)}</text>`);
  }
  fillText(text: string, x: number, y: number) { this.text(text, x, y, ` fill="${escapeXml(this.fillStyle)}"`); }
  strokeText(text: string, x: number, y: number) { this.text(text, x, y, ` fill="none"${this.strokeAttrs()}`); }
  /** Real text metrics from an off-screen canvas; a rough estimate when none is available (tests). */
  measureText(text: string): { width: number } {
    if (this.measurer === undefined) {
      try { this.measurer = document.createElement("canvas").getContext("2d"); } catch { this.measurer = null; }
    }
    if (this.measurer && typeof this.measurer.measureText === "function") {
      this.measurer.font = this.font;
      const width = this.measurer.measureText(text)?.width;
      if (Number.isFinite(width)) return { width };
    }
    return { width: text.length * 11 };
  }

  /** The drawing as a standalone SVG document. */
  toSvg(): string {
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${this.width} ${this.height}" width="${this.width}" height="${this.height}">${this.parts.join("")}</svg>`;
  }
  toDataURL(): string { return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(this.toSvg())}`; }
  get isEmpty() { return this.parts.length === 0; }
}
