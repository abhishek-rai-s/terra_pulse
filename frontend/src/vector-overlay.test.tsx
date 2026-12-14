import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import VectorOverlayControls, { nextOverlayColor, VECTOR_OVERLAY_COLORS } from "./components/VectorOverlayControls";
import { vectorOverlayPopup, type VectorOverlay } from "./components/MapView";

const response = {
  name: "Canals", feature_count: 2, geometry_types: ["line", "point"], bounds: [70, 20, 80, 30], simplified: false,
  data: { type: "FeatureCollection", features: [] },
};

function Harness({ onZoom }: { onZoom: (bounds: number[]) => void }) {
  const [overlays, setOverlays] = useState<VectorOverlay[]>([]);
  return <VectorOverlayControls overlays={overlays} onChange={setOverlays} onZoom={onZoom} />;
}

describe("vector overlay layers", () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  it("uploads a file, adds a toggleable legend entry and can remove it", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(response), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const onZoom = vi.fn();
    render(<Harness onZoom={onZoom} />);
    const file = new File(["{}"], "canals.geojson", { type: "application/geo+json" });
    await act(async () => { fireEvent.change(screen.getByLabelText("Upload overlay layer"), { target: { files: [file] } }); });
    expect(fetchMock).toHaveBeenCalledWith("/api/overlays/upload", expect.objectContaining({ method: "POST" }));
    const toggle = await screen.findByRole("checkbox", { name: "Canals" }) as HTMLInputElement;
    expect(toggle.checked).toBe(true);
    expect(onZoom).toHaveBeenCalledWith([70, 20, 80, 30]);
    expect(screen.getByText("Lines")).toBeTruthy();
    expect(screen.getByText("Points")).toBeTruthy();
    fireEvent.click(toggle);
    expect(toggle.checked).toBe(false);
    expect(screen.queryByText("Lines")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Remove Canals" }));
    expect(screen.queryByRole("checkbox", { name: "Canals" })).toBeNull();
  });

  it("shows the server's error for an unreadable file", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: { code: "invalid_overlay", message: "File is not valid KML" } }), { status: 422 })));
    render(<Harness onZoom={vi.fn()} />);
    await act(async () => { fireEvent.change(screen.getByLabelText("Upload overlay layer"), { target: { files: [new File(["x"], "a.kml")] } }); });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("File is not valid KML"));
  });

  it("assigns unused colours and escapes attribute popups", () => {
    expect(nextOverlayColor([])).toBe(VECTOR_OVERLAY_COLORS[0]);
    expect(nextOverlayColor([{ color: VECTOR_OVERLAY_COLORS[0] }])).toBe(VECTOR_OVERLAY_COLORS[1]);
    const html = vectorOverlayPopup("Wells", { name: "<b>x</b>", depth: 4, empty: null });
    expect(html).toContain("&#60;b&#62;x&#60;/b&#62;");
    expect(html).toContain("<th scope=\"row\">depth</th><td>4</td>");
    expect(html).not.toContain("empty");
  });
});
