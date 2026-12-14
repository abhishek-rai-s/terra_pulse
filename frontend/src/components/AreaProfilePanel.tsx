import { DATASETS, REPORT_CREDITS } from "../lib/references";
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type RefObject, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { chartNumber, chartXAxisLabel, chartYAxisLabel, fmtKm2 } from "../lib/format";
import ExpandableChart from "./ExpandableChart";
import ChartTooltip from "./ChartTooltip";
import { INTERPRETATION_PLACEHOLDER } from "../lib/profile-interpretations";

type ClassRecord = { code: number; name: string; color: string; interpretation?: string };
type AnnualClass = ClassRecord & { area_km2: number; share_of_aoi_percent: number };
type ClassComparison = Pick<ClassRecord, "code" | "name"> & { area_change_km2: number };
type Flow = { source: number; target: number; area_km2: number };
type ClassHover = { code: number; side?: "source" | "target"; anchor: DOMRect };
const UNCLASSIFIED = 255;
const UNCLASSIFIED_COLOR = "#a1a1aa";

type SummaryInterpretation = { key: string; label: string; name: string; text: string; anchor: HTMLButtonElement };

function InterpretationPopover({ interpretation, onClose }: {
  interpretation: SummaryInterpretation;
  onClose: (restoreFocus: boolean) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);
  useLayoutEffect(() => {
    const positionPopover = () => {
      const box = ref.current?.getBoundingClientRect();
      if (!box) return;
      const anchor = interpretation.anchor.getBoundingClientRect();
      const right = anchor.right + 8;
      const left = right + box.width <= window.innerWidth - 8 ? right : anchor.left - box.width - 8;
      setPosition({
        left: Math.max(8, Math.min(left, window.innerWidth - box.width - 8)),
        top: Math.max(8, Math.min(anchor.top, window.innerHeight - box.height - 8)),
      });
    };
    positionPopover();
    window.addEventListener("scroll", positionPopover, true);
    window.addEventListener("resize", positionPopover);
    return () => {
      window.removeEventListener("scroll", positionPopover, true);
      window.removeEventListener("resize", positionPopover);
    };
  }, [interpretation]);
  useEffect(() => {
    const outside = (event: PointerEvent) => {
      if (event.target instanceof Node && !ref.current?.contains(event.target) &&
          !interpretation.anchor.contains(event.target)) onClose(false);
    };
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(true); };
    document.addEventListener("pointerdown", outside);
    window.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      window.removeEventListener("keydown", escape);
    };
  }, [interpretation, onClose]);
  return createPortal(<div ref={ref} className="profile-interpretation" role="dialog" aria-labelledby={titleId}
    style={position ?? { left: -10000, top: -10000 }}>
    <div className="profile-interpretation-heading">
      <b id={titleId}>{interpretation.label}: {interpretation.name}</b>
      <button type="button" aria-label="Close interpretation" onClick={() => onClose(true)}>×</button>
    </div>
    <p>{interpretation.text}</p>
  </div>, document.body);
}

function ProfileChartTooltip({ chartRef, pointer, children }: {
  chartRef: RefObject<HTMLDivElement | null>;
  pointer: { x: number; y: number } | null;
  children: ReactNode;
}) {
  const tooltipRef = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);
  useLayoutEffect(() => {
    if (!pointer) {
      setPosition(null);
      return;
    }
    const bounds = chartRef.current?.getBoundingClientRect();
    const tooltip = tooltipRef.current?.getBoundingClientRect();
    if (!bounds || !tooltip) return;
    const width = tooltip.width;
    const height = tooltip.height;
    const viewportLeft = 8;
    const viewportRight = window.innerWidth - 8;
    const panelLeft = Math.max(viewportLeft, bounds.left);
    const panelRight = Math.min(viewportRight, bounds.right);
    const left = Math.max(panelLeft + width / 2, Math.min(pointer.x, panelRight - width / 2));
    const preferredTop = pointer.y - height - 10;
    const top = Math.max(bounds.top + 8, preferredTop);
    setPosition({ left, top });
  }, [chartRef, pointer]);
  if (!pointer) return null;
  return createPortal(
    <div ref={tooltipRef} className="profile-chart-tooltip" style={position ? {
      left: position.left,
      top: position.top,
    } : { left: -10000, top: -10000 }}>
      {children}
    </div>,
    document.body,
  );
}

type SoilChartItem = {
  name: string; area_sq_km: number; percentage_of_aoi: number; color: string;
  interpretation?: string; detailed_soil_types?: string[] | string;
};

