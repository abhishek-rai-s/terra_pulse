import { useEffect } from "react";
import SummaryReport from "./SummaryReport";

/** Full-page native HTML report for opening a saved TerraPulse analysis batch. */
export default function ReportViewApp() {
  const batchId = new URLSearchParams(window.location.search).get("batch_id");
  useEffect(() => { document.title = "TerraPulse Landscape Assessment"; }, []);
  return <main className="report-view-route"><SummaryReport batchId={batchId} /></main>;
}
