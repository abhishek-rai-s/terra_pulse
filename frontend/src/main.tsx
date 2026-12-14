import { createRoot } from "react-dom/client";
import App from "./App";
import ReportPrintApp from "./components/ReportPrintApp";
import ReportViewApp from "./components/ReportViewApp";
import "./styles.css";
import "./analysis-panel.css";
import "maplibre-gl/dist/maplibre-gl.css";

createRoot(document.getElementById("root")!).render(
  window.location.pathname === "/report/print" ? <ReportPrintApp /> :
    window.location.pathname === "/report/view" ? <ReportViewApp /> : <App />
);
