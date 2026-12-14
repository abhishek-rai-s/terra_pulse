import { createContext } from "react";
import type { ReportMapContext } from "./report-static-map";

export type MapBasemap = { url: string; attribution: string; max_zoom?: number; subdomains?: string };
export type MapResources = {
  context: ReportMapContext | null;
  basemap: MapBasemap | null;
  osmBasemap: MapBasemap | null;
  error: string;
};
export const ReportMapResources = createContext<MapResources>({ context: null, basemap: null, osmBasemap: null, error: "" });