function SoilBreakdownChart({ title, label, items, ambiguous }: {
  title: string; label: string; items: SoilChartItem[];
  ambiguous?: { area_sq_km: number; percentage_of_aoi: number };
}) {
  const chartRef = useRef<HTMLDivElement>(null);
  const [pointer, setPointer] = useState<{ x: number; y: number } | null>(null);
  const row: Record<string, string | number> = { name: "Soil area" };
  items.forEach((item, index) => { row[`item_${index}`] = item.percentage_of_aoi; });
  const tooltip = ({ active, payload }: any) => {
    if (!active || !payload?.length) return null;
    const item = payload.map((entry: any) => items[Number(String(entry.dataKey).replace("item_", ""))]).find(Boolean);
    if (!item) return null;
    return <ProfileChartTooltip chartRef={chartRef} pointer={pointer}>
      <b>{label}: {item.name}</b>
      {item.detailed_soil_types?.length > 0 && <div><b>Details:</b> {Array.isArray(item.detailed_soil_types) ? item.detailed_soil_types.join(", ") : item.detailed_soil_types}</div>}
      <div><b>Area:</b> {fmtKm2(item.area_sq_km)} km² · {chartNumber(item.percentage_of_aoi)}%</div>
      {item.interpretation && <div><b>Interpretation:</b> {item.interpretation}</div>}
    </ProfileChartTooltip>;
  };
  return <ExpandableChart className="chartbox" title={title}>
      <h4>{title}</h4>
      <div ref={chartRef} className="profile-stacked-chart"
        onMouseMove={event => setPointer({ x: event.clientX, y: event.clientY })}
        onMouseLeave={() => setPointer(null)}>
        <ResponsiveContainer>
          <BarChart data={[row]} layout="vertical" margin={{ top: 8, right: 12, bottom: 8, left: 12 }}>
            <XAxis type="number" domain={[0, 100]} hide />
            <YAxis type="category" dataKey="name" hide />
            <Tooltip isAnimationActive={false} shared={false} cursor={false} wrapperStyle={{ display: "none" }} content={tooltip} />
            {items.map((item, index) => <Bar key={item.name} dataKey={`item_${index}`} stackId="soil"
              fill={item.color} isAnimationActive={false} />)}
          </BarChart>
        </ResponsiveContainer>
      </div>
      <div className="profile-chart-legend">{items.map(item =>
        <span key={item.name}><i style={{ backgroundColor: item.color }} />{item.name} · {chartNumber(item.percentage_of_aoi)}%</span>)}</div>
      {ambiguous && ambiguous.area_sq_km > 0 && <p className="err" role="status">
        Ambiguous overlapping {label === "Soil Texture" ? "soil" : "soil type"} polygons: {fmtKm2(ambiguous.area_sq_km)} km²
        ({chartNumber(ambiguous.percentage_of_aoi)}% of AOI). This area is not assigned to a conflicting category.
      </p>}
    </ExpandableChart>;
}

function SoilTextureProfile({ profile }: { profile: any }) {
  if (!profile) return <div className="chartbox muted">Soil and aquifer data are unavailable. Run the analysis again to create the soil profile.</div>;
  const items: SoilChartItem[] = [
    ...(profile.categories ?? []).filter((item: SoilChartItem) => item.area_sq_km > 0),
    ...(profile.null_or_missing?.area_sq_km > 0 ? [{ name: "Null/Missing", ...profile.null_or_missing }] : []),
    ...(profile.unmapped_area_sq_km > 0 ? [{ name: "Unmapped Area", ...profile.unmapped, area_sq_km: profile.unmapped_area_sq_km }] : []),
  ];
  return <SoilBreakdownChart title="Soil texture breakdown" label="Soil Texture" items={items}
    ambiguous={profile.ambiguous_overlap} />;
}

function SoilTypeProfile({ profile }: { profile: any }) {
  if (!profile) return <div className="chartbox muted">Soil type data is unavailable. Run Site Profile again to calculate it.</div>;
  const items: SoilChartItem[] = [
    ...(profile.categories ?? []).filter((item: SoilChartItem) => item.area_sq_km > 0).map((item: SoilChartItem) => ({
      ...item, interpretation: item.interpretation?.trim() || INTERPRETATION_PLACEHOLDER,
    })),
    ...(["null_or_missing", "unmapped", "ambiguous_overlap"] as const).flatMap(key =>
      profile[key]?.area_sq_km > 0 ? [{ ...profile[key], name: {
        null_or_missing: "Null/Missing", unmapped: "Unmapped Area", ambiguous_overlap: "Ambiguous Overlap",
      }[key] }] : []),
  ];
  return <SoilBreakdownChart title="Soil type breakdown" label="Soil Type" items={items}
    ambiguous={profile.ambiguous_overlap} />;
}

function SoilSources({ soilTypeProfile, soilProfile }: { soilTypeProfile: any; soilProfile: any }) {
  const textureSources: any[] = soilProfile?.categories?.[0]?.sources ?? [];
  if (!soilTypeProfile && textureSources.length === 0) return null;
  return <div className="climate-method"><b>Source</b>
    {soilTypeProfile && <p>Soil type: {DATASETS.icar_aesr.name}, soil type field.</p>}
    {textureSources.length > 0 && <p>Soil texture: {textureSources.map((item: any, index: number) =>
      <span key={item.url}>{index > 0 ? " · " : ""}<a href={item.url} target="_blank" rel="noreferrer">{item.name}</a></span>)}</p>}
  </div>;
}

