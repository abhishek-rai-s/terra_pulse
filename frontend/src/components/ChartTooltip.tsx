import { cloneElement, createElement, isValidElement, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { DefaultTooltipContent, Tooltip } from "recharts";
import type { TooltipContentProps, TooltipProps, TooltipValueType } from "recharts";

type Props = TooltipProps<TooltipValueType, string | number>;

function FloatingContent({ tooltip, content }: {
  tooltip: TooltipContentProps<TooltipValueType, string | number>;
  content: Props["content"];
}) {
  const anchor = useRef<HTMLSpanElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);
  const active = tooltip.active && tooltip.payload.length > 0;
  const x = tooltip.coordinate?.x;
  const y = tooltip.coordinate?.y;
  useLayoutEffect(() => {
    if (!active || x == null || y == null) {
      setPosition(null);
      return;
    }
    const update = () => {
      const chart = anchor.current?.closest(".recharts-wrapper")?.getBoundingClientRect();
      const tip = box.current?.getBoundingClientRect();
      if (!chart || !tip) return;
      const left = Math.max(8, Math.min(chart.left + x + 12, window.innerWidth - tip.width - 8));
      const below = chart.top + y + 12;
      const top = Math.max(8, Math.min(below + tip.height <= window.innerHeight - 8 ? below : chart.top + y - tip.height - 12, window.innerHeight - tip.height - 8));
      setPosition({ left, top });
    };
    update();
    window.addEventListener("scroll", update, true);
    window.addEventListener("resize", update);
    return () => {
      window.removeEventListener("scroll", update, true);
      window.removeEventListener("resize", update);
    };
  }, [active, x, y, tooltip.payload]);

  const rendered = isValidElement(content) ? cloneElement(content, tooltip)
    : typeof content === "function" ? createElement(content, tooltip)
      : <DefaultTooltipContent {...tooltip} />;
  return <>
    <span ref={anchor} style={{ display: "none" }} />
    {active && createPortal(<div ref={box} className="floating-chart-tooltip"
      style={{ left: position?.left ?? 0, top: position?.top ?? 0, visibility: position ? "visible" : "hidden" }}>{rendered}</div>, document.body)}
  </>;
}

export default function ChartTooltip(props: Props) {
  return <Tooltip isAnimationActive={false} {...props} content={tooltip => <FloatingContent tooltip={tooltip} content={props.content} />} />;
}
