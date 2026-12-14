import { useEffect } from "react";
import SummaryReport from "./SummaryReport";

/** Compatibility route retained for the existing backend PDF renderer. */
export default function ReportPrintApp() {
  const params = new URLSearchParams(window.location.search);
  const batchId = params.get("batch_id");
  const printAfterLoad = params.get("print") === "1";
  useEffect(() => { document.title = "TerraPulse Landscape Assessment"; }, []);
  return <main className="report-print-route"><SummaryReport batchId={batchId} printAfterLoad={printAfterLoad} /></main>;
}