function AquiferProfile({ profile }: { profile: any }) {
  const chartRef = useRef<HTMLDivElement>(null);
  const [pointer, setPointer] = useState<{ x: number; y: number } | null>(null);
  if (!profile) return <div className="chartbox muted">Aquifer data is unavailable. Run the analysis again to create the aquifer profile.</div>;
  const items = [
    ...(profile.principal_aquifers ?? []).flatMap((principal: any) =>
      (principal.major_aquifers ?? []).filter((item: any) => item.area_sq_km > 0)
        .map((item: any) => ({ ...item, principal: principal.name, color: item.shade,
          interpretation: item.interpretation?.trim() || principal.interpretation }))),
    ...(profile.unclassified?.area_sq_km > 0 ? [{
      name: "Unclassified", area_sq_km: profile.unclassified.area_sq_km,
      percentage_of_aoi: profile.unclassified.percentage_of_aoi, color: profile.unclassified.color,
      source_description: "The source formation is unclassified.", interpretation: "", major_aquifers: [],
    }] : []),
    ...(profile.null_or_missing?.area_sq_km > 0 ? [{
      name: "Null/Missing", area_sq_km: profile.null_or_missing.area_sq_km,
      percentage_of_aoi: profile.null_or_missing.percentage_of_aoi, color: profile.null_or_missing.color,
      source_description: "The principal aquifer attribute is missing.", interpretation: "", major_aquifers: [],
    }] : []),
    ...(profile.unmapped_area_sq_km > 0 ? [{
      name: "Unmapped Area", area_sq_km: profile.unmapped_area_sq_km,
      percentage_of_aoi: profile.unmapped?.percentage_of_aoi ?? 0, color: profile.unmapped?.color,
      source_description: "No source polygon intersects this part of the AOI.", interpretation: "", major_aquifers: [],
    }] : []),
    ...(profile.major_ambiguous_overlap?.area_sq_km > 0 ? [profile.major_ambiguous_overlap] : []),
  ];
  const row: any = { name: "Aquifer area" };
  items.forEach((item: any, index: number) => { row[`item_${index}`] = item.percentage_of_aoi; row.details ??= {}; row.details[`item_${index}`] = item; });
  const tooltip = ({ active, payload }: any) => {
    if (!active || !payload?.length) return null;
    const item = payload.map((entry: any) => row.details?.[entry.dataKey]).find(Boolean);
    if (!item) return null;
    return <ProfileChartTooltip chartRef={chartRef} pointer={pointer}>
      <b>{item.principal ? "Major Aquifer" : "Aquifer"}: </b>{item.name}
      {item.principal && <div><b>Principal Aquifer:</b> {item.principal}</div>}
      <div><b>Area:</b> {fmtKm2(item.area_sq_km)} km² · {chartNumber(item.percentage_of_aoi)}%</div>
      {item.interpretation && <div><b>Interpretation:</b> {item.interpretation}</div>}
    </ProfileChartTooltip>;
  };
  return <>
    <ExpandableChart className="chartbox" title="Major aquifer breakdown">
      <h4>Major aquifer breakdown</h4>
      <div ref={chartRef} className="profile-stacked-chart"
        onMouseMove={event => setPointer({ x: event.clientX, y: event.clientY })}
        onMouseLeave={() => setPointer(null)}>
        <ResponsiveContainer>
          <BarChart data={[row]} layout="vertical" margin={{ top: 8, right: 12, bottom: 8, left: 12 }}>
            <XAxis type="number" domain={[0, 100]} hide />
            <YAxis type="category" dataKey="name" hide />
            <Tooltip isAnimationActive={false} shared={false} cursor={false} wrapperStyle={{ display: "none" }} content={tooltip} />
            {items.map((item: any, index: number) => <Bar key={`${item.principal ?? ""}:${item.name}`} dataKey={`item_${index}`} stackId="aquifer"
              fill={item.color} isAnimationActive={false} />)}
          </BarChart>
        </ResponsiveContainer>
      </div>
      <div className="profile-chart-legend">{items.map((item: any) =>
        <span key={`${item.principal ?? ""}:${item.name}`}><i style={{ backgroundColor: item.color }} />{item.principal ? `${item.principal} — ` : ""}{item.name} · {chartNumber(item.percentage_of_aoi)}%</span>)}</div>
      {profile.major_ambiguous_overlap?.area_sq_km > 0 && <p className="err" role="status">
        Ambiguous overlapping aquifer polygons: {fmtKm2(profile.major_ambiguous_overlap.area_sq_km)} km²
        ({chartNumber(profile.major_ambiguous_overlap.percentage_of_aoi)}% of AOI). This area is not assigned to a conflicting principal or subtype.
      </p>}
      <div className="climate-method"><b>Source</b><p>
      </p>{(profile.principal_aquifers?.[0]?.sources ?? []).length > 0 && <p>
        {profile.principal_aquifers[0].sources.map((source: any, index: number) =>
          <span key={source.url}>{index > 0 ? " · " : ""}<a href={source.url} target="_blank" rel="noreferrer">{source.name}</a></span>)}
      </p>}</div>
    </ExpandableChart>
  </>;
}

