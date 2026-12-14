import { useEffect, useRef, useState } from "react";
import { post } from "../api";

export default function ReportNameDialog({ geometry, onClose, onOpen }: { geometry: unknown; onClose: () => void; onOpen: (siteName: string) => void }) {
  const [siteName, setSiteName] = useState("");
  const [suggestedName, setSuggestedName] = useState("");
  const [lookupMessage, setLookupMessage] = useState("Finding the largest intersecting village…");
  const dialog = useRef<HTMLElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const edited = useRef(false);

  useEffect(() => {
    let active = true;
    if (!geometry) {
      setLookupMessage("Village name unavailable; enter a site name.");
      return () => { active = false; };
    }
    post<{ largest_intersecting_village: string | null; warnings?: string[] }>("/api/reports/site-name", { geometry })
      .then(result => {
        if (!active) return;
        if (result.largest_intersecting_village !== null && typeof result.largest_intersecting_village !== "string") {
          throw new Error("The village overlap result is unavailable.");
        }
        const name = result.largest_intersecting_village?.trim() ?? "";
        setSuggestedName(name);
        if (!edited.current) setSiteName(name);
        const warning = result.warnings?.find(item => /^Village (boundaries|overlap area) unavailable:/.test(item));
        setLookupMessage(name ? "" : warning ? `${warning}. Enter a site name.` : "No named village overlaps this area; enter a site name.");
      })
      .catch(error => {
        if (active) setLookupMessage(`Village name unavailable: ${error instanceof Error ? error.message : "lookup failed"}. Enter a site name.`);
      });
    return () => { active = false; };
  }, [geometry]);

  useEffect(() => {
    const previousFocus = document.activeElement;
    input.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      } else if (event.key === "Tab") {
        const controls = dialog.current?.querySelectorAll<HTMLElement>("button:not(:disabled), input");
        const first = controls?.[0];
        const last = controls?.[controls.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last?.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first?.focus();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      if (previousFocus instanceof HTMLElement) previousFocus.focus();
    };
  }, [onClose]);

  return <div className="download-dialog-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
    <section ref={dialog} className="download-dialog" role="dialog" aria-modal="true" aria-labelledby="report-name-title" aria-describedby="report-name-description">
      <header>
        <h3 id="report-name-title">Name your site</h3>
        <button type="button" className="download-dialog-close" aria-label="Close site name window" onClick={onClose}>×</button>
      </header>
      <p id="report-name-description" className="muted">Enter a site name to identify this area in the report and PDF.</p>
      {lookupMessage && <p className="muted" role="status">{lookupMessage}</p>}
      <form onSubmit={event => {
        event.preventDefault();
        if (!siteName.trim()) { input.current?.reportValidity(); return; }
        onOpen(siteName.trim());
      }}>
        <label className="field">Site name
          <input ref={input} type="text" required pattern={".*\\S.*"} title="Enter a site name, not just spaces." value={siteName} onChange={event => { edited.current = true; setSiteName(event.target.value); }} placeholder={suggestedName || "Enter site name"} />
        </label>
        <footer>
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={!siteName.trim()}>Open report</button>
        </footer>
      </form>
    </section>
  </div>;
}
