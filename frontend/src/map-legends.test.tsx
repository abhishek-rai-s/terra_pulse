import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ContourToggle, MapLayerLegend } from "./App";

describe("map layer legends", () => {
  it("rounds small values while keeping nearby range limits distinct", () => {
    const legend = { type: "ramp", min: 0.0000466, max: 0.0002, stops: [[0, "#000000"], [1, "#ffffff"]] };
    const view = render(<MapLayerLegend name="Slope" legend={legend} visible onChange={vi.fn()} />);
    expect([...view.container.querySelectorAll(".lbls span")].map(node => node.textContent)).toEqual(["0.00005", "0.0002"]);
    view.rerender(<MapLayerLegend name="Slope" legend={{ ...legend, max: 0.0000467 }} visible onChange={vi.fn()} />);
    const labels = [...view.container.querySelectorAll(".lbls span")].map(node => node.textContent);
    expect(labels[0]).not.toBe(labels[1]);
    view.unmount();
  });

  it("shows a continuous horizontal elevation gradient and updates its AOI range", () => {
    const legend = { type: "ramp", unit: "m", min: 176, max: 595,
      stops: [[0, "#355c3a"], [1 / 3, "#b8c878"], [2 / 3, "#d9c99d"], [1, "#8c6747"]] };
    const view = render(<MapLayerLegend name="Elevation" legend={legend} visible onChange={vi.fn()} />);
    const style = view.container.querySelector<HTMLElement>(".grad")!.style.background;
    expect(style).toContain("linear-gradient(90deg");
    expect(style).toContain("rgb(53, 92, 58)");
    expect(view.container.querySelector(".lbls")?.textContent).toBe("176.00595.00");
    view.rerender(<MapLayerLegend name="Elevation" legend={{ ...legend, min: -20, max: 20 }} visible onChange={vi.fn()} />);
    expect(view.container.querySelector(".lbls")?.textContent).toBe("-20.0020.00");
    view.unmount();
  });

  it("shows a ramp unit in the layer name and keeps its limits and note", () => {
    const onChange = vi.fn();
    const legend = { type: "ramp", unit: "m", min: 1, max: 23.456,
      stops: [[0, "#000000"], [1, "#ffffff"]], note: "Colour uses a logarithmic stretch." };
    const view = render(<MapLayerLegend name="Elevation" legend={legend} visible onChange={onChange} />);
    expect(screen.getByRole("checkbox", { name: "Elevation (m)" })).toBeTruthy();
    expect(view.container.querySelector("label")?.className).toBe("map-layer-toggle");
    expect(view.container.querySelector(".lbls")?.textContent).toBe("1.0023.46");
    expect(view.container.querySelector(".layer-legend")?.textContent).toBe("1.0023.46Colour uses a logarithmic stretch.");
    fireEvent.click(screen.getByRole("checkbox"));
    expect(onChange).toHaveBeenCalledOnce();
    view.rerender(<MapLayerLegend name="Elevation" legend={legend} visible={false} onChange={onChange} />);
    expect(view.container.querySelector(".layer-legend")).toBeNull();
    const checkbox = screen.getByRole("checkbox", { name: "Elevation (m)" }) as HTMLInputElement;
    expect(checkbox.checked).toBe(false);
    expect(checkbox.nextElementSibling?.textContent).toBe("Elevation (m)");
    view.rerender(<MapLayerLegend name="Elevation" legend={legend} visible onChange={onChange} />);
    expect(checkbox.checked).toBe(true);
  });

  describe("contour interval control", () => {
    it("shows dynamic, legacy and flat-terrain intervals", () => {
      const onChange = vi.fn();
      const view = render(<ContourToggle interval={0.2} visible={false} onChange={onChange} />);
      expect(view.container.querySelector("label")?.className).toBe("map-layer-toggle");
      const toggle = screen.getByRole("checkbox", { name: "0.2 m contours" });
      fireEvent.click(toggle);
      expect(onChange).toHaveBeenCalledOnce();
      view.rerender(<ContourToggle interval={0.0000466} visible onChange={onChange} />);
      expect(screen.getByRole("checkbox", { name: "0.00005 m contours" })).toBeTruthy();
      view.rerender(<ContourToggle interval={undefined} visible onChange={onChange} />);
      expect((screen.getByRole("checkbox", { name: "10 m contours" }) as HTMLInputElement).checked).toBe(true);
      view.rerender(<ContourToggle interval={null} visible={false} onChange={onChange} />);
      expect((screen.getByRole("checkbox", { name: "Contours (no elevation range)" }) as HTMLInputElement).disabled).toBe(true);
    });
  });

  it("keeps categorical legends and handles missing units", () => {
    const onChange = vi.fn();
    const view = render(<MapLayerLegend name="Vegetation" visible onChange={onChange}
      legend={{ type: "classes", items: [{ label: "No data", color: null }] }} />);
    expect(screen.getByRole("checkbox", { name: "Vegetation" })).toBeTruthy();
    expect(view.container.querySelector(".sw.no-data")).toBeTruthy();
    view.rerender(<MapLayerLegend name="Surface Water" visible onChange={onChange}
      legend={{ type: "ramp", min: 0, max: 1, stops: [[0, "#000000"], [1, "#ffffff"]] }} />);
    expect(screen.getByRole("checkbox", { name: "Surface Water" })).toBeTruthy();
  });

});
