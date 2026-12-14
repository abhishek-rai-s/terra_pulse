import { CLIMATE_CHART_COLORS } from "./report-palette";

/** The same monthly temperature series are rendered by the panel and report. */
export const CLIMATE_TEMPERATURE_SERIES = [
  { key: "temperature_c", label: "Daily mean average", color: CLIMATE_CHART_COLORS.temperatureMean, width: 2 },
  { key: "temperature_max_c", label: "Daily maximum average", color: CLIMATE_CHART_COLORS.temperatureMaximum, width: 1.5 },
  { key: "temperature_min_c", label: "Daily minimum average", color: CLIMATE_CHART_COLORS.temperatureMinimum, width: 1.5 },
] as const;

export const SOIL_MOISTURE_DEPTH_SERIES = [
  { key: "soil_moisture_0_7cm", label: "0–7 cm", color: "#8c510a" },
  { key: "soil_moisture_7_28cm", label: "7–28 cm", color: "#5ab4ac" },
  { key: "soil_moisture_28_100cm", label: "28–100 cm", color: "#01665e" },
] as const;

