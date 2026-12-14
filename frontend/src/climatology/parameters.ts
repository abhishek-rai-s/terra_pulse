import { CLIMATE_CHART_COLORS } from "../lib/report-palette";

export type ClimateParameter = {
  id: string;
  label: string;
  available: boolean;
  endpoint: string | null;
  unit: string;
  chart: { valueKey: string; label: string; color: string };
  summaryMetrics: string[];
  mapLayer: { id: string; label: string } | null;
  methodology: string;
};

// Parameter-specific configuration keeps the navigation open to future layers.
export const CLIMATE_PARAMETERS: ClimateParameter[] = [
  {
    id: "precipitation", label: "Rainfall", available: true,
    endpoint: "/api/climatology/open-meteo", unit: "mm/month",
    chart: { valueKey: "precipitation_mm", label: "AOI mean rainfall", color: CLIMATE_CHART_COLORS.rainfall },
    summaryMetrics: ["total_precipitation_mm", "monthly_mean_mm", "wettest_period_mm"],
    mapLayer: { id: "climate-precipitation", label: "Mean Annual Precipitation" },
    methodology: "Open-Meteo ERA5 daily precipitation is summed to monthly totals; complete annual totals are averaged for the map.",
  },
  {
    id: "temperature", label: "Temperature", available: true,
    endpoint: "/api/climatology/open-meteo", unit: "°C",
    chart: { valueKey: "temperature_c", label: "AOI mean 2 m temperature", color: CLIMATE_CHART_COLORS.temperatureMean },
    summaryMetrics: ["annual_mean_temperature_c", "monthly_mean_temperature_c", "warmest_month_c"],
    mapLayer: { id: "climate-temperature", label: "Mean Temperature" },
    methodology: "Open-Meteo ERA5-Land daily mean, maximum and minimum temperatures are averaged arithmetically; the map shows the daily mean over the selected date range.",
  },
  {
    id: "soil_moisture", label: "Soil Moisture", available: true,
    endpoint: "/api/climatology/open-meteo", unit: "m³/m³",
    chart: { valueKey: "soil_moisture_0_100cm_mean", label: "AOI mean soil moisture", color: CLIMATE_CHART_COLORS.soilMoisture },
    summaryMetrics: ["profile_average", "surface_average", "deep_average"],
    mapLayer: null,
    methodology: "Open-Meteo ERA5-Land daily mean volumetric soil moisture. The profile uses three distinct layers; the 0–100 cm mean is reported separately.",
  },
];
