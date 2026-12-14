// Single source of truth for administrative boundary symbology.
// The map layers and the legend both read from here; edit a value and refresh.
export type BoundaryLineType = "solid" | "dot" | "dash";

export interface BoundaryStyle {
  label: string;
  color: string;
  width: number; // CSS pixels
  opacity: number; // 0-1
  lineType: BoundaryLineType;
}

// Ordered coarsest to finest; also the legend order.
export const BOUNDARY_STYLES: Record<string, BoundaryStyle> = {
  country: { label: "Country", color: "#f02011", width: 2.5, opacity: 0.9, lineType: "solid" },
  states: { label: "State", color: "#c4805a", width: 2.5, opacity: 0.6, lineType: "solid" },
  districts: { label: "District", color: "#6f9bc4", width: 1.8, opacity: 0.55, lineType: "solid" },
  subdistricts: { label: "Sub-district", color: "#8a5a1c", width: 1.2, opacity: 1, lineType: "dash" },
  villages: { label: "Village", color: "#6b6b6b", width: 0.8, opacity: 0.85, lineType: "dot" },
};

export const BOUNDARY_LEVELS = Object.keys(BOUNDARY_STYLES);

// Colour of the hovered or selected shape.
export const BOUNDARY_HIGHLIGHT = "#e27616";

// Zoom scaling: [zoom, fraction of the full width]. Each style's `width` is reached at the last
// stop; below the first stop the first fraction applies. Use [[0, 1]] for constant widths.
export const WIDTH_ZOOM_STOPS: [number, number][] = [
  [4, 0.25],
  [8, 0.5],
  [12, 1],
];

// Dash lengths are multiples of the line width (MapLibre line-dasharray).
export const DASH_ARRAYS: Record<Exclude<BoundaryLineType, "solid">, number[]> = {
  dot: [1, 2],
  dash: [4, 4],
};

export const CSS_LINE_TYPES: Record<BoundaryLineType, "solid" | "dotted" | "dashed"> = {
  solid: "solid",
  dot: "dotted",
  dash: "dashed",
};
