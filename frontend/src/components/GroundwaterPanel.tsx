import { DATASETS } from "../lib/references";
import { useEffect, useMemo, useRef, useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, Line, LineChart, ResponsiveContainer, XAxis, YAxis } from "recharts";
import type { YAxisTickContentProps } from "recharts";
import { post } from "../api";
import { axisTickNumber, chartXAxisLabel, chartYAxisLabel } from "../lib/format";
import ExpandableChart from "./ExpandableChart";
import ChartTooltip from "./ChartTooltip";
import type { GroundwaterStationPoint } from "./MapView";
import { SEASON_PALETTES, groundwaterStationColor } from "../lib/report-palette";
import { groundwaterAxis, monthIndex, monthLabel, monthTimeAxis, splitSeriesAtGaps } from "../lib/groundwater-axis";
export { dataExtent, groundwaterAxis } from "../lib/groundwater-axis";

type Row = { month: string; groundwater_elevation_idw: number | null; stations_used: number; selection_radius_km: number | null; confidence: string };
type Station = { station_id: string; station_code: string; station_name: string; agency: string; latitude: number; longitude: number; month: string; groundwater_elevation_m: number | null; dem_elevation_m: number | null; dem_vertical_datum: string | null; conversion_status: string; valid_observation_count: number; confidence: string; distance_km: number };
type GroundwaterChange = { baseline_year: number; current_year: number; baseline_m: number; current_m: number; change_m: number; matched_seasons: number };
type Result = { monthly: Row[]; stations: Station[]; change: GroundwaterChange | null; aoi_reference: { latitude: number; longitude: number }; source: { name: string; url: string; method: string } };
export type GroundwaterMapData = { stations: GroundwaterStationPoint[] };
export type GroundwaterRefreshResponse = { result: Result; observations_updated: number; districts: number; failed_requests: number; elevation_sampling: { sampled: number; missing: number } };
export type GroundwaterProgress = { done: number; total: number; pages: number };
export type GroundwaterRefresh = { status: "loading"; progress?: GroundwaterProgress } | { status: "success"; response: GroundwaterRefreshResponse } | { status: "error"; error: string };
const seasons = [{name:"WN", months:[1,2]}, {name:"SM", months:[3,4,5]}, {name:"MO", months:[6,7,8,9]}, {name:"PM", months:[10,11,12]}];
const SEASON_COLORS: Record<string, string> = SEASON_PALETTES.groundwater;
const AOI_LINE_COLOR = "#000000";
const AOI_LINE_OPACITY = 0.25;
const AOI_LINE_WIDTH = 5;
const fmt = (n: number | null | undefined) => n == null || !Number.isFinite(n) ? "Insufficient Data" : `${n.toFixed(2)} m AMSL`;
export default function GroundwaterPanel({ geometry, refresh, onMapDataChange }: { geometry: any; startYear: number | ""; endYear: number | ""; refresh?: GroundwaterRefresh | null; onMapDataChange?: (value: GroundwaterMapData | null) => void }) {
  const [result, setResult] = useState<Result | null>(null);
  const requestId = useRef(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [hiddenLines, setHiddenLines] = useState<Set<string>>(() => new Set());
  const toggleLine = (key: string) => setHiddenLines(current => {
    const next = new Set(current);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });
  const refreshedResult = refresh?.status === "success" ? refresh.response.result : null;
  useEffect(() => {
    const id = ++requestId.current;
    setResult(refreshedResult); setBusy(false); setError(""); setHiddenLines(new Set());
    if (geometry && !refreshedResult) {
      setBusy(true);
      void post<Result>("/api/groundwater/query", { geometry }).then(response => {
        if (id === requestId.current) setResult(response);
      }).catch(e => {
        if (id === requestId.current) setError(e instanceof Error ? e.message : "Groundwater data could not be loaded.");
      }).finally(() => { if (id === requestId.current) setBusy(false); });
    }
    return () => { requestId.current++; };
  }, [geometry, refreshedResult]);
  const monthly = result?.monthly ?? [];
  const stationRows = useMemo(() => (result?.stations ?? []).filter(row => row.distance_km <= 10), [result]);
  const missingElevationStations = new Set((result?.stations ?? []).filter(row =>
    row.conversion_status === "missing_elevation" || row.conversion_status === "invalid_datum").map(row => row.station_id)).size;
  const valueFor = (row: Row) => row.groundwater_elevation_idw;
  const stationValue = (row: Station) => row.groundwater_elevation_m;
  const seasonal = useMemo(() => seasons.map(season => {
    const values = monthly.filter(row => season.months.includes(Number(row.month.slice(5,7)))).map(valueFor).filter((value): value is number => value != null && Number.isFinite(value));
    return { season: season.name, value: values.length ? values.reduce((sum,value) => sum + Number(value), 0) / values.length : null, months: values.length };
  }), [monthly]);
  const seasonalTrend = useMemo(() => [...new Set((result?.monthly ?? []).map(row => Number(row.month.slice(0,4))))].sort((a,b)=>a-b).flatMap(y =>
    seasons.map(season => {
      const values = (result?.monthly ?? []).filter(row => Number(row.month.slice(0,4)) === y && season.months.includes(Number(row.month.slice(5,7)))).map(valueFor).filter((value): value is number => value != null && Number.isFinite(value));
      return { year: y, label: `${y} ${season.name}`, season: season.name, value: values.length ? values.reduce((sum,value) => sum + value, 0) / values.length : null };
    })), [result]);
  const annualByYear = [...new Set(seasonalTrend.map(row => row.year))].flatMap(year => {
    const values = seasonalTrend.filter(row => row.year === year).map(row => row.value)
      .filter((value): value is number => value != null);
    return values.length ? [{ year, value: values.reduce((sum, value) => sum + value, 0) / values.length, seasons: values.length }] : [];
  });
  const annualAverage = annualByYear.length
    ? annualByYear.reduce((sum, row) => sum + row.value, 0) / annualByYear.length : null;
  const baseline = annualByYear[0];
  const comparison = result?.change;
  const change = comparison?.change_m ?? null;
  const percentage = change != null && comparison?.baseline_m != null && comparison.baseline_m !== 0 ? change / Math.abs(comparison.baseline_m) * 100 : null;
  const changePercentage = percentage != null && Number.isFinite(percentage) ? percentage : null;
  const selectedSeason = (highest: boolean) => seasonal.filter((row): row is { season: string; value: number; months: number } => row.value != null).reduce<any>((best, row) => !best || (highest ? row.value > best.value : row.value < best.value) ? row : best, null);
  const driest = selectedSeason(false), wettest = selectedSeason(true);
  const stationChart = monthly.map(row => {
    const output: Record<string, any> = { month: row.month, t: monthIndex(row.month), "AOI IDW average": valueFor(row) };
    for (const station of stationRows) if (station.month === row.month) output[`station:${station.station_id}`] = stationValue(station);
    return output;
  });
  const stationIds = [...new Set(stationRows.map(row => row.station_id))];
  const stationSummaries = useMemo(() => {
    const grouped = new Map<string, Station[]>();
    for (const row of stationRows) grouped.set(row.station_id, [...(grouped.get(row.station_id) ?? []), row]);
    return [...grouped.entries()].map(([station_id, records], index) => {
      const first = records[0];
      const recordYears = records.map(row => Number(row.month.slice(0,4)));
      return { station_id, station_code: first.station_code, color: groundwaterStationColor(index), station_name: first.station_name || first.station_code, agency: first.agency, latitude: first.latitude, longitude: first.longitude, distance_km: first.distance_km,
        first_year: Math.min(...recordYears), last_year: Math.max(...recordYears), monthly_records: records.length };
    }).sort((a,b) => a.distance_km - b.distance_km || a.station_name.localeCompare(b.station_name));
  }, [stationRows]);
  const time = monthTimeAxis(monthly.map(row => row.month));
  const chartValues = stationChart.flatMap(row => Object.entries(row).filter(([key]) => key !== "month" && key !== "t").map(([, value]) => value as number | null));
  const axis = groundwaterAxis([...chartValues, ...seasonalTrend.map(row => row.value)]);
  const plottedStations = stationChart.map(row => Object.fromEntries(Object.entries(row).map(([key, value]) =>
    [key, key !== "month" && key !== "t" && typeof value === "number" ? axis.encode(value) : value])));
  const lineStyle: Record<string, { name: string; stroke: string; strokeOpacity?: number; strokeWidth: number }> = {
    "AOI IDW average": { name: "AOI IDW average", stroke: AOI_LINE_COLOR, strokeOpacity: AOI_LINE_OPACITY, strokeWidth: AOI_LINE_WIDTH },
    ...Object.fromEntries(stationIds.map((id, index) => { const station = stationRows.find(row => row.station_id === id)!;
      return [`station:${id}`, { name: station.station_name || station.station_code, stroke: groundwaterStationColor(index), strokeWidth: 1 }]; })),
  };
  // lines bridge gaps of up to 6 months between readings; longer gaps are left open
  const split = splitSeriesAtGaps(plottedStations, Object.keys(lineStyle), 6);
  const plottedSeasons = seasonalTrend.map(row => ({ ...row, value: row.value == null ? null : axis.encode(row.value) }));
  const tick = ({ x, y, payload }: YAxisTickContentProps) =>
    axis.broken && payload.value === 0.1
      ? <path aria-label="Axis break" d={`M${Number(x) - 5},${Number(y) + 3} l4,-6 m2,6 l4,-6`} fill="none" stroke="#69756f" />
      : <text className="recharts-cartesian-axis-tick-value" x={x} y={y} dy="0.35em" textAnchor="end" fill="#69756f" fontSize={11}>{axisTickNumber(axis.decode(Number(payload.value)))}</text>;
  useEffect(() => {
    if (!onMapDataChange) return;
    if (!geometry || !result) { onMapDataChange(null); return; }
    onMapDataChange({ stations: stationSummaries });
  }, [geometry, result, stationSummaries, onMapDataChange]);
  return <div className="groundwater-results">
    <div className="notice">Groundwater elevation is indicative, not survey-grade AMSL. {missingElevationStations} station(s) are excluded from elevation interpolation because their DEM elevation or vertical datum is unavailable or invalid.</div>
    {busy && <p className="muted" role="status">Loading cached groundwater data…</p>}
    {refresh?.status === "loading" && <p className="muted" role="status">Refreshing India-WRIS data for this analysis…</p>}
    {refresh?.status === "error" && <div className="error-banner" role="alert">Groundwater refresh failed: {refresh.error}. Showing cached data if available.</div>}
    {refresh?.status === "success" && <p className="muted">Groundwater refresh complete</p>}
    {error && <div className="error-banner" role="alert">{error}</div>}
    {!geometry && <div className="climate-placeholder"><h4>Select an AOI</h4><p>Groundwater uses the centroid of the current AOI.</p></div>}
    {geometry && <>
      <div className="kpis groundwater-kpis">
        <div className="kpi"><b>{fmt(annualAverage)}</b><span>Average annual groundwater elevation{annualByYear.length ? ` (${baseline.year}–${annualByYear[annualByYear.length - 1].year})` : ""} · mean of available seasonal averages</span></div>
        <div className="kpi"><b>{change == null ? "Insufficient Data" : `${change > 0 ? "+" : ""}${change.toFixed(2)} m${changePercentage == null ? "" : ` · ${changePercentage > 0 ? "+" : ""}${changePercentage.toFixed(2)}%`}`}</b><span>{change == null || !comparison ? "Change requires an earlier year and a later year with all four seasons" : `${comparison.current_year} vs base year ${comparison.baseline_year} (${fmt(comparison.baseline_m)})${changePercentage == null ? " · percentage unavailable" : ""}`}</span></div>
        <div className="kpi"><b>{driest ? `${driest.season} · ${fmt(driest.value)}` : "Insufficient Data"}</b><span>Driest groundwater season</span></div>
        <div className="kpi"><b>{wettest ? `${wettest.season} · ${fmt(wettest.value)}` : "Insufficient Data"}</b><span>Wettest groundwater season</span></div>
      </div>
      <ExpandableChart className="chartbox" title="Seasonal Groundwater Elevation">
        <h4>Seasonal Groundwater Elevation</h4>
        <div className="chart-expandable-plot" style={{height:240,width:"100%"}}><ResponsiveContainer>
          <BarChart data={plottedSeasons} margin={{right:18,top:8,bottom:12}}>
            <CartesianGrid stroke="#dfe6e0" strokeDasharray="3 3" vertical={false}/>
            <XAxis dataKey="label" tick={{fontSize:11,fill:"#69756f"}} minTickGap={18} height={45} label={chartXAxisLabel("Year-Season")}/>
            <YAxis width={85} domain={axis.domain} ticks={axis.ticks} interval={0} allowDataOverflow tick={tick} label={chartYAxisLabel("Groundwater elevation (m AMSL)")}/>
            <ChartTooltip formatter={value => fmt(typeof value === "number" ? axis.decode(value) : null)}/>
            <Bar dataKey="value" name="Groundwater elevation" isAnimationActive={false} minPointSize={2}>{seasonalTrend.map(row => <Cell key={row.label} fill={SEASON_COLORS[row.season]}/>)}</Bar>
          </BarChart>
        </ResponsiveContainer></div>
        <div className="groundwater-chart-legend">{seasons.map(season => <span key={season.name}><i style={{background:SEASON_COLORS[season.name]}}/>{season.name}</span>)}</div>
        <p className="muted">WN, SM, MO, and PM seasonal means use available monthly AOI estimates; a season with one estimate uses that value. Zero values are shown as small marks; missing seasons are blank.</p>
        {axis.broken && <p className="muted">An axis break compresses the unused lower elevation range.</p>}
      </ExpandableChart>
      <ExpandableChart className="chartbox" title="Monthly Groundwater Elevation — Monitoring Stations">
        <h4>Monthly Groundwater Elevation — Monitoring Stations</h4>
        <div className="chart-expandable-plot" style={{height:300,width:"100%"}}><ResponsiveContainer>
          <LineChart data={split.rows} margin={{right:18,top:8,bottom:12}}>
            <CartesianGrid stroke="#dfe6e0" strokeDasharray="3 3" vertical={false}/>
            <XAxis dataKey="t" type="number" domain={time.domain} ticks={time.ticks} tickFormatter={monthLabel} interval={0} tick={{fontSize:10,fill:"#69756f"}}/>
            <YAxis width={85} domain={axis.domain} ticks={axis.ticks} interval={0} allowDataOverflow tick={tick} label={chartYAxisLabel("Groundwater elevation (m AMSL)")}/>
            <ChartTooltip labelFormatter={label => typeof label === "number" ? monthLabel(label) : label} formatter={value => fmt(typeof value === "number" ? axis.decode(value) : null)}/>
            {split.segments.map(segment => { const style = lineStyle[segment.base];
              // a reading with no neighbouring month gets a dot so it stays visible without a line
              const dot = segment.points === 1 ? { r: Math.max(2, style.strokeWidth / 2), fill: style.stroke, fillOpacity: style.strokeOpacity ?? 1, stroke: "none" } : false;
              return <Line key={segment.key} dataKey={segment.key} {...style} isAnimationActive={false} hide={hiddenLines.has(segment.base)} dot={dot} activeDot={false} connectNulls={false}/>; })}
          </LineChart>
        </ResponsiveContainer></div>
        <div className="groundwater-chart-legend"><button type="button" aria-pressed={!hiddenLines.has("AOI IDW average")} onClick={() => toggleLine("AOI IDW average")}><i style={{background:AOI_LINE_COLOR, opacity:AOI_LINE_OPACITY, height:AOI_LINE_WIDTH}}/>AOI IDW average</button>{stationSummaries.map(station => { const key = `station:${station.station_id}`; return <button type="button" key={station.station_id} aria-pressed={!hiddenLines.has(key)} onClick={() => toggleLine(key)}><i style={{background:station.color}}/>{station.station_name}</button>; })}</div>
        {axis.broken && <p className="muted">An axis break compresses the unused lower elevation range.</p>}
      </ExpandableChart>
      <div className="chartbox"><h4>Groundwater Stations</h4><div className="groundwater-stations">
        <table aria-label="Groundwater station annual coverage">
          <thead><tr><th>Station name</th><th>Station ID</th><th>Agency</th><th>Distance</th><th>Year range</th><th>Monthly records</th></tr></thead>
          <tbody>{stationSummaries.map(station=><tr key={station.station_id}>
            <td><span className="groundwater-station-name"><i aria-hidden="true" style={{background:station.color}}/><span>{station.station_name}</span></span></td>
            <td>{station.station_code}</td><td className="groundwater-station-agency" title={station.agency}>{station.agency}</td>
            <td>{station.distance_km.toFixed(2)} km</td><td>{station.first_year}–{station.last_year}</td><td>{station.monthly_records}</td>
          </tr>)}</tbody>
        </table>
        {!stationSummaries.length&&<p className="muted">No stations within 10 km of this AOI centroid.</p>}
      </div></div>
      <div className="climate-method"><b>Source and method</b><p><a href={result?.source.url ?? DATASETS.india_wris_groundwater.url} target="_blank" rel="noreferrer">{DATASETS.india_wris_groundwater.name}</a>. Records are cached in TerraPulse SQLite. HGZ values are retained, GGZ values are sign-converted, and contradictory signs and other datatype codes are excluded. Station elevation uses a 3×3 pixel median; stations without a valid DEM sample are excluded.</p>
        <p>Elevation model: GEM-15 DTM. Vertical datum: EGM96.</p>
        <p>All cached months are shown in chronological order. Hover for station code and month. Station gaps are kept disconnected. The AOI line uses 5 km selection, falling back to 10 km when fewer than three stations are within 5 km. Change compares AOI IDW estimates for matching seasons; stations may differ between years, which can affect the result. Negative means a drop and positive a rise. The percentage uses the absolute baseline elevation.</p></div>
    </>}
  </div>;
}
