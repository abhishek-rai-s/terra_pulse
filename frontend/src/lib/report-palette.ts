/** Shared semantic colours used by analysis panels and the printable report. */
export const SEASON_PALETTES = {
  groundwater: { WN: "#245c45", SM: "#27a69a", MO: "#6f9f72", PM: "#9a725b" },
  vegetation: { WN: "#245c45", SM: "#27a69a", MO: "#6f9f72", PM: "#9ab78b" },
  water: { WN: "#075985", SM: "#0284c7", MO: "#38bdf8", PM: "#7dd3fc" },
} as const;

export const VEGETATION_INTENSITY = [
  { key: "no_season_km2", label: "No season", color: "#d9c99d" },
  { key: "single_season_km2", label: "Single season", color: "#c7dfa3" },
  { key: "double_seasons_km2", label: "Double seasons", color: "#8fbd68" },
  { key: "triple_seasons_km2", label: "Triple seasons", color: "#4b965e" },
  { key: "all_year_km2", label: "All year", color: "#185c3a" },
  { key: "no_data_km2", label: "No data", color: "#d5dad7" },
] as const;

export const WATER_INTENSITY = [
  { key: "intensity_0_km2", label: "No seasons", color: "#d9c99d" },
  { key: "intensity_1_km2", label: "Single season", color: "#c6dbef" },
  { key: "intensity_2_km2", label: "Double seasons", color: "#6baed6" },
  { key: "intensity_3_km2", label: "Triple seasons", color: "#2171b5" },
  { key: "intensity_4_km2", label: "All Year", color: "#08306b" },
  { key: "no_data_km2", label: "No data", color: "#d5dad7" },
] as const;

export const VEGETATION_MONTHLY_COVERAGE = {
  high: { label: ">90% AOI coverage", color: "#245c45" },
  partial: { label: "Some coverage (<90%)", color: "#d9c99d" },
  none: { label: "No valid observations", color: "#aeb7b1" },
} as const;
export const WATER_MONTHLY_COVERAGE = {
  high: { label: ">90% AOI coverage", color: "#075985" },
  partial: { label: "Some coverage (<90%)", color: "#38bdf8" },
  none: { label: "No valid observations", color: "#cbd5e1" },
} as const;

export const TWI_THRESHOLD_COLORS = ["#6baed6", "#2171b5", "#08306b"] as const;
export const CLIMATE_CHART_COLORS = {
  rainfall: "#2586a6",
  temperatureMean: "#c87943",
  temperatureMaximum: "#c75447",
  temperatureMinimum: "#5486b3",
  soilMoisture: "#5b8f61",
} as const;
export const groundwaterStationColor = (index: number) => `hsl(${(index * 67) % 360} 42% 52%)`;
