import { useEffect, useRef, useState } from "react";

/** CSS pixels per millimetre (1 CSS px = 1/96 in, printed at true size). */
const PX_PER_MM = 96 / 25.4;

const SCALE_LENGTH_M = 1000;

export type ScaleBarSpec = { lengthM: number; barMm: number; label: string };

/** Returns the physical width needed to represent a fixed one-kilometre distance. */
export function pickScaleBar(extentWidthM: number, renderedWidthMm: number): ScaleBarSpec | null {
  if (!Number.isFinite(extentWidthM) || !Number.isFinite(renderedWidthMm) || extentWidthM <= 0 || renderedWidthMm <= 0) return null;
  return {
    lengthM: SCALE_LENGTH_M,
    barMm: SCALE_LENGTH_M * renderedWidthMm / extentWidthM,
    label: "1 km",
  };
}

/**
 * A map-proportional one-kilometre scale bar and north marker rendered below
 * the map.
 */
export default function MapFurniture({ extentWidthM, bearingDeg = 0, mapWidthFraction = 1 }:
  { extentWidthM: number; bearingDeg?: number; mapWidthFraction?: number }) {
  const stripRef = useRef<HTMLDivElement | null>(null);
  const [spec, setSpec] = useState<ScaleBarSpec | null>(null);
  useEffect(() => {
    const strip = stripRef.current;
    if (!strip) return;
    const measure = () => {
      const widthMm = strip.getBoundingClientRect().width * mapWidthFraction / PX_PER_MM;
      setSpec(pickScaleBar(extentWidthM, widthMm));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(strip);
    return () => observer.disconnect();
  }, [extentWidthM, mapWidthFraction]);
  const barWidthPx = spec ? spec.barMm * PX_PER_MM : 0;
  return <div ref={stripRef} className="report-map-furniture" aria-hidden="true">
    {spec && <div className="report-scale-bar">
      <span className="report-scale-label">{spec.label}</span>
      <svg className="report-scale-rule" width={barWidthPx + 1} height="9" role="presentation">
        <line x1="0.5" y1="4.5" x2={barWidthPx + 0.5} y2="4.5" stroke="#1c2b3f" strokeWidth="2"/>
        <line x1="0.5" y1="1" x2="0.5" y2="8" stroke="#1c2b3f" strokeWidth="1"/>
        <line x1={barWidthPx + 0.5} y1="1" x2={barWidthPx + 0.5} y2="8" stroke="#1c2b3f" strokeWidth="1"/>
      </svg>
    </div>}
    <svg className="report-north-arrow" viewBox="0 0 32 32" role="presentation">
      <circle cx="16" cy="16" r="14" fill="#fff" stroke="#1c2b3f" strokeWidth="1.5"/>
      <g transform={`rotate(${bearingDeg} 16 16)`}>
        <line x1="16" y1="1" x2="16" y2="16" stroke="#1c2b3f" strokeWidth="3"/>
        
      </g>
    </svg>
  </div>;
}