function ClassHoverDetails({ result, hover, id }: { result: any; hover: ClassHover; id: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);
  useLayoutEffect(() => {
    const box = ref.current?.getBoundingClientRect();
    if (!box) return;
    const left = hover.anchor.right + 8 + box.width <= window.innerWidth - 8
      ? hover.anchor.right + 8 : hover.anchor.left - box.width - 8;
    setPosition({
      left: Math.max(8, Math.min(left, window.innerWidth - box.width - 8)),
      top: Math.max(8, Math.min(hover.anchor.top, window.innerHeight - box.height - 8)),
    });
  }, [hover]);
  const item: ClassRecord | undefined = hover.code === UNCLASSIFIED
    ? { code: UNCLASSIFIED, name: "Unclassified / No data", color: UNCLASSIFIED_COLOR }
    : result.classes.find((entry: ClassRecord) => entry.code === hover.code);
  if (!item) return null;
  const years: number[] = result.transition_years;
  const values = years.map(year => {
    const annual = result.annual.find((row: any) => row.year === year);
    if (!annual) return null;
    if (hover.code === UNCLASSIFIED) {
      return { area: annual.unclassified_area_km2, share: annual.total_area_km2
        ? annual.unclassified_area_km2 / annual.total_area_km2 * 100 : null };
    }
    const entry = annual.classes.find((value: any) => value.code === hover.code);
    return entry ? { area: entry.area_km2, share: entry.share_of_aoi_percent } : null;
  });
  const validFlows: Flow[] = result.transitions.flows.filter((flow: Flow) =>
    flow.source !== flow.target && flow.source !== UNCLASSIFIED && flow.target !== UNCLASSIFIED && flow.area_km2 > 0);
  const largest = (side: "source" | "target") => validFlows
    .filter(flow => flow[side] === hover.code).sort((a, b) => b.area_km2 - a.area_km2)[0];
  const incoming = largest("target"), outgoing = largest("source");
  const name = (code: number) => result.classes.find((entry: ClassRecord) => entry.code === code)?.name ?? "Unknown class";
  const aoiArea = result.annual.find((row: any) => row.year === years[0])?.total_area_km2;
  const signed = (value: number, unit: string) => `${value < 0 ? "−" : "+"}${chartNumber(Math.abs(value))}${unit}`;
  const change = values[0] && values[1] ? values[1].area - values[0].area : null;
  const shareChange = values[0]?.share != null && values[1]?.share != null ? values[1].share - values[0].share : null;
  return createPortal(<div ref={ref} id={id} role="tooltip" className="lulc-class-tooltip"
    style={{ left: position?.left ?? 8, top: position?.top ?? 8, visibility: position ? "visible" : "hidden" }}>
    <b className="lulc-class-tooltip-title"><i style={{ backgroundColor: item.color }} />{item.name}</b>
    <table><thead><tr><th>Period</th><th>Area (km²)</th><th>Share of AOI</th></tr></thead><tbody>
      {years.map((year, index) => <tr key={year} className={hover.side === (index === 0 ? "source" : "target") ? "current" : ""}>
        <td>{year}</td><td>{values[index] ? chartNumber(values[index].area) : "—"}</td>
        <td>{values[index]?.share != null ? `${chartNumber(values[index].share)}%` : "—"}</td>
      </tr>)}
      <tr><th>Change</th><th className={change == null || change === 0 ? "" : change > 0 ? "positive" : "negative"}>
        {change == null ? "—" : signed(change, " km²")}</th>
        <th className={shareChange == null || shareChange === 0 ? "" : shareChange > 0 ? "positive" : "negative"}>
          {shareChange == null ? "—" : signed(shareChange, " pp")}</th></tr>
    </tbody></table>
    {hover.code === UNCLASSIFIED ? <div className="lulc-class-tooltip-major">A change in missing classification is not a confirmed land-cover change.</div>
      : <div className="lulc-class-tooltip-major"><b>Major transitions (% of AOI)</b>
        {incoming && <div><span className="positive">+{chartNumber(incoming.area_km2)} km²</span> | {aoiArea > 0 ? `${chartNumber(incoming.area_km2 / aoiArea * 100)}%` : "—"} | {name(incoming.source)} → {item.name}</div>}
        {outgoing && <div><span className="negative">−{chartNumber(outgoing.area_km2)} km²</span> | {aoiArea > 0 ? `${chartNumber(outgoing.area_km2 / aoiArea * 100)}%` : "—"} | {item.name} → {name(outgoing.target)}</div>}
        {!incoming && !outgoing && <div>No mapped class-to-class transition identified.</div>}
      </div>}
    {hover.code !== UNCLASSIFIED && (!Array.isArray(result.transitions.flow_class_codes) || result.transitions.flows.some((flow: Flow) =>
      (flow.source === hover.code && flow.target === UNCLASSIFIED) ||
      (flow.target === hover.code && flow.source === UNCLASSIFIED))) &&
      <div className="lulc-class-tooltip-major">Net area change may include missing classification; major transitions exclude no-data flows.</div>}
  </div>, document.body);
}

