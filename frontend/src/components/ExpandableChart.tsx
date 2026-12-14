import { createContext, useContext, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";

const ExpandedChartContext = createContext(false);
export const useExpandedChart = () => useContext(ExpandedChartContext);

export default function ExpandableChart({ title, className, children, as: Element = "div", labelledBy }: {
  title: string;
  className: string;
  children: ReactNode;
  as?: "div" | "section";
  labelledBy?: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const container = useRef<HTMLElement>(null);
  useEffect(() => { if (expanded) button.current?.focus(); }, [expanded]);
  const close = () => {
    setExpanded(false);
    button.current?.focus();
  };
  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (!expanded) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === "Tab") {
      const focusable = Array.from(container.current?.querySelectorAll<HTMLElement>(
        'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ) ?? []).filter(element => element.getClientRects().length > 0);
      if (!focusable.length) return;
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault(); last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault(); first.focus();
      }
    }
  };
  return <>
    {expanded && createPortal(<div className="chart-window-backdrop" onClick={close} />, document.body)}
    <Element ref={element => { container.current = element; }} className={`${className} chart-window${expanded ? " is-expanded" : ""}`}
      role={expanded ? "dialog" : undefined} aria-modal={expanded ? true : undefined}
      aria-label={expanded ? title : undefined} aria-labelledby={!expanded ? labelledBy : undefined}
      onKeyDown={onKeyDown}>
      <div className="chart-window-controls">
        <button ref={button} type="button" className="chart-window-toggle"
          aria-label={`${expanded ? "Close" : "Maximize"} ${title}`}
          title={expanded ? "Close chart" : "Maximize chart"}
          onClick={() => expanded ? close() : setExpanded(true)}>
          {expanded ? <span aria-hidden="true">×</span> : <svg aria-hidden="true" viewBox="0 0 24 24">
            <path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5" />
          </svg>}
        </button>
      </div>
      <ExpandedChartContext.Provider value={expanded}>{children}</ExpandedChartContext.Provider>
    </Element>
  </>;
}