export function AreaProfileSankey({ result, selectedClass, onSelectClass, onHover, tooltipId, hovered, active }: {
  result: any;
  selectedClass: number | null;
  onSelectClass: (code: number | null) => void;
  onHover: (hover: ClassHover | null) => void;
  tooltipId: string;
  hovered: ClassHover | null;
  active: boolean;
}) {
  const [selectedFlow, setSelectedFlow] = useState<Flow | null>(null);
  const [selectedNode, setSelectedNode] = useState<{ side: "source" | "target"; code: number } | null>(null);
  const classes: ClassRecord[] = result.classes.filter((item: ClassRecord) =>
    result.annual.some((row: any) => row.classes.some((entry: any) => entry.code === item.code && entry.area_km2 > 0)));
  const flows: Flow[] = result.transitions.flows;
  if (flows.some(flow => flow.source === UNCLASSIFIED || flow.target === UNCLASSIFIED)) {
    classes.push({ code: UNCLASSIFIED, name: "Unclassified / No data", color: UNCLASSIFIED_COLOR });
  }
  const className = (code: number) => classes.find(item => item.code === code)?.name ?? "Unknown class";
  useEffect(() => {
    if (selectedFlow && (selectedClass == null ||
        (selectedClass !== selectedFlow.source && selectedClass !== selectedFlow.target))) {
      setSelectedFlow(null);
    }
  }, [selectedClass, selectedFlow]);
  useEffect(() => {
    if (selectedNode && selectedClass !== selectedNode.code) setSelectedNode(null);
  }, [selectedClass, selectedNode]);
  useEffect(() => {
    if (!active) return;
    const clearOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setSelectedFlow(null);
        setSelectedNode(null);
        onSelectClass(null);
      }
    };
    window.addEventListener("keydown", clearOnEscape);
    return () => window.removeEventListener("keydown", clearOnEscape);
  }, [active, onSelectClass]);
  const sourceSelected = (flow: Flow) => selectedFlow
    ? selectedFlow.source === flow.source && selectedFlow.target === flow.target
    : selectedNode
      ? selectedNode.side === "source" ? flow.source === selectedNode.code : flow.target === selectedNode.code
      : selectedClass == null || flow.source === selectedClass || flow.target === selectedClass;
  const toggleNode = (side: "source" | "target", code: number) => {
    setSelectedFlow(null);
    if (selectedNode?.side === side && selectedNode.code === code) {
      setSelectedNode(null);
      onSelectClass(null);
    } else {
      setSelectedNode({ side, code });
      onSelectClass(code);
    }
  };
  const sourceTotals = new Map<number, number>();
  const targetTotals = new Map<number, number>();
  flows.forEach(flow => {
    sourceTotals.set(flow.source, (sourceTotals.get(flow.source) ?? 0) + flow.area_km2);
    targetTotals.set(flow.target, (targetTotals.get(flow.target) ?? 0) + flow.area_km2);
  });
  const totalArea = flows.reduce((sum, flow) => sum + flow.area_km2, 0);
  const valueScale = totalArea > 0 ? 300 / totalArea : 0;
  let nextY = 24;
  const layout = new Map(classes.map(item => {
    const sourceHeight = (sourceTotals.get(item.code) ?? 0) * valueScale;
    const targetHeight = (targetTotals.get(item.code) ?? 0) * valueScale;
    const rowHeight = Math.max(40, sourceHeight, targetHeight);
    const row = { y: nextY, height: rowHeight, sourceHeight, targetHeight,
      sourceY: nextY + (rowHeight - sourceHeight) / 2,
      targetY: nextY + (rowHeight - targetHeight) / 2 };
    nextY += rowHeight + 8;
    return [item.code, row];
  }));
  const sourceOffsets = new Map<number, number>();
  const targetOffsets = new Map<number, number>();
  const paths = flows.map(flow => {
    const source = classes.find(item => item.code === flow.source)!;
    const target = classes.find(item => item.code === flow.target)!;
    const thickness = flow.area_km2 * valueScale;
    const sourceY = layout.get(flow.source)!.sourceY + (sourceOffsets.get(flow.source) ?? 0);
    const targetY = layout.get(flow.target)!.targetY + (targetOffsets.get(flow.target) ?? 0);
    sourceOffsets.set(flow.source, (sourceOffsets.get(flow.source) ?? 0) + thickness);
    targetOffsets.set(flow.target, (targetOffsets.get(flow.target) ?? 0) + thickness);
    return { ...flow, sourceClass: source, targetClass: target, thickness, sourceY, targetY };
  });
  const clear = () => {
    setSelectedFlow(null);
    setSelectedNode(null);
    onSelectClass(null);
  };
  const height = Math.max(120, nextY + 16);
  const nodes = (side: "source" | "target") => classes.map(item => {
    const area = (side === "source" ? sourceTotals : targetTotals).get(item.code) ?? 0;
    const nodeSelected = selectedFlow
      ? selectedFlow.source === item.code || selectedFlow.target === item.code
      : selectedNode ? selectedNode.code === item.code
        : selectedClass == null || selectedClass === item.code;
    const row = layout.get(item.code)!;
    const swatch = <i style={{ height: side === "source" ? row.sourceHeight : row.targetHeight,
      backgroundColor: item.color, opacity: nodeSelected ? 1 : 0.3 }} />;
    return <button key={`${item.code}-${side}`} type="button" className={`lulc-sankey-node ${side}`}
      style={{ top: row.y, height: row.height }}
      aria-label={`${side === "source" ? "From" : "To"} ${item.name}: ${fmtKm2(area)} km²`}
      aria-describedby={hovered?.code === item.code && hovered.side === side ? tooltipId : undefined}
      onMouseEnter={event => onHover({ code: item.code, side, anchor: event.currentTarget.getBoundingClientRect() })}
      onMouseLeave={() => onHover(null)}
      onFocus={event => onHover({ code: item.code, side, anchor: event.currentTarget.getBoundingClientRect() })}
      onBlur={() => onHover(null)}
      onClick={() => toggleNode(side, item.code)}>
      {side === "target" && swatch}<span>{item.name}</span>{side === "source" && swatch}
    </button>;
  });
  return <div className="lulc-sankey" role="group" aria-label="Interactive first-to-last land-cover transitions">
    <div className="lulc-sankey-years"><span>{result.transition_years[0]} · From</span><span>{result.transition_years[1]} · To</span></div>
    <div className="lulc-sankey-plot" style={{ height }}>
    <div className="lulc-sankey-nodes">{nodes("source")}</div>
    <svg viewBox={`0 0 400 ${height}`} preserveAspectRatio="none" role="img" aria-label={`Land-cover transitions from ${result.transition_years[0]} to ${result.transition_years[1]}`}
      onClick={event => { if (event.target === event.currentTarget) clear(); }}>
      {paths.map(flow => {
        const { sourceY, targetY, thickness } = flow;
        const d = `M 0 ${sourceY} C 130 ${sourceY}, 270 ${targetY}, 400 ${targetY} L 400 ${targetY + thickness} C 270 ${targetY + thickness}, 130 ${sourceY + thickness}, 0 ${sourceY + thickness} Z`;
        return <path key={`${flow.source}-${flow.target}`} d={d} fill={flow.sourceClass.color}
          fillOpacity={sourceSelected(flow) ? 0.62 : 0.08} stroke={flow.sourceClass.color} strokeOpacity={sourceSelected(flow) ? 0.55 : 0.04}
          tabIndex={0} role="button"
          aria-label={`${flow.sourceClass.name} to ${flow.targetClass.name}: ${fmtKm2(flow.area_km2)} square kilometres`}
          onClick={event => {
            event.stopPropagation();
            if (selectedFlow?.source === flow.source && selectedFlow.target === flow.target) {
              setSelectedFlow(null);
              setSelectedNode(null);
              onSelectClass(null);
            } else {
              setSelectedFlow(flow);
              setSelectedNode(null);
              onSelectClass(flow.source);
            }
          }}
          onKeyDown={event => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              if (selectedFlow?.source === flow.source && selectedFlow.target === flow.target) {
                setSelectedFlow(null);
                setSelectedNode(null);
                onSelectClass(null);
              } else {
                setSelectedFlow(flow);
                setSelectedNode(null);
                onSelectClass(flow.source);
              }
            }
          }}>
          <title>{flow.sourceClass.name} → {flow.targetClass.name}: {fmtKm2(flow.area_km2)} km²</title>
        </path>;
      })}
    </svg>
    <div className="lulc-sankey-nodes">{nodes("target")}</div>
    </div>
    <div className="lulc-sankey-footer">
      <span>{selectedFlow ? `${className(selectedFlow.source)} → ${className(selectedFlow.target)}: ${fmtKm2(selectedFlow.area_km2)} km²` : selectedNode ? `${selectedNode.side === "source" ? "Outgoing" : "Incoming"} transitions for ${className(selectedNode.code)}.` : selectedClass == null ? "" : `Showing transitions involving ${className(selectedClass)}.`}</span>
      {(selectedClass != null || selectedFlow || selectedNode) && <button type="button" onClick={clear}>Clear selection</button>}
    </div>
  </div>;
}

export default function AreaProfilePanel({ result, year, selectedClass, onSelectClass }: {
  result: any;
  year: number;
  selectedClass: number | null;
  onSelectClass: (code: number | null) => void;
}) {
  const [section, setSection] = useState<"land-cover" | "soil-profile" | "aquifer">("land-cover");
  const [hoveredClass, setHoveredClass] = useState<ClassHover | null>(null);
  const [interpretation, setInterpretation] = useState<SummaryInterpretation | null>(null);
  const tooltipId = useId();
  const tabsId = useId();
  useEffect(() => { setInterpretation(null); }, [result, year]);
  useEffect(() => {
    if (!hoveredClass) return;
    const dismiss = () => setHoveredClass(null);
    const dismissOnEscape = (event: KeyboardEvent) => { if (event.key === "Escape") dismiss(); };
    window.addEventListener("scroll", dismiss, true);
    window.addEventListener("resize", dismiss);
    window.addEventListener("keydown", dismissOnEscape);
    return () => {
      window.removeEventListener("scroll", dismiss, true);
      window.removeEventListener("resize", dismiss);
      window.removeEventListener("keydown", dismissOnEscape);
    };
  }, [hoveredClass]);
  const selectedAnnual = result.annual.find((row: any) => row.year === year) ?? result.annual[result.annual.length - 1];
  const chartData = useMemo(() => result.annual.map((row: any) => {
    const values: Record<string, number> = { year: row.year };
    row.classes.forEach((item: any) => { values[`class_${item.code}`] = item.share_of_aoi_percent; });
    values.unclassified = row.total_area_km2
      ? row.unclassified_area_km2 / row.total_area_km2 * 100
      : 0;
    return values;
  }), [result]);
  const classes: ClassRecord[] = result.classes.filter((item: ClassRecord) =>
    result.annual.some((row: any) => row.classes.some((entry: any) => entry.code === item.code && entry.area_km2 > 0)));
  const hasUnclassified = result.annual.some((row: any) => row.unclassified_area_km2 > 0);
  const annualClasses: AnnualClass[] = selectedAnnual.classes;
  const prominent = annualClasses.reduce<AnnualClass | null>((largest, item) =>
    item.code !== UNCLASSIFIED && Number.isFinite(item.area_km2) && item.area_km2 > 0 &&
      (!largest || item.area_km2 > largest.area_km2) ? item : largest, null);
  const comparisons: ClassComparison[] = result.years.length > 1 ? result.comparison.filter((item: ClassComparison) =>
    item.code !== UNCLASSIFIED && Number.isFinite(item.area_change_km2)) : [];
  const largestGain = comparisons.filter(item => item.area_change_km2 > 0)
    .sort((a, b) => b.area_change_km2 - a.area_change_km2)[0];
  const largestLoss = comparisons.filter(item => item.area_change_km2 < 0)
    .sort((a, b) => a.area_change_km2 - b.area_change_km2)[0];
  const prominentSoil = [...(result.soil_profile?.categories ?? [])]
    .filter((item: any) => item.source_value !== 0 && item.area_sq_km > 0)
    .sort((a: any, b: any) => b.area_sq_km - a.area_sq_km)[0];
  const prominentAquifer = [...(result.aquifer_profile?.principal_aquifers ?? [])]
    .filter((item: any) => item.area_sq_km > 0)
    .sort((a: any, b: any) => b.area_sq_km - a.area_sq_km)[0];
  const prominentSoilType = result.soil_type_profile?.categories?.[0];
  const soilTypeSummaryName = prominentSoilType?.name?.replace(/\s*\([^)]*\)/g, "").trim() ?? "—";
  const closeInterpretation = (restoreFocus: boolean) => {
    if (restoreFocus) interpretation?.anchor.focus();
    setInterpretation(null);
  };
  const interpretationButton = (key: string, label: string, item: { name: string } | null | undefined, text: string) =>
    <button type="button" className="profile-interpretation-toggle" aria-label={`Show interpretation for ${label}`}
      aria-expanded={interpretation?.key === key} disabled={!item}
      onClick={event => {
        if (!item) return;
        const anchor = event.currentTarget;
        setInterpretation(current => current?.key === key ? null : { key, label, name: item.name, text, anchor });
      }}>→</button>;
  const numberOfChanges = result.transitions.flows.filter((flow: Flow) =>
    flow.source !== flow.target && flow.source !== UNCLASSIFIED && flow.target !== UNCLASSIFIED)
    .reduce((sum: number, flow: Flow) => sum + flow.area_km2, 0);
  const includesOneSided = Array.isArray(result.transitions.flow_class_codes);
  const tooltip = ({ active, payload, label }: any) => {
    if (!active || !payload?.length) return null;
    const row = result.annual.find((item: any) => item.year === Number(label));
    return <div className="lulc-tooltip"><b>{label}</b>
      {row?.classes.filter((item: any) => item.area_km2 > 0).map((item: any) => <div key={item.code} style={{ color: item.color }}>
        {item.name}: {chartNumber(item.share_of_aoi_percent)}% · {fmtKm2(item.area_km2)} km²
      </div>)}
      <div>Unclassified / No data: {chartNumber(row?.total_area_km2 ? row.unclassified_area_km2 / row.total_area_km2 * 100 : 0)}% · {fmtKm2(row?.unclassified_area_km2 ?? 0)} km²</div>
    </div>;
  };
  return <div className="area-profile-results">
    <div className="chartbox">
      <h4>Administrative Profile</h4>
      <table className="site-admin-table"><tbody>
        {([["Village", "village"], ["Sub-district", "subdistrict"], ["District", "district"], ["State", "state"]] as const).map(([label, key]) =>
          <tr key={key}><th scope="row">{label}</th><td>{result.administrative_areas?.[key]?.join(", ") || "None identified"}</td></tr>)}
      </tbody></table>
      {result.administrative_warnings?.map((warning: string) => <p className="err" role="status" key={warning}>{warning}</p>)}
    </div>
    <div className="kpis lulc-kpis profile-summary-primary">
      <div className="kpi profile-prominent-kpi">{interpretationButton("lulc", "Prominent land cover", prominent,
        result.classes.find((item: ClassRecord) => item.code === prominent?.code)?.interpretation?.trim()
          || INTERPRETATION_PLACEHOLDER)}<b>{prominent?.name ?? "—"}</b>
        <span style={{ padding: "0px" }}>Prominent land cover · {selectedAnnual.year} <br /> {prominent ? `${fmtKm2(prominent.area_km2)} km² · ${chartNumber(prominent.share_of_aoi_percent)}%` : "No classified area"} </span></div>
      {([["Largest net gain", largestGain, "gain"], ["Largest net loss", largestLoss, "loss"]] as const).map(([label, change, tone]) =>
        <div className={`kpi lulc-change-kpi ${tone}`} key={label}
          title="Net area change between the first and last available years may include missing classification.">
          <span className="lulc-change-label">{label}</span>
          <b>{change ? `${change.area_change_km2 > 0 ? "+" : ""}${chartNumber(change.area_change_km2)} km²` : "—"}</b>
          <span>{change ? `${change.name} · ${result.transition_years[0]}–${result.transition_years[1]}`
            : result.years.length > 1 ? `No net ${tone}` : "Requires at least two years"}</span>
        </div>)}
    </div>
    <div className="kpis lulc-kpis profile-summary-secondary">
      <div className="kpi profile-prominent-kpi">{interpretationButton("soil-type", "Prominent soil type", prominentSoilType,
        prominentSoilType?.interpretation?.trim() || INTERPRETATION_PLACEHOLDER)}<b>{soilTypeSummaryName}</b>
        <span>Prominent soil type<br />{prominentSoilType ? `${fmtKm2(prominentSoilType.area_sq_km)} km² · ${chartNumber(prominentSoilType.percentage_of_aoi)}%` : result.soil_type_profile ? "No classified area" : "Run Site Profile again to calculate soil type"}</span></div>
      <div className="kpi profile-prominent-kpi">{interpretationButton("soil", "Prominent soil texture", prominentSoil,
        prominentSoil?.interpretation?.trim() || "Interpretation is unavailable.")}<b>{prominentSoil?.name ?? "—"}</b>
        <span>Prominent soil texture<br />{prominentSoil ? `${fmtKm2(prominentSoil.area_sq_km)} km² · ${chartNumber(prominentSoil.percentage_of_aoi)}%` : "No classified area"}</span></div>
      <div className="kpi profile-prominent-kpi">{interpretationButton("aquifer", "Prominent aquifer", prominentAquifer,
        prominentAquifer?.interpretation?.trim() || "Interpretation is unavailable.")}<b>{prominentAquifer?.name ?? "—"}</b>
        <span>Prominent aquifer<br />{prominentAquifer ? `${fmtKm2(prominentAquifer.area_sq_km)} km² · ${chartNumber(prominentAquifer.percentage_of_aoi)}%` : "No classified area"}</span></div>
    </div>
    {interpretation && <InterpretationPopover interpretation={interpretation} onClose={closeInterpretation} />}
    <div className="site-profile-tabs" role="tablist" aria-label="Site Profile sections">
      {([["land-cover", "Land Cover"], ["soil-profile", "Soil Profile"], ["aquifer", "Aquifer"]] as const).map(([id, label]) =>
        <button key={id} type="button" role="tab" id={`${tabsId}-${id}-tab`} aria-controls={`${tabsId}-${id}-panel`}
          aria-selected={section === id} className={section === id ? "selected" : ""}
          onClick={() => { setHoveredClass(null); setSection(id); }}>{label}</button>)}
    </div>
    <div role="tabpanel" id={`${tabsId}-land-cover-panel`} aria-labelledby={`${tabsId}-land-cover-tab`} hidden={section !== "land-cover"}>
    <ExpandableChart className="chartbox" title="Annual land-cover composition">
      <h4>Annual land-cover composition</h4>
      <p className="muted lulc-chart-note">Click a class segment or legend item to link selection across the chart, transition diagram, and map.</p>
      <div className="lulc-chart"><ResponsiveContainer><BarChart data={chartData} margin={{ top: 8, right: 12, bottom: 22, left: 2 }}>
        <CartesianGrid stroke="#dfe6e0" strokeDasharray="3 3" vertical={false} />
        <XAxis dataKey="year" label={chartXAxisLabel("Year")} tick={{ fontSize: 11, fill: "#69756f" }} />
        <YAxis domain={[0, 100]} allowDataOverflow ticks={[0, 25, 50, 75, 100]} label={chartYAxisLabel("AOI area (%)")}
          tickFormatter={value => `${Math.round(Number(value))}%`} width={65} tick={{ fontSize: 11, fill: "#69756f" }} />
        <ChartTooltip content={tooltip} />
        {classes.map(item => <Bar isAnimationActive={false} key={item.code} dataKey={`class_${item.code}`} stackId="area" name={item.name} fill={item.color}>
          {chartData.map((_row: any, index: number) => <Cell key={`${item.code}-${index}`}
            fillOpacity={selectedClass == null || selectedClass === item.code ? 1 : 0.25}
            onClick={() => onSelectClass(selectedClass === item.code ? null : item.code)} />)}
        </Bar>)}
        {hasUnclassified && <Bar isAnimationActive={false} dataKey="unclassified" stackId="area" name="Unclassified / No data" fill={UNCLASSIFIED_COLOR}>
          {chartData.map((_row: any, index: number) => <Cell key={`unclassified-${index}`}
            fillOpacity={selectedClass == null || selectedClass === UNCLASSIFIED ? 1 : 0.25}
            onClick={() => onSelectClass(selectedClass === UNCLASSIFIED ? null : UNCLASSIFIED)} />)}
        </Bar>}
      </BarChart></ResponsiveContainer></div>
      <div className="lulc-legend">
        {classes.map(item => <button key={item.code} type="button" aria-pressed={selectedClass === item.code}
          aria-describedby={hoveredClass?.code === item.code && !hoveredClass.side ? tooltipId : undefined}
          className={selectedClass != null && selectedClass !== item.code ? "dim" : ""}
          onMouseEnter={event => { if (result.years.length > 1) setHoveredClass({ code: item.code, anchor: event.currentTarget.getBoundingClientRect() }); }}
          onMouseLeave={() => setHoveredClass(null)}
          onFocus={event => { if (result.years.length > 1) setHoveredClass({ code: item.code, anchor: event.currentTarget.getBoundingClientRect() }); }}
          onBlur={() => setHoveredClass(null)}
          onClick={() => onSelectClass(selectedClass === item.code ? null : item.code)}>
          <i style={{ backgroundColor: item.color }} />{item.name}
        </button>)}
        {hasUnclassified && <button type="button" aria-pressed={selectedClass === UNCLASSIFIED}
          aria-describedby={hoveredClass?.code === UNCLASSIFIED && !hoveredClass.side ? tooltipId : undefined}
          className={selectedClass != null && selectedClass !== UNCLASSIFIED ? "dim" : ""}
          onMouseEnter={event => { if (result.years.length > 1) setHoveredClass({ code: UNCLASSIFIED, anchor: event.currentTarget.getBoundingClientRect() }); }}
          onMouseLeave={() => setHoveredClass(null)}
          onFocus={event => { if (result.years.length > 1) setHoveredClass({ code: UNCLASSIFIED, anchor: event.currentTarget.getBoundingClientRect() }); }}
          onBlur={() => setHoveredClass(null)}
          onClick={() => onSelectClass(selectedClass === UNCLASSIFIED ? null : UNCLASSIFIED)}>
          <i style={{ backgroundColor: UNCLASSIFIED_COLOR }} />Unclassified / No data
        </button>}
      </div>
    </ExpandableChart>
    {result.years.length > 1 ? <ExpandableChart className="chartbox" title={`Land Cover Transitions: ${result.transition_years[0]} → ${result.transition_years[1]}`}>
      <h4>Land Cover Transitions: {result.transition_years[0]} → {result.transition_years[1]}</h4>
      {includesOneSided && <p className="lulc-chart-note">
        {fmtKm2(numberOfChanges)} km² changed class where both years are classified ·
        {` ${fmtKm2(result.transitions.one_sided_area_km2)} km² is classified in only one year`}
      </p>}
      <p className="muted lulc-chart-note">{includesOneSided
        ? ""
        : "This saved profile excludes pixels unclassified in either endpoint year. Run analysis again to include one-sided data."} Hover or focus a class for details. Click a left class to highlight outgoing flows, a right class for incoming flows, or a flow to isolate it.</p>
      <AreaProfileSankey result={result} selectedClass={selectedClass} onSelectClass={onSelectClass}
        onHover={setHoveredClass} tooltipId={tooltipId} hovered={hoveredClass} active={section === "land-cover"} />
    </ExpandableChart> : <div className="chartbox muted">Transitions require at least two available years.</div>}
    {hoveredClass && <ClassHoverDetails result={result} hover={hoveredClass} id={tooltipId} />}
    <div className="climate-method"><b>Source and method</b><p>{result.source?.collection && result.source.collection !== "projects/sat-io/open-datasets/landcover/ESRI_Global-LULC_10m_TS"
      ? "This saved profile uses an older land-cover source."
      : <a href={REPORT_CREDITS.lulc.url} target="_blank" rel="noopener noreferrer">{REPORT_CREDITS.lulc.label}</a>
       }. Net gains and losses compare first and last year class areas and may include changes in missing classification.</p></div>
    </div>
    <div role="tabpanel" id={`${tabsId}-soil-profile-panel`} aria-labelledby={`${tabsId}-soil-profile-tab`} hidden={section !== "soil-profile"}>
      <SoilTypeProfile profile={result.soil_type_profile} />
      <SoilTextureProfile profile={result.soil_profile} />
      <SoilSources soilTypeProfile={result.soil_type_profile} soilProfile={result.soil_profile} />
    </div>
    <div role="tabpanel" id={`${tabsId}-aquifer-panel`} aria-labelledby={`${tabsId}-aquifer-tab`} hidden={section !== "aquifer"}>
      <AquiferProfile profile={result.aquifer_profile} />
    </div>
  </div>;
}
